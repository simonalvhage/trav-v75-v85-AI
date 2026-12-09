"""Förändringar inför en omgång: nya textsignaler och streck/odds-rörelser.

Bara information (visas i txt och webben, påverkar inte systemet). Räknas fram ur det som redan
sparas, så det fungerar i efterhand för alla omgångar:
  nya_signaler  ur signalhistorik: när dök hästens nuvarande signal upp? En signal som är ny i
                senaste rundan har publiken troligen inte hunnit reagera på; ett tips som funnits
                sedan 48 h-rundan är redan inprisat.
  rorelser      ur snapshots: streck och vinnarodds ca N timmar före senaste snapshot jämfört med
                senaste. Stora streckökningar sent kan betyda att någon vet något.
"""
from __future__ import annotations

import math
from datetime import datetime, timedelta

from features import parse_game


def _rundor(conn, game_id: str) -> list[str]:
    """Signalrundornas namn i tidsordning (äldst först). Testrundor tas inte med."""
    rows = conn.execute("SELECT runda, MIN(skapad) FROM signalhistorik WHERE game_id=? "
                        "GROUP BY runda ORDER BY MIN(skapad)", (game_id,)).fetchall()
    return [r for r, _ in rows if not r.startswith("test")]


def runda_text(runda: str) -> str:
    return f"{runda} h-rundan" if runda.isdigit() else f"rundan {runda}"


def nya_signaler(conn, game_id: str) -> dict[tuple[int, int], dict]:
    """(avd, nr) -> {"sedan": runda då nuvarande signal kom, "ny": True om den kom i senaste rundan}.
    Bara hästar vars signal i senaste rundan inte är neutral. ny kräver minst två rundor."""
    rundor = _rundor(conn, game_id)
    if not rundor:
        return {}
    hist: dict[tuple[int, int], dict[str, str]] = {}
    for a, n, r, s in conn.execute("SELECT avd, nr, runda, signal FROM signalhistorik WHERE game_id=?",
                                   (game_id,)):
        hist.setdefault((a, n), {})[r] = s
    ut = {}
    for k, per in hist.items():
        # senaste rundan där hästen finns med (en avdelning kan sakna en runda)
        med = [r for r in rundor if r in per]
        if not med or per[med[-1]] == "neutral":
            continue
        nu, sedan = per[med[-1]], med[-1]
        for r in reversed(med[:-1]):
            if per[r] != nu:
                break
            sedan = r
        ut[k] = {"signal": nu, "sedan": sedan, "ny": sedan == med[-1] and len(med) > 1}
    return ut


def _ts(s: str) -> datetime:
    return datetime.fromisoformat(s[:19])


def _rader(blob) -> dict[tuple[int, int], tuple[float, float]]:
    import db
    ut = {}
    for r in parse_game(db.unpack(blob)):
        if r["struken"]:
            continue
        odds = r["odds"] if r["odds"] == r["odds"] and r["odds"] < 99.99 else math.nan   # 99,99 = platshållare
        ut[(r["avd"], r["nr"])] = (r["streck"], odds)
    return ut


def rorelser(conn, game_id: str, timmar: float = 24.0, fore: str | None = None) -> dict[tuple[int, int], dict]:
    """(avd, nr) -> {"streck_fore", "streck_nu", "odds_fore", "odds_nu", "timmar"}.
    Jämför senaste snapshot (före tiden `fore` om den ges) med den som ligger närmast `timmar`
    tidigare. Tomt om det inte finns två snapshots minst en timme isär."""
    q = "SELECT ts FROM snapshots WHERE game_id=?" + (" AND ts<=?" if fore else "") + " ORDER BY ts"
    ts = [t for (t,) in conn.execute(q, (game_id, fore) if fore else (game_id,))]
    if len(ts) < 2:
        return {}
    nu = _ts(ts[-1])
    mal = nu - timmar * timedelta(hours=1)
    tidig = min(ts[:-1], key=lambda t: abs((_ts(t) - mal).total_seconds()))
    h = (nu - _ts(tidig)).total_seconds() / 3600
    if h < 1:
        return {}
    blob = lambda t: conn.execute("SELECT raw FROM snapshots WHERE game_id=? AND ts=?", (game_id, t)).fetchone()[0]  # noqa: E731
    a, b = _rader(blob(tidig)), _rader(blob(ts[-1]))
    return {k: {"streck_fore": a[k][0], "streck_nu": v[0], "odds_fore": a[k][1], "odds_nu": v[1], "timmar": h}
            for k, v in b.items() if k in a}


def storsta_rorelser(ror: dict, antal: int = 5, min_pe: float = 0.03) -> list[tuple[tuple[int, int], dict]]:
    """Hästarna vars streck ändrats mest (minst min_pe procentenheter), störst först."""
    d = [(k, v) for k, v in ror.items() if v["streck_nu"] == v["streck_nu"] and v["streck_fore"] == v["streck_fore"]
         and abs(v["streck_nu"] - v["streck_fore"]) >= min_pe]
    return sorted(d, key=lambda x: -abs(x[1]["streck_nu"] - x[1]["streck_fore"]))[:antal]
