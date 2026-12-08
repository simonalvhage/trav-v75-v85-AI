"""Lokal research för textsignaler: SearXNG-sökning + sidhämtning, helt utan moln-API.

Per avdelning:
  1. Fasta sökningar om loppet (bana + datum, loppnamn).
  2. Fasta sökningar per häst ("hästnamn" trav).
  3. Fria sökningar: Qwen ser vad som hittats och föreslår egna sökfrågor (högst N per avdelning).
Varje sida delas upp per häst: ett stycke sparas hos de hästar det nämner. Utdrag äldre än två
månader före loppet slängs. Utdragen sparas och växer mellan signalrundorna; underlaget till Qwen
byggs av alla utdrag med utrymmet rättvist fördelat mellan hästarna.

Kräver en SearXNG-instans med json-formatet påslaget (search: formats: [html, json]).
"""
from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, timedelta
from html.parser import HTMLParser

from common import log

UA = "Mozilla/5.0 (X11; Linux x86_64) v85-hobby/1.0"
HOPPA = ("atg.se", "facebook.com", "instagram.com", "youtube.com", "x.com", "twitter.com",
         "tiktok.com", "linkedin.com")
MANAD = ["januari", "februari", "mars", "april", "maj", "juni", "juli", "augusti",
         "september", "oktober", "november", "december"]

FRI_SYSTEM = """Du hjälper till att researcha travhästar inför ett lopp. Du får hästarna och en
sammanfattning av vad sökningarna hittat hittills. Föreslå egna sökfrågor som kan ge AKTUELLA
nyheter: tränar- och kuskkommentarer, skador/sjukdom, utrustningsändringar (barfota, vagn),
uppladdning. Prioritera favoriter och hästar med lite träffar. Svara bara med JSON."""


class SokFel(RuntimeError):
    """SearXNG går inte att nå eller svarar fel. Hela den lokala researchen kan inte köras."""


def _s(cfg: dict) -> dict:
    s = cfg["signaler"]
    return {
        "url": s.get("searxng_url", "http://127.0.0.1:8888").rstrip("/"),
        "sprak": s.get("sok_sprak", "all"),
        "paus": float(s.get("sok_paus_s", 1.0)),
        "sidor_per_hast": int(s.get("sidor_per_hast", 2)),
        "sidor_lopp": int(s.get("sidor_lopp", 3)),
        "fria": int(s.get("fria_sokningar_per_avd", 3)),
        "max_hast": int(s.get("max_tecken_per_hast", 1500)),
        "max_avd": int(s.get("max_tecken_per_avd", 20000)),
    }


# ---------- sökning och hämtning ----------

def sok(inst: dict, fraga: str) -> list[dict]:
    """En sökning i SearXNG. Kastar SokFel om tjänsten inte svarar som väntat."""
    url = inst["url"] + "/search?" + urllib.parse.urlencode(
        {"q": fraga, "format": "json", "language": inst["sprak"]})
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            data = json.loads(r.read())
    except urllib.error.HTTPError as e:
        hint = " (json-formatet är inte påslaget i settings.yml)" if e.code == 403 else ""
        raise SokFel(f"SearXNG svarade {e.code}{hint}") from e
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as e:
        raise SokFel(f"SearXNG går inte att nå på {inst['url']} ({e})") from e
    finally:
        time.sleep(inst["paus"])
    ut = []
    for x in data.get("results") or []:
        u = x.get("url") or ""
        doman = urllib.parse.urlparse(u).netloc.lower()
        if not u.startswith("http") or any(doman == d or doman.endswith("." + d) for d in HOPPA):
            continue
        ut.append({"url": u, "titel": (x.get("title") or "").strip(),
                   "utdrag": (x.get("content") or "").strip(),
                   "datum": str(x.get("publishedDate") or "")[:10]})
    return ut


class _Text(HTMLParser):
    """Enkel reserv om trafilatura saknas: brödtext, en rad per block."""
    SKIP = {"script", "style", "nav", "header", "footer", "aside", "form", "noscript", "svg"}
    BLOCK = {"p", "div", "li", "br", "h1", "h2", "h3", "h4", "tr", "section", "article"}

    def __init__(self):
        super().__init__()
        self.ut, self.djup = [], 0

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.djup += 1
        elif tag in self.BLOCK:
            self.ut.append("\n")

    def handle_endtag(self, tag):
        if tag in self.SKIP and self.djup:
            self.djup -= 1

    def handle_data(self, data):
        if not self.djup:
            self.ut.append(data)


def hamta_sida(url: str) -> tuple[str, str]:
    """(text, datum) för en webbsida. Tom text om sidan inte är HTML eller inte går att hämta."""
    req = urllib.request.Request(url, headers={"User-Agent": UA,
                                               "Accept-Language": "sv,nb;q=0.8,en;q=0.5"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            if "html" not in (r.headers.get("Content-Type") or ""):
                return "", ""
            html = r.read(2_000_000).decode(r.headers.get_content_charset() or "utf-8", errors="replace")
    except (urllib.error.URLError, TimeoutError, ValueError, ConnectionError):
        return "", ""
    try:
        import trafilatura
        j = trafilatura.extract(html, output_format="json", with_metadata=True,
                                include_comments=False, url=url)
        if j:
            d = json.loads(j)
            return d.get("text") or "", str(d.get("date") or "")[:10]
        return "", ""
    except ImportError:
        p = _Text()
        p.feed(html)
        return re.sub(r"[ \t]+", " ", "".join(p.ut)), ""


def _monster(namn: str) -> re.Pattern:
    return re.compile(r"(?<!\w)" + re.escape(namn) + r"(?!\w)", re.I)


def stycken_per_hast(text: str, hastar: list[dict], max_tecken: int) -> dict[int, str]:
    """Stycken per häst (startnummer). Ett stycke hamnar hos varje häst det nämner och märks
    med vilka andra hästar det nämner. Stycket efter tas med (citat fortsätter ofta där), men
    bara för hästen som nämns först i stycket och bara om det inte nämner någon häst själv –
    annars blandas hästarna ihop."""
    monster = {h["nr"]: _monster(h["namn"]) for h in hastar if len(h["namn"]) >= 3}
    if not text or not monster:
        return {}
    namn = {h["nr"]: h["namn"] for h in hastar}
    st = [p.strip() for p in text.split("\n") if len(p.strip()) > 20]
    namner = [{nr for nr, m in monster.items() if m.search(p)} for p in st]
    forst = [min(n, key=lambda nr: monster[nr].search(p).start()) if n else None
             for p, n in zip(st, namner)]
    ut = {}
    for nr in monster:
        valda = []
        for i, p in enumerate(st):
            if nr not in namner[i]:
                continue
            andra = sorted(namner[i] - {nr})
            valda.append((f"[nämner även: {', '.join(f'{a} {namn[a]}' for a in andra)}] " if andra else "") + p)
            if forst[i] == nr and i + 1 < len(st) and not namner[i + 1]:
                valda.append(st[i + 1])
        if valda:
            ut[nr] = "\n".join(dict.fromkeys(valda))[:max_tecken]
    return ut


# ---------- insamling per avdelning ----------

def _hastar(race: dict) -> list[dict]:
    ut = []
    for s in race.get("starts") or []:
        if s.get("scratched"):
            continue
        h = s.get("horse") or {}
        t = h.get("trainer") or {}
        ut.append({"nr": s["number"], "namn": (h.get("name") or "").strip(),
                   "tranare": f'{t.get("firstName", "")} {t.get("lastName", "")}'.strip()})
    return ut


class Insamling:
    """Utdrag per häst och källa. Utdrag daterade före `aldst` (t.ex. två månader före loppet) slängs."""

    def __init__(self, hastar: list[dict], aldst: str):
        self.hastar, self.aldst = hastar, aldst
        self.poster: dict[tuple[int, str], dict] = {}
        self.sedda: set[str] = set()
        self.sidor = self.fel = self.gamla = 0

    def lagg(self, url: str, titel: str, datum: str, per_hast: dict[int, str]) -> int:
        if datum and datum < self.aldst:
            self.gamla += 1
            return 0
        for nr, text in per_hast.items():
            gammal = self.poster.get((nr, url))
            if not gammal or len(text) > len(gammal["text"]):
                self.poster[(nr, url)] = {"nr": nr, "url": url, "titel": titel, "datum": datum, "text": text}
        return len(per_hast)

    def antal(self, nr: int) -> int:
        return sum(1 for (n, _) in self.poster if n == nr)


def _las_traffar(inst: dict, ins: Insamling, traffar: list[dict], max_sidor: int) -> None:
    """Sökträffar -> utdrag: hämtar sidorna och sparar stycken om hästarna i loppet."""
    lasta = forsok = 0
    for t in traffar:
        if lasta >= max_sidor or forsok >= max_sidor * 2:
            break
        if t["url"] in ins.sedda:
            continue
        ins.sedda.add(t["url"])
        forsok += 1
        text, datum = hamta_sida(t["url"])
        ins.sidor += 1
        if not text:
            ins.fel += 1
            # sidan gick inte att läsa: använd sökmotorns utdrag om det nämner någon häst
            text, datum = t["utdrag"], ""
        if ins.lagg(t["url"], t["titel"], datum or t["datum"],
                    stycken_per_hast(text, ins.hastar, inst["max_hast"])):
            lasta += 1


def samla(cfg: dict, race: dict, fria_fragor=None, spelform: str = "V85") -> list[dict]:
    """Söker och läser sidor för en avdelning. Returnerar utdrag: {nr, url, titel, datum, text}.
    fria_fragor(system, user) -> list[str] eller None."""
    inst = _s(cfg)
    hastar = _hastar(race)
    bana = (race.get("track") or {}).get("name") or ""
    try:
        d = date.fromisoformat(str(race.get("date") or "")[:10])
        datum_text = f"{d.day} {MANAD[d.month - 1]}"
        aldst = (d - timedelta(days=60)).isoformat()
    except ValueError:
        datum_text, aldst = "", ""
    ins = Insamling(hastar, aldst)

    # 1) loppet: artiklar som täcker flera hästar
    fragor = [f"{spelform} {bana} {datum_text}".strip(), f"{bana} trav {datum_text} tränaren".strip()]
    if race.get("name"):
        fragor.append(f'"{race["name"]}" {bana}')
    for f in fragor:
        _las_traffar(inst, ins, sok(inst, f), inst["sidor_lopp"])

    # 2) varje häst (alla söks, oavsett hur mycket som redan hittats)
    for h in hastar:
        _las_traffar(inst, ins, sok(inst, f'"{h["namn"]}" trav'), inst["sidor_per_hast"])

    # 3) fria sökningar: Qwen föreslår själv
    if fria_fragor and inst["fria"] > 0:
        lage = "\n".join(f'{h["nr"]}. {h["namn"]} | tränare {h["tranare"] or "?"} | '
                         f'{ins.antal(h["nr"])} källor' for h in hastar)
        user = (f"Lopp: {race.get('name') or 'V-spelslopp'}, {bana}, {race.get('date')}\n\n"
                f"Hästar:\n{lage}\n\nFöreslå högst {inst['fria']} sökfrågor.")
        try:
            egna = (fria_fragor(FRI_SYSTEM, user) or [])[:inst["fria"]]
        except Exception as e:                     # fria sökningar är en bonus, aldrig ett stopp
            log(f"  fria sökningar hoppades över ({e})")
            egna = []
        for f in egna:
            log(f"  fri sökning: {f}")
            _las_traffar(inst, ins, sok(inst, str(f)[:200]), 2)

    log(f"  {len(ins.poster)} utdrag från {ins.sidor} sidor ({ins.fel} gick inte att läsa, "
        f"{ins.gamla} för gamla)")
    return list(ins.poster.values())


def fordela(behov: dict, tak: int) -> dict:
    """Rättvis fördelning av tak: den som behöver lite får allt, resten delar lika."""
    ut, rest, kvar = {}, dict(behov), tak
    while rest:
        andel = kvar // len(rest)
        sma = {k: v for k, v in rest.items() if v <= andel}
        if not sma:
            ut.update({k: andel for k in rest})
            break
        for k, v in sma.items():
            ut[k] = v
            kvar -= v
            del rest[k]
    return ut


def underlag(poster: list[dict], race: dict, max_tecken: int) -> str:
    """Text till Qwen: en rubrik per häst med dess egna utdrag, nyaste först. Utrymmet delas
    rättvist så att alla hästar får plats innan någon får mer."""
    texter = per_hast_text(poster, race, max_tecken)
    return "\n\n".join(f'## {h["nr"]}. {h["namn"]}\n\n{texter.get(h["nr"]) or "Inget hittat."}'
                       for h in _hastar(race))


def per_hast_text(poster: list[dict], race: dict, max_tecken: int) -> dict[int, str]:
    """Utdragen per häst (startnummer) som text, nyaste först, med utrymmet rättvist fördelat.
    Hästar utan utdrag saknas i svaret."""
    hastar = _hastar(race)
    per_nr: dict[int, list[dict]] = {}
    for p in sorted(poster, key=lambda p: p.get("datum") or "", reverse=True):
        per_nr.setdefault(p["nr"], []).append(p)
    andel = fordela({nr: sum(len(p["text"]) for p in ps) for nr, ps in per_nr.items()}, max_tecken)
    ut = {}
    for h in hastar:
        kvar = andel.get(h["nr"], 0)
        delar = []
        for p in per_nr.get(h["nr"], []):
            if kvar <= 0:
                break
            text = p["text"][:kvar]
            kvar -= len(text)
            delar.append(f'- Källa: {p.get("titel") or p["url"]} ({p.get("datum") or "datum okänt"}) '
                         f'{p["url"]}\n{text}')
        if delar:
            ut[h["nr"]] = "\n\n".join(delar)
    return ut


def research(cfg: dict, race: dict, fria_fragor=None, spelform: str = "V85") -> str:
    """Samlar och sammanställer underlag för en avdelning i ett steg."""
    return underlag(samla(cfg, race, fria_fragor, spelform), race, _s(cfg)["max_avd"])


FRI_SCHEMA = {
    "type": "object",
    "properties": {"sokningar": {"type": "array", "items": {"type": "string"}}},
    "required": ["sokningar"], "additionalProperties": False,
}
