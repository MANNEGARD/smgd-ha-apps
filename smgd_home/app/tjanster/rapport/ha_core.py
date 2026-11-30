"""Läsning ur Home Assistant Core (inte ur Home Assistants Supervisor) för rapportdelen, bara när report.show_integrations är true.

Vägen: WebSocket genom Home Assistants Supervisors proxy, ws://supervisor/core/websocket, med appens SUPERVISOR_TOKEN (kräver
homeassistant_api: true i config.yaml). Kommandot är config_entries/get (samma som Home Assistants egen sida "Integrationer" använder).
En liten WebSocket-klient i standardbiblioteket (RFC 6455: handskakning, maskade textramar, ping/pong, delade meddelanden), eftersom
appen inte har några Python-beroenden. Aldrig undantag utåt utom CoreFel; tidsgräns för hela anropet; token skrivs aldrig ut.

ANTAGANDE (inte provat mot en riktig Home Assistant): proxyvägen, auth-meddelandet med Supervisorns token och svarsformen för
config_entries/get (fälten entry_id, domain, title, state, disabled_by) är hämtade ur Home Assistants WebSocket-dokumentation och källa.
"""
import base64
import hashlib
import json
import os
import socket
import struct
import time
from urllib.parse import urlsplit

MAX_MEDDELANDE = 4_000_000
PROBLEM_HART = ("setup_error", "migration_error", "failed_unload")  # integrationen fungerar inte
PROBLEM_MJUKT = ("setup_retry",)                                    # försöker igen (t.ex. en enhet som är avstängd)
GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


class CoreFel(Exception):
    pass


class _Ws:
    def __init__(self, host, port, vag, slut):
        self.slut = slut
        try:
            self.s = socket.create_connection((host, port), timeout=max(0.5, slut - time.monotonic()))
        except OSError as e:
            raise CoreFel(f"ingen kontakt med Home Assistant Core ({type(e).__name__})")
        try:
            nyckel = base64.b64encode(os.urandom(16)).decode()
            self.s.sendall((f"GET {vag} HTTP/1.1\r\nHost: {host}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                            f"Sec-WebSocket-Key: {nyckel}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
            huvud = b""
            while b"\r\n\r\n" not in huvud:
                huvud += self._las(1, "handskakningen")
                if len(huvud) > 16384:
                    raise CoreFel("för långt svar vid handskakningen")
            rader = huvud.decode("latin-1").split("\r\n")
            if len(rader[0].split()) < 2 or rader[0].split()[1] != "101":
                raise CoreFel(f"WebSocket nekades ({rader[0][:40]})")
            ak = {r.split(":", 1)[0].strip().lower(): r.split(":", 1)[1].strip() for r in rader[1:] if ":" in r}
            vantat = base64.b64encode(hashlib.sha1((nyckel + GUID).encode()).digest()).decode()
            if ak.get("sec-websocket-accept") != vantat:
                raise CoreFel("fel Sec-WebSocket-Accept")
        except (OSError, CoreFel):
            self.s.close()
            raise

    def _las(self, n, vad="svaret"):
        ut = b""
        while len(ut) < n:
            rest = self.slut - time.monotonic()
            if rest <= 0:
                raise CoreFel(f"tidsgränsen gick ut vid {vad}")
            self.s.settimeout(rest)
            try:
                b = self.s.recv(n - len(ut))
            except (socket.timeout, OSError) as e:
                raise CoreFel(f"tidsgränsen gick ut eller anslutningen föll vid {vad} ({type(e).__name__})")
            if not b:
                raise CoreFel(f"anslutningen stängdes vid {vad}")
            ut += b
        return ut

    def skicka(self, text, opkod=0x1):
        data = text.encode("utf-8") if isinstance(text, str) else text
        n = len(data)
        huvud = bytes([0x80 | opkod]) + (bytes([0x80 | n]) if n < 126 else bytes([0x80 | 126]) + struct.pack(">H", n) if n < 65536 else bytes([0x80 | 127]) + struct.pack(">Q", n))
        mask = os.urandom(4)
        try:
            self.s.sendall(huvud + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))
        except OSError as e:
            raise CoreFel(f"kunde inte skicka ({type(e).__name__})")

    def ta_emot(self):
        """Ett helt textmeddelande som JSON (hanterar delade ramar, ping och stängning)."""
        delar, opkod_forst = b"", None
        while True:
            b0, b1 = self._las(2, "ramhuvudet")
            fin, opkod, maskad, n = b0 & 0x80, b0 & 0x0F, b1 & 0x80, b1 & 0x7F
            if n == 126:
                n = struct.unpack(">H", self._las(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", self._las(8))[0]
            if n > MAX_MEDDELANDE or len(delar) + n > MAX_MEDDELANDE:
                raise CoreFel("för stort svar från Home Assistant Core")
            mask = self._las(4) if maskad else None
            nyttolast = self._las(n, "ramen") if n else b""
            if mask:
                nyttolast = bytes(b ^ mask[i % 4] for i, b in enumerate(nyttolast))
            if opkod == 0x8:
                raise CoreFel("Home Assistant Core stängde anslutningen")
            if opkod == 0x9:
                self.skicka(nyttolast[:125], 0xA)
                continue
            if opkod == 0xA:
                continue
            if opkod in (0x1, 0x2):
                opkod_forst = opkod
                delar = nyttolast
            elif opkod == 0x0 and opkod_forst is not None:
                delar += nyttolast
            else:
                raise CoreFel("oväntad WebSocket-ram")
            if fin:
                try:
                    return json.loads(delar.decode("utf-8"))
                except ValueError:
                    raise CoreFel("svaret är inte JSON")

    def stang(self):
        try:
            self.s.close()
        except OSError:
            pass


def hamta_poster(bas, token, total_s=10):
    """config_entries/get: listan med integrationernas poster. Kastar CoreFel (med text utan token) vid varje fel."""
    if not token:
        raise CoreFel("SUPERVISOR_TOKEN saknas")
    u = urlsplit(bas)
    if u.scheme != "http" or not u.hostname:
        raise CoreFel("adressen till Home Assistants Supervisor ska vara http://")
    slut = time.monotonic() + total_s
    ws = _Ws(u.hostname, u.port or 80, "/core/websocket", slut)
    try:
        m = ws.ta_emot()
        if not isinstance(m, dict) or m.get("type") != "auth_required":
            raise CoreFel("Home Assistant Core började inte med auth_required")
        ws.skicka(json.dumps({"type": "auth", "access_token": token}))
        m = ws.ta_emot()
        if not isinstance(m, dict) or m.get("type") != "auth_ok":
            raise CoreFel("Home Assistant Core nekade appens åtkomst (homeassistant_api: true saknas?)")
        ws.skicka(json.dumps({"id": 1, "type": "config_entries/get"}))
        for _ in range(50):
            m = ws.ta_emot()
            if isinstance(m, dict) and m.get("id") == 1 and m.get("type") == "result":
                if m.get("success") is not True or not isinstance(m.get("result"), list):
                    kod = (m.get("error") or {}).get("code") if isinstance(m.get("error"), dict) else None
                    raise CoreFel(f"config_entries/get misslyckades ({str(kod)[:40] if kod else 'okänt fel'})")
                return m["result"]
        raise CoreFel("inget svar på config_entries/get")
    finally:
        ws.stang()


def sammanfatta(poster, kapa):
    """Integrationer som inte fungerar -> (tjänsteposter för rapporten, antal poster som räknades). Texten innehåller bara tillstånd och domän,
    aldrig integrationens egen felorsak (reason): den kan innehålla adresser eller nycklar."""
    aktiva = [p for p in poster if isinstance(p, dict) and not p.get("disabled_by") and p.get("source") != "ignore"]
    hart = [p for p in aktiva if p.get("state") in PROBLEM_HART]
    mjukt = [p for p in aktiva if p.get("state") in PROBLEM_MJUKT]
    ut = []
    if not aktiva:
        return ut, 0
    if hart or mjukt:
        delar = []
        if hart:
            delar.append(f"{len(hart)} fungerar inte")
        if mjukt:
            delar.append(f"{len(mjukt)} försöker igen")
        ut.append({"namn": "ha-integrationer", "visningsnamn": "Integrationer i Home Assistant", "lage": "fel" if hart else "varning",
                   "text": kapa(f"{', '.join(delar)} av {len(aktiva)}", 200)})
    else:
        ut.append({"namn": "ha-integrationer", "visningsnamn": "Integrationer i Home Assistant", "lage": "ok", "text": kapa(f"alla {len(aktiva)} fungerar", 200)})
    for p in (hart + mjukt)[:30]:
        dom = str(p.get("domain") or "okänd")
        lage = "fel" if p in hart else "varning"
        ut.append({"namn": kapa("integration-" + dom + "-" + str(p.get("entry_id") or "")[:8], 64).replace(" ", "-"),
                   "visningsnamn": kapa(str(p.get("title") or dom), 64), "lage": lage,
                   "text": kapa(f"{dom}: tillstånd {p.get('state')}", 200)})
    return ut, len(aktiva)
