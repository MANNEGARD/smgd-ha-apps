#!/usr/bin/python3
"""smgd-rapport: skickar maskinens statusrapport till portalens Supervisor-sida (POST https://smgd.se/api/supervisor/rapport).

  smgd-rapport visa      skriver rapporten som JSON utan att skicka något (felsökning; rör inget tillstånd)
  smgd-rapport skicka    samlar in och skickar EN rapport (det timern kör varje minut)
  smgd-rapport nyckel    ägaren skriver in maskinens nyckel vid tangentbordet (utan eko, aldrig som argument)
  smgd-rapport status    visar hur det gick sist; felkod 1 om rapporterna inte går fram
  smgd-rapport live      (tjänsten smgd-rapport-live) väntar på att någon tittar på Supervisor och skickar då liveprov varje sekund

Formatet är portalens (smgd-portal, server/rapport-schema.ts, version 1). Bara standardbiblioteket i python3; kommandon som
anropas om de finns: systemctl, docker, qm, pct, apt-get. Inställningar: /etc/smgd/rapport.env, nyckeln: /etc/smgd/rapport-nyckel.
Raderar ingenting utanför sina egna tillståndsfiler (/var/lib/smgd-rapport). Se README.md.
"""
import glob
import json
import os
import re
import shutil
import signal
import socket
import stat
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

VERSION = "0.2.1"
RAPPORTOR = f"smgd-rapport {VERSION}"

# Gränser ur portalens GRANSER (rapport-schema.ts). Överskrids listgränserna avvisar portalen HELA rapporten, så vi kapar själva.
MAX_DISKAR, MAX_TJANSTER, MAX_VM, MAX_BACKUPER, MAX_ANMALNINGAR = 16, 100, 100, 20, 20
LANGD_NAMN, LANGD_TEXT, LANGD_ANMALAN, LANGD_MONTERING = 64, 200, 500, 128
NYCKEL_FORM = re.compile(r"^sd1\.[a-f0-9]{12}\.[A-Za-z0-9_-]{43}$")
MASKINNAMN = re.compile(r"^[a-z0-9][a-z0-9-]{1,31}$")
NIVAER = ("info", "varning", "fel")
VIKT = {"fel": 0, "varning": 1, "info": 2}

# Filsystem som räknas som riktiga (resten: tmpfs, overlay, fuse, proc …).
RIKTIGA_FS = {"ext2", "ext3", "ext4", "xfs", "btrfs", "zfs", "f2fs", "vfat", "exfat", "ntfs", "ntfs3", "jfs", "reiserfs"}
UTESLUT_UNDER = ("/var/lib/docker", "/var/lib/containers", "/snap", "/run", "/sys", "/proc", "/dev")
# Hur gammal en vecko- respektive månadskontroll får bli innan den rapporteras som varning (timrarna: söndag / den 1:a).
KONTROLL_MAX_DAGAR = {"kontroll": 8, "prov": 35}


def standard() -> dict:
    return {
        "URL": "https://smgd.se/api/supervisor/rapport",
        "MASKIN": "",
        "TJANSTER": "",
        "DOCKER": "auto",
        "DOCKER_IGNORERA": "",
        "UPPDATERINGAR": "ja",
        "TILLAT_HTTP": "nej",
        "TIDSGRANS_S": "20",
        "ANMALAN_MIN": "60",
        "ENV": "/etc/smgd/rapport.env",
        "TJANSTFIL": "/run/smgd-rapport-tjanster/tjanster.json",  # skrivs av smgd-rapport-tjanster.service (har systemd-åtkomst, inget nät); rapportören når inte systemd själv
        "NYCKELFIL": "/etc/smgd/rapport-nyckel",
        "TILLSTAND": "/var/lib/smgd-rapport",
        "ANMALNINGAR": "/var/lib/smgd/anmalningar",
        "BACKUPKAT": "/var/lib/smgd-restic",
        "VPSHAMTA_STATUS": "/var/lib/smgd-vps-hamta/status.json",
        "VPSBACKUP_STATUS": "/var/lib/smgd-backup/status.json",
        "VERKTYG_STATUS": "/var/lib/smgd-verktyg-status/status.json",
        "ATGARDER": "/etc/smgd/atgarder.conf",
        "ATGARD_KO": "/var/lib/smgd/atgard/uppdrag",          # det ENDA rapportören och live-tjänsten får skriva i
        "ATGARD_INTERN": "/var/lib/smgd/atgard-intern",      # bara smgd-atgard skriver här; rapportören läser resultat och pågår
        "LIVE": "ja",
        "LIVE_URL": "",
        "LIVE_MAX_MIN": "30",
    }


def las_env_fil(sokvag: str) -> dict:
    ut = {}
    try:
        with open(sokvag, encoding="utf-8") as f:
            for rad in f:
                rad = rad.strip()
                if not rad or rad.startswith("#") or "=" not in rad:
                    continue
                k, v = rad.split("=", 1)
                k, v = k.strip(), v.strip()
                if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
                    v = v[1:-1]
                if k.startswith("SMGD_RAPPORT_"):
                    ut[k[len("SMGD_RAPPORT_"):]] = v
    except FileNotFoundError:
        pass
    return ut


def las_config() -> dict:
    c = standard()
    # Sökvägen till själva filen kan bara komma från miljön (annars vore det en cirkel).
    c["ENV"] = os.environ.get("SMGD_RAPPORT_ENV", c["ENV"])
    c.update(las_env_fil(c["ENV"]))
    for k in list(c):
        if f"SMGD_RAPPORT_{k}" in os.environ:
            c[k] = os.environ[f"SMGD_RAPPORT_{k}"]
    if not c["MASKIN"]:
        c["MASKIN"] = socket.gethostname().split(".")[0].lower()
    # Nyckeln kan komma som en systemd-"credential" (LoadCredential=nyckel:/etc/smgd/rapport-nyckel): live-tjänsten körs som DynamicUser och når inte /etc/smgd/rapport-nyckel själv.
    cred = os.environ.get("CREDENTIALS_DIRECTORY", "")
    if cred and c["NYCKELFIL"] == standard()["NYCKELFIL"] and "SMGD_RAPPORT_NYCKELFIL" not in os.environ and os.path.isfile(os.path.join(cred, "nyckel")):
        c["NYCKELFIL"] = os.path.join(cred, "nyckel")
    return c


# ---------- loggning (journalen: prioritetsprefix när vi körs av systemd) ----------
def logga(niva: str, text: str) -> None:
    pre = {"fel": "<3>", "varning": "<4>", "info": "<6>"}[niva] if os.environ.get("JOURNAL_STREAM") else ""
    ut = sys.stderr if niva != "info" else sys.stdout
    print(f"{pre}{niva.upper() if niva != 'info' else 'INFO'}: {text}", file=ut, flush=True)


def kapa(s: str, n: int) -> str:
    s = re.sub(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]", "", re.sub(r"[\t\n\r]+", " ", str(s))).strip()
    s = re.sub(r" {2,}", " ", s)
    return s if len(s) <= n else s[: n - 1].rstrip() + "…"


def iso(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def iso_ur_text(v) -> "str | None":
    """Tid ur en statusfil, som portalen kräver den: ISO 8601 med tidszon, år 2020–2100. Annars None."""
    if not isinstance(v, str) or not v:
        return None
    try:
        d = datetime.fromisoformat(v.replace("Z", "+00:00"))
    except ValueError:
        return None
    if d.tzinfo is None or not 2020 <= d.year <= 2100:
        return None
    return d.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def kor(args: list, timeout: int = 15, env_extra: "dict | None" = None) -> "subprocess.CompletedProcess | None":
    """Kör ett kommando utan skal. None om det saknas, tar för lång tid eller inte går att starta."""
    if shutil.which(args[0]) is None:
        return None
    env = dict(os.environ, LC_ALL="C", LANG="C")
    env.update(env_extra or {})
    try:
        return subprocess.run(args, capture_output=True, text=True, timeout=timeout, env=env, stdin=subprocess.DEVNULL)
    except (subprocess.TimeoutExpired, OSError):
        return None


def las_json_fil(sokvag: str):
    with open(sokvag, encoding="utf-8") as f:
        return json.load(f)


def skriv_atomart(sokvag: str, data: str, mode: int = 0o600) -> None:
    os.makedirs(os.path.dirname(sokvag), mode=0o700, exist_ok=True)
    tmp = f"{sokvag}.{os.getpid()}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, mode)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(data)
        os.replace(tmp, sokvag)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


# ---------- mätvärden ----------
def cpu_summa(proc: str = "/proc") -> "tuple[int, int] | None":
    try:
        with open(f"{proc}/stat") as f:
            d = f.readline().split()
        v = [int(x) for x in d[1:9]]  # user nice system idle iowait irq softirq steal (guest ingår redan i user)
        return sum(v), v[3] + v[4]
    except (OSError, ValueError, IndexError):
        return None


def cpu_last(tillstand: str, spara: bool, proc: str = "/proc") -> "float | None":
    """CPU-belastning i procent sedan förra rapporten (medelvärde över minuten). Utan färsk jämförelse: ett prov på en sekund."""
    nu = cpu_summa(proc)
    if nu is None:
        return None
    fil = os.path.join(tillstand, "cpu.json")
    fore = None
    try:
        d = las_json_fil(fil)
        if time.time() - d["t"] < 600 and d["total"] <= nu[0] and d["idle"] <= nu[1]:
            fore = (d["total"], d["idle"])
    except (OSError, ValueError, KeyError, TypeError):
        pass
    if fore is None:
        time.sleep(1)
        fore, nu = nu, (cpu_summa(proc) or nu)
    if spara:
        try:
            skriv_atomart(fil, json.dumps({"t": time.time(), "total": nu[0], "idle": nu[1]}))
        except OSError as e:
            logga("varning", f"kunde inte spara CPU-tillståndet: {e}")
    dt = nu[0] - fore[0]
    return None if dt <= 0 else round(max(0.0, min(100.0, 100.0 * (1 - (nu[1] - fore[1]) / dt))), 1)


def minne(proc: str = "/proc") -> "dict | None":
    try:
        m = {}
        with open(f"{proc}/meminfo") as f:
            for rad in f:
                k, _, v = rad.partition(":")
                m[k] = int(v.split()[0]) * 1024
        totalt, ledigt = m["MemTotal"], m["MemAvailable"]
        return {"anvant": max(0, totalt - ledigt), "totalt": totalt} if totalt > 0 else None
    except (OSError, ValueError, KeyError, IndexError):
        return None


def upptid(proc: str = "/proc") -> "int | None":
    try:
        with open(f"{proc}/uptime") as f:
            return int(float(f.read().split()[0]))
    except (OSError, ValueError, IndexError):
        return None


def temperatur(sys_rot: str = "/sys") -> "float | None":
    """Högsta temperaturen ur thermal_zone*/temp och hwmon*/temp*_input (millgrader); None om sensor saknas (t.ex. i en VM)."""
    varden = []
    for m in glob.glob(f"{sys_rot}/class/thermal/thermal_zone*/temp") + glob.glob(f"{sys_rot}/class/hwmon/hwmon*/temp*_input"):
        try:
            with open(m) as f:
                c = int(f.read().strip()) / 1000
            if -50 <= c <= 250:
                varden.append(c)
        except (OSError, ValueError):
            pass
    return round(max(varden), 1) if varden else None


def avkoda_mount(s: str) -> str:
    return re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), s)


def diskar(mounts_text: str, statvfs=os.statvfs, ar_katalog=os.path.isdir) -> list:
    """En post per riktig disk (en per enhet: bind-monteringar och subvolymer ger den kortaste monteringspunkten)."""
    per_enhet = {}
    for rad in mounts_text.splitlines():
        d = rad.split()
        if len(d) < 3:
            continue
        enhet, mp, fs = avkoda_mount(d[0]), avkoda_mount(d[1]), d[2]
        if fs not in RIKTIGA_FS or any(mp == u or mp.startswith(u + "/") for u in UTESLUT_UNDER) or not ar_katalog(mp):
            continue
        nyckel = enhet if fs == "zfs" else (enhet if enhet.startswith("/") else f"{fs}:{enhet}")
        if nyckel not in per_enhet or len(mp) < len(per_enhet[nyckel]):
            per_enhet[nyckel] = mp
    ut = []
    for mp in sorted(per_enhet.values()):
        try:
            s = statvfs(mp)
        except OSError:
            continue
        totalt = s.f_blocks * s.f_frsize
        if totalt > 0:
            ut.append({"monteringspunkt": kapa(mp, LANGD_MONTERING), "anvant": (s.f_blocks - s.f_bfree) * s.f_frsize, "totalt": totalt})
    return ut[:MAX_DISKAR]


# ---------- tjänster ----------
SYSTEMD_EGENSKAPER = ("LoadState", "ActiveState", "SubState", "Result", "Type")
TJANSTFIL_MAX_ALDER_S = 300


def systemd_egenskaper(c: "dict | None", unit: str) -> "dict | None":
    """Egenskaperna för en enhet. Rapportören når inte systemd själv (D-Bus och /run/systemd/private är spärrade i enheten, N2): hjälptjänsten
    smgd-rapport-tjanster skriver dem i en fil. Finns ingen fil alls (kört för hand, äldre installation) frågas systemctl direkt. None = svar saknas."""
    fil = c.get("TJANSTFIL") if c else None
    if fil and os.path.lexists(fil):
        try:
            d = las_json_fil(fil)
            if not isinstance(d, dict) or not isinstance(d.get("tid"), (int, float)) or time.time() - d["tid"] > TJANSTFIL_MAX_ALDER_S or not isinstance(d.get("enheter"), dict):
                return None
            e = d["enheter"].get(unit)
            return {k: str(e.get(k, "")) for k in SYSTEMD_EGENSKAPER} if isinstance(e, dict) else None
        except (OSError, ValueError):
            return None
    p = kor(["systemctl", "show"] + [x for k in SYSTEMD_EGENSKAPER for x in ("-p", k)] + ["--", unit], 10)
    if p is None or p.returncode != 0:
        return None
    return dict(r.split("=", 1) for r in p.stdout.splitlines() if "=" in r)


def tjanst_lage(unit: str, c: "dict | None" = None) -> dict:
    v = systemd_egenskaper(c, unit)
    if v is None:
        return {"namn": kapa(unit, LANGD_NAMN), "lage": "varning", "text": "tjänstens status saknas (systemctl svarade inte eller hjälptjänsten har inte kört)"}
    namn = kapa(unit, LANGD_NAMN)
    if v.get("LoadState") != "loaded":
        return {"namn": namn, "lage": "fel", "text": f"enheten finns inte ({v.get('LoadState', '?')})"}
    akt, sub, res, typ = v.get("ActiveState", ""), v.get("SubState", ""), v.get("Result", ""), v.get("Type", "")
    if akt == "active" or (akt == "inactive" and typ == "oneshot" and res == "success"):
        return {"namn": namn, "lage": "ok", "text": ""}
    if akt in ("activating", "reloading", "deactivating"):
        return {"namn": namn, "lage": "varning", "text": kapa(f"{akt} ({sub})", LANGD_TEXT)}
    return {"namn": namn, "lage": "fel", "text": kapa(f"{akt} ({sub}), resultat {res}", LANGD_TEXT)}


def docker_containrar(c: dict) -> list:
    if c["DOCKER"] == "nej" or (c["DOCKER"] == "auto" and shutil.which("docker") is None):
        return []
    p = kor(["docker", "ps", "-a", "--format", "{{.Names}}|{{.State}}|{{.Status}}"], 15, {"DOCKER_CONFIG": os.path.join(c["TILLSTAND"], "docker")})
    if p is None or p.returncode != 0:
        return [{"namn": "docker", "lage": "fel", "text": "docker svarar inte"}]
    ignorera = set(c["DOCKER_IGNORERA"].replace(",", " ").split())
    ut = []
    for rad in p.stdout.splitlines():
        d = rad.split("|", 2)
        if len(d) != 3 or d[0] in ignorera:
            continue
        namn, state, status = d
        if state == "running":
            lage = "fel" if "(unhealthy)" in status else "varning" if "health: starting" in status else "ok"
        elif state == "exited":
            lage = "varning" if re.search(r"Exited \(0\)", status) else "fel"
        elif state in ("paused", "created"):
            lage = "varning"
        else:  # restarting, dead, removing
            lage = "fel"
        ut.append({"namn": kapa(f"docker:{namn}", LANGD_NAMN), "lage": lage, "text": "" if lage == "ok" else kapa(f"{state}: {status}", LANGD_TEXT)})
    return ut


def tjanster(c: dict) -> list:
    ut = [tjanst_lage(u, c) for u in re.split(r"[,\s]+", c["TJANSTER"]) if u]
    ut += docker_containrar(c)
    return ut


# ---------- backuper ----------
def backuper(c: dict, minne_ok: dict) -> "tuple[list, list, list]":
    """(backuper, tjänster för vecko-/månadskontroller, anmälningar). minne_ok: namn → senast sedda lyckade tid (uppdateras)."""
    bk, extra_tj, anm = [], [], []
    host = socket.gethostname().split(".")[0].lower()
    for fil in sorted(glob.glob(os.path.join(c["BACKUPKAT"], "status-*.json"))):
        kmd = os.path.basename(fil)[len("status-"):-len(".json")]
        try:
            d = las_json_fil(fil)
            if not isinstance(d, dict):
                raise ValueError("inget objekt")
            ok = d.get("status") == "ok"
            tid = iso_ur_text(d.get("tid"))
            text = kapa(d.get("meddelande") or "", LANGD_TEXT)
            h = kapa(d.get("host") or host, 40)
        except (OSError, ValueError) as e:
            ok, tid, text, h = False, None, kapa(f"statusfilen {os.path.basename(fil)} kan inte läsas ({type(e).__name__})", LANGD_TEXT), host
        if kmd == "kor":
            namn = kapa(f"restic-{h}", LANGD_NAMN)
            if ok and tid:
                minne_ok[namn] = tid
            bk.append({"forrad": namn, "senast_lyckad": minne_ok.get(namn), "storlek": None, "lage": "ok" if ok else "fel", "text": text if not ok else ""})
        elif kmd in KONTROLL_MAX_DAGAR:
            # Veckokontrollen och månadsprovet hör inte hemma bland backuperna: portalen larmar när en backup är äldre än 36 h.
            namn = kapa(f"restic-{kmd}", LANGD_NAMN)
            gammal = tid is not None and (time.time() - datetime.fromisoformat(tid.replace("Z", "+00:00")).timestamp()) > KONTROLL_MAX_DAGAR[kmd] * 86400
            lage = "fel" if not ok else "varning" if gammal or tid is None else "ok"
            txt = text if not ok else (f"senaste körning {tid}, äldre än {KONTROLL_MAX_DAGAR[kmd]} dagar" if gammal else "")
            extra_tj.append({"namn": namn, "lage": lage, "text": kapa(txt, LANGD_TEXT)})
    try:
        d = las_json_fil(c["VPSHAMTA_STATUS"])
        ok = isinstance(d, dict) and d.get("status") == "ok"
        senast = iso_ur_text(d.get("senast_ok")) if isinstance(d, dict) else None
        bk.append({"forrad": "vps-hamta", "senast_lyckad": senast, "storlek": None, "lage": "ok" if ok else "fel", "text": "" if ok else kapa((d.get("fel") if isinstance(d, dict) else "") or "status saknar ok", LANGD_TEXT)})
    except FileNotFoundError:
        pass
    except (OSError, ValueError) as e:
        bk.append({"forrad": "vps-hamta", "senast_lyckad": None, "storlek": None, "lage": "fel", "text": kapa(f"statusfilen kan inte läsas ({type(e).__name__})", LANGD_TEXT)})
    b, a = vps_backup(c)
    if b:
        bk.append(b)
    anm += a
    return bk[:MAX_BACKUPER], extra_tj, anm


def vps_backup(c: dict) -> "tuple[dict | None, list]":
    """VPS:ens nattbackup: en rad JSON i SMGD_RAPPORT_VPSBACKUP_STATUS (standard /var/lib/smgd-backup/status.json), skriven av backupskriptet:
    {"tid": ISO, "ok": true|false, "senast_lyckad": ISO|"", "arkiv": "…", "storlek": byte, "fel": "…"}. Förrådet heter vps-backup.
    Saknad fil = inget rapporteras. Tom, trasig eller fel typer = en varningsanmälan (aldrig ett krasch eller en påhittad backup)."""
    sokv = c["VPSBACKUP_STATUS"]
    try:
        with open(sokv, encoding="utf-8", errors="replace") as f:
            text = f.read(8192)
    except FileNotFoundError:
        return None, []
    except OSError as e:
        return None, [{"niva": "varning", "text": kapa(f"backupstatusfilen {sokv} kan inte läsas ({type(e).__name__})", LANGD_ANMALAN)}]
    try:
        d = json.loads(text)
        if not isinstance(d, dict):
            raise ValueError("inget objekt")
        ok = d.get("ok")
        if not isinstance(ok, bool):
            raise ValueError("ok ska vara true eller false")
        tid = iso_ur_text(d.get("tid"))
        if tid is None:
            raise ValueError("tid saknas eller har fel form")
        senast = d.get("senast_lyckad", "")
        if senast not in ("", None) and iso_ur_text(senast) is None:
            raise ValueError("senast_lyckad har fel form")
        fel = d.get("fel", "")
        if not isinstance(fel, str):
            raise ValueError("fel ska vara text")
        storlek = d.get("storlek", 0)
        if isinstance(storlek, bool) or not isinstance(storlek, int) or storlek < 0:
            raise ValueError("storlek ska vara ett heltal")
    except ValueError as e:
        return None, [{"niva": "varning", "text": kapa(f"backupstatusfilen {sokv} är trasig: {e}. VPS-backupen rapporteras inte", LANGD_ANMALAN)}]
    if ok:
        return {"forrad": "vps-backup", "senast_lyckad": iso_ur_text(senast) or tid, "storlek": storlek or None, "lage": "ok", "text": ""}, []
    return {"forrad": "vps-backup", "senast_lyckad": iso_ur_text(senast), "storlek": None, "lage": "fel", "text": kapa(fel or "backupen misslyckades", LANGD_TEXT)}, []


def verktyg_status(c: dict) -> "tuple[dict | None, list]":
    """Verktygsuppdateraren (D-049, docs/operations/verktygsuppdatering.md) skriver /var/lib/smgd-verktyg-status/status.json:
    {"tid": ISO, "ok": bool, "digest": "…", "commit": "<40 hex>", "forsokt": "", "fel": "…"}. Visas som tjänsten "Verktygsuppdatering": ok, eller fel med texten
    (och varning om uppdateraren inte kört på en timme). Det driftsatta committet (de sju första tecknen) står i visningsnamnet. Saknad fil = ingen post
    (maskinen kör ingen verktygsuppdaterare); trasig fil = en varningsanmälan. Sökvägen är en inställning (SMGD_RAPPORT_VERKTYG_STATUS)."""
    sokv = c["VERKTYG_STATUS"]
    try:
        with open(sokv, encoding="utf-8", errors="replace") as f:
            text = f.read(8192)
    except FileNotFoundError:
        return None, []
    except OSError as e:
        return None, [{"niva": "varning", "text": kapa(f"verktygsstatusen {sokv} kan inte läsas ({type(e).__name__})", LANGD_ANMALAN)}]
    try:
        d = json.loads(text)
        if not isinstance(d, dict) or not isinstance(d.get("ok"), bool):
            raise ValueError("ok ska vara true eller false")
        tid = iso_ur_text(d.get("tid"))
        if tid is None:
            raise ValueError("tid saknas eller har fel form")
        commit = d.get("commit", "")
        if not isinstance(commit, str):
            raise ValueError("commit ska vara text")
        fel = d.get("fel", "")
        if not isinstance(fel, str):
            raise ValueError("fel ska vara text")
    except ValueError as e:
        return None, [{"niva": "varning", "text": kapa(f"verktygsstatusen {sokv} är trasig: {e}. Verktygsuppdateringen rapporteras inte", LANGD_ANMALAN)}]
    kort = commit[:7] if re.fullmatch(r"[0-9a-f]{7,64}", commit) else ""
    namn = "verktygsuppdatering"
    visning = f"Verktygsuppdatering ({kort})" if kort else "Verktygsuppdatering"
    gammal = time.time() - datetime.fromisoformat(tid.replace("Z", "+00:00")).timestamp() > 3600
    if not d["ok"]:
        return {"namn": namn, "visningsnamn": visning, "lage": "fel", "text": kapa(fel or "senaste körningen misslyckades", LANGD_TEXT)}, []
    if gammal:
        return {"namn": namn, "visningsnamn": visning, "lage": "varning", "text": kapa(f"uppdateraren har inte kört sedan {tid}", LANGD_TEXT)}, []
    return {"namn": namn, "visningsnamn": visning, "lage": "ok", "text": ""}, []


# ---------- virtuella maskiner (Proxmox) ----------
VM_LAGE = {"running": "igang", "stopped": "stoppad", "paused": "pausad", "suspended": "pausad", "prelaunch": "pausad"}


def virtuella_maskiner() -> "tuple[list | None, list]":
    """(lista eller None om ingen Proxmox, anmälningar). ANTAGANDE om utdataformatet (se README)."""
    if shutil.which("qm") is None and shutil.which("pct") is None:
        return None, []
    ut, anm = [], []
    for kmd in (["qm", "list"], ["pct", "list"]):
        if shutil.which(kmd[0]) is None:
            continue
        p = kor(kmd, 20)
        if p is None or p.returncode != 0:
            anm.append({"niva": "varning", "text": f"{' '.join(kmd)} misslyckades: de virtuella maskinernas läge saknas i den här rapporten"})
            continue
        for rad in p.stdout.splitlines()[1:]:  # första raden är rubrikraden
            d = rad.split()
            if len(d) < 3 or not d[0].isdigit():
                continue
            if kmd[0] == "qm":  # VMID NAME STATUS MEM(MB) BOOTDISK(GB) PID
                vmid, namn, status = int(d[0]), d[1], d[2]
            else:  # VMID Status [Lock] Name (Lock kan vara tom)
                vmid, status, namn = int(d[0]), d[1], d[-1]
            ut.append({"id": vmid, "namn": kapa(namn, LANGD_NAMN), "lage": VM_LAGE.get(status, "okand")})
    seen, unika = set(), []
    for v in ut:
        if v["id"] not in seen:
            seen.add(v["id"])
            unika.append(v)
    return unika[:MAX_VM], anm


# ---------- uppdateringar ----------
def uppdateringar(c: dict) -> "tuple[dict | None, list]":
    if c["UPPDATERINGAR"] == "nej":
        return None, []
    anm = []
    paket = None
    p = kor(["apt-get", "-s", "-o", "Debug::NoLocking=true", "dist-upgrade"], 90)
    if p is not None and p.returncode == 0:
        paket = sum(1 for r in p.stdout.splitlines() if r.startswith("Inst "))
    stamp = "/var/lib/apt/periodic/update-success-stamp"
    try:
        dagar = (time.time() - os.stat(stamp).st_mtime) / 86400
        if dagar > 4:
            anm.append({"niva": "varning", "text": f"apt-listorna uppdaterades senast för {int(dagar)} dagar sedan: antalet väntande paket kan vara missvisande"})
    except OSError:
        pass
    omstart = os.path.exists("/var/run/reboot-required")
    return {"paket_vantande": paket, "omstart_kravs": omstart, "appar": []}, anm


# ---------- fria anmälningar ----------
def anmalningar(c: dict) -> list:
    """*.json i anmälningskatalogen: {"niva": "info|varning|fel", "text": "…", "giltig_min": 60 (valfri)}. Filer raderas aldrig.
    En anmälan gäller så länge filen är yngre än giltig_min (standard ANMALAN_MIN); ägs den inte av root ignoreras den."""
    ut, nu = [], time.time()
    for fil in sorted(glob.glob(os.path.join(c["ANMALNINGAR"], "*.json"))):
        namn = os.path.basename(fil)
        if namn.startswith("."):
            continue
        try:
            st = os.lstat(fil)
            if not stat.S_ISREG(st.st_mode) or st.st_size > 4096:
                raise ValueError("ingen vanlig fil eller för stor (högst 4 kB)")
            if st.st_uid != 0 or st.st_mode & 0o022:
                ut.append({"niva": "varning", "text": f"anmälningsfilen {namn} ignoreras: den ska ägas av root och inte vara skrivbar för andra"})
                continue
            fd = os.open(fil, os.O_RDONLY | os.O_NOFOLLOW)
            with os.fdopen(fd, encoding="utf-8") as f:
                d = json.load(f)
            if not isinstance(d, dict) or d.get("niva") not in NIVAER or not isinstance(d.get("text"), str) or not d["text"].strip():
                raise ValueError('ska vara {"niva": info|varning|fel, "text": "…"}')
            gm = d.get("giltig_min", c["ANMALAN_MIN"])
            gm = int(gm)
            if not 1 <= gm <= 10080:
                raise ValueError("giltig_min ska vara 1–10080")
        except (OSError, ValueError, TypeError) as e:
            ut.append({"niva": "varning", "text": kapa(f"anmälningsfilen {namn} kan inte läsas: {e}", LANGD_ANMALAN)})
            continue
        if nu - st.st_mtime <= gm * 60:
            ut.append({"niva": d["niva"], "text": kapa(d["text"], LANGD_ANMALAN), "_t": st.st_mtime})
    ut.sort(key=lambda a: (VIKT[a["niva"]], -a.get("_t", 0)))
    return [{"niva": a["niva"], "text": a["text"]} for a in ut]


# ---------- åtgärder (D-042): rapportören skriver bara uppdrag i en kö, den utför ingenting ----------
UPPDRAG_ID = re.compile(r"^[A-Za-z0-9_-]{22}$")
ATGARDSNAMN = re.compile(r"^[a-z][a-z0-9-]{1,40}$")
KANDA_ATGARDER = ("uppdatera-paket",)  # de namn portalens schema känner; andra rapporteras aldrig


def atgardslista(c: dict) -> list:
    """Namnen i /etc/smgd/atgarder.conf (rader `namn = /sökväg/till/kommandot`). Filen måste ägas av root och inte vara skrivbar för andra, annars är listan tom."""
    sokv = c["ATGARDER"]
    try:
        st = os.stat(sokv)
        if st.st_uid != 0 or st.st_mode & 0o022:
            logga("varning", f"{sokv} ägs inte av root eller är skrivbar för andra: inga åtgärder rapporteras som påslagna")
            return []
        with open(sokv, encoding="utf-8") as f:
            rader = f.read(8192).splitlines()
    except OSError:
        return []
    ut = []
    for r in rader:
        r = r.split("#", 1)[0].strip()
        n = r.split("=", 1)[0].strip() if "=" in r else ""
        if ATGARDSNAMN.match(n) and n in KANDA_ATGARDER and n not in ut:
            ut.append(n)
    return ut


def boot_id() -> str:
    try:
        with open("/proc/sys/kernel/random/boot_id") as f:
            return f.read().strip()
    except OSError:
        return ""


HANGER_EFTER_S = 2 * 3600   # en åtgärd som pågått längre än så blockerar kön (ett i taget): rapportören varnar (M8)


def atgard_hanger(c: dict, atg: "dict | None") -> "dict | None":
    """En tjänstepost när ett uppdrag pågått i över två timmar: en hängande uppgradering stoppar annars alla nya uppdrag tyst."""
    if not atg or not atg.get("pagar") or not atg.get("pagar_sedan"):
        return None
    sek = time.time() - datetime.fromisoformat(atg["pagar_sedan"].replace("Z", "+00:00")).timestamp()
    if sek <= HANGER_EFTER_S:
        return None
    return {"namn": "atgard-pagar", "visningsnamn": "Åtgärd pågår länge", "lage": "varning",
            "text": kapa(f"en åtgärd har pågått i {int(sek // 3600)} h (sedan {atg['pagar_sedan']}); nya uppdrag väntar. Kontrollera maskinen: ps, dpkg --audit, journalctl -u smgd-atgard", LANGD_TEXT)}


def atgarder_rapport(c: dict) -> "dict | None":
    intern = c["ATGARD_INTERN"]
    paslagna = atgardslista(c)
    pagar, pagar_sedan = None, None
    try:
        fil = os.path.join(intern, "pagar.json")
        if time.time() - os.lstat(fil).st_mtime < 6 * 3600:  # en uppgradering får ta tid (den avbryts aldrig), men en gammal fil räknas inte
            d = las_json_fil(fil)
            # en pagar.json från en tidigare start av maskinen (annat boot-id) är övergiven: den visas inte som "pågår" (smgd-atgard städar den och ger uppdraget resultatet "avbröts")
            if isinstance(d, dict) and isinstance(d.get("id"), str) and UPPDRAG_ID.match(d["id"]) and d.get("boot_id") in (None, "", boot_id()):
                pagar, pagar_sedan = d["id"], iso_ur_text(d.get("start"))
    except (OSError, ValueError):
        pass
    resultat = []
    for fil in glob.glob(os.path.join(intern, "resultat", "*.json")):
        try:
            if time.time() - os.lstat(fil).st_mtime > 6 * 3600:
                continue
            d = las_json_fil(fil)
            klar = iso_ur_text(d.get("klar")) if isinstance(d, dict) else None
            if not isinstance(d, dict) or not UPPDRAG_ID.match(str(d.get("id", ""))) or d.get("namn") not in KANDA_ATGARDER or d.get("lage") not in ("ok", "fel") or not klar:
                continue
            paket = d.get("paket")
            resultat.append({"id": d["id"], "namn": d["namn"], "lage": d["lage"], "klar": klar,
                             "paket": paket if isinstance(paket, int) and not isinstance(paket, bool) and 0 <= paket <= 100000 else None,
                             "omstart_kravs": d.get("omstart_kravs") is True, "utdata": str(d.get("utdata", ""))[-1000:]})
        except (OSError, ValueError, AttributeError):
            continue
    resultat.sort(key=lambda r: r["klar"], reverse=True)
    if not paslagna and not resultat and pagar is None:
        return None
    ut = {"paslagna": paslagna, "pagar": pagar, "resultat": resultat[:10]}
    if pagar_sedan:
        ut["pagar_sedan"] = pagar_sedan
    return ut


MAX_KO = 5  # högst så många uppdrag i kön: en övertagen portal som skickar ett nytt id varje sekund fyller inte disken


def lagg_uppdrag(c: dict, u) -> bool:
    """Tar emot ett uppdrag ur portalens svar och lägger det i kön för den rotägda åtgärdstjänsten. Bara id, namn och utgångstid sparas; allt annat i svaret kastas.
    Rapportören avgör ingenting: tjänsten utför bara namn ur /etc/smgd/atgarder.conf, litar inte på kön och kontrollerar allt själv. Kön är det enda rapportören får skriva i."""
    if not isinstance(u, dict):
        return False
    id_, namn, utgar = u.get("id"), u.get("namn"), iso_ur_text(u.get("utgar"))
    if not (isinstance(id_, str) and UPPDRAG_ID.match(id_) and isinstance(namn, str) and ATGARDSNAMN.match(namn) and utgar):
        logga("varning", "portalen skickade ett uppdrag med fel form: ignoreras")
        return False
    ko, intern = c["ATGARD_KO"], c["ATGARD_INTERN"]
    # Redan i kön, eller redan hanterat (id-märket i tjänstens egen katalog): portalen lämnar ut ett hämtat uppdrag igen tills maskinen rapporterat det, och det är då ofarligt.
    if os.path.lexists(os.path.join(ko, id_ + ".json")) or os.path.lexists(os.path.join(intern, "gjort", id_ + ".json")):
        return False
    try:
        namnen = os.listdir(ko)
    except OSError as e:
        logga("varning", f"kunde inte läsa kön: {e}")
        return False
    nu = time.time()
    for n in namnen:  # gamla tillfälliga filer (avbruten skrivning) städas; tjänsten ignorerar dem ändå (namnet börjar med punkt)
        if n.startswith(".tmp-"):
            try:
                if nu - os.lstat(os.path.join(ko, n)).st_mtime > 600:
                    os.unlink(os.path.join(ko, n))
            except OSError:
                pass
    if sum(1 for n in namnen if re.match(r"^[A-Za-z0-9_-]{22}\.json$", n)) >= MAX_KO:
        logga("varning", f"kön har redan {MAX_KO} uppdrag: uppdraget {id_[:6]}… läggs inte till")
        return False
    tmp = os.path.join(ko, f".tmp-{os.getpid()}-{id_}")
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(json.dumps({"id": id_, "namn": namn, "utgar": utgar}))
        os.rename(tmp, os.path.join(ko, id_ + ".json"))
    except OSError as e:
        logga("varning", f"kunde inte lägga uppdraget i kön: {e}")
        try:
            os.unlink(tmp)
        except OSError:
            pass
        return False
    logga("info", f"uppdrag mottaget: {namn} ({id_[:6]}…); den rotägda åtgärdstjänsten avgör om det får utföras")
    return True


# ---------- live (D-041) ----------
def live_stods(c: dict) -> bool:
    if c["LIVE"] == "nej":
        return False
    v = systemd_egenskaper(c, "smgd-rapport-live.service")
    return bool(v and v.get("ActiveState") == "active")


class Provtagare:
    """Liveprov ur /proc: billigt (några hundra byte läsning), inga kommandon. Delta mot förra provet."""
    DISK = re.compile(r"^(sd[a-z]+|vd[a-z]+|xvd[a-z]+|nvme\d+n\d+|mmcblk\d+)$")
    NAT_BORT = ("lo", "veth", "docker", "br-", "virbr", "tap", "fwbr", "fwpr", "fwln")

    def __init__(self, proc: str = "/proc"):
        self.proc = proc
        self.fore = self.las()

    def las(self) -> dict:
        d = {"t": time.monotonic(), "cpu": cpu_summa(self.proc), "nat": (0, 0), "disk": (0, 0)}
        try:
            i = u = 0
            with open(f"{self.proc}/net/dev") as f:
                for rad in list(f)[2:]:
                    namn, _, v = rad.partition(":")
                    namn = namn.strip()
                    if namn.startswith(self.NAT_BORT):
                        continue
                    k = v.split()
                    i, u = i + int(k[0]), u + int(k[8])
            d["nat"] = (i, u)
        except (OSError, ValueError, IndexError):
            d["nat"] = None
        try:
            la = sk = 0
            with open(f"{self.proc}/diskstats") as f:
                for rad in f:
                    k = rad.split()
                    if len(k) >= 10 and self.DISK.match(k[2]):
                        la, sk = la + int(k[5]) * 512, sk + int(k[9]) * 512
            d["disk"] = (la, sk)
        except (OSError, ValueError, IndexError):
            d["disk"] = None
        return d

    def prov(self) -> dict:
        nu = self.las()
        f, self.fore = self.fore, nu
        dt = max(0.05, nu["t"] - f["t"])
        ut = {"t": round(time.time(), 2)}
        if nu["cpu"] and f["cpu"] and nu["cpu"][0] > f["cpu"][0]:
            tot, idle = nu["cpu"][0] - f["cpu"][0], nu["cpu"][1] - f["cpu"][1]
            ut["cpu"] = round(max(0.0, min(100.0, 100.0 * (1 - idle / tot))), 1)
        m = minne(self.proc)
        if m:
            ut["minne"] = m
        if nu["nat"] and f["nat"]:
            ut["nat"] = {"in": max(0, int((nu["nat"][0] - f["nat"][0]) / dt)), "ut": max(0, int((nu["nat"][1] - f["nat"][1]) / dt))}
        if nu["disk"] and f["disk"]:
            ut["disk"] = {"las": max(0, int((nu["disk"][0] - f["disk"][0]) / dt)), "skriv": max(0, int((nu["disk"][1] - f["disk"][1]) / dt))}
        try:
            with open(f"{self.proc}/loadavg") as fh:
                ut["last"] = [float(x) for x in fh.read().split()[:3]]
        except (OSError, ValueError):
            pass
        return ut


class LiveKlient:
    """En återanvänd anslutning mot portalen (keep-alive). Nyckeln läses ur filen när anslutningen öppnas och finns bara i minnet och i Authorization-huvudet."""

    def __init__(self, c: dict):
        import http.client
        self.http = http.client
        self.c = c
        bas = c["LIVE_URL"] or c["URL"]
        u = urllib.parse.urlsplit(bas)
        self.schema, self.host = u.scheme, u.netloc
        # Livevägarna följer rapportadressens prefix (/api/supervisor/rapport → /api/supervisor/live); en maskin som ännu har /api/drift/rapport i
        # rapport.env fortsätter på de gamla vägarna, som portalen godtar under övergången (D-048).
        m = re.search(r"^(.*)/rapport$", u.path)
        self.prefix = m.group(1) if m else "/api/supervisor"
        self.nyckel = None
        self.conn = None

    def oppna(self, timeout: float):
        import ssl
        if self.nyckel is None:
            self.nyckel = las_nyckel(self.c)
        if self.schema == "https":
            self.conn = self.http.HTTPSConnection(self.host, timeout=timeout, context=ssl.create_default_context())
        else:
            self.conn = self.http.HTTPConnection(self.host, timeout=timeout)

    def stang(self):
        try:
            if self.conn:
                self.conn.close()
        except OSError:
            pass
        self.conn = None

    def anrop(self, metod: str, vag: str, kropp: "dict | None" = None, timeout: float = 10) -> "tuple[int | None, dict | None]":
        """(status eller None vid nätfel, JSON). Ett nytt försök på en ny anslutning om den återanvända hunnit stängas."""
        data = json.dumps(kropp, separators=(",", ":")).encode() if kropp is not None else None
        for forsok in (1, 2):
            if self.conn is None:
                self.oppna(timeout)
            self.conn.timeout = timeout
            if self.conn.sock is not None:
                self.conn.sock.settimeout(timeout)
            try:
                self.conn.request(metod, self.prefix + vag, body=data, headers={"Authorization": f"Bearer {self.nyckel}", "User-Agent": RAPPORTOR,
                                                                 **({"Content-Type": "application/json"} if data else {})})
                r = self.conn.getresponse()
                text = r.read(65536).decode("utf-8", "replace")
                if r.status in (301, 302, 303, 307, 308):
                    self.stang()
                    return r.status, None  # följs aldrig: nyckeln skulle kunna följa med
                if r.will_close:
                    self.stang()
                try:
                    j = json.loads(text)
                except ValueError:
                    j = None
                return r.status, j if isinstance(j, dict) else None
            except (OSError, self.http.HTTPException):
                self.stang()
                if forsok == 2:
                    return None, None
        return None, None


def live_sanda(c: dict, kl: LiveKlient, stopp: list) -> None:
    """Skickar ett liveprov per sekund tills portalen säger att ingen tittar, tre försök i rad misslyckas, eller taket nåtts."""
    start = time.monotonic()
    tak = max(1, int(c["LIVE_MAX_MIN"])) * 60
    p = Provtagare()
    time.sleep(0.25)
    missar = 0
    nasta = time.monotonic()
    while not stopp[0]:
        if time.monotonic() - start > tak:
            return
        st, j = kl.anrop("POST", "/live", p.prov(), timeout=3)
        if st == 200 and j:
            missar = 0
            lagg_uppdrag(c, j.get("uppdrag"))
            if not j.get("titta"):
                return
        else:
            missar += 1
            if st in (401, 403, 404) or missar >= 3:
                return
        nasta += 1.0
        paus = nasta - time.monotonic()
        if paus < -2:
            nasta = time.monotonic()
        elif paus > 0:
            time.sleep(paus)


def cmd_live(c: dict) -> int:
    """Tjänsten: alltid igång men overksam. Väntar (lång väntande förfrågan) på att någon tittar, sänder då liveprov, och går tillbaka till att vänta."""
    if not MASKINNAMN.match(c["MASKIN"]):
        raise SystemExit(f"FEL: maskinnamnet '{kapa(c['MASKIN'], 40)}' är inte giltigt (SMGD_RAPPORT_MASKIN).")
    kontrollera_adress(c)
    stopp = [False]

    def sluta(*_):
        stopp[0] = True
    signal.signal(signal.SIGTERM, sluta)
    signal.signal(signal.SIGINT, sluta)
    kl = LiveKlient(c)
    fel_i_rad, senaste_fel = 0, ""
    while not stopp[0]:
        t0 = time.monotonic()
        try:
            st, j = kl.anrop("GET", "/live/vantan", timeout=40)
        except SystemExit as e:  # nyckelfilen saknas eller är fel: vänta och försök om
            logga("fel", re.sub(r"^FEL: ", "", str(e))[:300])   # loggan lägger själv till FEL:
            kl.nyckel = None
            st, j = -1, None
        if st == 200 and j is not None:
            if fel_i_rad:
                logga("info", f"live: portalen nås igen (efter {fel_i_rad} misslyckade försök)")
            fel_i_rad = 0
            lagg_uppdrag(c, j.get("uppdrag"))
            if j.get("titta"):
                logga("info", "live: någon tittar på Supervisor, börjar sända")
                live_sanda(c, kl, stopp)
                logga("info", "live: slutar sända (ingen tittar)")
            elif time.monotonic() - t0 < 1.0:
                time.sleep(1.0)  # en portal som svarar direkt utan att vänta ska inte snurras mot
        else:
            fel_i_rad += 1
            orsak = f"HTTP {st}" if st else "ingen kontakt"
            if st in (401, 403):
                kl.nyckel = None
                paus = 300  # fel nyckel blir inte rätt av att pröva ofta
            else:
                paus = min(60, 5 * fel_i_rad)
            if fel_i_rad in (1, 10) or fel_i_rad % 60 == 0 or orsak != senaste_fel:
                logga("varning", f"live: portalen nåddes inte ({orsak}); väntar {paus} s (misslyckade i rad: {fel_i_rad})")
            senaste_fel = orsak
            for _ in range(paus):
                if stopp[0]:
                    break
                time.sleep(1)
    return 0


# ---------- rapporten ----------
def samla(c: dict, spara: bool) -> "tuple[dict, dict]":
    """(rapport, nytt backuptillstånd). spara=True lägger CPU-jämförelsen (och senast sedda lyckade backuper) i tillståndskatalogen."""
    bk_fil = os.path.join(c["TILLSTAND"], "backup.json")
    try:
        bk_ok = las_json_fil(bk_fil)
        if not isinstance(bk_ok, dict):
            bk_ok = {}
    except (OSError, ValueError):
        bk_ok = {}
    mv = {"diskar": []}
    v = cpu_last(c["TILLSTAND"], spara)
    if v is not None:
        mv["cpu_last"] = v
    m = minne()
    if m:
        mv["minne"] = m
    try:
        with open("/proc/mounts") as f:
            mv["diskar"] = diskar(f.read())
    except OSError:
        pass
    u = upptid()
    if u is not None:
        mv["upptid_s"] = u
    t = temperatur()
    if t is not None:
        mv["temperatur_c"] = t

    tj = tjanster(c)
    bk, extra_tj, anm_bk = backuper(c, bk_ok)
    tj += extra_tj
    vt, anm_vt = verktyg_status(c)
    if vt:
        tj.append(vt)
    atg = atgarder_rapport(c)
    hg = atgard_hanger(c, atg)
    if hg:
        tj.append(hg)
    vm, anm_vm = virtuella_maskiner()
    upd, anm_upd = uppdateringar(c)
    anm = anmalningar(c) + anm_vm + anm_upd + anm_bk + anm_vt
    anm.sort(key=lambda a: VIKT[a["niva"]])
    unika, namn = [], set()
    for x in tj:  # portalen avvisar dubbletter
        if x["namn"] not in namn:
            namn.add(x["namn"])
            unika.append(x)
    r = {
        "version": 1,
        "maskin": c["MASKIN"],
        "tid": iso(time.time()),
        "rapportor": RAPPORTOR,
        "matvarden": mv,
        "tjanster": unika[:MAX_TJANSTER],
        "backuper": bk,
        "uppdateringar": upd,
        "virtuella_maskiner": vm if vm is not None else [],
        "anmalningar": anm[:MAX_ANMALNINGAR],
        "live": live_stods(c),
        "atgarder": atg,
    }
    return r, bk_ok


# ---------- nyckel ----------
CRED_BAS = "/run/credentials"   # systemds katalog för credentials: /run/credentials/<ENHET> (per enhet; $CREDENTIALS_DIRECTORY pekar dit, systemd.exec "Credentials")


def cred_bas() -> str:
    """Rotkatalogen för credential-kataloger. Bara ett prov får peka om den (SMGD_RAPPORT_PROV_CRED_BAS), och bara till en riktig katalog direkt under /tmp: annars gäller /run/credentials."""
    p = os.environ.get("SMGD_RAPPORT_PROV_CRED_BAS", "")
    if p and os.path.isabs(p) and os.path.realpath(p) == p and os.path.dirname(p) == "/tmp":
        return p
    return CRED_BAS


def i_credential_katalog(sokv: str) -> bool:
    """Ligger filen direkt i systemds credential-katalog för den här enheten? $CREDENTIALS_DIRECTORY ska vara en riktig katalog (ingen symlänk, inga ..) som ligger
    direkt under /run/credentials, vara rotägd och inte skrivbar för andra, och filen ska ligga direkt i den. Vid minsta tvekan: nej (då gäller det strikta kravet)."""
    cred = os.environ.get("CREDENTIALS_DIRECTORY", "")
    if not cred or not os.path.isabs(cred) or ".." in cred.split("/") or cred != os.path.normpath(cred):
        return False
    if os.path.realpath(cred) != cred or os.path.dirname(cred) != cred_bas() or os.path.dirname(sokv) != cred:
        return False
    try:
        dst = os.lstat(cred)
    except OSError:
        return False
    return stat.S_ISDIR(dst.st_mode) and dst.st_uid == 0 and not dst.st_mode & 0o022


def las_nyckel(c: dict) -> str:
    """Nyckeln ur filen. Vägrar om filen är läsbar för andra, inte ägs av root eller har fel form (utan att visa innehållet).
    Vanlig sökväg: root och inga rättigheter för grupp eller andra (600). Ligger filen i systemds credential-katalog (live-tjänsten, DynamicUser) lägger systemd den som root:root 0440
    med en ACL för tjänstens användare: då godtas root som ägare, ingen rättighet för andra (o=0) och ingen skrivrätt för någon annan än ägaren; gruppbiten är ACL-masken."""
    sokv = c["NYCKELFIL"]
    try:
        fd = os.open(sokv, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        raise SystemExit(f"FEL: nyckelfilen {sokv} saknas. Skriv in nyckeln vid tangentbordet: sudo smgd-rapport nyckel")
    except OSError as e:
        raise SystemExit(f"FEL: nyckelfilen {sokv} kan inte öppnas: {e.strerror}")
    with os.fdopen(fd) as f:
        st = os.fstat(f.fileno())
        if i_credential_katalog(sokv):
            if not stat.S_ISREG(st.st_mode) or st.st_uid != 0 or st.st_mode & 0o007 or st.st_mode & 0o022:
                raise SystemExit(f"FEL: nyckelfilen {sokv} (systemd-credential) har fel ägare eller rättigheter (ägare uid {st.st_uid}, läge {st.st_mode & 0o7777:o}): den ska ägas av root och inte vara åtkomlig för andra. Använd inte nyckeln innan det är rättat (källfilen /etc/smgd/rapport-nyckel ska vara root 600).")
        elif st.st_mode & 0o077 or (st.st_uid != 0 and os.geteuid() == 0):
            raise SystemExit(f"FEL: nyckelfilen {sokv} måste ägas av root och ha rättigheterna 600 (chmod 600 {sokv}). Använd inte nyckeln innan det är rättat.")
        nyckel = f.read().strip()
    if not NYCKEL_FORM.match(nyckel):
        raise SystemExit(f"FEL: nyckelfilen {sokv} har fel form (ska vara en rad: sd1.<12 tecken>.<43 tecken>). Skriv in den igen: sudo smgd-rapport nyckel")
    return nyckel


def nyckel_signatur(c: dict) -> str:
    try:
        st = os.stat(c["NYCKELFIL"])
        return f"{st.st_ino}:{st.st_mtime_ns}:{st.st_size}"
    except OSError:
        return ""


def cmd_nyckel(c: dict) -> int:
    import termios
    import getpass
    if not (sys.stdin.isatty() and sys.stderr.isatty()):
        print("FEL: nyckeln skrivs in vid tangentbordet (en terminal krävs). Den tas aldrig som argument eller från en pipe.", file=sys.stderr)
        return 2
    if os.geteuid() != 0:
        print("FEL: kör som root: sudo smgd-rapport nyckel", file=sys.stderr)
        return 2
    print(f"Klistra in maskinens nyckel för {c['MASKIN']} (från portalens sida Supervisor; den visas inte när du skriver) och tryck Enter.", file=sys.stderr)
    try:
        nyckel = getpass.getpass("Nyckel: ", stream=sys.stderr).strip()
    except (EOFError, KeyboardInterrupt, termios.error):
        print("\nAvbrutet: ingenting sparades.", file=sys.stderr)
        return 2
    if not NYCKEL_FORM.match(nyckel):
        print("FEL: det där är inte en nyckel (ska vara sd1.<12 tecken>.<43 tecken>). Ingenting sparades.", file=sys.stderr)
        return 2
    skriv_atomart(c["NYCKELFIL"], nyckel + "\n", 0o600)
    print(f"Nyckeln sparades i {c['NYCKELFIL']} (600, bara root). Pröva: sudo smgd-rapport skicka", file=sys.stderr)
    return 0


# ---------- skicka ----------
class IngenOmdirigering(urllib.request.HTTPRedirectHandler):
    """Följer aldrig en omdirigering: då skulle nyckeln kunna följa med till en annan värd."""
    def redirect_request(self, *a, **k):
        return None


class TidUte(Exception):
    pass


def lage_fil(c: dict) -> str:
    return os.path.join(c["TILLSTAND"], "lage.json")


def las_lage(c: dict) -> dict:
    try:
        d = las_json_fil(lage_fil(c))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def spara_lage(c: dict, d: dict) -> None:
    try:
        skriv_atomart(lage_fil(c), json.dumps(d, ensure_ascii=False))
    except OSError as e:
        logga("varning", f"kunde inte skriva {lage_fil(c)}: {e}")


def skicka_http(c: dict, nyckel: str, kropp: bytes) -> "tuple[int | None, dict | None, str]":
    """(HTTP-status eller None vid nätfel, svarets JSON, text). Hela anropet har en total tidsgräns (TIDSGRANS_S)."""
    gräns = max(3, int(c["TIDSGRANS_S"]))
    req = urllib.request.Request(c["URL"], data=kropp, method="POST", headers={
        "Authorization": f"Bearer {nyckel}", "Content-Type": "application/json", "User-Agent": RAPPORTOR})

    def alarm(*_):
        raise TidUte()
    gammal = signal.signal(signal.SIGALRM, alarm)
    signal.alarm(gräns)
    try:
        opener = urllib.request.build_opener(IngenOmdirigering)
        try:
            with opener.open(req, timeout=gräns) as r:
                status, text = r.status, r.read(65536).decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            status, text = e.code, e.read(65536).decode("utf-8", "replace")
    except TidUte:
        return None, None, f"ingen fullständig respons inom {gräns} s"
    except (urllib.error.URLError, OSError, ValueError) as e:
        orsak = getattr(e, "reason", e)
        return None, None, f"{type(orsak).__name__}: {orsak}"
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, gammal)
    try:
        j = json.loads(text)
    except ValueError:
        j = None
    return status, j if isinstance(j, dict) else None, text[:200]


def kontrollera_adress(c: dict) -> None:
    u = urllib.parse.urlsplit(c["URL"])
    if u.scheme == "https":
        return
    if u.scheme == "http" and c["TILLAT_HTTP"] == "ja":
        logga("varning", "SMGD_RAPPORT_TILLAT_HTTP=ja: nyckeln skickas utan kryptering (bara för prov)")
        return
    raise SystemExit(f"FEL: SMGD_RAPPORT_URL måste börja med https:// (nyckeln skickas i klartext annars): {kapa(c['URL'], 80)}")


def cmd_skicka(c: dict, tvinga: bool) -> int:
    if not MASKINNAMN.match(c["MASKIN"]):
        raise SystemExit(f"FEL: maskinnamnet '{kapa(c['MASKIN'], 40)}' är inte giltigt för portalen (små bokstäver, siffror, bindestreck; 2–32 tecken). Sätt SMGD_RAPPORT_MASKIN i {c['ENV']}.")
    kontrollera_adress(c)
    nyckel = las_nyckel(c)
    lage = las_lage(c)
    sig = nyckel_signatur(c)
    nu = iso(time.time())
    if lage.get("nekad_signatur") and lage["nekad_signatur"] == sig and not tvinga:
        # En avvisad nyckel blir inte rätt av att försöka igen; fem fel i rad spärrar dessutom maskinen på portalen i 15 minuter.
        logga("fel", f"nyckeln avvisades av portalen {lage.get('nekad_tid', '?')} (401) och är inte bytt sedan dess: inget skickas. "
                     f"Hämta en ny nyckel på smgd.se/supervisor (Ny nyckel) och skriv in den: sudo smgd-rapport nyckel")
        return 1
    rapport, bk_ok = samla(c, spara=True)
    kropp = json.dumps(rapport, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    try:
        skriv_atomart(os.path.join(c["TILLSTAND"], "backup.json"), json.dumps(bk_ok))
    except OSError as e:
        logga("varning", f"kunde inte spara backuptillståndet: {e}")
    status, svar, text = skicka_http(c, nyckel, kropp)
    ny = {"version": 1, "senast_forsok": nu, "senast_lyckad": lage.get("senast_lyckad"), "http": status, "fel_i_rad": lage.get("fel_i_rad", 0)}
    rc = 0
    if status == 200 and svar and svar.get("ok"):
        ny.update(resultat="ok", senast_lyckad=nu, fel_i_rad=0, text="", nekad_signatur=None)
        lagg_uppdrag(c, svar.get("uppdrag"))
        if svar.get("ignorerade"):
            logga("varning", f"portalen ignorerade fält i rapporten (rapportören är äldre eller nyare än portalens schema): {kapa(', '.join(map(str, svar['ignorerade'])), 200)}")
        if lage.get("fel_i_rad"):
            logga("info", f"rapporten går fram igen (efter {lage['fel_i_rad']} misslyckade försök)")
    elif status == 401:
        ny.update(resultat="nekad", text="401: nyckeln är fel eller indragen", nekad_signatur=sig, nekad_tid=nu, fel_i_rad=ny["fel_i_rad"] + 1)
        logga("fel", "portalen nekade nyckeln (401): den är fel, indragen eller ersatt av en nyare. Hämta en ny på smgd.se/supervisor (Ny nyckel) och skriv in den: sudo smgd-rapport nyckel")
        rc = 1
    elif status == 403:
        ny.update(resultat="avvisad", text="403: nyckeln hör till en annan maskin", fel_i_rad=ny["fel_i_rad"] + 1)
        logga("fel", f"portalen svarade 403: nyckeln hör till en annan maskin än '{c['MASKIN']}'. Kontrollera SMGD_RAPPORT_MASKIN i {c['ENV']} och nyckeln.")
        rc = 1
    elif status in (400, 413, 415):
        fel = svar.get("fel") if svar else None
        ny.update(resultat="avvisad", text=f"{status}: rapporten avvisades", fel_i_rad=ny["fel_i_rad"] + 1)
        logga("fel", f"portalen avvisade rapporten ({status}): {kapa('; '.join(map(str, fel)) if isinstance(fel, list) else text, 300)} (en bugg i rapportören eller ett nytt schema)")
        rc = 1
    else:
        # Portalen nere, 429, 5xx, nätfel, tidsgräns: tyst omförsök nästa minut. Ingen kö: nästa rapport är alltid färsk.
        orsak = f"HTTP {status}" if status else text
        ny.update(resultat="nedat", text=kapa(orsak, 200), fel_i_rad=ny["fel_i_rad"] + 1)
        if ny["fel_i_rad"] in (1, 10) or ny["fel_i_rad"] % 60 == 0:
            logga("varning", f"portalen nåddes inte ({kapa(orsak, 120)}); försöker igen nästa minut (misslyckade i rad: {ny['fel_i_rad']})")
    spara_lage(c, ny)
    return rc


def cmd_visa(c: dict) -> int:
    rapport, _ = samla(c, spara=False)
    print(json.dumps(rapport, ensure_ascii=False, indent=2))
    return 0


def cmd_tjanster(c: dict) -> int:
    """Hjälptjänsten smgd-rapport-tjanster (ingen nätverksåtkomst, skrivskyddad): frågar systemd om de enheter rapportören ska titta på och skriver svaren i en fil.
    Det är den enda delen som talar med systemd; rapportören, som talar med portalen, gör det inte."""
    enheter = [u for u in re.split(r"[,\s]+", c["TJANSTER"]) if u] + ["smgd-rapport-live.service"]
    ut = {}
    for u in dict.fromkeys(enheter):
        p = kor(["systemctl", "show"] + [x for k in SYSTEMD_EGENSKAPER for x in ("-p", k)] + ["--", u], 10)
        if p is not None and p.returncode == 0:
            ut[u] = dict(r.split("=", 1) for r in p.stdout.splitlines() if "=" in r)
    try:
        skriv_atomart(c["TJANSTFIL"], json.dumps({"tid": time.time(), "enheter": ut}), 0o644)
    except OSError as e:
        print(f"FEL: kunde inte skriva {c['TJANSTFIL']}: {e.strerror}", file=sys.stderr)
        return 1
    return 0


def cmd_status(c: dict) -> int:
    lage = las_lage(c)
    print(f"Rapportör:   {RAPPORTOR}")
    print(f"Maskin:      {c['MASKIN']}")
    print(f"Adress:      {c['URL']}")
    print(f"Nyckelfil:   {c['NYCKELFIL']} ({'finns' if os.path.exists(c['NYCKELFIL']) else 'SAKNAS'})")
    t = kor(["systemctl", "is-active", "smgd-rapport.timer"], 5)
    if t is not None:
        print(f"Timer:       {t.stdout.strip() or 'okänd'}")
    if not lage:
        print("Senast:      ingen rapport har försökt skickas ännu")
        return 1
    print(f"Senaste försök:  {lage.get('senast_forsok')}  resultat: {lage.get('resultat')}  {lage.get('text') or ''}".rstrip())
    print(f"Senast lyckad:   {lage.get('senast_lyckad') or 'aldrig'}")
    if lage.get("nekad_signatur") and lage["nekad_signatur"] == nyckel_signatur(c):
        print("Väntar på ny nyckel: sudo smgd-rapport nyckel")
        return 1
    try:
        ålder = time.time() - datetime.fromisoformat(lage["senast_lyckad"].replace("Z", "+00:00")).timestamp()
    except (KeyError, AttributeError, ValueError):
        return 1
    return 0 if ålder < 600 else 1


def main(argv: list) -> int:
    if len(argv) < 2 or argv[1] in ("-h", "--help", "hjälp"):
        print((__doc__ or "").split("\n\n")[0])
        return 0 if len(argv) >= 2 else 2
    if argv[1] in ("--version", "version"):
        print(RAPPORTOR)
        return 0
    c = las_config()
    kmd = argv[1]
    if kmd == "visa":
        return cmd_visa(c)
    if kmd == "skicka":
        return cmd_skicka(c, "--tvinga" in argv[2:])
    if kmd == "nyckel":
        return cmd_nyckel(c)
    if kmd == "status":
        return cmd_status(c)
    if kmd == "live":
        return cmd_live(c)
    if kmd == "tjanster":
        return cmd_tjanster(c)
    print(f"FEL: okänt underkommando: {kmd} (visa | skicka | nyckel | status | live | tjanster)", file=sys.stderr)
    return 2


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv))
    except BrokenPipeError:
        sys.exit(0)
