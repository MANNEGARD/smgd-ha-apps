# SMGD Home Assistant-appar

App-förråd för Home Assistant med **SMGD Bridge**, den lokala agenten för SMGD Developer Lab.

Lägg till förrådet i Home Assistant under **Inställningar → Tillägg → Tilläggsbutik → ⋮ → Förråd**:

```
https://github.com/MANNEGARD/smgd-ha-apps
```

Förrådet låg tidigare under `SMGD-MP`. Har du lagt till den gamla adressen fungerar den via omdirigering –
lägg inte till förrådet en gång till.

Här finns appens beskrivning (inställningar, dokumentation, ikon), `Dockerfile` och bryggans färdiga paket
(`bridge.mjs`). Home Assistant bygger avbilden själv vid installation och uppdatering; ingen avbild hämtas från
ett container-register. Källkoden finns i det privata `MANNEGARD/smgd-developer-lab` (`apps/bridge`).
