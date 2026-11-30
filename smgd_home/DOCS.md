# SMGD Home – dokumentation

Appen har två delar: **rapportdelen** (på som standard) och **åtkomstdelen** (av som standard).

## Säkerhet och behörigheter – läs först
Home Assistant ger behörigheter till **hela appen**. SMGD Home ber därför om åtkomstdelens behörigheter hela tiden, även om du aldrig slår på åtkomstdelen:

- **Home Assistants Supervisor som manager** (`hassio_role: manager`): kan hantera appar, säkerhetskopior, uppdateringar, loggar, värd och nät.
- **Home Assistants API** (`homeassistant_api`): full styrrätt över tjänster, lås och larm.
- **Skrivrätt till konfigurationsmappen** (`/config`), inklusive `secrets.yaml` i klartext, och läsrätt till `/ssl`.
- **Port 8788** (bara när åtkomstdelen är på).

**När åtkomstdelen är avstängd** (standard) gör appen bara det rapportdelen gör: läser skrivskyddade `…/info`-vägar hos Home Assistants Supervisor och skickar rapporten. Ingen port lyssnar,
och inget hos Home Assistant Core anropas (om du inte slår på `report.show_integrations`).

**När åtkomstdelen är på** kan den som har åtkomstnyckeln, från en tillåten adress, läsa i princip allt i Home Assistant (även hemligheter) och, efter ditt ja i Claude Code, ändra det: filer, tjänster, appar,
säkerhetskopior och uppdateringar. Tänk på:

- **Porten är bara för hemnätet.** Öppna den aldrig mot internet (ingen portvidarebefordran i routern).
- **Utan TLS startar åtkomstdelen inte** (om du inte uttryckligen sätter `access.allow_plaintext: true`). TLS betyder att anslutningen krypteras så att ingen på hemnätet kan läsa nyckeln eller innehållet (även hemligheter ur `secrets.yaml`). Du behöver två filer i `/ssl`: `fullchain.pem` (certifikatet) och `privkey.pem` (nyckeln). Enklast: installera Home Assistants app **Let's Encrypt** (kräver ett eget domännamn); den lägger filerna i `/ssl`. Utan domän: skapa ett eget certifikat med `openssl req -x509 -newkey rsa:2048 -nodes -days 365 -subj "/CN=<namn>" -addext "subjectAltName=DNS:<namn>" -keyout privkey.pem -out fullchain.pem`, lägg filerna i `/ssl` och låt datorn där Claude Code körs lita på `fullchain.pem` (`NODE_EXTRA_CA_CERTS=/sökväg/fullchain.pem`). Namnet i certifikatet måste vara det namn Claude Code ansluter till. Slå sedan på `access.tls`. Sätt `allow_plaintext` på bara om du förstår att nyckeln då går i klartext.
- **Adresslistan** (`access.allowed_addresses`) är ett skydd mot slumpmässiga anrop. Den skyddar inte mot den som kan förfalska en adress på nätet. Tom lista nekar allt. För breda nät (`0.0.0.0/0`, större än `/16` för IPv4 eller `/48` för IPv6) vägras vid start. **Obelagt:** att Docker i Home Assistant OS visar klientens riktiga adress. Över IPv6 eller en hairpin-väg kan alla klienter se ut att komma från Docker-gatewayen (t.ex. `172.30.32.1`). Lägg aldrig gatewayens adress i listan: då släpps alla in. Kontrollera med en felaktig nyckel och läs loggraden `…från otillåten adress <adress>`.
- **Nyckeln** (`access.key`) ligger i appens inställningar och **ingår i Home Assistants säkerhetskopior**: kryptera dem. Hos den som ansluter hamnar nyckeln i Claudes användarkonfiguration.
- **Rapportdelen har appens fulla behörighet även när åtkomstdelen är av.** En bugg i rapportdelen når lika långt som åtkomstdelen.
- **Rollen manager kan mer än flaggorna täcker.** Efter ditt ja kan `andra_api` utan någon extra flagga bland annat installera och avinstallera andra appar, ändra mounts och registries och starta om eller stänga av värden. Flaggorna gäller bara backuper och radion.
- **Fyra klasser, fail closed.** Varje ändring Claude gör hamnar i en av: (a) vägras (rör appen själv, eller kan inte garanteras göra det inte), (b) kräver en flagga i anropet (radera backup, återställa backup, radions lagring och nät), (c) känd vanlig ändring (t.ex. tända en lampa, även en Zigbee-lampa, ladda om automationer, köra ett ofarligt skript), eller (d) **oklassat**: allt annat som inte uttryckligen känns igen (nya tjänstenamn, `host/reboot`, okända mål i vanliga domäner, installation av en ny app, körbar kod …). Oklassat kräver flaggan `bekrafta_oklassat: true`, och svaret förklarar varför. Kan anropet röra appen själv och målet inte går att avgöra vägras det i stället. Flaggan syns i anropet du godkänner. Exempel: `light.fizzbuzz` (ett påhittat tjänstenamn) nekas utan flaggan; `host/reboot` med `bekrafta_oklassat: true` startar om värden.
- **Innehåll klassas både när det sparas och när det körs, men bara när det går genom appen.** En automation, ett skript eller en scen som Claude sparar, och en rad som Claude skriver i `automations.yaml`, `scripts.yaml`, `packages/` m.fl., granskas (skyddade tjänster ger flagga eller vägran; mallade tjänstenamn **vägras**, liksom en mall som hela värdet för `data` eller `target` och en mall i ett steg som kan röra appen utom under ofarliga nycklar som `message` och `title`; okända nycklar och blueprints är oklassade, och blueprints är aldrig en vanlig ändring: deras indata granskas, men blueprintens egen logik syns inte; **körbar kod** kräver alla tre flaggorna, se nedan). Ett skript Claude startar via appen granskas på det sparade innehållet. **Automationer, skript och anpassade integrationer som du själv redan har lagt in klassas inte när Home Assistant kör dem av sig självt** (tidsutlösta automationer, webhooks, händelser). **Filer tolkas med en riktig YAML-tolk (samma tolkning som Home Assistants) och det tolkade trädet klassas med samma funktioner som API-anropen, så att samma anrop ger samma klass i alla former; en fil som inte går att tolka skrivs inte. `!include*` läses och klassas.** Bara det som är nytt eller ändrat jämfört med filen som finns granskas. Skript som körs granskas både i filen och i den laddade versionen (kommandona `script/config` och `automation/config` är lästa ur Home Assistants källa och **inte provade mot en riktig instans**). Flaggorna gör avsikten synlig i det du godkänner; de hindrar inte det som redan ligger i Home Assistant, och **de ersätter inte att du läser det du godkänner**, särskilt när anropet skriver filer eller sparar en automation. Zigbee2MQTT:s egna entiteter (plattform `mqtt`, namn med `zigbee2mqtt` eller bridge) räknas som radio; att Zigbee2MQTT exponerar dem så är obelagt. Ett eget bastopic för Zigbee2MQTT känns inte igen om du inte anger det i `zigbee2mqtt_topics`. En app som installeras ur ett butiksförråd kan begära rollen admin: installation av en ny app är därför alltid oklassad, och du ska läsa dess behörigheter noga. En blueprint som pekar på en strömbrytare, knapp eller uppdatering som saknar eget id i Home Assistants register (till exempel en YAML-definierad) går inte att använda genom appen; det följer av självskyddet, och även `all` som indata vägras. Blueprints som tar en Zigbee-enhet som indata (till exempel för fjärrkontroller) kräver radioflaggan, eftersom enheten också har en firmware-uppdatering. **Körbar kod kan inte granskas och kan därför också gå förbi självskyddet** (stoppa appen via Supervisorn, återställa en backup, röra radion): `shell_command`, `python_script`, `pyscript`, `rest_command`, `command_line`, `custom_components/`, `appdaemon/`, skriptfiler och att anropa dem kräver därför **alla tre flaggorna** (`bekrafta_radera_backup`, `bekrafta_aterstall_backup`, `bekrafta_radio`) tillsammans. Det är den enda uttalade vägen där det gäller; ägaren kan välja att den i stället ska vägras helt. Apper som verkar vara backupappar (slug eller namn; listan kan inte vara fullständig) kräver raderaflaggan för sina inställningar.
- **Appens egna verktyg vägrar att stoppa, ändra, uppdatera eller läsa ut inställningarna för appen åtkomstdelen själv kör i.** Det är en spärr i verktygen, inte ett fullständigt skydd mot någon som når Home Assistant på annat sätt.
- **Ditt ja i Claude Code är den enda spärren för vanliga ändringar.** Tillåter du ett ändringsverktyg "för sessionen" frågar Claude Code inte mer. Tre saker kräver ändå en uttrycklig flagga i själva anropet:
  radera en säkerhetskopia, återställa från en säkerhetskopia och ändra radions lagring (Zigbee, Z-Wave, Thread).
- En ändring av `configuration.yaml` kan göra att Home Assistant inte startar. En kopia av den gamla filen och en säkerhetskopia tas, men återställningen görs för hand.

## Komma igång (rapportdelen)
1. Lägg till maskinen på övervakningssidan (för SMGD: SMGD Supervisor → Lägg till maskin). Nyckeln visas en gång.
2. I appens inställningar, gruppen **Statusrapport**: fyll i adressen (`portal_url`), maskinens namn och nyckeln. Låt `report_path` vara som den är.
3. Spara och starta appen. Loggen säger "rapportdelen startad". Efter någon minut slutar maskinen vara tyst på övervakningssidan.
4. Vill du se integrationer i fel på övervakningssidan: slå på **Visa integrationer i fel**.

## Komma igång (åtkomstdelen)
1. Skapa en nyckel (`openssl rand -hex 32`) och skriv den i gruppen **Åtkomst för Claude Code**, fältet nyckel.
2. Ange **Tillåtna adresser** (t.ex. maskinen där Claude Code körs). Tom lista nekar allt.
3. Slå på **På** och starta om appen. Loggen säger "SMGD Home åtkomst … lyssnar på port 8788". Saknas nyckeln eller är den för kort säger loggen "KAN INTE STARTA" och delen ligger stilla.
4. Koppla in Claude Code enligt åtkomstdelens README (`nuc/home/atkomst/README.md` i det privata `smgd-infrastructure`; servernamnet är `smgd-home`, adressen `http://<ha-adress>:8788/mcp`).
5. Det som Claude ändrar syns som anmälningar i rapporten (inga värden, bara vad som gjordes).

## Loggen
| Rad | Betyder |
|---|---|
| `tjänsten atkomst är avstängd (inställningen access.enabled)` | Åtkomstdelen är av (standard). Ingen port lyssnar. |
| `KAN INTE STARTA: access.key saknas eller är kortare än 32 tecken …` | Påslagen men utan giltig nyckel. Delen startas inte och inte om i en slinga; ändra och starta om appen. |
| `VARNING: access.allowed_addresses är tom …` | Servern lyssnar men nekar alla anrop tills du anger adresser. |
| `tjänsten atkomst avslutades (felkod …); startas om om N s` | Åtkomstdelen kraschade; den startas om. Rapportdelen påverkas inte. |
| `fyll i report.portal_url, …` | Något av de tre fälten saknas. Inget skickas. |
| `portalen nekade nyckeln (401)` | Fel eller indragen nyckel. Hämta en ny, skriv in den och starta om. Inget skickas förrän nyckeln ändrats. |
| `portalen nåddes inte` | Övervakningssidan är nere eller nätet saknas. Appen försöker igen nästa intervall utan kö. |
| `portalen ignorerade fält` | Appen och sidan har olika schemaversioner. Rapporten togs ändå emot. |

Nycklarna skrivs aldrig i loggen. Mer om behörigheter och hur man lägger till fler delar: README.md.
