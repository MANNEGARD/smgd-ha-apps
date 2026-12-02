# SMGD BLE-relä

Liten **utgående** agent som kör i ditt hemnätverk och låter BLE-panelen på SMGD Portal
(`smgd.se/android`) nå SMGD Home-åtkomstens BLE-verktyg (`las_ble_*`, `andra_ble_*`) – utan att
öppna hemnätet mot molnet.

- Gör bara **utgående** anslutningar: hämtar BLE-jobb från portalen (long-poll) och utför dem mot
  SMGD Home-åtkomstens MCP-väg lokalt i hemnätet.
- Öppnar inga portar och begär varken host-nätverk, Supervisor-API, Home Assistants API eller
  konfigurationsmappen.
- Åtkomst-addonets token ligger bara i den här appens konfiguration och lämnar aldrig hemmet.

Installation och inställningar: se fliken **Dokumentation** (`DOCS.md`).
