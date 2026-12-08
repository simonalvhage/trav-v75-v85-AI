"""Gör om ATG:s spel-JSON till en rad per start med indata (features) och facit.

Enheter i ATG-datan (verifierat mot riktiga omgångar):
  betDistribution  heltal, summa 10000 per avdelning  -> /10000 = andel
  vinnare odds     heltal x100 (1960 = 19.60)
  winPercentage    heltal x100 procent (2439 = 24.39 %) -> /10000 = andel
  earnings, turnover, payout  öre
  horse.money      kr
Statistiken i historiska spel är som den såg ut före loppet (läcker inte facit).
"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd

NAN = math.nan

# Indata till modellen. Ändrar du listan: kör `python v85.py traena` igen.
BAS_FEATURES = [
    "alder", "kon_sto", "kon_valack", "pengar_log",
    "liv_starter", "liv_vinst", "liv_plats", "liv_kr_start_log", "liv_startpoang",
    "ar_starter", "ar_vinst", "ar_top3", "ar_kr_start_log", "iar_starter", "iar_vinst",
    "rekord_s", "rekord_auto", "snittodds5_log",
    "kusk_vinst_iar", "kusk_vinst_ifjol", "kusk_starter_iar",
    "tranare_vinst_iar", "tranare_vinst_ifjol",
    "spar", "startnr", "distans", "tillagg", "autostart",
    "skor_fram", "skor_bak", "skor_fram_andrad", "skor_bak_andrad",
    "sulky_am", "sulky_andrad", "kuskbyte", "falt", "bana",
]
RELATIVA = ["liv_vinst", "ar_vinst", "ar_kr_start_log", "rekord_s",
            "kusk_vinst_iar", "snittodds5_log", "pengar_log"]
ODDS_FEATURES = ["odds_q", "odds_q_log", "odds_rank"]
KATEGORISKA = ["bana"]


def _relativa() -> list[str]:
    from historik import HIST_RELATIVA
    return RELATIVA + HIST_RELATIVA


def features(anvand_odds: bool) -> list[str]:
    from historik import HIST_FEATURES
    rel = [f"{f}_rel" for f in _relativa()] + [f"{f}_rank" for f in _relativa()]
    return BAS_FEATURES + HIST_FEATURES + rel + (ODDS_FEATURES if anvand_odds else [])


# ---------- hjälpare ----------

def _n(x) -> float:
    try:
        return NAN if x is None else float(x)
    except (TypeError, ValueError):
        return NAN


def _z(x: float) -> float:
    return 0.0 if math.isnan(x) else x


def _div(a: float, b: float) -> float:
    return a / b if b and not math.isnan(a) and not math.isnan(b) and b > 0 else NAN


def _log1p(x: float) -> float:
    return math.log1p(x) if not math.isnan(x) and x >= 0 else NAN


def _block(b: dict | None) -> tuple[float, float, float, float]:
    """(starter, segrar, topp3, intjänat_öre) ur ett statistik-block."""
    b = b or {}
    starter = _n(b.get("starts"))
    pl = b.get("placement") or {}
    segrar = _n(pl.get("1"))
    if math.isnan(segrar) and b.get("winPercentage") is not None and not math.isnan(starter):
        segrar = starter * _n(b.get("winPercentage")) / 10000
    topp3 = sum(_z(_n(pl.get(k))) for k in ("1", "2", "3")) if pl else NAN
    return starter, segrar, topp3, _n(b.get("earnings"))


def _ar(person: dict | None, ar: int) -> dict:
    return (((person or {}).get("statistics") or {}).get("years") or {}).get(str(ar)) or {}


def _vinstandel(person: dict | None, ar: int) -> tuple[float, float]:
    b = _ar(person, ar)
    starter, segrar, _, _ = _block(b)
    andel = _div(segrar, starter)
    if math.isnan(andel) and b.get("winPercentage") is not None:
        andel = _n(b.get("winPercentage")) / 10000
    return andel, starter


def _rekord_s(rec: dict | None) -> float:
    t = (rec or {}).get("time") or {}
    if not t or t.get("minutes") is None:
        return NAN
    return _n(t.get("minutes")) * 60 + _n(t.get("seconds")) + _z(_n(t.get("tenths"))) / 10


# ---------- tolkning ----------

def game_meta(game: dict) -> dict:
    """Omgångsdata: typ, datum, omsättning, utdelning per antal rätt, vinnare per avdelning."""
    gid = game["id"]
    bt = gid.split("_")[0]
    pool = (game.get("pools") or {}).get(bt) or {}
    res = pool.get("result") or {}
    utd = {k: {"systems": int(_z(_n(v.get("systems")))), "payout": int(_z(_n(v.get("payout"))))}
           for k, v in (res.get("payouts") or {}).items() if isinstance(v, dict)}
    potter = {k: int(_z(_n(v))) for k, v in (pool.get("payouts") or {}).items()
              if not isinstance(v, dict)}
    vinnare = []
    for race in game.get("races") or []:
        rp = ((race.get("pools") or {}).get(bt) or {}).get("result") or {}
        w = rp.get("winners")
        if not w:
            w = [s.get("number") for s in race.get("starts") or []
                 if ((s.get("result") or {}).get("place")) == 1]
        vinnare.append([int(x) for x in w if x is not None])
    return {
        "game_id": gid, "speltyp": bt, "datum": gid.split("_")[1],
        "status": game.get("status"), "avdelningar": len(game.get("races") or []),
        "omsattning_ore": int(_z(_n(pool.get("turnover")))),
        "utdelning": utd, "potter": potter, "vinnare": vinnare,
    }


def parse_game(game: dict) -> list[dict]:
    """En dict per start i spelet (inkl. strukna, flaggade)."""
    gid = game["id"]
    bt = gid.split("_")[0]
    rader = []
    for avd, race in enumerate(game.get("races") or [], start=1):
        datum = (race.get("date") or gid.split("_")[1])[:10]
        ar = int(datum[:4])
        bana = (race.get("track") or {}).get("id")
        rp = ((race.get("pools") or {}).get(bt) or {}).get("result") or {}
        pool_vinnare = set(rp.get("winners") or [])
        autostart = 1.0 if race.get("startMethod") == "auto" else 0.0
        race_dist = _n(race.get("distance"))
        for s in race.get("starts") or []:
            h = s.get("horse") or {}
            d = s.get("driver") or {}
            t = h.get("trainer") or {}
            st = h.get("statistics") or {}
            life = st.get("life") or {}
            cy = _block(_ar(h, ar))
            py = _block(_ar(h, ar - 1))
            ar_st = _z(cy[0]) + _z(py[0])
            ar_seg = _z(cy[1]) + _z(py[1])
            ar_t3 = _z(cy[2]) + _z(py[2])
            ar_kr = (_z(cy[3]) + _z(py[3])) / 100
            kusk_i, kusk_st = _vinstandel(d, ar)
            kusk_f, _ = _vinstandel(d, ar - 1)
            tr_i, _ = _vinstandel(t, ar)
            tr_f, _ = _vinstandel(t, ar - 1)
            skor = h.get("shoes") or {}
            fram = skor.get("front") or {}
            bak = skor.get("back") or {}
            sulky = h.get("sulky") or {}
            styp = (sulky.get("type") or {})
            rec = h.get("record") or {}
            res = s.get("result") or {}
            pools = s.get("pools") or {}
            odds_raw = _n((pools.get("vinnare") or {}).get("odds"))
            if math.isnan(odds_raw):
                odds_raw = _n(res.get("finalOdds")) * 100
            streck_raw = _n((pools.get(bt) or {}).get("betDistribution"))
            plac = _n(res.get("place"))
            nr = s.get("number")
            snittodds = _n((st.get("lastFiveStarts") or {}).get("averageOdds")) / 100
            sex = h.get("sex")
            rader.append({
                "start_id": s.get("id"), "race_id": race.get("id"), "game_id": gid,
                "speltyp": bt, "avd": avd, "lopp": race.get("number"), "datum": datum,
                "nr": nr, "hast": h.get("name"), "hast_id": h.get("id"), "kusk_id": d.get("id"),
                "kusk": f"{d.get('firstName', '')} {d.get('lastName', '')}".strip(),
                "tranare": f"{t.get('firstName', '')} {t.get('lastName', '')}".strip(),
                "struken": 1 if s.get("scratched") else 0,
                "placering": plac,
                "vinnare": 1 if (nr in pool_vinnare) or plac == 1 else 0,
                "odds": odds_raw / 100 if odds_raw > 100 else NAN,
                "streck": streck_raw / 10000 if not math.isnan(streck_raw) else NAN,
                # features
                "alder": _n(h.get("age")),
                "kon_sto": 1.0 if sex == "mare" else 0.0,
                "kon_valack": 1.0 if sex == "gelding" else 0.0,
                "pengar_log": _log1p(_n(h.get("money"))),
                "liv_starter": _n(life.get("starts")),
                "liv_vinst": _n(life.get("winPercentage")) / 10000,
                "liv_plats": _n(life.get("placePercentage")) / 10000,
                "liv_kr_start_log": _log1p(_n(life.get("earningsPerStart")) / 100),
                "liv_startpoang": _n(life.get("startPoints")),
                "ar_starter": ar_st,
                "ar_vinst": _div(ar_seg, ar_st),
                "ar_top3": _div(ar_t3, ar_st),
                "ar_kr_start_log": _log1p(_div(ar_kr, ar_st)),
                "iar_starter": _z(cy[0]),
                "iar_vinst": _div(cy[1], cy[0]),
                "rekord_s": _rekord_s(rec),
                "rekord_auto": 1.0 if rec.get("startMethod") == "auto" else 0.0,
                "snittodds5_log": math.log(snittodds) if snittodds > 0 else NAN,
                "kusk_vinst_iar": kusk_i, "kusk_vinst_ifjol": kusk_f, "kusk_starter_iar": kusk_st,
                "tranare_vinst_iar": tr_i, "tranare_vinst_ifjol": tr_f,
                "spar": _n(s.get("postPosition")), "startnr": _n(nr),
                "distans": race_dist, "tillagg": _n(s.get("distance")) - race_dist,
                "autostart": autostart,
                "skor_fram": 1.0 if fram.get("hasShoe") else 0.0 if fram else NAN,
                "skor_bak": 1.0 if bak.get("hasShoe") else 0.0 if bak else NAN,
                "skor_fram_andrad": 1.0 if fram.get("changed") else 0.0,
                "skor_bak_andrad": 1.0 if bak.get("changed") else 0.0,
                "sulky_am": 1.0 if styp.get("code") == "AM" else 0.0,
                "sulky_andrad": 1.0 if styp.get("changed") else 0.0,
                "kuskbyte": 1.0 if s.get("originalDriver") else 0.0,
                "bana": _n(bana),
            })
    return rader


def add_race_features(df: pd.DataFrame) -> pd.DataFrame:
    """Lopp-relativa indata och marknadssannolikhet. Anropas EFTER att strukna tagits bort."""
    from historik import HIST_FEATURES
    df = df.copy()
    for f in HIST_FEATURES:
        if f not in df:
            df[f] = np.nan
    g = df.groupby("race_id")
    df["falt"] = g["nr"].transform("count").astype(float)
    for f in _relativa():
        df[f"{f}_rel"] = df[f] - g[f].transform("mean")
        df[f"{f}_rank"] = g[f].rank(pct=True)
    inv = 1.0 / df["odds"]
    df["odds_q"] = inv / inv.groupby(df["race_id"]).transform("sum")
    df["odds_q_log"] = np.log(df["odds_q"])
    df["odds_rank"] = df.groupby("race_id")["odds"].rank(method="min")
    return df


def fyll_odds_med_streck(df: pd.DataFrame) -> tuple[pd.DataFrame, int]:
    """Live: lopp där vinnaroddsen saknas får odds härledda ur strecken (försiktigt antagande).
    Tidigt i veckan är vinnarpoolen tunn och ATG visar 99,99 även för hästar som folket spelar.
    En häst med 99,99 i odds men minst 1,5 % i streck (aldrig i historiken) räknas därför som
    saknade odds för hela loppet."""
    df = df.copy()
    platshallare = (df["odds"] >= 99.99) & (df["streck"] >= 0.015)
    saknas = (df["odds"].isna() | platshallare).groupby(df["race_id"]).transform("any")
    s = df["streck"].clip(lower=0.002)
    df.loc[saknas, "odds"] = (1.0 / s[saknas]).round(2)
    return df, int(df.loc[saknas, "race_id"].nunique())
