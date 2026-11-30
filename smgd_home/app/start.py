"""Startpunkt för appen SMGD Home: startar EN process per tjänst och håller dem igång.

En tjänst är en mapp under tjanster/ med en tjanst.json:
  {"namn": "rapport", "alternativ": "report", "kommando": ["python3", "-u", "rapport_tjanst.py"]}
  namn        tjänstens namn (loggraderna börjar med det)
  alternativ  gruppen i appens inställningar (options.json) som hör till tjänsten; tjänsten startas bara om gruppen har  enabled: true
  kommando    startas med tjänstens mapp som arbetskatalog och app/delat på PYTHONPATH
Det här skriptet läser inga hemligheter, skriver inga och loggar aldrig inställningarna. En tjänst som dör startas om efter en
väntetid som växer (5 s … 60 s) och stör inte de andra. Avslutar en tjänst med felkod 78 (EX_CONFIG: inställningarna tillåter inte start, t.ex.
påslagen utan nyckel) startas den inte om i en slinga; den ligger stilla tills appen startas om, och hälsokontrollen räknar det inte som ett fel. SIGTERM (Supervisorn stoppar appen) stoppar alla tjänster och avslutar.

  python3 start.py            kör
  python3 start.py --halsa    hälsokontroll för Docker: varje startad tjänst ska ha rört sin hälsofil de senaste 10 minuterna
"""
import json
import os
import signal
import subprocess
import sys
import time

HIT = os.path.dirname(os.path.abspath(__file__))
TJANSTER = os.environ.get("SMGD_HOME_TJANSTER", os.path.join(HIT, "tjanster"))
OPTIONER = os.environ.get("SMGD_HOME_OPTIONS", "/data/options.json")
HALSA = os.environ.get("SMGD_HOME_HALSA", "/tmp/smgd-home-halsa")
STOPP = [False]
KONFIGFEL = 78
STOPPTID = float(os.environ.get("SMGD_HOME_STOPPTID", "8"))  # Supervisorn väntar 10 s innan den dödar appen


def logga(text):
    print(f"[start] {text}", flush=True)


def las_optioner():
    try:
        with open(OPTIONER, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def hitta():
    ut = []
    try:
        namn = sorted(os.listdir(TJANSTER))
    except OSError:
        return ut
    for n in namn:
        fil = os.path.join(TJANSTER, n, "tjanst.json")
        if not os.path.isfile(fil):
            continue
        try:
            with open(fil, encoding="utf-8") as f:
                t = json.load(f)
            assert isinstance(t["namn"], str) and isinstance(t["alternativ"], str)
            assert isinstance(t["kommando"], list) and all(isinstance(x, str) for x in t["kommando"]) and t["kommando"]
        except (OSError, ValueError, KeyError, AssertionError):
            logga(f"tjänsten i {n}: tjanst.json är trasig, hoppas över")
            continue
        t["mapp"] = os.path.join(TJANSTER, n)
        ut.append(t)
    return ut


def aktiva(optioner):
    ut = []
    for t in hitta():
        grupp = optioner.get(t["alternativ"])
        if isinstance(grupp, dict) and grupp.get("enabled") is True:
            ut.append(t)
        else:
            logga(f"tjänsten {t['namn']} är avstängd (inställningen {t['alternativ']}.enabled)")
    return ut


def halsa():
    ok = True
    for t in aktiva(las_optioner()):
        fil = os.path.join(HALSA, t["namn"])
        try:
            if time.time() - os.stat(fil).st_mtime > 600:
                print(f"{t['namn']}: ingen livstecken på över 10 minuter")
                ok = False
        except OSError:
            # Ny tjänst som ännu inte hunnit: godta de första minuterna efter start
            if time.time() - os.stat("/proc/1").st_mtime > 600:
                print(f"{t['namn']}: ingen hälsofil")
                ok = False
    return 0 if ok else 1


def kor():
    tjanster = aktiva(las_optioner())
    if not tjanster:
        logga("ingen tjänst är påslagen i inställningarna; väntar (slå på en och starta om appen)")
    os.makedirs(HALSA, exist_ok=True)
    env = dict(os.environ, SMGD_HOME_HALSA=HALSA)
    env["PYTHONPATH"] = os.path.join(HIT, "delat") + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    tillstand = {t["namn"]: {"t": t, "p": None, "nasta": 0.0, "paus": 5, "inaktiv": False, "rort": float("-inf")} for t in tjanster}

    def sluta(*_):
        STOPP[0] = True
    signal.signal(signal.SIGTERM, sluta)
    signal.signal(signal.SIGINT, sluta)
    while not STOPP[0]:
        nu = time.monotonic()
        for namn, s in tillstand.items():
            p = s["p"]
            if p is not None and p.poll() is not None:
                if p.returncode == KONFIGFEL:
                    logga(f"tjänsten {namn} startar inte: inställningarna tillåter det inte (se felraden ovan). Den startas inte om; ändra inställningarna och starta om appen")
                    s["p"], s["inaktiv"] = None, True
                else:
                    logga(f"tjänsten {namn} avslutades (felkod {p.returncode}); startas om om {s['paus']} s")
                    s["p"], s["nasta"] = None, nu + s["paus"]
                    s["paus"] = min(60, s["paus"] * 2)
            if s["inaktiv"]:
                if nu - s["rort"] > 60:  # en tjänst som medvetet ligger stilla är inte ett fel för hälsokontrollen
                    s["rort"] = nu
                    try:
                        with open(os.path.join(HALSA, namn), "w") as f:
                            f.write(str(time.time()))
                    except OSError:
                        pass
                continue
            if s["p"] is None and nu >= s["nasta"] and not STOPP[0]:
                s["p"] = subprocess.Popen(s["t"]["kommando"], cwd=s["t"]["mapp"], env=env)
                logga(f"tjänsten {namn} startad")
                s["start"] = nu
            elif s["p"] is not None and nu - s.get("start", nu) > 120:
                s["paus"] = 5  # den har gått stabilt: nästa omstart börjar om med kort väntan
        time.sleep(0.5)
    # Stoppa ALLA tjänster samtidigt (SIGTERM till alla först) och vänta högst 8 s totalt, så att appen är klar inom Supervisorns 10 s även när en tjänst
    # struntar i SIGTERM; den som är kvar efter tidsgränsen dödas.
    for s in tillstand.values():
        if s["p"] is not None:
            s["p"].terminate()
    slut = time.monotonic() + STOPPTID
    kvar = {n: s for n, s in tillstand.items() if s["p"] is not None}
    while kvar and time.monotonic() < slut:
        for n in [n for n, s in kvar.items() if s["p"].poll() is not None]:
            logga(f"tjänsten {n} stoppad")
            del kvar[n]
        time.sleep(0.1)
    for n, s in kvar.items():
        s["p"].kill()
        try:
            s["p"].wait(timeout=2)
        except subprocess.TimeoutExpired:
            pass
        logga(f"tjänsten {n} stoppades med våld (svarade inte på SIGTERM inom {STOPPTID:g} s)")
    return 0


if __name__ == "__main__":
    sys.exit(halsa() if "--halsa" in sys.argv[1:] else kor())
