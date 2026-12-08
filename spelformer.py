"""Regler per spelform och datum (radpris, avdelningar, poolfördelning, jackpotgränser).

Källor (kontrollerade okt 2026):
- V85 från 25/10 2025: 8/7/6/5 rätt = 35/15/15/35 %, jackpot om 6 eller 5 rätt ger under 5 kr.
- V85 från 2/7 2026 (ATG-nyhet 29/6 2026): 30/20/15/35 %. 6 rätt: jackpotgräns 7 kr.
  5 rätt: ingen jackpot, under 5 kr flyttas pengarna till 6-rättspoolen.
- V85 pausas tills vidare. V75 tillbaka 28/11 2026 (ATG pressmeddelande 17/9 2026):
  60 öre/rad, 7/6/5 rätt = 40/20/40 %, jackpot om någon pool ger under 15 kr, max 5 000 system.
- Gamla V75 (t.o.m. 18/10 2025): 50 öre/rad, 40/20/40 % (syns i ATG:s data).
  Jackpotgränsen 15 kr på 5 rätt är ett antagande.
Backtesten använder ATG:s verkliga utdelning, så reglerna här påverkar bara EV-systembyggaren
och skarpt spel.
"""
from __future__ import annotations

REGLER: dict[str, list[dict]] = {
    "V85": [
        {"fran": "2025-10-25", "avd": 8, "radpris": 0.50,
         "andelar": {8: 0.35, 7: 0.15, 6: 0.15, 5: 0.35},
         "jackpot": {6: 5.0, 5: 5.0}, "flytt": {}},
        {"fran": "2026-07-02", "avd": 8, "radpris": 0.50,
         "andelar": {8: 0.30, 7: 0.20, 6: 0.15, 5: 0.35},
         "jackpot": {6: 7.0}, "flytt": {5: (5.0, 6)}},
    ],
    "V75": [
        {"fran": "1993-01-01", "avd": 7, "radpris": 0.50,
         "andelar": {7: 0.40, 6: 0.20, 5: 0.40},
         "jackpot": {5: 15.0}, "flytt": {}},
        {"fran": "2026-11-28", "avd": 7, "radpris": 0.60,
         "andelar": {7: 0.40, 6: 0.20, 5: 0.40},
         "jackpot": {7: 15.0, 6: 15.0, 5: 15.0}, "flytt": {}},
    ],
}
ATERBETALNING = 0.65
SPELBARA = ("V75", "V85")          # spelformer som spela/auto kan bygga system för


def regel(speltyp: str, datum: str) -> dict:
    """Reglerna som gällde för speltypen ett visst datum (YYYY-MM-DD)."""
    perioder = REGLER.get(speltyp)
    if not perioder:
        raise ValueError(f"Okänd spelform {speltyp}. Stöds: {', '.join(REGLER)}")
    giltiga = [r for r in perioder if r["fran"] <= datum] or perioder[:1]
    return {**giltiga[-1], "speltyp": speltyp}


def speltyp(game_id: str) -> str:
    return game_id.split("_")[0]


def datum(game_id: str) -> str:
    return game_id.split("_")[1]


def nasta_spel(atg, speltyper=SPELBARA) -> dict | None:
    """Närmast kommande omgång bland speltyperna: {'id', 'startTime', ...} eller None."""
    kandidater = []
    for typ in speltyper:
        try:
            n = atg.nasta(typ)
        except Exception:
            n = None
        if n and n.get("id") and n.get("startTime"):
            kandidater.append(n)
    return min(kandidater, key=lambda n: n["startTime"]) if kandidater else None


def potter_kr(r: dict, omsattning_kr: float, jackpot_kr: float = 0.0) -> dict[int, float]:
    """Förväntade vinstpotter i kr per antal rätt. Överförd jackpot läggs på toppen."""
    pot = {k: omsattning_kr * ATERBETALNING * a for k, a in r["andelar"].items()}
    pot[r["avd"]] = pot.get(r["avd"], 0.0) + jackpot_kr
    return pot
