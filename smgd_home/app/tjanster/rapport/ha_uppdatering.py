"""Uppdateringar av Home Assistant-maskinen: listan som rapporteras, och åtgärderna `uppdatera-paket` och `uppdatera-valda` (D-056, D-057).

Samma modell som rapportören på övriga maskiner (nuc/rapport/README.md §10 och §10b): portalen skickar bara NAMNET på en åtgärd, ett id och (för `uppdatera-valda`) ett urval av
{typ, id}. Aldrig ett kommando, en adress eller en parameter. Maskinen (den här filen) kontrollerar allt själv och litar inte på uppdraget:
  * Bara `uppdatera-valda` med ett uttryckligt, giltigt, icke-tomt urval godtas. `uppdatera-paket` ("alla") vägras helt för en Home Assistant-maskin och rapporteras aldrig som påslagen.
    Ett uppdrag där åtgärdsnamn och urval inte hör ihop ignoreras helt. Ett ogiltigt urval blir aldrig "uppdatera allt".
  * Tillägg: en tilläggsuppdatering är körbar kod, så den har ett EGET val, report.allow_addon_updates (av som standard; D-060, kompletterar D-053). Av: tilläggen står kvar i listan med orsaken (`ej`) men kan inte väljas
    (portalen erbjuder dem inte) och ett uppdrag som innehåller ett tillägg vägras helt. Core, Supervisor och OS styrs av report.allow_updates.
  * Utgångstiden får vara högst 30 minuter fram (som Debian-tjänsten).
  * Varje valt id ska stå i appens EGEN lista över väntande uppdateringar i körögonblicket (läst på nytt ur Home Assistants Supervisor, inte ur rapporten eller uppdraget).
    Ett id som inte stämmer vägrar HELA uppdraget: ett val från en bild som blivit gammal ska inte köras till hälften.
  * Ett uppdrag körs högst en gång (markör med O_EXCL i /data/atgard/gjort/ innan något görs) och bara om det inte gått ut.
  * Avstängt som standard: `report.allow_updates` (false) i appens inställningar. Utan det rapporteras inga åtgärder som påslagna och portalen skickar inget.

Sorterna (portalens UPPD_SORTER i server/rapport-schema.ts): ha-core (id core), ha-os (id os), ha-supervisor (id supervisor), ha-tillagg (id = tilläggets slug).

Hur varje slag uppdateras (belagt i Home Assistants Supervisors källkod, main 2026-11-30: supervisor/api/{homeassistant,os,supervisor,store,backups,jobs}.py):
  * Tillägg:   POST /store/addons/<slug>/update   (kropp alltid JSON – api_validate läser request.json), bara med report.allow_addon_updates. Med ägarens val "säkerhetskopiera" skickas
               Supervisorns eget {"backup": true} (delsäkerhetskopia av just det tillägget; kontrolleras INTE, varken av appen eller av Supervisor (apps/manager.py uppdaterar ändå om den misslyckas), och kan ta tid för stora tillägg). Går inte för appen själv.
  * Valet "sakerhetskopia" (true/false) följer med uppdraget; saknas det eller är det ogiltigt gäller true. false = ingen säkerhetskopia alls.
  * Core:      POST /core/update {}  – UTAN backup-valet: Supervisorns `update(backup=True)` anropar do_backup_partial utan att kolla resultatet och backups/manager.py fångar felet, så Core
               uppdateras även om säkerhetskopian misslyckas. Appen tar därför säkerhetskopian SJÄLV: POST /backups/new/partial {homeassistant: true}, kräver en slug, läser tillbaka
               GET /backups/<slug>/info och kräver att Home Assistant ingår. Först då uppdateras Core.
  * Supervisor: POST /supervisor/update  {}  – ingen backup-parameter finns. Supervisor startar om sig själv: anslutningen kan falla, och då avgör bara att /supervisor/info visar den nya versionen.
  * OS:        POST /os/update   {}   – ingen backup-parameter finns. Därför tas en FULL säkerhetskopia först: POST /backups/new/full (väntar tills den är klar och svarar med slug;
               bekräftas sedan med GET /backups/<slug>/info). OS-uppdateringen läggs i den inaktiva boot-platsen och gäller först efter en omstart (version_pending): maskinen startas INTE om.
               Den fulla säkerhetskopian kontrolleras (Home Assistant ska ingå; tillägg och mappar som saknas rapporteras) och gäller även Core (Core får då ingen egen). Misslyckas den
               eller saknar Home Assistant uppdateras varken Core eller OS.
  * Appen själv: Supervisor vägrar ("App <slug> can't update itself!", APIForbidden i api/store.py). Den tas därför aldrig med i listan eller i ett uppdrag; i stället kommer en
               info-anmälan om att den väntar och hur den uppdateras för hand. (Beställarens önskan "uppdatera SMGD Home sist och rapportera 'påbörjad' före" går inte att uppfylla.)
Ordning: säkerhetskopia (om OS) → tillägg → Core → Supervisor → OS. Ett steg räknas som uppdaterat FÖRST när Home Assistants Supervisor visar den nya versionen (info-vägen läses på nytt).
Behörighet: allt går genom ROLE_MANAGER (api/middleware/security.py: /core/.+, /os/.+, /supervisor/.+, /store.*, /backups.*, /jobs/.+, /addons/<slug>/…). Roll: se roll_ok().
"""
import json
import os
import re
import stat
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from datetime import datetime, timezone

import ha_insamling as HA
import smgd_rapport_karna as R

SORTER = ("ha-core", "ha-os", "ha-supervisor", "ha-tillagg")
FASTA_ID = {"ha-core": "core", "ha-os": "os", "ha-supervisor": "supervisor"}
SORT_NAMN = {"ha-core": "Home Assistant Core", "ha-os": "Home Assistant OS", "ha-supervisor": "Home Assistants Supervisor"}
ORDNING = {"ha-tillagg": 0, "ha-core": 1, "ha-supervisor": 2, "ha-os": 3}
TILLAGG_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{1,63}$")          # som portalens UPPD_SORTER["ha-tillagg"].id
UPPDRAG_ID = re.compile(r"^[A-Za-z0-9_-]{22}$")
ATGARDSNAMN = ("uppdatera-paket", "uppdatera-valda")
MAX_POSTER = 300
MAX_KO = 5
MAX_PER_TIMME = 10
TIM_S = 3600
LANG_ANROP_S = 3600          # en säkerhetskopia, en Core- eller en OS-uppdatering kan ta lång tid; anropet har ingen annan tidsgräns
SUPERVISOR_VANTA_S = 600     # efter /supervisor/update: så länge väntar vi på att den nya versionen syns
UTDATA_MAX = 1000
logga = R.logga


def id_ok(typ, id_):
    if typ in FASTA_ID:
        return id_ == FASTA_ID[typ]
    return typ == "ha-tillagg" and isinstance(id_, str) and bool(TILLAGG_ID.fullmatch(id_))


def _vtext(v):
    """Versionen som text: som den är, utan styrtecken och högst 64 tecken. Ingen form kasseras (en post får aldrig tappas för att versionen ser konstig ut)."""
    t = R.kapa(v, 64) if isinstance(v, (str, int, float)) and not isinstance(v, bool) else ""
    return t or "okänd"


_OKANT_ID = "okant-id"   # platshållare i rapporten för ett tillägg vars slug portalen inte tar (raden har ej; kan inte väljas)
EJ_TILLAGG = "uppdatering av tillägg härifrån är avstängd (en tilläggsuppdatering är körbar kod och har ett eget val): slå på report.allow_addon_updates i appen, eller uppdatera i Home Assistant"
EJ_SJALV = "SMGD Home kan inte uppdatera sig själv (Home Assistant tillåter inte att en app gör det): uppdatera den under Inställningar → Appar"


def _okand_rad(a, n):
    return {"typ": "ha-tillagg", "id": f"{_OKANT_ID}-{n}", "namn": R.kapa(a.get("namn") or "tillägg med okänt id", 80), "fran": _vtext(a.get("version")), "till": _vtext(a.get("version_latest")),
            "ej": "okänt id, kan inte uppdateras härifrån"}


def lista_ur_ha(ha, sjalv=None, tillagg_med=True):
    """(lista, kapad, sjalv_vantar) ur HA.samla(). ALLT som väntar eller inte gick att läsa står i listan; ingenting filtreras bort tyst. Posterna: {typ, id, namn, fran, till}
    i den ordning de uppdateras (Core, Supervisor, OS, sedan tilläggen efter namn), och de som inte kan uppdateras härifrån har dessutom `ej` (orsaken, ren text):
      * en källa som inte gick att läsa (/core/info, /supervisor/info, /os/info): en rad med versionerna 'okänd' och orsaken (`_olasbar`: räknas inte som väntande),
      * tillägg när report.allow_addon_updates är av (tillagg_med=False),
      * appen själv (Home Assistant vägrar att en app uppdaterar sig själv).
    Versioner visas som de är (_vtext). Nycklar som börjar med _ är interna (de riktiga versionerna för bekräftelsen, och _olasbar) och rapporteras inte (uppdateringar_av).
    kapad = bara om listan kapats vid 300 poster. sjalv_vantar = (fran, till) om appen själv har en uppdatering."""
    fel_av = {f["kalla"]: f["text"] for f in ha["fel"]}
    ut = []
    for typ, d, kalla in (("ha-core", ha["core"], "/core/info"), ("ha-supervisor", ha["supervisor"], "/supervisor/info"), ("ha-os", ha["os"], "/os/info")):
        if d is None:
            ut.append({"typ": typ, "id": FASTA_ID[typ], "namn": SORT_NAMN[typ], "fran": "okänd", "till": "okänd", "ej": R.kapa(f"kunde inte läsas ({fel_av.get(kalla, 'okänt fel')})", 200), "_olasbar": True})
        elif d.get("update_available") is True:
            ut.append({"typ": typ, "id": FASTA_ID[typ], "namn": SORT_NAMN[typ], "fran": _vtext(d.get("version")), "till": _vtext(d.get("version_latest")),
                       "_fran": str(d.get("version") or ""), "_till": str(d.get("version_latest") or "")})
    tillagg, sjalv_vantar = [], None
    for a in ha["appar"]:
        if not a.get("update_available"):
            continue
        if not TILLAGG_ID.fullmatch(a["slug"]):   # ett id portalen inte tar: raden visas ändå, med orsak (rapporten får aldrig avvisas för ett id)
            tillagg.append(_okand_rad(a, len(tillagg)))
            continue
        ar_sjalv = (a["slug"] == sjalv) if sjalv else a["slug"].endswith("_smgd_home")   # utan känd slug: appens slug är <förrådets hash>_smgd_home
        post = {"typ": "ha-tillagg", "id": a["slug"], "namn": R.kapa(a.get("namn") or a["slug"], 80), "fran": _vtext(a.get("version")), "till": _vtext(a.get("version_latest")),
                "_fran": str(a.get("version") or ""), "_till": str(a.get("version_latest") or "")}
        if ar_sjalv:
            sjalv_vantar = (a.get("version") or "okänd", a.get("version_latest") or "okänd")
            post["ej"] = EJ_SJALV
        elif not tillagg_med:
            post["ej"] = EJ_TILLAGG
        tillagg.append(post)
    for a in ha.get("okanda_appar", []):   # appar vars slug insamlingen inte kunde använda
        if a.get("update_available"):
            tillagg.append(_okand_rad(a, len(tillagg)))
    tillagg.sort(key=lambda p: (p["namn"].lower(), p["id"]))
    ut += tillagg
    kapad = len(ut) > MAX_POSTER
    return ut[:MAX_POSTER], kapad, sjalv_vantar


def utan_interna(lista):
    """Posterna som de rapporteras: utan interna nycklar (_…)."""
    return [{k: v for k, v in p.items() if not k.startswith("_")} for p in lista]


def omstart_kravs(ha):
    """Ett OS som är installerat men inte startat om (version_pending) kräver en omstart; None när OS-uppgifterna saknas."""
    d = ha["os"]
    if d is None:
        return None
    return bool(d.get("version_pending"))


# ---------- klienten som får skriva (POST) mot Home Assistants Supervisor ----------
class SkrivKlient:
    """POST mot Home Assistants Supervisor. Följer aldrig omdirigeringar, går aldrig genom en proxy, skickar alltid en JSON-kropp. Token skrivs aldrig ut."""

    def __init__(self, bas=None, token=None):
        self.bas = (bas or os.environ.get("SUPERVISOR_URL") or "http://supervisor").rstrip("/")
        if not self.bas.startswith("http://"):
            raise HA.SupervisorFel("Home Assistants Supervisors adress ska vara http:// (appens interna nät)")
        self._token = token if token is not None else os.environ.get("SUPERVISOR_TOKEN", "")
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), HA._IngenOmdirigering)

    def post(self, vag, kropp, tidsgrans=30):
        """(HTTP-status eller None vid nätfel, data-delen som ordbok eller None, kort text utan hemligheter). Status 200 med result ok = lyckat."""
        if not self._token:
            return None, None, "SUPERVISOR_TOKEN saknas"
        req = urllib.request.Request(self.bas + vag, data=json.dumps(kropp).encode("utf-8"), method="POST",
                                     headers={"Authorization": f"Bearer {self._token}", "Content-Type": "application/json"})
        try:
            with self._opener.open(req, timeout=tidsgrans) as r:
                status, text = r.status, r.read(2_000_000).decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            status, text = e.code, e.read(65536).decode("utf-8", "replace")
        except (urllib.error.URLError, OSError, ValueError) as e:
            return None, None, f"ingen kontakt ({type(getattr(e, 'reason', e)).__name__})"
        try:
            j = json.loads(text)
        except ValueError:
            return status, None, "svaret är inte JSON"
        if not isinstance(j, dict):
            return status, None, "svaret är inte JSON"
        msg = R.kapa(re.sub(r"\s+", " ", str(j.get("message") or "")), 160)
        if status == 200 and j.get("result") == "ok":
            d = j.get("data")
            return 200, d if isinstance(d, dict) else {}, ""
        return status, None, msg or f"HTTP {status}"


# ---------- uppdraget: form och kontroll ----------
def tolka_uppdrag(u):
    """Ett uppdrag ur portalens svar -> {id, namn, utgar, urval|None, sakerhetskopia} eller None. Fail closed: bara id, namn, utgar, urval och sakerhetskopia läses; allt annat kastas."""
    if not isinstance(u, dict):
        return None
    id_, namn, utgar = u.get("id"), u.get("namn"), R.iso_ur_text(u.get("utgar"))
    if not (isinstance(id_, str) and UPPDRAG_ID.fullmatch(id_) and namn in ATGARDSNAMN and utgar):
        return None
    if (namn == "uppdatera-valda") != ("urval" in u):
        return None   # uppdatera-paket med urval, eller uppdatera-valda utan: hela uppdraget ignoreras, aldrig "alla"
    urval = None
    if "urval" in u:
        v = u["urval"]
        if not (isinstance(v, list) and 1 <= len(v) <= MAX_POSTER and all(isinstance(x, dict) and set(x) == {"typ", "id"} and x["typ"] in SORTER and id_ok(x["typ"], x["id"]) for x in v)):
            return None
        if len({(x["typ"], x["id"]) for x in v}) != len(v):
            return None
        urval = [{"typ": x["typ"], "id": x["id"]} for x in v]
    sk = u.get("sakerhetskopia")
    sk = sk if isinstance(sk, bool) else True   # saknas fältet eller är det ogiltigt gäller säkerhetskopia (säker standard), aldrig "ingen"
    return {"id": id_, "namn": namn, "utgar": utgar, "urval": urval, "sakerhetskopia": sk}


# ---------- filerna (/data/atgard): markörer, pågående, resultat ----------
def _mapp(kat, namn):
    d = os.path.join(kat, namn)
    os.makedirs(d, mode=0o700, exist_ok=True)
    return d


def _skriv(sokv, data):
    tmp = f"{sokv}.tmp-{os.getpid()}-{threading.get_ident()}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(data)
    os.replace(tmp, sokv)


def ta_marke(kat, id_):
    """Sant om det här var första gången id:t ses (markören skapades med O_EXCL); falskt om uppdraget redan har tagits."""
    try:
        fd = os.open(os.path.join(_mapp(kat, "gjort"), id_ + ".json"), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        os.close(fd)
        return True
    except FileExistsError:
        return False


def har_marke(kat, id_):
    return os.path.lexists(os.path.join(kat, "gjort", id_ + ".json"))


def uppdrag_senaste_timmen(kat, nu=None):
    nu = time.time() if nu is None else nu
    d = os.path.join(kat, "gjort")
    try:
        return sum(1 for n in os.listdir(d) if nu - os.lstat(os.path.join(d, n)).st_mtime < TIM_S)
    except OSError:
        return 0


def stada(kat, nu=None):
    """Tar bort markörer och resultat som är över två dygn gamla (portalen lämnar aldrig ut ett uppdrag så länge)."""
    nu = time.time() if nu is None else nu
    for sub in ("gjort", "resultat"):
        d = os.path.join(kat, sub)
        try:
            for n in os.listdir(d):
                f = os.path.join(d, n)
                try:
                    if nu - os.lstat(f).st_mtime > 2 * 86400:
                        os.unlink(f)
                except OSError:
                    pass
        except OSError:
            pass


def skriv_resultat(kat, res):
    _skriv(os.path.join(_mapp(kat, "resultat"), res["id"] + ".json"), json.dumps(res, ensure_ascii=False))


def skriv_pagar(kat, id_, namn, start):
    os.makedirs(kat, mode=0o700, exist_ok=True)
    _skriv(os.path.join(kat, "pagar.json"), json.dumps({"id": id_, "namn": namn, "start": R.iso(start)}))


def ta_bort_pagar(kat):
    try:
        os.unlink(os.path.join(kat, "pagar.json"))
    except OSError:
        pass


def atgard_start(kat):
    """Vid start av rapportdelen: en pagar.json från en tidigare process är övergiven (appen stoppades eller kraschade under ett uppdrag). Uppdraget får resultatet 'fel: avbröts';
    Home Assistants Supervisor kan ändå ha hunnit klart något, och det är därför inte 'lyckat'."""
    sokv = os.path.join(kat, "pagar.json")
    try:
        with open(sokv, encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError):
        return
    ta_bort_pagar(kat)
    if isinstance(d, dict) and isinstance(d.get("id"), str) and UPPDRAG_ID.fullmatch(d["id"]) and d.get("namn") in ATGARDSNAMN:
        skriv_resultat(kat, {"id": d["id"], "namn": d["namn"], "lage": "fel", "klar": R.iso(time.time()), "paket": None, "omstart_kravs": False,
                             "utdata": "Avbröts: appen stoppades eller startades om under uppdraget. Kontrollera i Home Assistant (Inställningar → System → Uppdateringar) vad som hann göras.",
                             "uppgraderade": [], "ej": []})


def atgarder_rapport(kat, paslagna, nu=None):
    """Rapportens `atgarder`: påslagna åtgärder, ett pågående uppdrag och de senaste resultaten (högst tre bär namnlistor). None när det inte finns något att säga."""
    nu = time.time() if nu is None else nu
    pagar, pagar_sedan = None, None
    try:
        sokv = os.path.join(kat, "pagar.json")
        if nu - os.lstat(sokv).st_mtime < 6 * TIM_S:
            with open(sokv, encoding="utf-8") as f:
                d = json.load(f)
            if isinstance(d, dict) and isinstance(d.get("id"), str) and UPPDRAG_ID.fullmatch(d["id"]):
                pagar, pagar_sedan = d["id"], R.iso_ur_text(d.get("start"))
    except (OSError, ValueError):
        pass
    resultat = []
    namnlista = lambda v: [x for x in (v if isinstance(v, list) else []) if isinstance(x, str) and 2 <= len(x) <= 100 and (x in FASTA_ID.values() or TILLAGG_ID.fullmatch(x))][:100]  # noqa: E731
    d_res = os.path.join(kat, "resultat")
    try:
        filer = os.listdir(d_res)
    except OSError:
        filer = []
    for n in filer:
        fil = os.path.join(d_res, n)
        try:
            if nu - os.lstat(fil).st_mtime > 6 * TIM_S:
                continue
            with open(fil, encoding="utf-8") as f:
                d = json.load(f)
            klar = R.iso_ur_text(d.get("klar")) if isinstance(d, dict) else None
            if not isinstance(d, dict) or not UPPDRAG_ID.fullmatch(str(d.get("id", ""))) or d.get("namn") not in ATGARDSNAMN or d.get("lage") not in ("ok", "fel") or not klar:
                continue
            p = d.get("paket")
            resultat.append({"id": d["id"], "namn": d["namn"], "lage": d["lage"], "klar": klar,
                             "paket": p if isinstance(p, int) and not isinstance(p, bool) and 0 <= p <= 100000 else None,
                             "omstart_kravs": d.get("omstart_kravs") is True, "utdata": R.kapa(str(d.get("utdata", "")), UTDATA_MAX),
                             "uppgraderade": namnlista(d.get("uppgraderade")), "ej": namnlista(d.get("ej"))})
        except (OSError, ValueError, AttributeError):
            continue
    resultat.sort(key=lambda r: r["klar"], reverse=True)
    for r in resultat[3:]:
        r["uppgraderade"], r["ej"] = [], []
    if not paslagna and not resultat and pagar is None:
        return None
    ut = {"paslagna": list(paslagna), "pagar": pagar, "resultat": resultat[:10]}
    if pagar_sedan:
        ut["pagar_sedan"] = pagar_sedan
    return ut


# ---------- körningen ----------
class Ctx:
    """Det en körning behöver utifrån: läsklient, skrivklient, om åtgärderna är påslagna, appens egen slug och tid. Prov byter ut delarna."""

    def __init__(self, las=None, skriv=None, tillat=lambda: False, sjalv=None, sov=time.sleep, nu=time.time, tillat_tillagg=lambda: False):
        self.las = las or HA.SupervisorKlient(total_tidsgrans=10 ** 9)
        self.skriv = skriv or SkrivKlient()
        self.tillat = tillat
        self.tillat_tillagg = tillat_tillagg   # report.allow_addon_updates: en tilläggsuppdatering är körbar kod och har ett eget val
        self._sjalv = sjalv
        self.sov = sov
        self.nu = nu
        self._slug, self._slug_forsok = "", None

    def sjalv(self):
        """Appens egen slug (GET /addons/self/info är tillåten för varje app); None om den inte gick att läsa (nytt försök efter fem minuter, tills dess gäller slugen _smgd_home)."""
        if not self._slug and (self._slug_forsok is None or self.nu() - self._slug_forsok > 300):
            self._slug_forsok = self.nu()
            try:
                s = self.las.hamta("/addons/self/info").get("slug")
                self._slug = s if isinstance(s, str) and HA.SLUG.match(s) else ""
            except HA.SupervisorFel:
                self._slug = ""
        return self._slug or None

    def info(self, vag):
        try:
            return self.las.hamta(vag)
        except HA.SupervisorFel:
            return None


def roll_ok(las):
    """Har appen rollen manager? GET /core/stats matchar bara ROLE_MANAGER och ROLE_HOMEASSISTANT (/core/.+), aldrig standardrollen (bara /.+/info). 200 = ja. Ingen ändring görs."""
    try:
        las.hamta("/core/stats")
        return True
    except HA.SupervisorFel:
        return False


def paslagna_atgarder(tillat, las):
    """['uppdatera-valda'] när ägaren slagit på det OCH Home Assistants Supervisor släpper igenom rollen manager; annars tom lista (inga knappar på Supervisor).
    `uppdatera-paket` ("alla") rapporteras aldrig för en Home Assistant-maskin: den vägras av appen, bara ett uttryckligt urval godtas."""
    return ["uppdatera-valda"] if tillat and roll_ok(las) else []


def _refusera(u, text, ej=()):
    return {"id": u["id"], "namn": u["namn"], "lage": "fel", "paket": 0, "omstart_kravs": False, "uppgraderade": [], "ej": list(ej), "rader": [text]}


def _nyast(d, till):
    """Har Home Assistants Supervisor nu den nya versionen? (Versionen är den begärda, eller något som inte längre väntar och som inte är den gamla.)"""
    return d is not None and (d.get("version") == till or d.get("version_pending") == till)


def planera(u, ha, sjalv, tillagg_med=False):
    """(plan, fel). plan = posterna i uppdateringsordning. fel = text om uppdraget ska vägras helt. Bara det som står i appens egen nyläsning och går att uppdatera härifrån kan väljas;
    ett val av en post med `ej` (oläsbar källa, tillägg utan eget val, appen själv) vägrar hela uppdraget med orsaken."""
    lista, _kapad, _ = lista_ur_ha(ha, sjalv, tillagg_med)
    egna = {(p["typ"], p["id"]): p for p in lista}
    saknas = [x["id"] for x in (u["urval"] or []) if (x["typ"], x["id"]) not in egna]
    if saknas:
        return None, ("Det här väntar inte längre enligt Home Assistants Supervisor (en gammal bild på sidan?): " + ", ".join(saknas[:5])
                      + (" …" if len(saknas) > 5 else "") + ". Hela uppdraget vägrades; inget uppdaterades. Ladda om sidan.")
    ej = [egna[(x["typ"], x["id"])] for x in (u["urval"] or []) if egna[(x["typ"], x["id"])].get("ej")]
    if ej:
        return None, ("Det här kan inte uppdateras härifrån: " + "; ".join(f"{p['namn']}: {p['ej']}" for p in ej[:3]) + ". Hela uppdraget vägrades; inget uppdaterades.")
    plan = [egna[(x["typ"], x["id"])] for x in (u["urval"] or [])]
    plan.sort(key=lambda p: (ORDNING[p["typ"]], p["id"]))
    return plan, None


FULL_MAPPAR = ("ssl", "share", "media", "addons/local")   # mapparna en full säkerhetskopia ska ha (homeassistant = Home Assistants konfiguration ingår som hemma-flaggan)


def _ta_backup(ctx, rader, full, installerade=()):
    """Säkerhetskopia före Core eller OS, tagen och KONTROLLERAD av appen själv (Supervisors Core-uppdatering tittar inte på om dess egen säkerhetskopia lyckades: backups/manager.py
    fångar felet och Core uppdateras ändå). full=True (OS ingår): POST /backups/new/full; annars (bara Core): POST /backups/new/partial {homeassistant: true}. Anropet blockerar tills
    Supervisorn är klar och ska svara med en slug; den läses sedan tillbaka (GET /backups/<slug>/info) och Home Assistant ska ingå (homeassistant = en version, inte tom).
    En full säkerhetskopia ska dessutom ha alla installerade tillägg och mapparna: det som saknas loggas och rapporteras men stoppar inte (bara att Home Assistant saknas stoppar).
    Sant bara när säkerhetskopian finns och har Home Assistant."""
    tid = datetime.fromtimestamp(ctx.nu(), timezone.utc).strftime("%Y-%m-%d %H:%M")
    if full:
        rader.append("Full säkerhetskopia före OS-uppdateringen …")
        status, d, text = ctx.skriv.post("/backups/new/full", {"name": "SMGD Home före uppdatering " + tid}, LANG_ANROP_S)
    else:
        rader.append("Säkerhetskopia av Home Assistant före Core-uppdateringen …")
        status, d, text = ctx.skriv.post("/backups/new/partial", {"name": "SMGD Home före Core-uppdatering " + tid, "homeassistant": True}, LANG_ANROP_S)
    slug = d.get("slug") if d else None
    vad = "varken Core eller OS uppdateras" if full else "Core uppdateras inte"
    if status != 200 or not isinstance(slug, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", slug):
        rader.append(f"Säkerhetskopian misslyckades ({text or 'inget svar'}): {vad}.")
        return False
    info = ctx.info(f"/backups/{slug}/info")
    if not info or info.get("slug") != slug:
        rader.append(f"Säkerhetskopian kunde inte bekräftas i Home Assistants Supervisor: {vad}.")
        return False
    if not info.get("homeassistant"):
        rader.append(f"Säkerhetskopian blev klar men innehåller inte Home Assistant: {vad}.")
        return False
    if full:
        har = {a.get("slug") for a in (info.get("addons") or info.get("apps") or []) if isinstance(a, dict)}
        saknas_t = sorted(set(installerade) - har)
        saknas_m = [m for m in FULL_MAPPAR if m not in (info.get("folders") or [])]
        if saknas_t or saknas_m:
            rader.append("Varning: säkerhetskopian saknar " + "; ".join(x for x in (("tillägg: " + ", ".join(saknas_t[:10])) if saknas_t else "", ("mappar: " + ", ".join(saknas_m)) if saknas_m else "") if x) + ".")
            logga("varning", f"säkerhetskopian {slug[:8]} saknar {len(saknas_t)} tillägg och {len(saknas_m)} mappar")
    rader.append(f"Säkerhetskopia klar och bekräftad ({slug[:8]}), med Home Assistant.")
    return True


def _steg(ctx, p, med_sk=True):
    """Uppdaterar en post. (lyckat, text). Lyckat bara när Home Assistants Supervisor sedan visar den nya versionen."""
    typ, id_, fran, till = p["typ"], p["id"], p.get("_fran", p["fran"]), p.get("_till", p["till"])
    namn = f"{p['namn']} {p['fran']} → {p['till']}"
    if typ == "ha-tillagg":
        status, _d, text = ctx.skriv.post(f"/store/addons/{id_}/update", {"backup": True} if med_sk else {}, LANG_ANROP_S)
        if status != 200:
            return False, f"{namn}: misslyckades ({text})"
        d = ctx.info(f"/addons/{id_}/info")
        return (True, f"{namn}: klar") if d is not None and (d.get("version") == till or (d.get("version") != fran and d.get("update_available") is False)) else (False, f"{namn}: Supervisor sa ok men visar inte den nya versionen")
    if typ == "ha-core":
        status, _d, text = ctx.skriv.post("/core/update", {}, LANG_ANROP_S)
        if status != 200:
            return False, f"{namn}: misslyckades ({text})"
        return (True, f"{namn}: klar") if _nyast(ctx.info("/core/info"), till) else (False, f"{namn}: Supervisor sa ok men visar inte den nya versionen")
    if typ == "ha-os":
        status, _d, text = ctx.skriv.post("/os/update", {}, LANG_ANROP_S)
        if status != 200:
            return False, f"{namn}: misslyckades ({text})"
        return (True, f"{namn}: installerad, gäller efter omstart") if _nyast(ctx.info("/os/info"), till) else (False, f"{namn}: Supervisor sa ok men visar inte den nya versionen")
    # Supervisor: startar om sig själv, anslutningen kan falla. Ett HTTP-fel är ett tydligt nej; annars avgör bara den nya versionen.
    status, _d, text = ctx.skriv.post("/supervisor/update", {}, 60)
    if status is not None and status != 200:
        return False, f"{namn}: misslyckades ({text})"
    slut = ctx.nu() + SUPERVISOR_VANTA_S
    while True:
        if _nyast(ctx.info("/supervisor/info"), till):
            return True, f"{namn}: klar"
        if ctx.nu() >= slut:
            return False, f"{namn}: den nya versionen syntes inte inom {SUPERVISOR_VANTA_S // 60} minuter (utfallet är okänt)"
        ctx.sov(5)


MAX_UTGAR_S = 1800   # som Debian-tjänsten (smgd-atgard.py): ett uppdrag som gäller längre än 30 minuter framåt är fel


def utgangsfel(u, nu):
    """Text om uppdraget har gått ut eller har en utgångstid för långt fram (över 30 minuter), annars None."""
    t = datetime.fromisoformat(u["utgar"].replace("Z", "+00:00")).timestamp()
    if t < nu:
        return "Uppdraget hade gått ut innan appen hann börja."
    if t > nu + MAX_UTGAR_S:
        return "Uppdragets utgångstid ligger mer än 30 minuter fram: ett sådant uppdrag godtas inte."
    return None


def kor_uppdrag(u, ctx):
    """Utför ett kontrollerat uppdrag. Ger resultatet: {id, namn, lage, paket, omstart_kravs, uppgraderade, ej, rader}. Kastar aldrig (fel blir lage fel)."""
    if not ctx.tillat():
        return _refusera(u, "Uppdatera härifrån är avstängt i appens inställningar (report.allow_updates). Inget uppdaterades.")
    if u["namn"] == "uppdatera-paket":
        return _refusera(u, "Appen tar inte emot 'uppdatera alla' (uppdatera-paket) för en Home Assistant-maskin: bara ett uttryckligt urval (uppdatera-valda). Inget uppdaterades.")
    fel_tid = utgangsfel(u, ctx.nu())
    if fel_tid:
        return _refusera(u, fel_tid + " Inget uppdaterades.")
    ha = HA.samla(ctx.las)
    tillagg_med = bool(ctx.tillat_tillagg())
    plan, fel = planera(u, ha, ctx.sjalv(), tillagg_med)
    if fel:
        return _refusera(u, fel, [x["id"] for x in (u["urval"] or [])])
    if not plan:
        return {"id": u["id"], "namn": u["namn"], "lage": "ok", "paket": 0, "omstart_kravs": False, "uppgraderade": [], "ej": [], "rader": ["Inget väntade på att uppdateras."]}
    rader, upp, ej = [], [], []
    har_os = any(p["typ"] == "ha-os" for p in plan)
    har_core = any(p["typ"] == "ha-core" for p in plan)
    med_sk = u["sakerhetskopia"]
    if med_sk:
        backup_ok = _ta_backup(ctx, rader, True, [a["slug"] for a in ha["appar"]]) if har_os else (_ta_backup(ctx, rader, False) if har_core else True)
    else:
        backup_ok = True
        rader.append("Ingen säkerhetskopia togs (ägarens val).")
    omstart = False
    for p in plan:
        if p["typ"] in ("ha-core", "ha-os") and not backup_ok:
            ej.append(p["id"])
            rader.append(f"{p['namn']}: hoppades över (säkerhetskopian saknas)")
            continue
        try:
            ok, text = _steg(ctx, p, med_sk)
        except Exception as e:  # noqa: BLE001 - ett fel i ett steg får inte fälla de andra eller lämna uppdraget utan resultat
            ok, text = False, f"{p['namn']}: oväntat fel ({type(e).__name__})"
        rader.append(text)
        (upp if ok else ej).append(p["id"])
        if ok and p["typ"] == "ha-os":
            omstart = True
    return {"id": u["id"], "namn": u["namn"], "lage": "ok" if not ej else "fel", "paket": len(upp), "omstart_kravs": omstart, "uppgraderade": upp, "ej": ej, "rader": rader}


def utfor(u, ctx, kat, vaek=lambda: None):
    """Hela vägen för ett uppdrag: markör (högst en gång), pågående, körning, resultat. Ger resultatet, eller None om uppdraget redan tagits.
    vaek() anropas när uppdraget börjar (pågår) och när resultatet är skrivet, så att rapportdelen skickar en rapport direkt i stället för vid nästa intervall."""
    if not ta_marke(kat, u["id"]):
        return None
    if uppdrag_senaste_timmen(kat, ctx.nu()) > MAX_PER_TIMME:
        res = _refusera(u, f"För många uppdrag den senaste timmen (högst {MAX_PER_TIMME}). Inget uppdaterades.")
    else:
        start = ctx.nu()
        skriv_pagar(kat, u["id"], u["namn"], start)
        vaek()
        try:
            res = kor_uppdrag(u, ctx)
        except Exception as e:  # noqa: BLE001
            res = _refusera(u, f"Oväntat fel i appen ({type(e).__name__}); utfallet är okänt. Kontrollera i Home Assistant vad som hann göras.")
        finally:
            ta_bort_pagar(kat)
    utdata = "\n".join(res.pop("rader"))
    res["utdata"] = utdata[-UTDATA_MAX:]
    res["klar"] = R.iso(ctx.nu())
    skriv_resultat(kat, res)
    vaek()
    logga("info" if res["lage"] == "ok" else "varning", f"uppdrag {u['id'][:6]}… ({u['namn']}): {res['lage']}, {res['paket']} uppdaterade, {len(res['ej'])} inte")
    return res


class Utforare(threading.Thread):
    """Tråden som tar emot uppdrag (från minutrapportens och liveprovets svar) och kör dem ett i taget. Rapportens huvudtråd fortsätter under tiden och rapporterar 'pågår'."""

    def __init__(self, ctx, kat, stopp, vaek=lambda: None):
        super().__init__(name="atgard", daemon=True)
        self.ctx, self.kat, self.stopp, self.vaek = ctx, kat, stopp, vaek
        self.ko = deque()
        self.cond = threading.Condition()
        self.senast_stadat = 0.0

    def ta_emot(self, rå):
        """Läggs i kön om uppdraget har rätt form, inte redan tagits eller ligger i kön, och kön inte är full. Sant om det lades till."""
        if rå is None:
            return False
        u = tolka_uppdrag(rå)
        if u is None:
            logga("varning", "portalen skickade ett uppdrag med fel form (eller där åtgärdsnamnet och urvalet inte hör ihop): hela uppdraget ignoreras")
            return False
        if utgangsfel(u, self.ctx.nu()) in ("Uppdragets utgångstid ligger mer än 30 minuter fram: ett sådant uppdrag godtas inte.",):
            logga("varning", "portalen skickade ett uppdrag med en utgångstid mer än 30 minuter fram: ignoreras")
            return False
        if not self.ctx.tillat():
            return False   # avstängt: portalen skickar inget (paslagna är tom), och ett gammalt uppdrag får gå ut
        with self.cond:
            if har_marke(self.kat, u["id"]) or any(x["id"] == u["id"] for x in self.ko):
                return False
            if len(self.ko) >= MAX_KO:
                logga("varning", f"kön har redan {MAX_KO} uppdrag: uppdraget {u['id'][:6]}… läggs inte till")
                return False
            self.ko.append(u)
            self.cond.notify()
        logga("info", f"uppdrag mottaget: {u['namn']} ({u['id'][:6]}…{'' if u['urval'] is None else f', {len(u['urval'])} valda'}); appen kontrollerar det mot Home Assistants Supervisor innan något görs")
        return True

    def run(self):
        while not self.stopp[0]:
            with self.cond:
                if not self.ko:
                    self.cond.wait(1.0)
                u = self.ko.popleft() if self.ko else None
            if self.ctx.nu() - self.senast_stadat > 3600:
                self.senast_stadat = self.ctx.nu()
                stada(self.kat)
            if u is None:
                continue
            try:
                utfor(u, self.ctx, self.kat, self.vaek)
            except Exception as e:  # noqa: BLE001 - tråden ska aldrig dö
                logga("fel", f"oväntat fel i uppdragstråden: {type(e).__name__}: {R.kapa(str(e), 150)}")


def atgard_katalog(kat):
    """Skapar katalogen (0700) och kontrollerar att den ägs av appens användare och inte är en symlänk."""
    os.makedirs(kat, mode=0o700, exist_ok=True)
    st = os.lstat(kat)
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
        raise OSError("uppdragskatalogen är inte en vanlig katalog som appen äger")
    os.chmod(kat, 0o700)
    return kat
