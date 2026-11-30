# SMGD Home

En app för Home Assistant som samlar flera små delar i en och samma app. Det finns två delar:

- **Rapportdelen** (på som standard) skickar maskinens status till en övervakningssida (för SMGD: SMGD Supervisor).
- **Åtkomstdelen** (**av som standard**) är en MCP-server som låter Claude Code läsa och, efter ditt ja i Claude Code, ändra i Home Assistant.

Fler delar kan läggas bredvid utan att de andra skrivs om (se "Lägg till en tjänst").

> **Rapportdelen har appens fulla behörighet.** Även när åtkomstdelen är av (standard) kör rapportdelen i samma app med `hassio_role: manager`, Home Assistants API och skrivrätt till `/config`. En bugg i rapportdelen har alltså samma räckvidd som åtkomstdelen.
>
> **Läs "Behörigheter" innan du installerar.** Home Assistant ger behörigheter till hela appen, inte till en del av den. Appen ber därför om
> åtkomstdelens behörigheter (Home Assistants Supervisor som manager, Home Assistants API, skrivrätt till konfigurationsmappen och en port) även
> när åtkomstdelen är avstängd och bara rapportdelen används. Skilda behörigheter kräver två appar.

Home Assistant OS är låst, så den vanliga rapportören (ett systemd-program) kan inte installeras där. Den här appen gör
samma sak inifrån: den läser maskinens värden och frågar Home Assistants Supervisor (Home Assistants egen
hanterare, inte SMGD Supervisor) och skickar en rapport i samma format som rapportören på övriga maskiner.

## Vad rapporten innehåller
Processor, minne, disk (datapartitionen), upptid, versioner av Home Assistant OS, Core och Home Assistants Supervisor,
väntande uppdateringar (OS, Core, Supervisor, appar), senaste säkerhetskopia (tid och storlek), om Home Assistants
Supervisor säger att systemet inte är friskt eller ostött, och appar som ska starta av sig själva men inte gör det.
**Valfritt** (`report.show_integrations`, av som standard): integrationer i Home Assistant som inte fungerar (bara tillstånd och domän, aldrig felorsaken).
**Anmälningar:** åtkomstdelen skriver en post per ändring den gör; rapportdelen tar med dem (se "Anmälningar").

## Behörigheter (config.yaml) – och varför
**De gäller hela appen, alltid, även när `access.enabled` är `false`.**

| Rad | Varför |
|---|---|
| `hassio_api: true` | Home Assistants Supervisor. Rapportdelen anropar bara skrivskyddade `…/info`-vägar (`/os/info`, `/core/info`, `/supervisor/info`, `/resolution/info`, `/backups/info`, `/addons/<app>/info`) och ändrar inget. |
| `hassio_role: manager` | **Bara åtkomstdelen behöver den.** Med rollen kan appen hantera andra appar (starta, stoppa, uppdatera, ändra inställningar), skapa och återställa säkerhetskopior, uppdatera Core/OS/Supervisor och läsa värd, nät, loggar och hårdvara. Standardrollen räcker inte; `admin` är starkare än det som behövs. ANTAGANDE (inte provat): `manager` släpper igenom alla vägar åtkomstdelen använder; ger någon väg 403, höj till `admin`. En följd av rollen: Supervisor lämnar ut andra appars inställningar (kan innehålla lösenord) till appen. Rapportdelen läser inte dem. |
| (om `manager`) | Genom `andra_api` kan åtkomstdelen, efter ditt ja i Claude Code och **utan någon extra flagga**, bland annat **installera och avinstallera andra appar, ändra mounts och registries (en registry-inloggning kan innehålla lösenord), starta om eller stänga av värden** och uppdatera Core/OS/Supervisor. Flaggorna (nedan) gäller bara backuper och radion. Bara appen åtkomstdelen själv kör i är skyddad. |
| `homeassistant_api: true` | Home Assistant Core genom Supervisorns proxy (tillstånd, tjänster, register, mallar, konfigurationskontroll). **Ger i praktiken full styrrätt** (tjänster, lås, larm) åt den som styr åtkomstdelen. Rapportdelen använder den bara om `report.show_integrations` är `true`. |
| `map: homeassistant_config` (läs och skriv, `/config`) | Åtkomstdelens filverktyg läser och skriver i Home Assistants konfigurationsmapp, **inklusive `secrets.yaml` i klartext**. |
| `map: ssl` (bara läsning) | Certifikatet om `access.tls` slås på. |
| `ports: 8788/tcp` | Åtkomstdelens server. **Porten lyssnar bara när `access.enabled` är `true`.** Den är bara för hemnätet: öppna den aldrig mot internet (ingen portvidarebefordran i routern, ingen väg via smgd.se). |
| `init: false` | Appen startar sin egen startpunkt (`app/start.py`); Home Assistants s6-bas behövs inte. |

**Inte begärt, med avsikt:** `host_network`, `full_access`, `privileged`, `uart`, `usb`, `devices`, `docker_api`, `host_dbus`, `auth_api`, och mapparna `backup`, `share` och `media`
(säkerhetskopior hanteras genom Home Assistants Supervisor).

## Inställningar
### Gruppen `report` (rapportdelen)
| Fält | |
|---|---|
| `enabled` | På/av för rapportdelen (standard på) |
| `portal_url` | Övervakningssidans adress (`https://…`; `http` godtas inte) |
| `report_path` | Vägen på adressen. Standard `/api/supervisor/rapport` |
| `machine_name` | Maskinens namn på övervakningssidan (små bokstäver, siffror, bindestreck) |
| `machine_key` | Maskinens nyckel (lösenordsfält; visas aldrig i loggen) |
| `interval_seconds` | 30–600, standard 60 |
| `show_integrations` | Integrationer i fel i rapporten (standard `false`). Läses ur Home Assistant Core med WebSocket-kommandot `config_entries/get` genom Supervisorns proxy |

Nyckeln sparas av Home Assistant i appens inställningar och **ingår därför i Home Assistants säkerhetskopior** (kryptera dem).
En ny nyckel hämtas på övervakningssidan; skriv in den och starta om appen. Efter ett nekande (401) skickar appen inget mer
förrän nyckeln ändrats (annars spärrar övervakningssidan maskinen ett tag).

### Gruppen `access` (åtkomstdelen, **av som standard**)
| Fält | |
|---|---|
| `enabled` | **Standard `false`.** Åtkomstdelen startas inte och ingen port lyssnar förrän du sätter den till `true` och startar om appen |
| `key` | Åtkomstnyckeln, minst 32 tecken, slumpad (`openssl rand -hex 32`). Lösenordsfält; visas aldrig i loggen. Utan nyckel (eller med en kortare) **startar delen inte** |
| `allowed_addresses` | IP-adresser eller nät (`192.0.2.10`, `192.0.2.0/28`) som får ansluta. **Tom lista = alla anrop nekas.** Ett skydd mot slumpmässiga anrop, inte mot den som kan förfalska en adress på nätet. **För breda nät vägras vid start:** högst `/16` för IPv4 (65 536 adresser, ett helt privat nät) och `/48` för IPv6; `0.0.0.0/0` och `::/0` går alltså inte. Ett hemnät är `/24` eller `/64`. Lägg **aldrig** Docker-gatewayens adress här (se nedan) |
| `allow_plaintext` | **Standard `false`.** Utan `tls` startar åtkomstdelen **inte** om du inte sätter detta till `true` (felkod 78 med en rad om varför). Sätt det bara om du förstår att nyckeln och allt innehåll då går i klartext över hemnätet |
| `tls` | Kryptera med `fullchain.pem` och `privkey.pem` i `/ssl` (namn: `tls_certificate`, `tls_key`). **Utan TLS går nyckeln och allt innehåll, även hemligheter ur `secrets.yaml`, okrypterat över hemnätet** |
| `zigbee2mqtt_topics` | Lista med bastopics som räknas som radions lagring (standard `["zigbee2mqtt"]`). Har du ändrat Zigbee2MQTT:s `base_topic` måste du ange det här, annars känns det inte igen |
| `backup_required` | Standard `true`: en automatisk säkerhetskopia tas före uppdateringar, återställning och ändring av centrala filer, och ändringen görs inte om kopian misslyckas |
| `backup_window_min` | Högst en automatisk säkerhetskopia per så många minuter (standard 60) |
| `lockout_attempts`, `lockout_min`, `rate_per_min`, `notice_valid_min` | Spärr efter fel nyckel (5 fel → 15 min), hastighetsgräns (300/min och adress) och hur länge en ändring syns som anmälan (180 min) |

Porten är fast 8788 i appen; välj värdens port under **Nätverk** i appens inställningar. Servern läser också `access.port`, men fältet
finns inte i inställningsschemat med flit: ändras den inre porten når den inte längre den publicerade.
**Nyckeln ingår i Home Assistants säkerhetskopior** (kryptera dem) och hamnar, hos den som använder den, i Claudes användarkonfiguration.

**Källadressen bakom Docker i Home Assistant OS är obelagd.** Det är inte provat att Docker i HAOS visar klientens riktiga adress. Över IPv6 eller en \"hairpin\"-väg kan alla klienter se ut att komma från Docker-gatewayen (t.ex. `172.30.32.1`); då är adresslistan värdelös. Lägg aldrig gatewayens adress i listan. Kontrollera första gången med en felaktig nyckel och läs loggraden.

**Fyra klasser, fail closed.** Varje anrop genom `andra_tjanst`, `andra_api`, `andra_ws` och filverktygen hamnar i exakt en klass, och det som inte uttryckligen känns igen är den fjärde:

| Klass | Vad händer | Exempel |
|---|---|---|
| (a) **Vägras** | Anropet (eller innehållet som sparas eller körs) rör appen själv, eller kan inte garanteras göra det inte. Går aldrig igenom, ens med alla flaggor. | `hassio.app_stop` mot egen app, även inuti en sparad automation, ett sparat skript, en scen eller en rad i `automations.yaml`; `update.install` på appens egen uppdateringsentitet; ett mål som inte går att slå upp, eller en mall i målet, i en domän som kan röra appen (`update`, `switch`, `button`, `homeassistant`, `scene`, `hassio`); `hassio.addon_*`/`app_*` utan ett bokstavligt annat slug i samma steg i en fil; en kedja av skript som är för djup för att följas |
| (b) **Flagga** | `bekrafta_radera_backup`, `bekrafta_aterstall_backup` eller `bekrafta_radio` krävs. Radioflaggan gäller bara radions **lagring och nät**: radiodomänernas egna tjänster (`zha.*`, `zwave_js.*` …), register- och konfigurationsändringar för radioposter, radiotillägg, radiostickors firmware (`update.install`), radiofilerna och MQTT mot Zigbee2MQTT. Zigbee2MQTT:s egna entiteter (plattform `mqtt`, t.ex. "permit join", bridge-omstart, en Zigbee-OTA) räknas som radio för `update`, `switch`, `button`, `select` och `number` när deras `unique_id`, `entity_id` eller enhets-identifierare innehåller `zigbee2mqtt` (eller ditt eget bastopic) eller "bridge"; en lampa eller sensor via Zigbee2MQTT är fortsatt vanlig. **Obelagt:** att Zigbee2MQTT faktiskt exponerar dem så. | `backup/delete`; `hassio.restore_full`; `zha.remove`; en sparad automation som innehåller `hassio.restore_full`; inställningar för en backupapp (Google Drive Backup kan radera backuper) |
| (c) **Känd vanlig ändring** | Går igenom med enbart ägarens ja: vanliga entitetstjänster på uppslagna entiteter (**även en Zigbee-, Z-Wave- eller Matter-lampa**: att tända den är en vanlig åtgärd), omladdningar, `homeassistant.restart`, helpers, notify, start/stopp av en annan app, ändra en icke-radiointegrations inställningar, och **sparat eller körbart innehåll som själv klassas som vanligt**. | `light.turn_on` på `light.koket` eller en Zigbee-lampa; `script.turn_on` på ett skript vars sparade innehåll är ofarligt; en ofarlig rad i `automations.yaml` |
| (d) **Oklassat** | Allt annat: nya tjänstenamn, blueprints (`use_blueprint`, även med ofarlig indata; id:n i indata som pekar på appen vägras, `all` vägras och radions firmware kräver radioflaggan; gäller i alla YAML-former, även flödesstil i filer), okända nycklar i sparat innehåll, WebSocket-typer och Supervisor-vägar, `host/reboot`, `mounts`, installation av en ny app, flöden och repairs, mål som inte går att slå upp (okänd entitet, en YAML-lampa utan registerpost) i domäner som INTE kan röra appen, okända stegtyper. (Körbar kod är inte oklassad utan kräver alla tre flaggorna, se nedan.) (Kan anropet röra appen själv, eller en skyddad klass, och målet inte går att avgöra, är det aldrig oklassat: det vägras eller kräver sin flagga.) Kräver **`bekrafta_oklassat: true`**; svaret utan flaggan förklarar varför (och, för filer, vilken rad som avgjorde). | Se nedan |

**Innehåll klassas både när det sparas och när det körs.** Det som skrivs eller körs GENOM appen granskas:
- *Sparas via API* (`config/automation|script|scene/config/<id>`): kroppen går genom samma stegklassning som `execute_script` (alla nästlade steg; scenens entiteter genom måluppslaget). Innehåll som rör appen själv vägras, skyddat innehåll kräver sin flagga, mallade tjänstenamn **vägras**, okända stegtyper och okända nycklar är oklassade (och det som ligger under en okänd nyckel, i `variables`, `fields` eller i en blueprints `input` genomsöks ändå: hittas `hassio.restore*`, radiotjänster, appens egen slug eller egna entiteter ger det flagga eller vägran), rent vanligt innehåll är (c). **En blueprint (`use_blueprint`) är aldrig (c):** vi ser inte blueprintens egen logik, så den är oklassad även med ofarlig indata; indata (`input`) granskas rekursivt (åtgärdslistor går genom stegklassningen, mål genom måluppslaget, strängar genom textreglerna) och det strängaste utfallet gäller. **Varje sträng** i indata (även i listor, nästlade objekt och kommaseparerade) som är ett entitets-, enhets-, områdes-, etikett- eller våningsid i registren slås upp i strängaste läge, eftersom vi inte vet vad blueprinten gör med id:t: träffar det appen själv vägras det, träffar det radions firmware/lagring (`update.*`, radiotillägg, Zigbee2MQTT-brygga, radiostickan) krävs radioflaggan, och en enhet, ett område, en etikett eller en våning räknas efter alla sina entiteter. Ett id som ser ut som en entitet men inte finns i registret vägras om domänen kan röra appen (`update`, `switch`, `button` …), annars är det oklassat. Går registren inte att läsa vägras innehåll med `use_blueprint`. Samma sak gäller den laddade versionen när en blueprint-automation eller ett blueprint-skript körs.
- *Körs via appen* (`script.turn_on`, `script.<namn>`, `automation.trigger/turn_on/toggle`, `scene.*`, `homeassistant.turn_on/toggle` med mål i script/automation/scene): det **sparade innehållet hämtas** (id via entitetsregistrets `unique_id`) och klassas på samma sätt; skript som anropar skript följs högst 4 nivåer. Home Assistant kör den **laddade** versionen, som kan skilja sig från filen: appen hämtar den också (WebSocket-kommandona `script/config` och `automation/config` med `entity_id`) och klassar båda. **Det exakta formatet på de kommandona är läst ur Home Assistants källkod och inte provat mot en riktig instans.** Går den laddade versionen eller innehållet inte att hämta är det oklassat på översta nivån. En kedja djupare än 4 nivåer, en slinga som inte går att följa eller innehåll som inte går att hämta inne i en kedja **vägras**, med besked om att köra det innersta skriptet direkt.
- *Filskrivning* under `/config` (från 0.4.0): filen **tolkas med en riktig YAML-tolk** (paketet `yaml`, inställt att ge samma träd som Home Assistants PyYAML, YAML 1.1: `yes`/`no`/`on`/`off` som bool, `<<`-sammanslagning, oktala tal; se nedan) och det **tolkade trädet** klassas med EXAKT samma funktioner som ett direkt anrop (`execute_script`/`call_service`): varje steg, målen mot registren, mallregeln, självskyddet och flaggorna. Ingen egen filtolkning av vad ett steg betyder; därför ger samma anrop **samma klass** via API, sparat innehåll och fil, i alla YAML-former (provas för 216 anrop i 13 former: API, sparad automation och skript, blockstil, flödesstil, kompakt JSON, hela dokumentet som en JSON-rad, ankare+alias, `<<`-nyckel, `!include`, paket, okänd fil). Bara det som är nytt eller ändrat jämfört med filen som finns granskas (ett steg som ändrats granskas i sin helhet). Allt som inte går att tolka vägras med ett begripligt fel: syntaxfel, tabbtecken, dubblettnycklar (vi gissar inte vilken som vinner), sammansatta nycklar, okänd tagg (en tagg är aldrig "bara en sträng"), alias utan ankare, alias-bomber och orimlig storlek eller djup. **En `.yaml`/`.yml`-fil (och JSON under `.storage/`) som inte går att tolka skrivs alltså inte.** `!secret`, `!env_var` och `!input` går inte att avgöra och behandlas som en mall i fältet där de står (i ett mål, en tjänst, en app eller en åtgärdslista vägras de i ett steg som kan röra appen; under ofarliga nycklar som `message` går de). `!include`, `!include_dir_list`, `!include_dir_named`, `!include_dir_merge_list` och `!include_dir_merge_named` **läses och klassas** (inom config-katalogen, högst 4 nivåer och 50 filer och 2 MB; utanför roten eller över taket vägras), så att ett ofarligt skal inte kan dra in en farlig fil; ett include som redan fanns i filen granskas inte på nytt. En skrivning till en fil som dras in av en annan klassas som det den är (en lista av steg, ett skript, en automation: allt klassas generiskt i varje roll den kan ha). **Var åtgärder hittas:** automationer (`action`/`actions`), skript (`sequence`), scener (`entities`: samma regel som `scene.apply`), blueprint-användning (`use_blueprint` + `input`) och blueprint-definitioner (alltid oklassade), template-entiteters åtgärdsblock (`turn_on`, `turn_off`, `press`, `set_value` …), `intent_script`, universal `media_player` (`commands`), instrumentpaneler (`tap_action`/`hold_action` med `call-service`/`perform-action` klassas som ett sparat skript: ägaren trycker på knappen i tron att den är ofarlig; `toggle`, `more-info`, `navigate` m.fl. är ofarliga), `homeassistant: packages:` (rekursivt) och `packages/`. Bedömda som vanliga konfigändringar (c) eftersom de inte kör åtgärder: `alert` (notifierare och data), `timer`, `schedule`, `input_*`, `group`, `alexa` och `google_assistant` (de exponerar entiteter men kör inget själva) samt `conversation` utan `intent_script`. En okänd integration eller ett okänt paket genomsöks generiskt: allt som ser ut som ett tjänsteanrop klassas som ett steg (nycklarna `action`, `service`, `perform_action`, `sequence`, `choose`, `parallel`, `event` …); hittas inget är det en vanlig konfigändring (c). Mallregeln: i ett steg som kan röra appen vägras varje mall utom under en uttryckligen ofarlig nyckel (`message`, `title`, `name`, `description`, `alias`, `brightness`, `transition`, `value_template`, `response_variable`, `metadata` m.fl.; listan är `OFARLIGA_MALLNYCKLAR` i koden): alltså vägras en mall i ett mål-, tjänste- eller appfält, en mall som **hela värdet** för `data`, `data_template`, `service_data` eller `target`, en mall i en okänd eller nästlad nyckel i `data`, och en mall som steget självt eller som värde för `sequence`/`then`/`else`/`default`/`actions`/`choose`/`repeat`/`parallel`; en mall i ett steg som skickar en händelse (`event`, `event_data`) är oklassad. **Körbar kod** (`shell_command`, `python_script`, `pyscript`, `rest_command`, `command_line` och plattformar som kör kommandon, `custom_components/`, `python_scripts/`, `pyscript/`, `appdaemon/`, Node-RED-flöden, `.py`/`.sh`/`.js`-filer samt att anropa `shell_command.*`, `python_script.*`, `pyscript.*`, `rest_command.*` via API, fil eller sparat innehåll) **kan inte granskas och kan därför också gå förbi självskyddet** (stoppa appen via Supervisorn, återställa en backup, röra radion). Det är den enda uttalade vägen där det gäller. Därför krävs **alla tre flaggorna** (`bekrafta_radera_backup`, `bekrafta_aterstall_backup`, `bekrafta_radio`) tillsammans, inte bara `bekrafta_oklassat`, och felsvaret säger det rakt ut. Regeln sitter på ett ställe (`KODREGEL` i `regler.mjs`) och kan ändras till "vägras helt". **Textnätet som finns kvar** efter trädklassningen gäller bara säkerhetsfynd som inte kan ge falsk vägran av formen: appens egen slug och egna entiteter som sträng, Zigbee2MQTT-ämnen som sträng, och ett helt tjänstenamn som sträng utanför ett steg (`hassio.restore_*`, `hassio.addon_*`/`app_*`, radiodomäner; t.ex. i `variables` eller blueprint-indata). Radreglerna (mall på en rad, `use_blueprint` på en rad, YAML-escape, `!include` på en rad, ord som `shell_command` i text) är borttagna: trädet avgör. **Kan fortfarande ge falsk vägran:** en mall i en nyckel som inte står på listan i ett steg som kan röra appen, ett mål som saknas i registren (till exempel en YAML-definierad entitet) i ett steg med `update`, `switch`, `button`, `homeassistant`, `scene` eller `hassio`, en blueprint med `!input` som åtgärd eller tjänstenamn, en fil med ett tabbtecken, en blockskalär (`|`/`>`) som slutar filen utan radbrytning, `all` i blueprint-indata, ett orelaterat ord i en blueprints indata som råkar vara ett id som hör till appen. **Gränser som bara riktig Home Assistant kan bekräfta:** att YAML-tolkningen är identisk med Home Assistants i alla hörn (provat mot PyYAML 6.0.3 med 489 dokument, se nedan), vilka nycklar som en viss integration läser, och det Home Assistant kör av sig självt (tidsutlösta automationer, webhooks, händelser) som aldrig går genom appen. **Differentialprovet mot PyYAML** (`prov/yaml-diff.mjs`, körs av `kor.sh` när python3 med PyYAML finns) jämför trädet för en korpus av knepiga dokument (komplexa nycklar, `!!str`-taggar, dubblettnycklar, CRLF, BOM, tabbar, flerradigt flöde med kommentarer, block-skalärer, `yes`/`no`/`on`/`off`, oktalt, tidsstämplar, `~`/`null`, Unicode, ankare, `<<`, alias-bomber och 400 slumpade): samma träd eller en vägran, aldrig ett annat träd.
- `andra_ladda_om` och `andra_core_starta_om` förblir vanliga: det farliga fångas när innehållet skrivs.

Två exempel på (d). Utan flagga: `andra_tjanst { domain: "light", tjanst: "fizzbuzz", data: { entity_id: "light.koket" } }` svarar *"Vägrade: anropet kunde inte klassas säkert: light.fizzbuzz: tjänsten finns inte på listan över kända vanliga tjänster … kräver bekrafta_oklassat: true"* och inget skickas. Med flagga: `andra_api { tjanst: "supervisor", metod: "POST", sokvag: "host/reboot", bekrafta_oklassat: true }` startar om värden. Flaggan syns i anropet som du godkänner i Claude Code.
Målet slås upp (`entity_id`, `device_id`, `area_id`, `label_id`, även etiketter på områden, `floor_id`; i `data`, `data_template` och `target`, ihopslagna som Home Assistant gör) mot registren. Ett eget bastopic för Zigbee2MQTT känns **inte** igen om du inte anger det i `zigbee2mqtt_topics`. En app som installeras ur ett butiksförråd kan begära rollen admin: installation av en ny app är därför alltid oklassad och ska läsas noga. Att en app tyder på backup avgörs av slug och namn; listan kan aldrig vara fullständig.

**Vad som gäller exakt:** innehåll som skrivs eller körs GENOM appen klassas. **Automationer, skript och anpassade integrationer som du själv redan har lagt in** klassas när de körs via appen men **inte när Home Assistant kör dem av sig självt** (en tidsutlöst automation, en webhook, en händelse). Flaggorna gör avsikten synlig i det du godkänner; de hindrar inte det som redan ligger i Home Assistant, och **de ersätter inte att du läser det du godkänner**, särskilt när anropet skriver filer eller sparar en automation. Ditt ja i Claude Code är den verkliga spärren.
Genom appens egna verktyg vägras: att stoppa, starta om, uppdatera, avinstallera eller ändra den app åtkomstdelen själv kör i, att ändra dess entiteter, och att läsa ut dess inställningar (nycklarna maskas i varje svar). Det är en spärr i appens verktyg, inget annat: den som har appens rätt i Home Assistant på annat sätt, eller ett innehåll som granskningen inte ser, kan gå förbi den. `las_api` läser bara en vitlista av vägar, och konfigurationskontrollen är ett `andra_`-verktyg (`andra_konfigkontroll`) eftersom Home Assistant kan installera paket när den körs.

Hur åtkomstdelen kopplas in i Claude Code, vilka verktyg den har (`las_*` läser, `andra_*` ändrar efter ditt ja i Claude Code) och dess skydd beskrivs i dess egen README i det privata
`smgd-infrastructure` (`nuc/home/atkomst/README.md`). Servernamnet i Claude Code är `smgd-home`.

### Anmälningar
Åtkomstdelen skriver en liten fil per ändring i `/data/anmalningar/` (`atkomst-<tid>-<slump>.json`: `{"niva","text","giltig_min"}`; lyckad ändring = `info`, nekad eller misslyckad = `varning`, aldrig `fel`).
Rapportdelen läser katalogen och skickar dem som `anmalningar` i rapporten, så att det syns på övervakningssidan vad Claude gjort. Gränser och skydd: högst 15 filer per rapport
(de nyaste), högst 4 kB, bara vanliga filer som ägs av appens egen användare och inte är skrivbara för andra, symlänkar följs aldrig, filer äldre än `giltig_min` hoppas över (rapportdelen raderar
inget), `fel` blir `varning`, texten kapas till 500 tecken och **rensas från hemligheter** (de kända nycklarna, `Bearer …`, rapportnyckelns form och långa nyckelliknande strängar ersätts med `[dolt]`).
Trasiga eller otillåtna filer blir en enda sammanfattande varning utan filinnehåll.

## Om åtkomstdelen går sönder
Varje del är en egen process under samma startpunkt. Kraschar åtkomstdelen startas den om efter en växande väntetid (5, 10, 20 … högst 60 s) och rapportdelen märker inget. Avslutar den med felkod 78 (inställningarna
tillåter inte start: avstängd, ingen eller för kort nyckel) startas den inte om i en slinga; loggen säger varför och den ligger stilla tills du ändrar inställningarna och startar om appen. Hälsokontrollen
räknar det inte som ett fel.

## Lägg till en tjänst (en tredje del)
1. Skapa `app/tjanster/<namn>/` med dina filer och en `tjanst.json`:
   ```json
   {"namn": "atkomst", "alternativ": "access", "kommando": ["node", "/app/tjanster/atkomst/atkomst.mjs"]}
   ```
   `alternativ` är gruppen i inställningarna; tjänsten startas bara om `<grupp>.enabled` är `true`. Kommandot kan vara Python eller Node (avbilden har båda).
2. Lägg gruppen i `config.yaml` under både `options:` och `schema:` (som `report:` och `access:`), med `enabled: bool`.
3. Behöver tjänsten fler behörigheter: lägg raderna i `config.yaml` och motivera dem här. De gäller hela appen.
4. Python-tjänster får `app/delat/` på `PYTHONPATH`: `import ha_insamling` (Home Assistant-insamlingen: `SupervisorKlient`, `samla()`) och
   `import smgd_rapport_karna` (rapportörens funktioner) fungerar direkt. Skriv hälsotecken genom att röra filen
   `$SMGD_HOME_HALSA/<namn>` minst var tionde minut (hälsokontrollen kräver det).
5. Lägg aldrig en hemlighet i miljön eller på kommandoraden: tjänsten läser sin egen grupp ur `/data/options.json`. Avsluta med felkod 78 när inställningarna inte tillåter start.
6. Höj `version` i `config.yaml`. `start.py` startar tjänsten som en egen process, startar om den om den dör (5–60 s väntetid) och stoppar den
   när appen stoppas.

## Delad kod: kopior, källan finns i ett annat repo
Källan till sanningen är det privata `smgd-infrastructure`; ett publikt repo kan inte hämta från ett privat vid bygget, och Home Assistant bygger avbilden ur den här mappen. Därför finns kopior, och **de ändras aldrig här**:

| Fil här | Källa i `smgd-infrastructure` | Spår |
|---|---|---|
| `app/delat/smgd_rapport_karna.py` | `nuc/rapport/smgd-rapport.py` (rapportörens kärna) | `app/delat/KALLA.json`: sökväg, commit, SHA256 |
| `app/delat/ha_insamling.py` | `nuc/home/smgd-home/kalla/ha_insamling.py` | samma |
| `app/tjanster/atkomst/atkomst.mjs` | `nuc/home/atkomst` (`src/`, `package.json`, `package-lock.json`, `bygg.sh`) | `app/tjanster/atkomst/KALLA.json`: sökväg, commit (eller `null` om källan inte var committad), SHA256 för paketet **och** för källan det byggdes ur, versionerna av esbuild, MCP-SDK och zod |

`nuc/home/smgd-home/synka.sh --kontrollera` visar att allt är aktuellt (`--bygg-om` bygger dessutom åtkomstpaketet på nytt och kräver att det är byte för byte lika), `--kor` uppdaterar (`--del atkomst` bara åtkomstpaketet).

### Hur Node-koden kommer in: en färdig fil (esbuild), inte `npm ci` i Dockerfile
Åtkomstdelen är **ett färdigt paket** (`atkomst.mjs`, ES-modul, ca 1,5 MB med MCP-SDK och zod) på samma sätt som `smgd_bridge/bridge.mjs`. Skälen:
- Home Assistant bygger avbilden på användarens maskin. Ett bygge som kör `npm ci` beror på npm-registret och på att TLS fungerar där bygget körs (i den miljö där appen provades bryts TLS inifrån `docker build` av en proxy, och bygget faller utan ett extra CA-paket som Home Assistant inte kan skicka). Med ett färdigt paket hämtar bygget bara två avbilder från Docker Hub.
- Det som provades är det som körs: paketet är byte för byte lika vid varje ombygge (provat), och det publika repot har exakt den fil som `synka.sh` har byggt ur de låsta versionerna (`package-lock.json`, esbuild 0.25.12).
- Nackdelen är en stor genererad fil i Git; den är spårad (`KALLA.json`) och kontrolleras av `synka.sh --kontrollera --bygg-om`.

## Bygge
Home Assistant bygger avbilden själv (inget `image:` i `config.yaml`) ur `Dockerfile`: Python 3.13 på Alpine (Docker Hub, bara standardbiblioteket) och Node 22 kopierad ur `node:22-alpine` (samma Alpine-version, så att musl och `libstdc++` passar).
Inget `apk`, inget `npm` och inga andra nedladdningar vid bygget. Appen öppnar ingen port om inte `access.enabled` är `true`.

## Vad som är provat
Provat i Docker mot låtsasversioner av Home Assistants Supervisor och Core (skrivna efter dokumentationen) och en låtsasportal; rapporterna är också prövade mot den riktiga portalens schema. **Inte provat:** en riktig Home Assistant eller Supervisor,
Home Assistants egen byggkedja, att `hassio_role: manager` räcker, att källadressen bevaras av Dockers portar i Home Assistant OS (annars är `allowed_addresses` värdelös: se åtkomstdelens README §9), proxyvägen `ws://supervisor/core/websocket` för
`show_integrations`, och Claude Code som klient.
