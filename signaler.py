"""Textsignaler (LLM-delen).

Steg 1, research (signaler.research i config):
  "aros"   = lokalt och gratis: SearXNG söker, sidorna hämtas, Qwen på Aros föreslår egna
             sökningar (lokalsok.py). Faller tillbaka på Claude om SearXNG inte svarar och
             reserv_claude = true.
  "claude" = Claude Sonnet med web search letar info och skriver text med källor (kostar).
Steg 2, extraktion: Qwen på Aros (eller Claude Haiku) gör om underlaget till JSON
          per häst: signal, säkerhet, kategorier, notering, källor. Vid lokal research läses
          en häst i taget (bara dess egna utdrag), så att uppgifter inte hamnar på fel häst.
Ingen LLM väljer hästar. Signalerna sparas och kan vägas in med signal_vikt i config.
"""
from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request

from common import log, now

SIGNALER = ["mycket_negativ", "negativ", "neutral", "positiv", "mycket_positiv"]
POANG = {"mycket_negativ": -2, "negativ": -1, "neutral": 0, "positiv": 1, "mycket_positiv": 2}
SAKERHET = {"lag": 0.33, "medel": 0.67, "hog": 1.0}
KATEGORIER = ["form", "halsa", "utrustning", "tranarkommentar", "kuskkommentar",
              "tips", "taktik", "ovrigt", "ingen_info"]

SCHEMA = {
    "type": "object",
    "properties": {"hastar": {"type": "array", "items": {
        "type": "object",
        "properties": {
            "nr": {"type": "integer"},
            "signal": {"type": "string", "enum": SIGNALER},
            "sakerhet": {"type": "string", "enum": list(SAKERHET)},
            "kategorier": {"type": "array", "items": {"type": "string", "enum": KATEGORIER}},
            "notering": {"type": "string"},
            "kallor": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["nr", "signal", "sakerhet", "kategorier", "notering", "kallor"],
        "additionalProperties": False}}},
    "required": ["hastar"], "additionalProperties": False,
}

RESEARCH_SYSTEM = """Du researchar svenska travhästar inför ett V75/V85-lopp.
Sök efter aktuell information (senaste veckorna) om varje häst: tränar- och kuskkommentarer,
intervjuer, hälsa/skador/sjukdom, utrustningsändringar (barfota, vagn), uppladdning/form,
taktik och startspår.
Regler:
- Ange bara det du hittar i källor. Gissa inte. Skriv "ingen info" om inget finns.
- Ange URL för varje uppgift och när den publicerades om det framgår.
- Ge ingen spelrekommendation och ingen egen bedömning av vinstchans."""

EXTRAKT_SYSTEM = """Du gör om research om travhästar till JSON. Följ schemat exakt.
En post per startnummer i listan. signal = hur informationen påverkar hästens chans jämfört
med vad statistiken visar: positiv/negativ, mycket_ bara vid tydliga uppgifter (t.ex. skada,
sjukdom, tränaren mycket positiv). Saknas info: signal neutral, sakerhet lag,
kategorier ["ingen_info"], tom notering. notering: max 120 tecken, svenska.
kallor: URL:er ur researchen.
Underlaget kan vara råa utdrag från webbsidor:
- Använd bara uppgifter som tydligt gäller rätt häst i rätt sammanhang (samma namn kan vara
  en annan häst eller ett vanligt ord).
- Resultat och statistik (segrar, placeringar, tider, intjänade pengar) känner statistiken
  redan till. De ensamma ger signal neutral. Signal ges för nyheter: hälsa/skada, sjukdom,
  utrustningsändring, tränar- eller kuskkommentar, uppladdning, strykningsrisk.
- Uppgifter äldre än ca två månader eller utan datum: sakerhet lag.
- Underlaget har en rubrik per häst. Använd för en häst bara utdragen under dess egen rubrik.
  "[nämner även: ...]" betyder att stycket handlar om flera hästar: avgör vilken häst varje
  uppgift gäller och ge den bara till den hästen.
- tranarkommentar/kuskkommentar: bara när tränaren eller kusken själv citeras eller uttalar sig.
  Journalisters och tipsares åsikter ("jag tror", "tipsetta", "ett givet streck") är kategori
  tips. Tips ensamma ger högst positiv/negativ med sakerhet lag – folket har redan läst dem."""

# Pris USD per miljon tokens (platform.claude.com/docs/en/about-claude/pricing, okt 2026)
PRIS = {"claude-sonnet-5-5": (2.0, 10.0), "claude-haiku-5-5": (0.10, 0.50),
        "claude-opus-5-5": (4.0, 20.0)}


class Kostnad:
    def __init__(self):
        self.usd = 0.0

    def add(self, modell: str, usage) -> None:
        pin, pout = PRIS.get(modell, (2.0, 10.0))
        self.usd += usage.input_tokens / 1e6 * pin + usage.output_tokens / 1e6 * pout
        stu = getattr(usage, "server_tool_use", None)
        if stu is not None and getattr(stu, "web_search_requests", None):
            self.usd += stu.web_search_requests * 0.01


def hastlista(race: dict, bara: int | None = None) -> str:
    rader = []
    for s in race.get("starts") or []:
        if s.get("scratched") or (bara is not None and s["number"] != bara):
            continue
        h, d = s.get("horse") or {}, s.get("driver") or {}
        t = h.get("trainer") or {}
        rader.append(f'{s["number"]}. {h.get("name")} | kusk {d.get("firstName", "")} {d.get("lastName", "")}'
                     f' | tränare {t.get("firstName", "")} {t.get("lastName", "")}'
                     f' | spår {s.get("postPosition")}')
    return "\n".join(rader)


def _claude():
    if not os.environ.get("ANTHROPIC_API_KEY"):
        raise RuntimeError("ANTHROPIC_API_KEY saknas (lägg den i .env).")
    import anthropic
    return anthropic.Anthropic()


def research(client, cfg: dict, race: dict, kostnad: Kostnad) -> str:
    m = cfg["signaler"]["research_modell"]
    prompt = (f'Lopp: {race.get("name") or "V-spelslopp"}, {race.get("date")}, '
              f'{(race.get("track") or {}).get("name")}, {race.get("distance")} m, '
              f'{race.get("startMethod")}start.\n\nHästar:\n{hastlista(race)}')
    messages = [{"role": "user", "content": prompt}]
    resp = None
    for _ in range(5):                                   # hantera pause_turn
        resp = client.messages.create(
            model=m, max_tokens=4096, system=RESEARCH_SYSTEM, messages=messages,
            tools=[{"type": "web_search_20250305", "name": "web_search",
                    "max_uses": cfg["signaler"]["max_sokningar_per_avd"],
                    "user_location": {"type": "approximate", "country": "SE",
                                      "timezone": "Europe/Stockholm"}}])
        kostnad.add(m, resp.usage)
        if resp.stop_reason != "pause_turn":
            break
        messages.append({"role": "assistant", "content": resp.content})
    return "\n".join(b.text for b in resp.content if b.type == "text")


def _tolka_json(text: str) -> dict:
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text).strip()
    start, slut = text.find("{"), text.rfind("}")
    return json.loads(text[start:slut + 1])


def _aros_json(cfg: dict, system: str, user: str, schema: dict, namn: str, max_tokens: int = 4000) -> dict:
    a = cfg["aros"]
    body = {
        "model": a["modell"], "temperature": 0.1, "max_tokens": max_tokens,
        "messages": [{"role": "system", "content": system},
                     {"role": "user", "content": user}],
        "response_format": {"type": "json_schema",
                            "json_schema": {"name": namn, "strict": True, "schema": schema}},
    }
    headers = {"Content-Type": "application/json"}
    if a.get("api_nyckel_fil"):
        with open(a["api_nyckel_fil"]) as f:
            headers["Authorization"] = f"Bearer {f.read().strip()}"
    req = urllib.request.Request(f'{a["url"].rstrip("/")}/chat/completions',
                                 data=json.dumps(body).encode(), headers=headers)
    with urllib.request.urlopen(req, timeout=a["timeout_s"]) as r:
        svar = json.loads(r.read())
    return _tolka_json(svar["choices"][0]["message"]["content"])


def extrahera_aros(cfg: dict, user: str) -> dict:
    return _aros_json(cfg, EXTRAKT_SYSTEM, user, SCHEMA, "signaler")


def fria_fragor_aros(cfg: dict):
    """Funktion som låter Qwen föreslå egna sökfrågor (den fria delen av lokal research)."""
    import lokalsok

    def fraga(system: str, user: str) -> list[str]:
        svar = _aros_json(cfg, system, user, lokalsok.FRI_SCHEMA, "sokningar", max_tokens=1500)
        return [str(f).strip() for f in svar.get("sokningar") or [] if str(f).strip()]
    return fraga


def extrahera_claude(client, cfg: dict, user: str, kostnad: Kostnad) -> dict:
    m = cfg["signaler"]["claude_extraktion_modell"]
    resp = client.messages.create(
        model=m, max_tokens=4096, system=EXTRAKT_SYSTEM,
        messages=[{"role": "user", "content": user}],
        output_config={"format": {"type": "json_schema", "schema": SCHEMA}})
    kostnad.add(m, resp.usage)
    return _tolka_json(next(b.text for b in resp.content if b.type == "text"))


def stada(data: dict, nummer: list[int]) -> list[dict]:
    """Säkerställer en giltig post per startnummer."""
    per_nr = {}
    for h in (data or {}).get("hastar") or []:
        try:
            nr = int(h.get("nr"))
        except (TypeError, ValueError):
            continue
        if nr not in nummer:
            continue
        per_nr[nr] = {
            "nr": nr,
            "signal": h.get("signal") if h.get("signal") in SIGNALER else "neutral",
            "sakerhet": h.get("sakerhet") if h.get("sakerhet") in SAKERHET else "lag",
            "kategorier": [k for k in h.get("kategorier") or [] if k in KATEGORIER] or ["ingen_info"],
            "notering": str(h.get("notering") or "")[:200],
            "kallor": [str(k) for k in h.get("kallor") or []][:6],
        }
    for nr in nummer:
        per_nr.setdefault(nr, {"nr": nr, "signal": "neutral", "sakerhet": "lag",
                               "kategorier": ["ingen_info"], "notering": "", "kallor": []})
    return [per_nr[n] for n in nummer]


def _spara_utdrag(conn, gid: str, avd: int, poster: list[dict]) -> None:
    t = now().isoformat(timespec="seconds")
    conn.executemany("INSERT OR REPLACE INTO researchutdrag VALUES (?,?,?,?,?,?,?,?)",
                     [(gid, avd, p["nr"], p["url"], p["titel"], p["datum"], p["text"], t) for p in poster])
    conn.commit()


def _utdrag(conn, gid: str, avd: int) -> list[dict]:
    """Alla utdrag som samlats för avdelningen, från alla rundor."""
    return [{"nr": nr, "url": u, "titel": ti, "datum": d, "text": te} for nr, u, ti, d, te in conn.execute(
        "SELECT nr, url, titel, datum, text FROM researchutdrag WHERE game_id=? AND avd=?", (gid, avd))]


def kor(conn, cfg: dict, game: dict, avd_filter: int | None = None, runda: str = "manuell",
        reserv_claude: bool | None = None) -> float:
    """Kör research + extraktion för alla avdelningar. Returnerar kostnad i USD.
    runda: namn i signalhistoriken (t.ex. "48" = 48 h före start). reserv_claude=False: använd
    aldrig Claude (de automatiska rundorna), None: enligt config."""
    import lokalsok
    sc = cfg["signaler"]
    lokal = sc.get("research", "claude") == "aros"
    reserv = sc.get("reserv_claude", True) if reserv_claude is None else reserv_claude
    klient = []                                  # Claude skapas bara om den behövs

    def client():
        if not klient:
            klient.append(_claude())
        return klient[0]

    kostnad = Kostnad()
    gid = game["id"]
    # Sökmotorerna börjar blockera efter en stund, så sena avdelningar får sämst underlag.
    # Varje ny runda börjar därför en avdelning längre fram (runda 0 från avd 1, runda 1 från avd 2 ...).
    lopp = list(enumerate(game.get("races") or [], start=1))
    tidigare = conn.execute("SELECT COUNT(DISTINCT runda) FROM signalhistorik WHERE game_id=? AND runda<>?",
                            (gid, runda)).fetchone()[0]
    if lopp and not avd_filter:
        start = tidigare % len(lopp)
        lopp = lopp[start:] + lopp[:start]
        log(f"Runda {runda}: börjar med avd {lopp[0][0]}")
    for avd, race in lopp:
        if avd_filter and avd != avd_filter:
            continue
        nummer = [s["number"] for s in race.get("starts") or [] if not s.get("scratched")]
        text, per_hast = None, None
        if lokal:
            log(f"Avd {avd}: lokal research (SearXNG + Aros) ...")
            try:
                _spara_utdrag(conn, gid, avd, lokalsok.samla(cfg, race, fria_fragor_aros(cfg),
                                                             gid.split("_")[0]))
                poster = _utdrag(conn, gid, avd)
                max_tecken = int(sc.get("max_tecken_per_avd", 20000))
                text = lokalsok.underlag(poster, race, max_tecken)
                per_hast = lokalsok.per_hast_text(poster, race, max_tecken)
            except lokalsok.SokFel as e:
                log(f"Avd {avd}: lokal research misslyckades ({e})")
                lokal = False                    # försök inte igen i nästa avdelning
                if not reserv:
                    raise
        if text is None:
            log(f"Avd {avd}: research med Claude ...")
            text = research(client(), cfg, race, kostnad)
        conn.execute("INSERT OR REPLACE INTO researchtext VALUES (?,?,?,?)",
                     (gid, avd, text, now().isoformat(timespec="seconds")))
        conn.commit()                            # innan Aros arbetar i flera minuter
        if per_hast is None:                     # Claude-research: hela avdelningen i ett anrop
            fragor = {None: f"Hästar:\n{hastlista(race)}\n\nResearch:\n{text}"}
        else:                                    # en häst i taget; utan utdrag = ingen_info direkt
            fragor = {nr: f"Häst:\n{hastlista(race, nr)}\n\nUtdrag om hästen:\n{t}"
                      for nr, t in per_hast.items()}
        log(f"Avd {avd}: extraktion ({len(fragor)} anrop) ...")
        data = {"hastar": []}
        for nr, user in fragor.items():
            svar = None
            if cfg["signaler"]["extraktion"] == "aros":
                try:
                    svar = extrahera_aros(cfg, user)
                except (urllib.error.URLError, TimeoutError, ValueError, KeyError, json.JSONDecodeError) as e:
                    log(f"Avd {avd}{f' nr {nr}' if nr else ''}: Aros misslyckades ({e})")
                    if not reserv:
                        raise
            if svar is None:
                log(f"Avd {avd}{f' nr {nr}' if nr else ''}: extraktion med Claude ...")
                svar = extrahera_claude(client(), cfg, user, kostnad)
            poster = (svar or {}).get("hastar") or []
            data["hastar"] += [h for h in poster if nr is None or h.get("nr") == nr]
        t = now().isoformat(timespec="seconds")
        for h in stada(data, nummer):
            rad = (h["signal"], h["sakerhet"], json.dumps(h["kategorier"], ensure_ascii=False),
                   h["notering"], json.dumps(h["kallor"], ensure_ascii=False), t)
            # signaler = senaste rundan (används av spela), signalhistorik = alla rundor
            conn.execute("INSERT OR REPLACE INTO signaler VALUES (?,?,?,?,?,?,?,?,?)", (gid, avd, h["nr"], *rad))
            conn.execute("INSERT OR REPLACE INTO signalhistorik VALUES (?,?,?,?,?,?,?,?,?,?)",
                         (gid, avd, h["nr"], runda, *rad))
        conn.commit()
        log(f"Avd {avd}: klar (hittills ${kostnad.usd:.2f})")
    return kostnad.usd


def hamta(conn, game_id: str) -> dict[tuple[int, int], dict]:
    rows = conn.execute("SELECT avd, nr, signal, sakerhet, kategorier, notering FROM signaler "
                        "WHERE game_id=?", (game_id,)).fetchall()
    return {(a, n): {"signal": s, "sakerhet": sk, "kategorier": json.loads(k), "notering": no}
            for a, n, s, sk, k, no in rows}


def justering(sig: dict | None, vikt: float) -> float:
    """Multiplikator på vinstchansen: exp(vikt * poäng * säkerhet)."""
    if not sig or vikt == 0:
        return 1.0
    import math
    return math.exp(vikt * POANG.get(sig["signal"], 0) * SAKERHET.get(sig["sakerhet"], 0.33))


def rapport(conn, alla) -> None:
    """Utvärderar sparade signaler mot facit: vann hästar med positiva signaler oftare än modellen trodde?"""
    import pandas as pd
    sig = pd.read_sql("SELECT s.game_id, s.avd, s.nr, s.signal, p.p_modell FROM signaler s "
                      "JOIN prediktioner p USING (game_id, avd, nr)", conn)
    if sig.empty:
        print("Inga signaler med sparade prediktioner ännu. Kör `spela` efter `signaler`.")
        return
    facit = alla[["game_id", "avd", "nr", "vinnare"]]
    d = sig.merge(facit, on=["game_id", "avd", "nr"], how="inner")
    if d.empty:
        print("Inga avgjorda omgångar med signaler ännu. Kör `uppdatera` efter loppen.")
        return
    print(f"Signaler mot facit ({d['game_id'].nunique()} omgångar, {len(d)} hästar):")
    print(f"  {'Signal':<16}{'Antal':>6}{'Väntade segrar':>16}{'Verkliga':>10}{'Kvot':>7}")
    for s in SIGNALER:
        g = d[d["signal"] == s]
        if g.empty:
            continue
        vant, verk = g["p_modell"].sum(), g["vinnare"].sum()
        print(f"  {s:<16}{len(g):>6}{vant:>16.1f}{verk:>10}{verk / vant if vant else 0:>7.2f}")
    print("Kvot > 1: hästarna vann oftare än modellen trodde. Positiva signaler bör ha kvot > 1,")
    print("negativa < 1. Först efter några hundra hästar säger det något. Höj då signal_vikt.")
