# SMGD Home Assistant-appar

App-förråd för Home Assistant med två appar:

- **SMGD Bridge** – den lokala agenten för SMGD Developer Lab.
- **SMGD Home** – en app med flera delar för maskinen som kör Home Assistant. Rapportdelen skickar maskinens status till SMGD Supervisor (en övervakningssida); åtkomstdelen (av som standard) låter Claude Code läsa och ändra i Home Assistant. **Appens behörigheter gäller hela appen och är omfattande** – läs [`smgd_home/README.md`](smgd_home/README.md) (behörigheter, inställningar, hur fler delar läggs till) innan du installerar.

Lägg till förrådet i Home Assistant under **Inställningar → Tillägg → Tilläggsbutik → ⋮ → Förråd**:

```
https://github.com/MANNEGARD/smgd-ha-apps
```

Förrådet låg tidigare under `SMGD-MP`. Har du lagt till den gamla adressen fungerar den via omdirigering –
lägg inte till förrådet en gång till.

Här finns apparnas beskrivning (inställningar, dokumentation, ikon), `Dockerfile` och bryggans färdiga paket
(`bridge.mjs`). Home Assistant bygger avbilden själv vid installation och uppdatering; ingen avbild hämtas från
ett container-register. Källkoden finns i det privata `MANNEGARD/smgd-developer-lab` (`apps/bridge`).
