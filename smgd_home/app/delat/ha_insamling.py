"""Home Assistant-specifik insamling via Home Assistants Supervisors API, för appen "SMGD Home" (smgd-ha-apps, mappen smgd_home).

KÄLLAN TILL SANNINGEN för den här filen är smgd-infrastructure (nuc/home/smgd-home/kalla/ha_insamling.py). Appen har en
KOPIA i app/delat/ (nuc/home/smgd-home/synka.sh kopierar och visar att kopian är aktuell). Ändra aldrig kopian för hand.

Filen känner inte till portalen eller rapportens format: den hämtar bara vad Home Assistants Supervisor säger och ger det som vanliga
ordböcker. Rapportdelen översätter det till SMGD Supervisors format (tjanster/rapport_tjanst.py); en annan del av appen kan
återanvända den som den är.

Gränssnitt:
  SupervisorKlient(bas=None, token=None, tidsgrans=10, total_tidsgrans=45)   .hamta("/os/info") -> "data"-delen av svaret
  samla(klient) -> dict (se samla())      aldrig undantag: ett anrop som misslyckas blir en post i "fel"
  SupervisorFel                           kastas av .hamta()

Vägarna och behörigheten (belagt i Home Assistants Supervisors källkod, supervisor/api/__init__.py och api/middleware/security.py, main 2026-11-29):
  /supervisor/info, /core/info, /os/info, /resolution/info, /backups/info, /addons/<slug>/info
  Alla matchar mönstret /.+/info som en app med hassio_api: true och standardrollen (default) får anropa. /addons (listan) och
  /available_updates kräver rollen manager och används därför INTE; appens lista hämtas ur "addons" i /supervisor/info
  (v1-svaret; märkt "Deprecated" i källan: ANTAGANDE att den finns kvar, annars blir det en post i "fel").
  /addons/<slug>/info ger andra appars inställningar maskerade ({}) till appar utan rollen manager (api/apps.py, expose_options).
Nyckeln (SUPERVISOR_TOKEN) skrivs aldrig ut, loggas aldrig och skickas bara till Home Assistants Supervisor.
"""
import json
import os
import re
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

# Home Assistants Supervisor tillåter [-_.A-Za-z0-9]+ i en apps slug (RE_SLUG i supervisor/apps/const.py); en slug med bindestreck (t.ex. exempel-fa) ska inte tappas bort.
SLUG = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")


class SupervisorFel(Exception):
    pass


class _IngenOmdirigering(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


class SupervisorKlient:
    """Läser Home Assistants Supervisors API. Följer aldrig omdirigeringar och går aldrig genom en proxy."""

    def __init__(self, bas=None, token=None, tidsgrans=10, total_tidsgrans=45):
        self.bas = (bas or os.environ.get("SUPERVISOR_URL") or "http://supervisor").rstrip("/")
        if not self.bas.startswith("http://"):
            raise SupervisorFel("Home Assistants Supervisors adress ska vara http:// (appens interna nät)")
        self._token = token if token is not None else os.environ.get("SUPERVISOR_TOKEN", "")
        self.tidsgrans = tidsgrans
        self.total_tidsgrans = total_tidsgrans
        self._start = None
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _IngenOmdirigering)

    def ny_omgang(self):
        """Startar om den totala tidsgränsen (anropas i början av varje insamling)."""
        self._start = time.monotonic()

    def hamta(self, vag):
        if not self._token:
            raise SupervisorFel("SUPERVISOR_TOKEN saknas (appen kör inte under Home Assistants Supervisor, eller hassio_api är av)")
        if self._start is not None and time.monotonic() - self._start > self.total_tidsgrans:
            raise SupervisorFel("hoppade över: insamlingen har tagit för lång tid")
        req = urllib.request.Request(self.bas + vag, headers={"Authorization": f"Bearer {self._token}"})
        try:
            with self._opener.open(req, timeout=self.tidsgrans) as r:
                text = r.read(2_000_000).decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            raise SupervisorFel(f"HTTP {e.code}")
        except (urllib.error.URLError, OSError, ValueError) as e:
            raise SupervisorFel(f"ingen kontakt ({type(getattr(e, 'reason', e)).__name__})")
        try:
            j = json.loads(text)
        except ValueError:
            raise SupervisorFel("svaret är inte JSON")
        if not isinstance(j, dict) or j.get("result") != "ok" or not isinstance(j.get("data"), dict):
            msg = j.get("message") if isinstance(j, dict) else None
            raise SupervisorFel(f"Home Assistants Supervisor svarade inte ok{': ' + str(msg)[:100] if msg else ''}")
        return j["data"]


def _s(v, n=100):
    return str(v)[:n] if v is not None else ""


def _tid(iso):
    """Tidpunkten som tal för sortering; en tid som inte går att läsa hamnar sist."""
    try:
        d = datetime.fromisoformat(iso.replace("Z", "+00:00"))
        return (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).timestamp()
    except ValueError:
        return 0.0


def _komp(d, nycklar):
    return {k: d.get(k) for k in nycklar}


def samla(klient):
    """Ger (alla nycklar finns alltid):
      os, core, supervisor   {version, version_latest, update_available, ...} eller None om anropet misslyckades
      okanda_appar           [{namn, version, version_latest, update_available}] – appar vars slug inte matchar SLUG (visas som okända, aldrig tappade)
      appar                  [{slug, namn, version, version_latest, update_available, state, boot}]
      backuper               [{slug, namn, datum, typ, storlek_bytes, skyddad}] nyast först
      dagar_till_inaktuell   heltal eller None
      upplosning             {unhealthy: [..], unsupported: [..], problem: [{type, context, reference}]} eller None
      fel                    [{kalla: "/os/info", text: "HTTP 403"}]  – varje misslyckat anrop, aldrig tyst
    """
    ut = {"os": None, "core": None, "supervisor": None, "appar": [], "okanda_appar": [], "backuper": [], "dagar_till_inaktuell": None, "upplosning": None, "fel": []}
    if hasattr(klient, "ny_omgang"):
        klient.ny_omgang()

    def hamta(vag):
        try:
            return klient.hamta(vag)
        except SupervisorFel as e:
            ut["fel"].append({"kalla": vag, "text": _s(e, 120)})
            return None

    d = hamta("/os/info")
    if d is not None:
        ut["os"] = _komp(d, ("version", "version_latest", "version_pending", "update_available", "board"))
    d = hamta("/core/info")
    if d is not None:
        ut["core"] = _komp(d, ("version", "version_latest", "update_available"))
    d = hamta("/supervisor/info")
    lista = None
    if d is not None:
        ut["supervisor"] = _komp(d, ("version", "version_latest", "update_available", "healthy", "supported", "channel"))
        lista = d.get("addons")
        if not isinstance(lista, list):
            ut["fel"].append({"kalla": "/supervisor/info", "text": "svaret har ingen lista 'addons' (Home Assistants Supervisor kan ha tagit bort den)"})
            lista = []
    for a in lista or []:
        if not isinstance(a, dict):
            continue
        if not SLUG.match(str(a.get("slug", ""))):   # ett id vi inte kan använda i en adress: tappas inte tyst, utan listas i okanda_appar (utan id)
            ut["okanda_appar"].append({"namn": _s(a.get("name"), 80), "version": _s(a.get("version"), 40), "version_latest": _s(a.get("version_latest"), 40), "update_available": bool(a.get("update_available"))})
            continue
        slug = a["slug"]
        info = hamta(f"/addons/{slug}/info") or {}
        ut["appar"].append({
            "slug": slug, "namn": _s(info.get("name") or a.get("name") or slug, 80),
            "version": _s(info.get("version") or a.get("version"), 40), "version_latest": _s(info.get("version_latest") or a.get("version_latest"), 40),
            "update_available": bool(info.get("update_available", a.get("update_available"))),
            "state": _s(info.get("state") or a.get("state") or "unknown", 20), "boot": _s(info.get("boot"), 20),
        })
    d = hamta("/backups/info")
    if d is not None:
        for b in d.get("backups") or []:
            if isinstance(b, dict) and b.get("date"):
                sb = b.get("size_bytes")
                if not isinstance(sb, int) or isinstance(sb, bool):
                    sb = int(float(b["size"]) * 1048576) if isinstance(b.get("size"), (int, float)) else None
                ut["backuper"].append({"slug": _s(b.get("slug"), 20), "namn": _s(b.get("name"), 80), "datum": _s(b["date"], 40),
                                       "typ": _s(b.get("type"), 10), "storlek_bytes": sb, "skyddad": bool(b.get("protected"))})
        ut["backuper"].sort(key=lambda b: _tid(b["datum"]), reverse=True)  # nyast först
        dsi = d.get("days_until_stale")
        ut["dagar_till_inaktuell"] = dsi if isinstance(dsi, int) and not isinstance(dsi, bool) else None
    d = hamta("/resolution/info")
    if d is not None:
        ut["upplosning"] = {
            "unhealthy": [_s(x, 60) for x in d.get("unhealthy") or []][:20],
            "unsupported": [_s(x, 60) for x in d.get("unsupported") or []][:20],
            "problem": [{"type": _s(i.get("type"), 60), "context": _s(i.get("context"), 40), "reference": _s(i.get("reference"), 60)}
                        for i in d.get("issues") or [] if isinstance(i, dict)][:20],
        }
    return ut
