# SMGD BLE-relä – dokumentation

## Vad appen gör

BLE-panelen på SMGD Portal (`smgd.se/android`) ska kunna lista BLE-enheter i hela huset, läsa deras
GATT och köra läs/skriv/notis-sessioner – via Home Assistants Bluetooth (ESPHome-proxyer + dongel),
samma väg som SMGD Home-åtkomsten (`las_ble_*`, `andra_ble_*`, integrationen `smgd_ble`).

Portalen kör i molnet och når med flit **inte** hemnätet direkt (det skyddar hemmet). Den här appen
är bron: den kör i Home Assistant, **hämtar** BLE-jobb från portalen över en utgående anslutning,
utför dem mot åtkomst-addonet lokalt, och lämnar tillbaka svaret.

| Steg | Vad reläet gör |
|---|---|
| 1 | Long-pollar `GET {portal}/api/android/ble-rela/next` med relänyckeln. |
| 2 | Får ett jobb (t.ex. `las_ble_enheter`) och anropar åtkomst-addonets MCP-väg lokalt (med addon-token, ingen `Origin`). |
| 3 | Lämnar svaret: `POST {portal}/api/android/ble-rela/result`. |

Reläet gör **ett jobb i taget** (BLE ansluter en enhet åt gången) och kompilerar eller kör aldrig
fria kommandon. Web Bluetooth-vägen i panelen (telefonens egen Bluetooth) rör aldrig reläet.

## Installation

1. **SMGD Home** måste vara installerad och åtkomstdelen påslagen (`access.enabled: true`) med en
   nyckel satt. BLE-verktygen kräver integrationen `smgd_ble` i Home Assistant.
2. Lägg till SMGD:s app-förråd i **Inställningar → Tillägg → Tilläggsbutik → ⋮ → Förråd** om det
   inte redan finns, installera **SMGD BLE-relä**.
3. Öppna fliken **Konfiguration** och fyll i:
   - **portal_url** – `https://smgd.se`
   - **rela_nyckel** – samma hemliga relänyckel som satts i portalens miljö (`SMGD_PORTAL_BLE_RELA_TOKEN`).
   - **addon_url** – åtkomst-addonets MCP-adress i hemnätet, `http://<ha-adress>:8788/mcp`.
   - **addon_nyckel** – åtkomst-addonets `access.key` (samma nyckel Claude Code använder).
4. **Addonets `allowed_addresses`** (under SMGD Home → Konfiguration) måste släppa in reläets
   källadress. Reläet kör som ett tillägg i Home Assistant, så lägg till Home Assistants
   tilläggsnät `172.30.32.0/23` (eller den adress reläet loggar om anropet nekas med 403).
5. Starta appen. Låt **Starta vid uppstart** vara på. Loggen ska visa `startar: portal …` och sedan
   inga fel; i portalens BLE-panel (HA-läget) ska **Skanna** nu ge enheter.

## Inställningar

| Inställning | Betydelse |
|---|---|
| **portal_url** | SMGD Portals adress (`https://smgd.se`). |
| **rela_nyckel** | Delad hemlig nyckel mellan reläet och portalen. Samma värde som `SMGD_PORTAL_BLE_RELA_TOKEN` i portalens miljö. |
| **addon_url** | Åtkomst-addonets MCP-adress i hemnätet (`http://<ha-adress>:8788/mcp`). |
| **addon_nyckel** | Åtkomst-addonets `access.key`. Stannar i den här appen; lämnar aldrig hemmet. |
| **log_niva** | `debug`, `info`, `warn` eller `error`. |

Ändringar gäller efter omstart av appen.

## Säkerhet

- Appen begär **inga** behörigheter (ingen HA-API, inget Supervisor-API, inga portar, inget
  host-nätverk, ingen konfigurationsmapp). Den gör bara utgående HTTP.
- Nycklar skrivs aldrig i loggen.
- Reläet skickar bara vidare de verktygsanrop portalen köar (`las_ble_*`/`andra_ble_*` med adress och
  parametrar); portalen admin-gärdar och validerar dem innan de köas. Reläet utför inget på eget bevåg.

## Felsökning

- **Panelen säger "BLE-reläet är inte anslutet":** appen kör inte, eller `portal_url`/`rela_nyckel`
  stämmer inte. Se loggen.
- **401 i loggen:** `rela_nyckel` matchar inte portalens `SMGD_PORTAL_BLE_RELA_TOKEN`.
- **Jobb-fel "addonet nekade (403)":** reläets källadress saknas i SMGD Homes `allowed_addresses`
  (se Installation steg 4). "401": fel `addon_nyckel`. "svarade inte": addonet/`smgd_ble` svarar inte.
