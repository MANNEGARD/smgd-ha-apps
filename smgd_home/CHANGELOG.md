# Ändringar

## 0.4.1
Kodregelns täckning var för smal: kod som webbläsaren kör (en ändrad `www/…/kort.js`, en ny `www/x.mjs` eller `x.html`, `frontend: extra_module_url`, `lovelace: resources`, `panel_custom`, `.storage/lovelace_resources`) och inloggning med kommando (`homeassistant: auth_providers: - type: command_line`) räknades som vanliga ändringar och gick runt både självskyddet och de tre flaggorna. Rättat:
- **Filer: tillåtlista i stället för spärrlista.** Kodregeln avgörs FÖRE varje undantag (även `www/`). Bara YAML, JSON och uttalade datatyper är inte körbar kod; allt annat (okänd ändelse, ingen ändelse, `.js/.mjs/.html/.svg/.xml/.py/.sh/.jinja …`, exekverbar bit, och varje fil i `custom_components/`, `appdaemon/`, `custom_templates/` m.fl.) kräver alla tre flaggorna. Ändelsen går inte att lura (versaler, `x.txt.js`, avslutande punkt/blanksteg, Unicode-liknande tecken). `.css` är oklassat.
- **Konfiguration:** `type:` ELLER `platform:` som är en kodplattform var som helst i trädet; `auth_providers` (`trusted_networks`, `command_line`, `legacy_api_password` kräver alla tre flaggorna; övrigt oklassat), `auth_mfa_modules`, `.storage/auth*`; allt som laddar kod i webbläsaren; `notify` med `platform: file`; `downloader.*`; ett generiskt nät för okända integrationer (nycklar som `command`, `*_bin`, `script_path`; värden som slutar på `.sh`/`.py`/`.js`); `http:` och `allowlist_*` oklassade; ESPHome-C++ oklassat (`!lambda` tillåts i `esphome/`).
- **Ändringsmedvetenhet:** gammalt och nytt träd jämförs per nyckelväg; orört känsligt kräver inget, tillagt/ändrat/borttaget klassas, ordningen i listor spelar ingen roll.
- Ett villkor (`condition: template` med `value_template` m.fl.) kör ingenting och ger inte längre oklassat.

## 0.4.0
Metodbyte: textgranskningen av filer föll i fyra kontroller i rad på skillnaden mellan hur texten lästes och hur YAML-laddaren tolkar den (senast kompakt JSON i en YAML-fil, och fil mildare än API). Nu **tolkas filen med en riktig YAML-tolk** (paketet `yaml`, låst version, buntat med esbuild; inställt på YAML 1.1 som PyYAML) och det tolkade trädet klassas med exakt samma funktioner som API-vägen (`sekvens()`, måluppslaget, mallregeln, självskyddet, flaggorna):
- Samma anrop ger samma klass i alla former (API, sparat, fil i blockstil, flödesstil, kompakt JSON, hela dokumentet som en rad, ankare+alias, `<<`, `!include`, paket): ett paritetsprov med 216 anrop i 13 former.
- Det som inte går att tolka vägras (syntaxfel, tabbar, dubblettnycklar, komplexa nycklar, okända taggar, alias-bomber, för stort/djupt). `!secret`/`!env_var`/`!input` behandlas som en mall i fältet; `!include*` läses och klassas (högst 4 nivåer, 50 filer, 2 MB, inom config-roten).
- Åtgärder hittas i automationer, skript, scener, blueprints, template-entiteter, intent_script, universal media_player, instrumentpaneler och paket; okända strukturer genomsöks generiskt.
- **Körbar kod kräver alla tre flaggorna** (via API, fil och sparat innehåll) och felsvaret säger rakt ut att den inte kan granskas och kan gå förbi självskyddet. Regeln sitter på ett ställe (`KODREGEL`).
- Mallregeln delas nu av fil och API (`OFARLIGA_MALLNYCKLAR`): en mall i `message`/`title` intill `homeassistant.turn_on` går även via API:t.
- Radreglerna i filgranskningen är borttagna (falsk vägran för mall i `message` i flödesstil); kvar finns ett litet textnät över det tolkade trädets strängar.
- Differentialprov mot PyYAML (`prov/yaml-diff.mjs`): samma träd eller en vägran för 489 dokument.

## 0.3.8
Nionde kontrollen: 0.3.7 släppte igenom (som vanlig ändring) en mall som HELA värdet för `data`/`data_template`/`service_data` i en fil (`update.install` med `data: "{{ … }}"`), vilket 0.3.6 vägrade. Rättat fail closed: i ett steg som kan röra appen (eller köra script/automation) vägras varje mall utom under en uttryckligen ofarlig nyckel (`message`, `title`, `alias`, `brightness` …); en mall som hela värdet för data/target, som steget självt eller som värde för `sequence`/`then`/`else`/`default`/`choose`/`repeat`/`parallel` vägras (även på API-vägarna, där en sträng som steg tidigare bara blev oklassad). Mål slås nu upp mot registren i ALLA filsteg med en tjänst (en select-entitet hos Zigbee2MQTT kräver radioflaggan i fil som via API:t); ett prov jämför fil- och API-vägen för en tabell av anrop.

## 0.3.7
Åttonde kontrollen: en blueprint-användning i flödesstil på en rad i en fil (`use_blueprint: {path: x.yaml, input: {d: <egen enhet>}}`) gick förbi id-uppslaget eftersom indata delades upp per rad. Filgranskningen läser nu blueprint-regioner och steg oberoende av YAML-form: varje ordliknande token i en `use_blueprint`-region (även flödesstil över flera rader, citat, ankare/alias, `<<:`, flerradiga skalärer, kommentarer, flera dokument) slås upp som id, och i ett steg som kan röra appen slås målens tokens upp (egen app, radio, `all`, okänt id i känslig domän). Tjänstenamn, app/slug och mallar i ett steg avgörs av nyckeln före (inte radens form). Dokumenterat vad som kan ge falsk vägran.

## 0.3.6
Sjunde kontrollen: `all` som blueprint-indata (`e: all`, `ALL`, ` all `, i lista, kommaseparerat) slogs inte upp och släpptes igenom med bara `bekrafta_oklassat`, trots att en blueprint kan använda det som mål för `update.install`. Nu vägras `all` överallt där indata genomsöks (utom i `variables`/`fields` i vanliga skript); `none` är ofarligt. Ett objekt `{entity_id: all}` vägrades redan av måluppslaget (nu provat). Id:n som nycklar i ett objekt i indata slås också upp. Dokumentationen förtydligad om blueprints mot id-lösa entiteter och Zigbee-enheter.

## 0.3.5
Sjätte kontrollen: id-strängar i blueprint-indata (en enhets-, område-, etikett- eller våningsid, eller en radioentitet utan "zha." i namnet) slogs aldrig upp. Rättat:
- Varje sträng i blueprint-indata (och i andra värden som genomsöks som sista nät), även i listor, nästlade objekt och kommaseparerade, som är ett id i registren slås upp i strängaste läge: appen själv vägras, radions firmware/lagring kräver radioflaggan, en enhet/ett område/en etikett/en våning räknas efter alla sina entiteter. Okänt entitets-id i en domän som kan röra appen vägras. Går registren inte att läsa vägras innehåll med `use_blueprint`. Gäller även i filer (indatablocket).
- Filgranskningen räknar nu även `entities`/`entity` som målfält (en mall i `scene.apply` `entities:` vägras).

## 0.3.4
Femte kontrollen fann att indata till en blueprint aldrig granskades (en sparad eller körd blueprint-automation kunde återställa en backup utan flagga och stoppa appen själv). Rättat:
- `use_blueprint` är aldrig en vanlig ändring (oklassat), och `input` granskas rekursivt, både när innehållet sparas, när den laddade versionen körs och när det skrivs i en fil (hela indatablocket är "steget"): åtgärdslistor genom stegklassningen, mål genom måluppslaget, strängar och nästlade värden genom textreglerna. Det strängaste utfallet gäller.
- Principen gäller alla okända nycklar (i innehållet och i skriptsteg) och `variables`/`wait_for_trigger`/`fields`: det okända är oklassat och det som ligger under genomsöks ändå efter skyddade tjänster, egen slug och egna entiteter.
- En mall i filgranskningen ger bara vägran när den står i ett mål-, tjänste- eller appfält (en mall i `message`/`title` intill `homeassistant.turn_on` går igenom).
- Dokumentationen rättad: mallade tjänstenamn vägras (stod som oklassade).

## 0.3.3
Fjärde kontrollen fann fyra luckor i klassningen. Rättat:
- Mallat MÅL i en fil (`update.install`, `switch.*`, `button.*`, `homeassistant.*`, `scene.*`, `hassio.*` med `entity_id: "{{ … }}"`) och mallat tjänstenamn i fil vägras, som i API-vägen.
- `hassio.addon_*`/`app_*` i en fil vägras om inte ett bokstavligt annat slug står i samma steg; okänd hassio-tjänst vägras. Ett anrop som kan röra appen själv blir aldrig "oklassat": målet som inte går att avgöra vägras (självskydd).
- Skript och automationer klassas efter både filen och den LADDADE versionen (WebSocket `script/config`, `automation/config`; formatet är lästa ur källan, inte provat mot en riktig Home Assistant).
- För djup kedja, slinga som inte går att följa och innehåll som inte går att hämta inne i en kedja vägras (kör det innersta skriptet direkt).
- Zigbee2MQTT:s entiteter (plattform `mqtt`, namn med zigbee2mqtt/bridge) räknas som radio för update/switch/button/select/number.
- Dokumentationen säger nu exakt vad som vägras genom appens verktyg, att filgranskningen är en textgranskning som kan luras, och att flaggorna inte ersätter att läsa det man godkänner.

## 0.3.2
Tredje kontrollgranskningen: SPARAT INNEHÅLL granskades inte, vilket öppnade allt igen (en sparad automation med `hassio.restore_full`, `hassio.app_stop` mot egen app eller `zha.remove` kördes inom en minut). Nu klassas innehåll både när det sparas och när det körs:
- **Sparas via API** (`config/automation|script|scene/config/<id>`) klassas på kroppen med samma stegklassning som `execute_script`; **körs via appen** (`script.turn_on`, `script.<namn>`, `automation.trigger/turn_on/toggle`, `scene.*`, och omvägen `homeassistant.turn_on/toggle`) hämtas det sparade innehållet och klassas (skript som anropar skript följs högst 4 nivåer; går det inte att hämta är det oklassat). Scenens entiteter går genom måluppslaget.
- **Filskrivning** under `/config` granskas på det NYA innehållet (konservativ textgranskning av raderna som tillkommer eller ändras): skyddade tjänster ger flagga eller vägran, körbar kod, `!include`, blueprints och mallade tjänstenamn är oklassat; svaret visar vilken rad som avgjorde. Filverktygen har nu alla fyra flaggorna.
- Radioflaggan gäller bara radions lagring och nät: vanliga entitetstjänster på en Zigbee-, Z-Wave- eller Matter-lampa är vanliga. Fler vanliga ändringar: `homeassistant.restart`, helpers via WebSocket, options-flöden för icke-radioposter, `script.turn_on` på ofarligt innehåll, `notify`-tjänster som finns i Home Assistants tjänstelista (inte längre `notify.*`).
- Inställningar för en backupapp (Google Drive Backup m.fl.) kräver raderaflaggan; installation av en ny app är oklassad; etiketter på områden följs i måluppslaget; registren hämtas högst en gång per anrop.
- Rättat i dokumentationen: innehåll som skrivs eller körs genom appen klassas; automationer, skript och anpassade integrationer som redan ligger i Home Assistant klassas inte när Home Assistant kör dem av sig självt.

## 0.3.1
Kontrollgranskningen av 0.3.0 fann nya vägar förbi en lista över farliga anrop. Klassningen är nu **fail closed**:
- **Fyra klasser:** (a) vägras, (b) kräver en av de tre flaggorna, (c) känd vanlig ändring (uttrycklig lista), (d) **oklassat**: allt annat kräver den nya flaggan `bekrafta_oklassat: true`, och svaret utan den förklarar varför. Nya tjänstenamn, WebSocket-typer och Supervisor-vägar blir därmed oklassade i stället för tyst vanliga.
- Tjänsteanrop: `data`, `data_template`, `service_data` och `target` slås ihop; mål (entity_id, device_id, area_id, label_id, floor_id) slås upp mot registren (appens egna entiteter vägras, radion kräver flaggan, okänt är oklassat). Mall i anropet är oklassat, och vägras helt i domäner som kan röra appen själv. `hassio`: `addon_*` och `app_*` lika, fälten `addon` och `app`; okänd egen slug vägrar hela domänen.
- `backup/config/update`: `retention` på alla nivåer. Flöden och repairs kräver radioflaggan om handlern inte kan slås upp som icke-radio. `execute_script`: varje steg klassas, okända stegtyper är oklassade, för djup sekvens vägras. `mqtt.publish`: ämnet klassas efter sammanslagning; nytt `access.zigbee2mqtt_topics` (eget bastopic måste anges).
- Anslutningstaket gäller per grupp: otillåtna adresser kan inte längre uppta de tillåtnas platser. Filsökningen är asynkron och kontrollerar tiden per rad (tak på mönsterlängd). Kopian till `.smgd-kopior` öppnar källan med `O_NOFOLLOW` och kopierar från beskrivaren; FIFO och enhetsfiler öppnas inte; listning och läsning är kapplöpningsskyddade. `las_mall`: beskrivningen säger att tidsgränsen bara avbryter vårt anrop.
- Rättat: provet för `.storage/core.config_entries` kunde inte falla. `KALLA.json` visar `commit: null` så länge källan inte är committad (paketet är detsamma när den committas och bunten byggs om).

## 0.3.0
Åtgärder efter den oberoende granskningen 2026-11-29:
- **Flaggorna (radera/återställ backup, radions lagring) klassas efter vad anropet gör**, inte efter verktyg och sökväg: samma klassning för tjänsteanrop, WebSocket, Core- och Supervisor-vägar. Sökvägar med `%` vägras; `v2/` och `apps/` normaliseras. Radiolistan utvidgad. OBS: den här versionen byggde på en lista över farliga anrop och granskningen fann nya vägar förbi den (se 0.3.1); påståendet att klassningen var komplett höll inte.
- **Självskydd:** appen åtkomstdelen kör i kan inte stoppas, ändras eller läsas ut (vägras efter normalisering, i alla verktyg); egna inställningar (nycklarna) maskas i varje lässvar; okänd egen slug = fail closed. För breda nät i `allowed_addresses` vägras (högst /16 IPv4, /48 IPv6).
- **`las_api` har en vitlista** (en GET kunde köra webhooks). `las_konfigkontroll` heter nu `andra_konfigkontroll` (biverkningar). `las_mall` har tidsgräns.
- **Okrypterat kräver uttryckligt val:** utan TLS startar åtkomstdelen inte om inte `access.allow_plaintext` är `true`.
- Reguljära uttryck i filsökningen körs med V8:s linjära motor (kunde låsa servern). Kapplöpningsskydd för filskrivning. Anmälningar innehåller bara verktyg, mål-klass och utfall. Tak för samtidiga anslutningar och kort rubriktid. Validering före backup. Tak på förskjutning.
- Basavbilderna låsta med digest. Startpunkten stoppar tjänsterna samtidigt inom Supervisorns 10 s.

## 0.2.0
- **Åtkomstdelen** (ny, **av som standard**): en MCP-server (Node 22) som ger Claude Code åtkomst till Home Assistant. Startas av samma startpunkt som rapportdelen, som egen process. Inställningar i gruppen `access`.
- **Behörigheter vidgade för hela appen** (gäller även när åtkomstdelen är av): `hassio_role: manager`, `homeassistant_api: true`, `map` (`/config` skrivbar, `/ssl` läsbar) och port 8788. Se README.md.
- Avbilden har nu både Python och Node (Node ur `node:22-alpine`). Åtkomstdelen är ett färdigt paket (esbuild) byggt ur `smgd-infrastructure`; spår i `app/tjanster/atkomst/KALLA.json`.
- Rapportdelen skickar åtkomstdelens anmälningar (`/data/anmalningar/`) som `anmalningar`, med gränser och rensning av hemligheter.
- Rapportdelen: `report.show_integrations` (standard `false`): integrationer i fel ur Home Assistant Core.
- Startpunkten: felkod 78 (inställningarna tillåter inte start) startar inte om delen i en slinga och räknas inte som ett hälsofel.
- Översättningar (sv, en) för de nya fälten.

## 0.1.0
- Första versionen: startpunkt som kan starta flera tjänster, rapportdelen (statusrapport), delad insamling av Home Assistants Supervisor-uppgifter.
