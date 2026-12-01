"""Livevärden för Home Assistant-maskinen (D-041, D-055): samma protokoll och samma gränser som rapportörens `smgd-rapport live` (nuc/rapport/README.md §9).

Appen håller en väntande förfrågan öppen mot SMGD Supervisor (GET <prefix>/live/vantan, svarar efter högst 25 s eller direkt när någon öppnar sidan). När någon tittar skickas ett litet
liveprov ungefär en gång i sekunden över EN återanvänd anslutning (POST <prefix>/live): CPU, minne, disk-I/O och last ur /proc. Sändningen slutar av sig själv när portalen svarar
titta:false, efter tre misslyckade försök i rad, eller efter taket (30 minuter) – och börjar om med att vänta. Tål att portalen är nere: väntetid som växer (5, 10, 15 … högst 60 s),
inget snurr, och ett 401/403 ger fem minuters väntan (fel nyckel blir inte rätt av att prövas ofta) eller tills nyckeln ändrats. Samma maskinnyckel som rapporten; hålls bara i minnet och
i Authorization-huvudet. Omdirigeringar följs aldrig och http:// vägras (R.kontrollera_adress). Liveproven lagras inte.

Skillnad mot rapportörens: NÄT (nat) skickas inte. Appen kör inte med värdens nät (host_network: false), så /proc/net/dev i containern visar bara appens egen trafik, inte maskinens:
ett sådant värde vore missvisande. CPU, minne, disk-I/O och last är värdens (/proc/stat, meminfo, diskstats och loadavg är inte namnrymdsavgränsade), samma källor som minutrapporten använder.
Uppdrag som portalen lämnar i svaren (för den som tittar eller inte) lämnas vidare till `uppdrag_in` (tråden som kontrollerar och kör dem, ha_uppdatering.Utforare).
Körs i en TRÅD i rapporttjänsten (inte egen process): bara http.client och /proc, inga signaler (R.skicka_http använder SIGALRM och får bara köras i huvudtråden).
"""
import time

import smgd_rapport_karna as R

HARD_TAK_MIN = 30
LOGGA = R.logga


class HaProvtagare(R.Provtagare):
    """Rapportörens provtagare utan nätet (se ovan)."""

    def prov(self):
        p = super().prov()
        p.pop("nat", None)
        return p


def _vanta(s, stopp, sov, ror, ater=None):
    """Väntar s sekunder i steg om en sekund (hälsofilen rörs, SIGTERM avbryter). ater() sant avbryter väntan (t.ex. ny nyckel)."""
    for _ in range(int(s)):
        if stopp[0] or (ater is not None and ater()):
            return
        ror()
        sov(1)


def live_sanda(kl, uppdrag_in, stopp, sov=time.sleep, ror=lambda: None, tak_min=HARD_TAK_MIN, prov_fabrik=HaProvtagare):
    """Ett liveprov per sekund tills portalen säger att ingen tittar, tre försök i rad misslyckas, eller taket nåtts."""
    start = time.monotonic()
    tak = max(1, int(tak_min)) * 60
    p = prov_fabrik()
    sov(0.25)
    missar = 0
    nasta = time.monotonic()
    while not stopp[0]:
        if time.monotonic() - start > tak:
            return
        ror()
        st, j = kl.anrop("POST", "/live", p.prov(), timeout=3)
        if st == 200 and j:
            missar = 0
            uppdrag_in(j.get("uppdrag"))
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
            sov(paus)


def kor_live(inst, uppdrag_in, stopp, sov=time.sleep, ror=lambda: None, tak_min=HARD_TAK_MIN, klient_fabrik=R.LiveKlient, prov_fabrik=HaProvtagare):
    """Tjänstens slinga: alltid igång men overksam. inst() ger (c, nyckel) när livedelen är påslagen och inställd, annars None (då väntar vi och tittar igen).
    c har URL (rapportadressen; livevägarna följer dess prefix), LIVE_URL ('' = samma), TILLAT_HTTP och TIDSGRANS_S."""
    kl, url, nyckel_nu = None, None, None
    fel_i_rad, senaste_fel = 0, ""
    nekad_nyckel = None
    while not stopp[0]:
        ror()
        i = inst()
        if i is None:
            _vanta(5, stopp, sov, ror)
            continue
        c, nyckel = i
        if nekad_nyckel is not None and nekad_nyckel == nyckel:
            _vanta(5, stopp, sov, ror)   # portalen har nekat just den här nyckeln: inget prövas förrän den ändrats
            continue
        nekad_nyckel = None
        try:
            R.kontrollera_adress(c)
        except SystemExit:
            _vanta(30, stopp, sov, ror)   # http:// vägras; rapportdelen loggar orsaken
            continue
        if kl is None or url != c["URL"]:
            kl = klient_fabrik(c)
            url = c["URL"]
            nyckel_nu = None
        if nyckel_nu != nyckel:
            kl.nyckel = nyckel
            kl.stang()
            nyckel_nu = nyckel
        t0 = time.monotonic()
        st, j = kl.anrop("GET", "/live/vantan", timeout=40)
        if st == 200 and j is not None:
            if fel_i_rad:
                LOGGA("info", f"live: portalen nås igen (efter {fel_i_rad} misslyckade försök)")
            fel_i_rad = 0
            uppdrag_in(j.get("uppdrag"))
            if j.get("titta"):
                LOGGA("info", "live: någon tittar på SMGD Supervisor, börjar sända")
                live_sanda(kl, uppdrag_in, stopp, sov, ror, tak_min, prov_fabrik)
                LOGGA("info", "live: slutar sända (ingen tittar)")
            elif time.monotonic() - t0 < 1.0:
                sov(1.0)   # en portal som svarar direkt utan att vänta ska inte snurras mot
        else:
            fel_i_rad += 1
            orsak = f"HTTP {st}" if st else "ingen kontakt"
            if st in (401, 403):
                nekad_nyckel = nyckel
                paus = 300
            else:
                paus = min(60, 5 * fel_i_rad)
            if fel_i_rad in (1, 10) or fel_i_rad % 60 == 0 or orsak != senaste_fel:
                LOGGA("varning", f"live: portalen nåddes inte ({orsak}); väntar {paus} s (misslyckade i rad: {fel_i_rad})")
            senaste_fel = orsak
            _vanta(paus, stopp, sov, ror, ater=lambda: (inst() or (None, None))[1] != nyckel)
    return 0

