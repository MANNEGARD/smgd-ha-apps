"""Rapportdelen i SMGD Home: skickar maskinens statusrapport till en övervakningssida (för SMGD: SMGD Supervisor), POST <portal_url><report_path>, Bearer-nyckel.

Samma rapportformat och samma avsändarkod som rapportören på övriga maskiner (delat/smgd_rapport_karna.py är en kopia av den;
källan är smgd-infrastructure). Det Home Assistant-specifika kommer ur delat/ha_insamling.py (Home Assistants Supervisor, dess API).
Inställningarna ligger i gruppen "report" i appens inställningar (/data/options.json):
  enabled, portal_url, report_path (standard /api/supervisor/rapport), machine_name, machine_key (lösenordsfält), interval_seconds,
  show_integrations (standard false: läser integrationer i fel ur Home Assistant Core, se ha_core.py)
  live (standard true: livevärden med sekundvisning medan SMGD Supervisor är öppen, se ha_live.py)
  allow_updates (standard false: "Uppdatera härifrån", se ha_uppdatering.py; kräver rollen manager)
Anmälningar (rapportens "anmalningar") läses ur filerna i /data/anmalningar/ som andra delar av appen (åtkomstdelen) lägger där, se anmalningar_ur_katalog().
Nyckeln läses ur filen, hålls bara i minnet och i Authorization-huvudet, skrivs aldrig ut och loggas aldrig.
"""
import hashlib
import json
import os
import re
import signal
import stat
import sys
import time

import threading

import ha_core
import ha_insamling as HA
import ha_live
import ha_uppdatering as HU
import smgd_rapport_karna as R

VERSION = "0.3.0"
RAPPORTOR = f"smgd-home-rapport {VERSION} ({R.RAPPORTOR})"
OPTIONER = os.environ.get("SMGD_HOME_OPTIONS", "/data/options.json")
HALSA = os.environ.get("SMGD_HOME_HALSA", "/tmp/smgd-home-halsa")
TILLSTAND = os.environ.get("SMGD_HOME_RAPPORT_TILLSTAND", "/tmp/smgd-home-rapport")
DATAKAT = os.environ.get("SMGD_HOME_DATAKAT", "/data")  # disken som rapporteras: datapartitionen
ANMALNINGAR = os.environ.get("SMGD_HOME_ANMALNINGAR", os.path.join(DATAKAT, "anmalningar"))  # delarnas anmälningsfiler
MAX_ANMALNINGSFILER = 15   # högst så många filer tas med per rapport (portalen tar högst 20 anmälningar; 2 platser är reserverade för rapportdelens egna)
MAX_ANMALAN_BYTE = 4096
ANMALAN_MIN = 60           # giltighet om filen inte anger giltig_min
ATGARD = os.environ.get("SMGD_HOME_ATGARD", os.path.join(DATAKAT, "atgard"))  # markörer, pågående uppdrag och resultat (ha_uppdatering.py)
STOPP = [False]
logga = R.logga
VAK = threading.Event()   # sätts när ett uppdrag börjar eller är klart: huvudloopen skickar då en rapport direkt (högst var 5:e sekund, portalens gräns)
DRIFT = {"ctx": None, "utforare": None, "live": None}   # sätts i main(): uppdragskontexten, uppdragstråden och livetråden (None = inte startade, t.ex. i prov av enstaka funktioner)


def las_optioner():
    try:
        with open(OPTIONER, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def las_alternativ():
    g = las_optioner().get("report")
    return g if isinstance(g, dict) else {}


def las_hemligheter():
    """Värden som aldrig får följa med i en rapport: rapportnyckeln, åtkomstnyckeln (access.key) och Supervisorns token. Bara i minnet, loggas aldrig."""
    o = las_optioner()
    ut = []
    for grupp, falt in (("report", "machine_key"), ("access", "key")):
        g = o.get(grupp)
        v = g.get(falt) if isinstance(g, dict) else None
        if isinstance(v, str) and v:
            ut.append(v)
    t = os.environ.get("SUPERVISOR_TOKEN")
    if t:
        ut.append(t)
    return ut


def rensa(text, hemligheter):
    """Tar bort det som ser ut som en hemlighet ur en anmälningstext: de kända värdena, Bearer-nycklar, rapportnyckelns form och långa nyckelliknande strängar."""
    for h in hemligheter:
        if len(h) >= 6:
            text = text.replace(h, "[dolt]")
    text = re.sub(r"(?i)\bbearer\s+\S+", "Bearer [dolt]", text)
    text = re.sub(r"\bsd1\.[A-Za-z0-9_-]{6,}\.[A-Za-z0-9_-]{6,}", "[dolt]", text)
    return re.sub(r"[A-Za-z0-9_-]{32,}", "[dolt]", text)


def anmalningar_ur_katalog(katalog=None, hemligheter=(), nu=None):
    """Anmälningarna som andra delar av appen lagt som filer i /data/anmalningar/ (åtkomstdelen skriver en per ändring):
    {"niva": "info|varning|fel", "text": "…", "giltig_min": 1–10080 (valfri, standard 60)}, formatet i rapportörens README §4.
    Gränser och skydd: högst 15 filer (de nyaste), högst 4 kB, bara vanliga filer som ägs av appens egen användare och inte är skrivbara för andra,
    symlänkar följs aldrig, filer äldre än giltig_min hoppas över (filerna raderas aldrig här: den som skrev dem städar). `fel` nedgraderas till
    `varning` (en anmälan ur en fil ska aldrig kunna ge larm). Texten kapas till 500 tecken och rensas från hemligheter (rensa()).
    Trasiga eller otillåtna filer blir EN sammanfattande varning utan filinnehåll. Returnerar [{"niva", "text"}]."""
    katalog = katalog or ANMALNINGAR
    nu = time.time() if nu is None else nu
    try:
        namn = [n for n in os.listdir(katalog) if n.endswith(".json") and not n.startswith(".")]
    except OSError:
        return []
    kandidater, ignorerade = [], 0
    for n in namn:
        fil = os.path.join(katalog, n)
        try:
            st = os.lstat(fil)
            if not stat.S_ISREG(st.st_mode) or st.st_size > MAX_ANMALAN_BYTE or st.st_uid != os.getuid() or st.st_mode & 0o022:
                raise ValueError("otillåten fil")
            kandidater.append((st.st_mtime, n, fil))
        except (OSError, ValueError):
            ignorerade += 1
    kandidater.sort(reverse=True)
    ut = []
    for mtid, n, fil in kandidater[:MAX_ANMALNINGSFILER]:
        try:
            fd = os.open(fil, os.O_RDONLY | os.O_NOFOLLOW)
            with os.fdopen(fd, encoding="utf-8") as f:
                d = json.load(f)
            if not isinstance(d, dict) or d.get("niva") not in R.NIVAER or not isinstance(d.get("text"), str) or not d["text"].strip():
                raise ValueError("fel form")
            gm = d.get("giltig_min", ANMALAN_MIN)
            if isinstance(gm, bool) or not isinstance(gm, int) or not 1 <= gm <= 10080:
                raise ValueError("fel giltig_min")
        except (OSError, ValueError, UnicodeError):
            ignorerade += 1
            continue
        if nu - mtid > gm * 60:
            continue
        niva = "varning" if d["niva"] == "fel" else d["niva"]
        text = R.kapa(rensa(R.kapa(d["text"], R.LANGD_ANMALAN), list(hemligheter)), R.LANGD_ANMALAN)
        if text:
            ut.append({"niva": niva, "text": text})
    ut.sort(key=lambda a: R.VIKT[a["niva"]])  # varning före info; inom samma nivå nyast först (sorteringen är stabil)
    if ignorerade or len(kandidater) > MAX_ANMALNINGSFILER:
        extra = []
        if ignorerade:
            extra.append(f"{ignorerade} anmälningsfiler ignorerades (trasiga, för stora, fel ägare eller skrivbara för andra)")
        if len(kandidater) > MAX_ANMALNINGSFILER:
            extra.append(f"{len(kandidater) - MAX_ANMALNINGSFILER} äldre anmälningsfiler togs inte med (högst {MAX_ANMALNINGSFILER} per rapport)")
        ut.insert(0, {"niva": "varning", "text": R.kapa("; ".join(extra), R.LANGD_ANMALAN)})
    return ut


def ror_halsa():
    try:
        os.makedirs(HALSA, exist_ok=True)
        with open(os.path.join(HALSA, "rapport"), "w") as f:
            f.write(str(time.time()))
    except OSError:
        pass


def signatur(nyckel):
    return hashlib.sha256(nyckel.encode()).hexdigest()[:12]  # för att känna igen en avvisad nyckel; avslöjar inget


# ---------- översättning: Home Assistant-lägen -> rapportformat ----------
def _ver(d):
    return R.kapa(d.get("version") or "okänd", 64) if d else "okänd"


def tjanster_av(ha):
    ut = []

    def komp(namn, vis, d, extra_lage=None):
        if d is None:
            return
        lage, text = "ok", _ver(d)
        if extra_lage:
            lage, text = extra_lage
            text = f"{_ver(d)}: {text}"
        ut.append({"namn": namn, "visningsnamn": vis, "lage": lage, "text": R.kapa(text, 200)})

    komp("ha-os", "Home Assistant OS", ha["os"])
    komp("ha-core", "Home Assistant Core", ha["core"])
    sv = ha["supervisor"]
    extra = None
    if sv is not None:
        if sv.get("healthy") is False:
            extra = ("fel", "Home Assistants Supervisor säger att systemet inte är friskt")
        elif sv.get("supported") is False:
            extra = ("varning", "systemet räknas som ostött av Home Assistants Supervisor")
    komp("ha-supervisor", "Home Assistants Supervisor", sv, extra)
    up = ha["upplosning"]
    if up is not None:
        delar = []
        if up["unhealthy"]:
            delar.append("ohälsosamt: " + ", ".join(up["unhealthy"]))
        if up["unsupported"]:
            delar.append("ostött: " + ", ".join(up["unsupported"]))
        if up["problem"]:
            delar.append("ärenden: " + ", ".join(sorted({p["type"] for p in up["problem"]})))
        lage = "fel" if up["unhealthy"] else "varning" if delar else "ok"
        ut.append({"namn": "ha-reparationer", "visningsnamn": "Home Assistants Supervisor: kontroller", "lage": lage, "text": R.kapa("; ".join(delar), 200)})
    appar = ha["appar"]
    if appar:
        trasiga = [a for a in appar if a["boot"] == "auto" and a["state"] != "started" or a["state"] == "error"]
        start = sum(1 for a in appar if a["state"] == "started")
        ut.append({"namn": "ha-appar", "visningsnamn": "Appar i Home Assistant", "lage": "fel" if trasiga else "ok",
                   "text": R.kapa(f"{start} av {len(appar)} startade" + (f"; stoppade: {', '.join(a['namn'] for a in trasiga)}" if trasiga else ""), 200)})
        for a in trasiga[:40]:
            ut.append({"namn": R.kapa("app-" + a["slug"], 64), "visningsnamn": R.kapa(a["namn"], 64), "lage": "fel",
                       "text": R.kapa(f"tillstånd {a['state']} (ska starta automatiskt)" if a["state"] != "error" else "tillstånd error", 200)})
    if ha["fel"]:
        ut.append({"namn": "ha-supervisor-api", "visningsnamn": "Läsning av Home Assistants Supervisor", "lage": "varning",
                   "text": R.kapa("; ".join(f"{f['kalla']}: {f['text']}" for f in ha["fel"][:6]), 200)})
    return ut


def uppdateringar_av(ha, sjalv=None):
    """Samma form som rapportörens (README §10b): en lista med en post per väntande uppdatering, {typ, id, namn, fran, till}, för Core, Supervisor, OS och tilläggen, så att SMGD Supervisors
    generiska kort visar den med val och ignorering. paket_vantande är antalet i listan (portalens kort räknar med det), `appar` är tom (annars visas samma sak två gånger).
    Appen själv ingår inte (Home Assistant låter den inte uppdatera sig själv: se ha_uppdatering.py) och får en info-anmälan i stället."""
    lista, kapad, _ = HU.lista_ur_ha(ha, sjalv)
    ut = {"paket_vantande": len(lista) if lista is not None else None, "omstart_kravs": HU.omstart_kravs(ha), "appar": []}
    if lista is not None:   # inget alls läsbart: ingen lista (portalen faller då tillbaka på "uppdatera alla" och säger det)
        ut["lista"] = lista
        ut["lista_kapad"] = kapad
    return ut


def integrationer_av(klient):
    """Integrationer i fel ur Home Assistant Core (bara när report.show_integrations är true). Ett fel här fäller aldrig rapporten: det blir en varning."""
    try:
        poster = ha_core.hamta_poster(klient.bas, getattr(klient, "_token", ""))
    except ha_core.CoreFel as e:
        return [{"namn": "ha-integrationer-api", "visningsnamn": "Läsning av integrationer i Home Assistant", "lage": "varning", "text": R.kapa(str(e), 200)}]
    except Exception as e:  # noqa: BLE001 - valfri funktion: inget fel här får störa den vanliga rapporten
        return [{"namn": "ha-integrationer-api", "visningsnamn": "Läsning av integrationer i Home Assistant", "lage": "varning", "text": R.kapa(f"oväntat fel: {type(e).__name__}", 200)}]
    return ha_core.sammanfatta(poster, R.kapa)[0]


def backuper_av(ha, hamtat):
    if not hamtat:
        return []
    if not ha["backuper"]:
        return [{"forrad": "ha-backup", "senast_lyckad": None, "storlek": None, "lage": "fel", "text": "inga säkerhetskopior"}]
    nyast = ha["backuper"][0]
    tid = R.iso_ur_text(nyast["datum"])
    return [{"forrad": "ha-backup", "senast_lyckad": tid, "storlek": nyast["storlek_bytes"], "lage": "ok" if tid else "fel",
             "text": "" if tid else "kan inte läsa tiden på senaste säkerhetskopian"}]


def samla_rapport(c, klient, namn, alt=None):
    alt = alt or {}
    ha = HA.samla(klient)
    mv = {"diskar": []}
    v = R.cpu_last(TILLSTAND, True)
    if v is not None:
        mv["cpu_last"] = v
    m = R.minne()
    if m:
        mv["minne"] = m
    try:
        s = os.statvfs(DATAKAT)
        if s.f_blocks * s.f_frsize > 0:
            mv["diskar"].append({"monteringspunkt": "ha-data", "anvant": (s.f_blocks - s.f_bfree) * s.f_frsize, "totalt": s.f_blocks * s.f_frsize})
    except OSError:
        pass
    u = R.upptid()
    if u is not None:
        mv["upptid_s"] = u
    t = R.temperatur()
    if t is not None:
        mv["temperatur_c"] = t
    alla_fel = len(ha["fel"]) >= 5 and ha["os"] is None and ha["core"] is None and ha["supervisor"] is None
    anm = []
    if alla_fel:
        anm.append({"niva": "varning", "text": R.kapa(f"Home Assistants Supervisor går inte att läsa ({ha['fel'][0]['text']}): Home Assistant-uppgifterna saknas i den här rapporten", 500)})
    tj = tjanster_av(ha)
    if alt.get("show_integrations") is True:
        tj += integrationer_av(klient)
    ctx = DRIFT["ctx"]
    sjalv = ctx.sjalv() if ctx else None
    _, _, sjalv_vantar = HU.lista_ur_ha(ha, sjalv)
    if sjalv_vantar:
        anm.append({"niva": "info", "text": R.kapa(f"SMGD Home {sjalv_vantar[1]} väntar (kör {sjalv_vantar[0]}). Home Assistant tillåter inte att en app uppdaterar sig själv: uppdatera den under Inställningar → Appar.", 500)})
    atg, paslagna = None, []
    if ctx:
        tillat = alt.get("allow_updates") is True
        if tillat and DRIFT["utforare"] is None:
            anm.append({"niva": "varning", "text": "Uppdatera härifrån är påslaget (report.allow_updates), men appen kan inte skriva i sin uppdragskatalog: inga åtgärder erbjuds. Se loggen."})
        else:
            paslagna = HU.paslagna_atgarder(tillat, ctx.las)
            if tillat and not paslagna:
                anm.append({"niva": "varning", "text": "Uppdatera härifrån är påslaget (report.allow_updates), men Home Assistants Supervisor släpper inte igenom appens roll manager (GET /core/stats nekades): inga åtgärder erbjuds."})
        atg = HU.atgarder_rapport(ATGARD, paslagna)
    anm += anmalningar_ur_katalog(hemligheter=las_hemligheter())
    return {
        "version": 1, "maskin": namn, "tid": R.iso(time.time()), "rapportor": R.kapa(RAPPORTOR, 64),
        "matvarden": mv, "tjanster": tj[:R.MAX_TJANSTER],
        "backuper": backuper_av(ha, not any(f["kalla"] == "/backups/info" for f in ha["fel"])),
        "uppdateringar": uppdateringar_av(ha, sjalv), "virtuella_maskiner": [], "anmalningar": anm[:R.MAX_ANMALNINGAR],
        "live": live_igang(alt), "atgarder": atg,
    }


# ---------- live och uppdrag (trådar i den här processen) ----------
def live_igang(alt):
    """Sant när livedelen är påslagen (report.live, standard true) och tråden lever: portalen visar då sekundvisning."""
    t = DRIFT["live"]
    return bool(alt.get("live", True) is not False and t is not None and t.is_alive())


def live_inst():
    """(c, nyckel) för livetråden när rapportdelen och livedelen är påslagna och inställda (samma kontroller som en_cykel, men tyst: en_cykel loggar orsaken), annars None."""
    o = las_alternativ()
    if o.get("enabled") is not True or o.get("live", True) is False:
        return None
    bas = (o.get("portal_url") or "").strip().rstrip("/")
    vag = (o.get("report_path") or "/api/supervisor/rapport").strip()
    namn = (o.get("machine_name") or "").strip()
    nyckel = (o.get("machine_key") or "").strip()
    if not bas or not R.MASKINNAMN.match(namn) or not R.NYCKEL_FORM.match(nyckel):
        return None
    url = bas + (vag if vag.startswith("/") else "/" + vag)
    return {"URL": url, "LIVE_URL": "", "TIDSGRANS_S": "20", "TILLAT_HTTP": os.environ.get("SMGD_HOME_TILLAT_HTTP", "nej")}, nyckel


def ta_emot_uppdrag(rå):
    u = DRIFT["utforare"]
    if u is not None:
        u.ta_emot(rå)


def starta_tradar():
    """Uppdragstråden (kör kontrollerade uppdrag ett i taget) och livetråden. Båda är daemon-trådar: huvudtråden rapporterar vidare medan de arbetar.
    Går uppdragskatalogen inte att använda startar bara livetråden; då rapporteras inga åtgärder som påslagna (se samla_rapport)."""
    ctx = HU.Ctx(tillat=lambda: las_alternativ().get("allow_updates") is True)
    DRIFT["ctx"] = ctx
    try:
        HU.atgard_katalog(ATGARD)
        HU.atgard_start(ATGARD)
        DRIFT["utforare"] = HU.Utforare(ctx, ATGARD, STOPP, VAK.set)
        DRIFT["utforare"].start()
    except OSError as e:
        DRIFT["utforare"] = None
        logga("varning", f"uppdragskatalogen {ATGARD} kan inte användas ({type(e).__name__}): Uppdatera härifrån fungerar inte")

    def live_slinga():
        while not STOPP[0]:
            try:
                ha_live.kor_live(live_inst, ta_emot_uppdrag, STOPP)
            except Exception as e:  # noqa: BLE001 - livetråden får aldrig dö tyst eller fälla rapporten
                logga("fel", f"oväntat fel i livedelen: {type(e).__name__}: {R.kapa(str(e), 150)}")
                for _ in range(10):
                    if STOPP[0]:
                        return
                    time.sleep(1)
    t = threading.Thread(target=live_slinga, name="live", daemon=True)
    DRIFT["live"] = t
    t.start()


# ---------- huvudloop ----------
class Lage:
    def __init__(self):
        self.fel_i_rad = 0
        self.nekad = None        # signaturen på en nyckel portalen avvisat (401)
        self.senast_logg = {}    # nyckel -> (text, tid)

    def en_gang(self, nyckel, text, nivå="varning", var_s=3600):
        """Loggar en rad bara när texten ändras eller en timme gått, så att ett bestående fel inte fyller loggen."""
        fore = self.senast_logg.get(nyckel)
        nu = time.time()
        if fore is None or fore[0] != text or nu - fore[1] > var_s:
            logga(nivå, text)
            self.senast_logg[nyckel] = (text, nu)


def en_cykel(lage, klient):
    o = las_alternativ()
    if o.get("enabled") is not True:
        lage.en_gang("av", "rapportdelen är avstängd (report.enabled)", "info")
        return
    bas = (o.get("portal_url") or "").strip().rstrip("/")
    vag = (o.get("report_path") or "/api/supervisor/rapport").strip()
    url = bas + (vag if vag.startswith("/") else "/" + vag) if bas else ""
    namn = (o.get("machine_name") or "").strip()
    nyckel = (o.get("machine_key") or "").strip()
    if not url or not namn or not nyckel:
        saknas = [n for n, v in (("portal_url", bas), ("machine_name", namn), ("machine_key", nyckel)) if not v]
        lage.en_gang("saknas", f"rapporten skickas inte: fyll i {', '.join('report.' + s for s in saknas)} i appens inställningar och starta om appen")
        return
    if not R.MASKINNAMN.match(namn):
        lage.en_gang("namn", "rapporten skickas inte: machine_name ska vara små bokstäver, siffror och bindestreck (2–32 tecken)")
        return
    if not R.NYCKEL_FORM.match(nyckel):
        lage.en_gang("form", "rapporten skickas inte: machine_key har fel form (ska vara sd1.<12 tecken>.<43 tecken>, kopiera hela nyckeln från SMGD Supervisor)")
        return
    c = {"URL": url, "TIDSGRANS_S": os.environ.get("SMGD_HOME_TIDSGRANS_S", "20"), "TILLAT_HTTP": os.environ.get("SMGD_HOME_TILLAT_HTTP", "nej")}
    try:
        R.kontrollera_adress(c)
    except SystemExit as e:
        lage.en_gang("adress", str(e).replace("SMGD_RAPPORT_URL", "report.portal_url"))
        return
    sig = signatur(nyckel)
    if lage.nekad == sig:
        lage.en_gang("nekad", "portalen har nekat den här nyckeln (401): inget skickas förrän machine_key ändrats. Hämta en ny nyckel på SMGD Supervisor (Ny nyckel), "
                              "skriv in den i appens inställningar och starta om appen. (Portalen spärrar en maskin efter fem felaktiga nycklar i 15 minuter, därför provas den inte igen.)", "fel")
        return
    rapport = samla_rapport(c, klient, namn, o)
    kropp = json.dumps(rapport, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    status, svar, text = R.skicka_http(c, nyckel, kropp)
    if status == 200 and svar and svar.get("ok"):
        if lage.fel_i_rad:
            logga("info", f"rapporten går fram igen (efter {lage.fel_i_rad} misslyckade försök)")
        lage.fel_i_rad = 0
        lage.senast_logg.pop("nere", None)
        lage.en_gang("ok", "rapporten skickas (första lyckade sändningen)", "info", var_s=10 ** 9)
        if svar.get("ignorerade"):
            lage.en_gang("ignorerade", f"portalen ignorerade fält i rapporten: {R.kapa(', '.join(map(str, svar['ignorerade'])), 200)}")
        ta_emot_uppdrag(svar.get("uppdrag"))
        return
    lage.fel_i_rad += 1
    if status == 401:
        lage.nekad = sig
        lage.en_gang("nekad401", "portalen nekade nyckeln (401): den är fel, indragen eller ersatt. Hämta en ny på SMGD Supervisor (Ny nyckel), skriv in den i appens inställningar och starta om appen.", "fel", var_s=1)
    elif status == 403:
        lage.en_gang("403", f"portalen svarade 403: nyckeln hör till en annan maskin än '{namn}'. Kontrollera machine_name och machine_key.", "fel")
    elif status in (400, 413, 415):
        fel = svar.get("fel") if svar else None
        lage.en_gang("avvisad", f"portalen avvisade rapporten ({status}): {R.kapa('; '.join(map(str, fel)) if isinstance(fel, list) else text, 300)} (en bugg i appen eller ett nytt schema)", "fel")
    else:
        # Portalen nere, 429, 5xx, nätfel, tidsgräns: tyst omförsök nästa intervall, ingen kö (nästa rapport är alltid färsk)
        orsak = f"HTTP {status}" if status else R.kapa(text, 120)
        if lage.fel_i_rad in (1, 10) or lage.fel_i_rad % 60 == 0:
            logga("varning", f"portalen nåddes inte ({orsak}); försöker igen om en stund (misslyckade i rad: {lage.fel_i_rad})")


def main():
    def sluta(*_):
        STOPP[0] = True
    signal.signal(signal.SIGTERM, sluta)
    signal.signal(signal.SIGINT, sluta)
    lage = Lage()
    klient = HA.SupervisorKlient()
    starta_tradar()
    logga("info", f"rapportdelen startad ({RAPPORTOR})")
    while not STOPP[0]:
        t0 = time.monotonic()
        ror_halsa()
        try:
            en_cykel(lage, klient)
        except Exception as e:  # noqa: BLE001 - en bugg i en omgång får inte fälla tjänsten; texten innehåller aldrig nyckeln
            logga("fel", f"oväntat fel i rapportdelen: {type(e).__name__}: {R.kapa(str(e), 150)}")
        try:
            iv = int(las_alternativ().get("interval_seconds", 60))
        except (TypeError, ValueError):
            iv = 60
        iv = max(30, min(600, iv)) if os.environ.get("SMGD_HOME_PROV_INTERVALL") is None else int(os.environ["SMGD_HOME_PROV_INTERVALL"])
        while not STOPP[0] and time.monotonic() - t0 < iv:
            if VAK.is_set() and time.monotonic() - t0 >= 5:
                break   # ett uppdrag har börjat eller blivit klart: rapportera direkt så att SMGD Supervisor ser det inom sekunder
            time.sleep(0.5)
        VAK.clear()
    logga("info", "rapportdelen stoppad")
    return 0


if __name__ == "__main__":
    sys.exit(main())
