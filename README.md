# V75/V85: modell, system och spelfil

Hämtar ATG-data, tränar en egen modell på historiken, bygger ett V75/V85-system mot din budget och
skriver en spelfil (XML) som du laddar upp hos ATG. Textsignaler (SearXNG + din Qwen på Aros,
eller Claude) är valfria.

```
ATG-data ──> SQLite ──> ML-modell (LightGBM, lokalt) ──> vinstchans per häst
                                                              │
SearXNG/Claude ──> Aros Qwen 35B ──> textsignaler ─(valfritt)───┤
                                                              ▼
                                         system mot budget (värde mot streck)
                                                              ▼
                                         spelfil .xml  +  system .txt
```

## 0. LXC på Aros (rekommenderat)

På Proxmox-värden (Aros), i skalet:
```bash
pveam update
pveam available --section system | grep debian-13       # notera exakt namn
pveam download local debian-13-standard_<VERSION>_amd64.tar.zst
pct create 110 local:vztmpl/debian-13-standard_<VERSION>_amd64.tar.zst \
  --hostname v85 --cores 4 --memory 4096 --swap 512 --rootfs local-lvm:16 \
  --net0 name=eth0,bridge=vmbr0,ip=dhcp --unprivileged 1 --features nesting=1 \
  --onboot 1 --timezone Europe/Stockholm
pct start 110
pct enter 110
```
(Välj ett ledigt id i stället för 110. `pct enter` kräver inget lösenord. Samma sak går att göra i Proxmox webb: Create CT.)

I containern:
```bash
apt update && apt install -y python3-venv libgomp1 unzip
# kopiera v85.zip till /opt (t.ex. från Macen: scp v85.zip root@<lxc-ip>:/opt/)
cd /opt && unzip v85.zip && cd /opt/v85
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
cp .env.example .env && nano .env && chmod 600 .env
# flytta din databas från Macen så slipper du köra backfill igen (från Macen):
#   scp -r ~/v85/data root@<lxc-ip>:/opt/v85/
cp v85-webb.service /etc/systemd/system/ && systemctl enable --now v85-webb
(crontab -l 2>/dev/null; echo '*/15 * * * * cd /opt/v85 && .venv/bin/python v85.py auto >> data/auto.log 2>&1') | crontab -
```
Öppna **http://<lxc-ip>:8501** i webbläsaren (`hostname -I` visar ip:t).

## Webbgränssnitt

Allt i README går att göra från webben:

| Flik | Innehåll |
|---|---|
| Översikt | status, nästa V85 med nedräkning, senaste från auto |
| Kör | knappar för backfill, historik, uppdatera, träna, backtest, info, signaler, spela, snapshot |
| Jobb | pågående och färdiga körningar med logg i realtid, stoppknapp |
| Backtest | välj en körning: tabell per strategi och speltyp, netto över tid som graf |
| Spelfiler | ladda ner XML till ATG och txt, se systemet |
| Inställningar | redigera config.toml (kontrolleras innan den sparas) |

Jobben körs i bakgrunden och fortsätter även om du stänger sidan. Ingen inloggning,
så använd den bara på ditt eget nät. Lokalt på Macen: `.venv/bin/streamlit run webb.py`.

## 1. Installera (en gång)

Kräver Python 3.11+ och en maskin som når ATG och Aros, t.ex. en LXC på Aros (Debian 13).

```bash
apt install -y python3-venv libgomp1
mkdir -p /opt/v85 && cd /opt/v85          # packa upp filerna här
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env                       # lägg in ANTHROPIC_API_KEY (bara för textsignaler)
alias v85="/opt/v85/.venv/bin/python /opt/v85/v85.py"
```

## 2. Samla historik (en gång, ca 1 timme)

```bash
v85 backfill --fran 2020-01-01
```
Hämtar alla V85, V75, V86 och GS75 sedan 2020, ca 1 anrop per sekund. Kan avbrytas och
startas om, och fortsätter då där den slutade. `v85 status` visar vad som finns.

## 2b. Hämta hästarnas historik (en gång, ca 4–10 timmar)

```bash
v85 historik
```
Ett anrop per häst ger hela karriären: placering, odds, km-tid, galopp, bana, kusk och
startmetod i varje tidigare lopp. Det blir formindata som form senaste 5, galoppbenägenhet,
dagar sedan senaste start, bästa km-tid senaste året och resultat på samma bana/med samma kusk.
Bara lopp FÖRE varje start används, så backtesten blir ärlig.

- Tiden beror på antalet hästar (ett anrop per sekund). Avbryt med Ctrl+C och kör igen för att fortsätta.
- Snabbare: `v85 historik --fran 2020-01-01` tar bara hästar som startat sedan 2020.
- Efteråt sköter `uppdatera` och `spela` historiken själva, bara för hästar som sprungit sedan sist.

## 3. Träna modellen

```bash
v85 traena
```
Tar under en minut. Visar vilka indata som betyder mest. Modellen sparas i `data/modell/`.

Träningen skattar också **Benter-vikter** (syns i `v85 status`): hur mycket modellen, vinnaroddsen
och strecken väger när de kombineras, skattat på de senaste ~15 % av datan som modellen inte
tränats på. Hög modellvikt = modellen tillför något utöver marknaden. Negativ streckvikt = folket
överstreckar favoriterna.

## 4. Simulera tidigare omgångar

```bash
v85 backtest --fran 2022-01-01 --budget 300
```
Varje månad tränas en modell bara på data före månaden. Sedan spelas månadens V85/V75-omgångar
med din budget och rättas mot verkligt facit och verklig utdelning (ATG:s verkliga potter, så
olika poolregler över tid blir rätt automatiskt). Strategier:

| Strategi | Vinstchans | Systemet byggs för |
|---|---|---|
| `modell_traff` | modellen | flest rätt |
| `benter_traff` | modell + odds + streck (Benter) | flest rätt |
| `benter_ev` | Benter | störst förväntad utdelning över alla vinstnivåer (experimentell) |
| `odds_ev` | vinnaroddsen | **nolltest**: ska ge högst ca 65 % på sikt. Klart mer = fel eller tur |
| `streck` | strecken | flest rätt (som folket, referens) |

Detta ska du titta på:
- **Återbet.** = utdelning / insats. Över 100 % = vinst.
- **90 %-intervall**: där återbetalningen hamnar om omgångarna dras om 2 000 gånger. Bara om
  **hela intervallet ligger över 100 %** är vinsten trolig. Går det över 100 % vet du inte.
- **P(>100 %)** och **P(>streck)**: andel av omdragningarna där strategin går plus resp. slår folket.
- **Utfall/förv**: verkligt utfall delat med vad strategin själv trodde. Under 1 = den överskattar sig.
- **Log loss**: Modell och Benter ska vara lägre än vinnaroddsen, annars tillför de inget.
- Per år: är det jämnt, eller en enda storvinst?

Detaljer per omgång hamnar i `utdata/backtest_*.csv`. Snabbare variant: `--omtraning kvartal`.

## 5. Spela en omgång

```bash
v85 info                    # nästa V75/V85: streck, odds, modellens chans
v85 signaler                # valfritt: textsignaler (lokalt gratis, eller Claude ca $1-2)
v85 spela --budget 300      # bygger system + filer
```
`spela` tar närmast kommande omgång av V75 och V85 (`spel.speltyper`). **V85 pausas och V75
kommer tillbaka lördag 28 november 2026** (60 öre/rad, 7/6/5 rätt = 40/20/40 %, jackpot om någon
pool ger under 15 kr). Regler per spelform och datum finns i `spelformer.py`.

Du får två filer i `utdata/`:
- `v75_2026-11-28_xxxx.xml` (eller `v85_...`): spelfilen (xxxx = checksumma, ändra inte filen)
- `V75_..._system.txt`: systemet i klartext med **Exportrad** (t.ex. `1: 4 | 2: 1,3,7 | ...`),
  modellens chans per vinstnivå, förväntad utdelning och en tabell per avdelning

Vid jackpot: `v85 spela --jackpot 5000000` lägger den överförda jackpoten på toppotten (påverkar
EV-strategin och "förväntad utdelning"). Jackpotens storlek ser du på atg.se.

Ladda upp: **atg.se/spel/reducerat → Filinlämning →** välj xml-filen. ATG kontrollerar filen
och visar systemet innan du betalar. Med `skriv_radfil = true` i config får du även alla rader
som txt (`4,1,2,6,1,3,4,1` per rad).

**Första gången:** testa med en liten budget (`--budget 20`). Filformatet kommer från ett öppet
projekt, inte från officiell ATG-dokumentation. Testa V75-filen särskilt inför 28/11.

Tips: peka `utdata` i config på en mapp på NAS:en, så når du filen från mobilen.

## 6. Automatiskt

```bash
crontab -e
*/15 * * * * cd /opt/v85 && .venv/bin/python v85.py auto >> data/auto.log 2>&1
```
`auto` gör rätt sak vid rätt tid och klarar även söndags-V85 och ändrade starttider:

| När | Vad |
|---|---|
| varje natt kl 04 | hämtar resultat, rättar dina spel, tränar om varje vecka |
| 72 h före start | sparar streck/odds varje timme |
| 6 h före start | textsignaler (om `signaler.aktiv = true`) |
| 75 min före start | bygger system och spelfil, skickar notis |
| 65 min före start | startar sena snapshots: streck/odds 60, 30, 15, 10, 5 och 2 min före start |

De sena snapshotsen används inte av modellen än. De samlas in så att det om några månader går att
testa om sena rörelser i strecken och oddsen säger något.

Du laddar själv upp filen. Inget spelas automatiskt med dina pengar.

### Docker på Aros (rekommenderat för auto)

```bash
# på Aros, i en mapp med alla filer från zip:en
scp -r simon@macbook:~/v85/data ./data      # flytta databasen så slipper du backfill igen
cp .env.example .env                        # lägg in ANTHROPIC_API_KEY
docker compose up -d --build                # kör auto var 15:e minut
docker logs -f v85                          # se vad den gör
docker exec -it v85 python v85.py status    # vilket kommando som helst
```
I Portainer: Stacks → Add stack → klistra in `docker-compose.yml`, eller bygg med kommandona ovan
och hantera sedan containern i Portainer. `data/` och `utdata/` ligger kvar utanför containern.

## 7. Efteråt

```bash
v85 status          # databas, modell, Benter-vikter, papperspel och facit
v85 signalrapport   # vinner hästar med positiva signaler oftare än modellen trodde?
```
**Papperspel:** varje system som `spela` skapar sparas och rättas automatiskt efter omgången, oavsett
om du laddade upp filen eller inte. Fliken Papperspel i webben visar utfall mot vad modellen
förväntade sig och ett 90 %-intervall från 5 avgjorda omgångar. Det är det ärligaste testet, eftersom
det använder streck och odds från före spelstopp. Spela inte riktiga pengar förrän intervallet
ligger över 100 %, eller se det som underhållning med en budget du klarar att förlora.
Textsignalerna påverkar inte systemet förrän du höjer `signal_vikt` (t.ex. 0.2). Gör det först
när `signalrapport` efter några månader visar att signalerna träffar.

## Inställningar (`config.toml`)

| Nyckel | Standard | Betydelse |
|---|---|---|
| `spel.budget_kr` | 300 | maxinsats per omgång |
| `spel.speltyper` | V75, V85 | vilka spelformer spela/auto tar |
| `spel.mal` | traff | `traff` (flest rätt), `ev` (förväntad utdelning) eller `varde` |
| `modell.sannolikhet` | modell | `modell` eller `benter` (modell + odds + streck) |
| `modell.anvand_odds` | true | vinnarodds som indata |
| `ev.tak_ggr_insats` | 50 | EV räknar utdelning upp till 50 x insatsen (skydd mot lotterisystem) |
| `ev.max_varde` | 2.0 | EV räknar vinstchansen som högst 2 x strecket |
| `modell.signal_vikt` | 0.0 | textsignalernas påverkan |
| `signaler.research` | aros | `aros` (SearXNG + Qwen, gratis) eller `claude` (web search, kostar) |
| `signaler.searxng_url` | 127.0.0.1:8888 | din SearXNG, se avsnittet nedan |
| `signaler.fria_sokningar_per_avd` | 3 | egna sökfrågor som Qwen hittar på per avdelning |
| `signaler.extraktion` | aros | `aros` (gratis) eller `claude` |
| `aros.url` | 192.168.0.73:8090/v1 | din llama.cpp-server, modell `qwen35b` |
| `notis.url` | tom | t.ex. Home Assistant-webhook |

Byter du indata eller `anvand_odds`: kör `v85 traena` igen.

## Lokala textsignaler (SearXNG + Qwen, gratis)

Med `signaler.research = "aros"` görs researchen helt på Aros:

1. **Fasta sökningar om loppet** (`V85 <bana> <dag> <månad>`, loppnamnet). Stycken som nämner
   någon av hästarna sparas.
2. **Fasta sökningar per häst** (`"hästnamn" trav`). Alla hästar söks, ingen sökgräns.
3. **Fria sökningar:** Qwen ser hur mycket som hittats per häst och föreslår egna sökfrågor
   (högst `fria_sokningar_per_avd`).
4. **Extraktion:** Qwen gör om underlaget till signaler, som tidigare.

Underlaget sparas i tabellen `researchtext`, så du kan läsa exakt vad Qwen fick se. Svarar inte
SearXNG används Claude i stället om `reserv_claude = true` (kostar), annars avbryts körningen.

### Installera SearXNG (Docker, t.ex. via Portainer)

`docker-compose.yml`:
```yaml
services:
  searxng:
    image: docker.io/searxng/searxng:latest
    container_name: searxng
    restart: unless-stopped
    ports:
      - "8888:8080"
    volumes:
      - ./config:/etc/searxng
      - ./data:/var/cache/searxng
```
`config/settings.yml` (json-formatet måste slås på, annars svarar API:t 403):
```yaml
use_default_settings: true
server:
  secret_key: "byt-till-en-lang-slumpstrang"   # t.ex. openssl rand -hex 32
  limiter: false
  public_instance: false
search:
  formats:
    - html
    - json
```
Starta och testa från v85-LXC:n:
```bash
docker compose up -d
curl -s "http://<searxng-ip>:8888/search?q=%22Youans+Son%22+trav&format=json" | head -c 500
```
Sätt sedan `searxng_url = "http://<searxng-ip>:8888"` i `config.toml` och testa en avdelning:
`v85 signaler --avd 1` (eller knappen Textsignaler).

**Kontextlängd i llama.cpp:** underlaget är upp till ca 6 000 tokens per avdelning. Kontrollera att
llama-server startas med `--ctx-size` på minst 16384 per slot (med `--parallel N` delas
kontexten mellan N slots). Är kontexten för liten misslyckas extraktionen, och då används Claude
Haiku om `reserv_claude = true`. Sänk annars `max_tecken_per_avd`.

**Bra att veta:**
- Sökmotorerna bakom SearXNG kan blockera vid för många sökningar. En omgång gör ca 100–130
  sökningar med 1 s paus (`sok_paus_s`). Höj pausen om loggen visar fel.
- Betalväggar (t.ex. Travronden+) går inte att läsa. Då används sökmotorns korta utdrag.
- Räkna med 30–60 min per omgång, beroende på hur snabbt Qwen läser. Det ryms gott i auto-fönstret.

## Så väljs systemet

1. Modellen ger vinstchans per häst. Den tränas på hästens, kuskens och tränarens statistik,
   rekord, spår, distans, skor, vagn, vinnarodds och (efter `historik`) hästens senaste lopp.
2. Med `sannolikhet = "benter"` vägs modellens chans ihop med vinnaroddsen och strecken
   (Benter 1994, konditionell logit per lopp). Det kalibrerar också chanserna.
3. Systemet börjar med den troligaste hästen i varje avdelning och lägger sedan till hästar
   tills budgeten är slut:
   - `traff` (standard): störst chans till flest rätt.
   - `ev`: simulerar 10 000 tänkta utfall. För varje utfall räknas hur många av publikens rader
     som får 5, 6, 7 (och 8) rätt utifrån strecken, och vad dina rader då skulle ge enligt
     poolfördelning och jackpotgränser. Den häst som ger mest förväntad utdelning per ny krona
     läggs till. Utdelningstak och värdetak hindrar den från att jaga osannolika miljonvinster.
     **Experimentell**: utan taken överskattade den sig 50 gånger om i test.
4. **Förväntad utdelning** är modellens egen bedömning, räknad på andra simuleringar än de som
   byggde systemet. Det är backtesten och papperspelet som visar om den håller.

## Viktigt att veta

- ATG:s API är inofficiellt och odokumenterat. Det kan ändras eller stängas utan förvarning.
  ATG:s kontovillkor förbjuder automatisk datainsamling från webbplatserna. Håll nere takten,
  använd datan bara för eget bruk och sprid den inte vidare.
- Backtesten använder slutodds och slutstreck. Skarpt spelar du ca 75 min före start, så
  verkligheten blir något sämre.
- Gamla V75:s jackpotgräns (15 kr på 5 rätt) är antagen. Den påverkar bara EV-beräkningen,
  backtesten använder verklig utdelning.
- Max 15 startnummer per avdelning och 5 000 rader per spelfil.
- Ingen garanti för vinst. Spelbolaget behåller 35 % av insatserna i snitt.
