"""Hästhistorik: alla tidigare lopp per häst från ATG, och formindata byggda på dem.

ATG: races/{lopp-id}/start/{startnummer} -> horse.results.records = hela karriären
(verifierat: 152 lopp 2013-2021 i ett svar, hasMoreRecords=false). Ett anrop per häst räcker.
Svaret innehåller även lopp EFTER det efterfrågade, så indata byggs bara av lopp
med datum före aktuellt lopp (inget läckage).

Per lopp i historiken: date, place ("1".."8", "0" = oplacerad, saknas vid diskning),
odds (x100), kmTime, galloped/disqualified/scratched (på toppnivå),
track{id, condition}, race{startMethod}, start{distance, postPosition, driver{id}}.
"""
from __future__ import annotations

import math
from datetime import timedelta

import numpy as np
import pandas as pd

import db
from common import log, now

HIST_FEATURES = [
    "h_starter", "h_dagar_sedan", "h5_seger", "h5_top3", "h5_galopp", "h10_galopp",
    "h5_diskv", "h5_kmtid", "h_kmtid_basta12", "h_kmtid_trend", "h5_odds_log",
    "h_senaste_plac", "h_senaste_galopp", "h_bana_starter", "h_bana_top3",
    "h_kusk_starter", "h_kusk_top3", "h_metod_top3",
]
HIST_RELATIVA = ["h5_kmtid", "h_kmtid_basta12", "h5_top3", "h_dagar_sedan"]

_D0 = np.datetime64("1970-01-01", "D")


# ---------- hämtning ----------

def _hamta(atg, race_id: str, nr: int) -> list | None:
    data = atg.get(f"races/{race_id}/start/{nr}")
    if data is None:
        return None
    return (((data.get("horse") or {}).get("results") or {}).get("records")) or []


def uppdatera(conn, atg, alla: pd.DataFrame, fran: str | None = None, max_antal: int | None = None) -> int:
    """Hämtar historik för hästar som saknas eller har startat sedan senaste hämtning."""
    d = alla.dropna(subset=["hast_id"])
    if fran:
        d = d[d["datum"] >= fran]
    senast = d.sort_values("datum").groupby("hast_id").tail(1)
    status = db.historik_status(conn)
    att_gora = [(int(r.hast_id), r.race_id, int(r.nr), r.datum) for r in senast.itertuples()
                if int(r.hast_id) not in status or (status[int(r.hast_id)][0] or "") < r.datum]
    if max_antal:
        att_gora = att_gora[:max_antal]
    if not att_gora:
        log("Hästhistoriken är redan uppdaterad.")
        return 0
    if atg.min_interval:
        log(f"Hämtar historik för {len(att_gora)} hästar, ca {len(att_gora) * atg.min_interval / 60:.0f} min. "
            "Avbryt med Ctrl+C och kör igen för att fortsätta.")
    for i, (h, race_id, nr, datum) in enumerate(att_gora, 1):
        rec = _hamta(atg, race_id, nr)
        if rec is not None:
            senaste = max([r.get("date", "") for r in rec] + [datum])
            db.spara_historik(conn, h, rec, senaste)
            conn.commit()                        # direkt: håll aldrig databasen låst medan ATG svarar
        if i % 100 == 0 or i == len(att_gora):
            log(f"  {i}/{len(att_gora)} hästar")
    conn.commit()
    return len(att_gora)


def for_spel(conn, atg, game: dict, max_alder_dagar: int = 3) -> int:
    """Hämtar historik för startande i ett kommande spel (om den saknas eller är gammal)."""
    status = db.historik_status(conn)
    grans = (now() - timedelta(days=max_alder_dagar)).isoformat()
    n = 0
    for race in game.get("races") or []:
        for s in race.get("starts") or []:
            h = (s.get("horse") or {}).get("id")
            if h is None or s.get("scratched"):
                continue
            if h in status and status[h][1] >= grans:
                continue
            rec = _hamta(atg, race["id"], s["number"])
            if rec is not None:
                db.spara_historik(conn, h, rec, max([r.get("date", "") for r in rec] + [""]))
                conn.commit()
                n += 1
    conn.commit()
    return n


# ---------- indata ----------

def _n(x) -> float:
    try:
        return math.nan if x is None else float(x)
    except (TypeError, ValueError):
        return math.nan


def _forbered(records: list) -> dict[str, np.ndarray]:
    """Sorterade arrayer per häst (strukna lopp tas bort)."""
    rows = []
    for r in records:
        if r.get("scratched") or not r.get("date"):
            continue
        plac = _n(r.get("place"))
        km = r.get("kmTime") or {}
        kmtid = (_n(km.get("minutes")) * 60 + _n(km.get("seconds")) + _n(km.get("tenths") or 0) / 10
                 if km.get("minutes") is not None else math.nan)
        start = r.get("start") or {}
        rows.append((
            (np.datetime64(r["date"][:10], "D") - _D0).astype(int),
            plac if not math.isnan(plac) else 0.0,
            1.0 if r.get("galloped") else 0.0,
            1.0 if r.get("disqualified") else 0.0,
            kmtid,
            _n(r.get("odds")) / 100,
            _n((r.get("track") or {}).get("id")),
            _n((start.get("driver") or {}).get("id")),
            1.0 if (r.get("race") or {}).get("startMethod") == "auto" else 0.0,
        ))
    if not rows:
        return {}
    a = np.array(sorted(rows), dtype=float)
    return {"dag": a[:, 0], "plac": a[:, 1], "galopp": a[:, 2], "diskv": a[:, 3], "km": a[:, 4],
            "odds": a[:, 5], "bana": a[:, 6], "kusk": a[:, 7], "auto": a[:, 8]}


def _mean(x: np.ndarray) -> float:
    x = x[~np.isnan(x)]
    return float(x.mean()) if len(x) else math.nan


def _rad(h: dict, dag: int, bana: float, kusk: float, auto: float) -> dict:
    i = int(np.searchsorted(h["dag"], dag))          # bara lopp FÖRE dagens datum
    if i == 0:
        return {"h_starter": 0.0}
    sl5, sl10 = slice(max(0, i - 5), i), slice(max(0, i - 10), i)
    plac5 = h["plac"][sl5]
    top3 = lambda p: float(((p >= 1) & (p <= 3)).mean()) if len(p) else math.nan  # noqa: E731
    km5 = h["km"][sl5]
    ar = h["dag"][:i] >= dag - 365
    km12 = h["km"][:i][ar]
    km12 = km12[~np.isnan(km12)]
    odds5 = h["odds"][sl5]
    odds5 = odds5[odds5 > 1]
    sista = h["km"][max(0, i - 2):i]
    tidigare = h["km"][max(0, i - 5):max(0, i - 2)]
    mb = h["bana"][:i] == bana
    mk = h["kusk"][:i] == kusk
    mm = h["auto"][:i] == auto
    return {
        "h_starter": float(i),
        "h_dagar_sedan": float(dag - h["dag"][i - 1]),
        "h5_seger": float((plac5 == 1).mean()),
        "h5_top3": top3(plac5),
        "h5_galopp": float(h["galopp"][sl5].mean()),
        "h10_galopp": float(h["galopp"][sl10].mean()),
        "h5_diskv": float(h["diskv"][sl5].mean()),
        "h5_kmtid": _mean(km5),
        "h_kmtid_basta12": float(km12.min()) if len(km12) else math.nan,
        "h_kmtid_trend": _mean(sista) - _mean(tidigare),
        "h5_odds_log": float(np.log(odds5).mean()) if len(odds5) else math.nan,
        "h_senaste_plac": float(h["plac"][i - 1]) if h["plac"][i - 1] > 0 else 9.0,
        "h_senaste_galopp": float(h["galopp"][i - 1]),
        "h_bana_starter": float(mb.sum()),
        "h_bana_top3": top3(h["plac"][:i][mb]),
        "h_kusk_starter": float(mk.sum()),
        "h_kusk_top3": top3(h["plac"][:i][mk]),
        "h_metod_top3": top3(h["plac"][:i][mm][-10:]),
    }


def add_historik_features(df: pd.DataFrame, historik: dict[int, list]) -> pd.DataFrame:
    """Lägger till formindata. Hästar utan hämtad historik får tomma värden (NaN)."""
    df = df.copy()
    ut = {f: np.full(len(df), np.nan) for f in HIST_FEATURES}
    if historik and len(df):
        dagar = (pd.to_datetime(df["datum"]).to_numpy().astype("datetime64[D]") - _D0).astype(int)
        hast = df["hast_id"].to_numpy()
        bana = df["bana"].to_numpy(dtype=float)
        kusk = pd.to_numeric(df.get("kusk_id"), errors="coerce").to_numpy(dtype=float) \
            if "kusk_id" in df else np.full(len(df), np.nan)
        auto = df["autostart"].to_numpy(dtype=float)
        ordning = pd.Series(np.arange(len(df))).groupby(hast).apply(list)
        for h, idx in ordning.items():
            rec = historik.get(int(h)) if not pd.isna(h) else None
            if not rec:
                continue
            arr = _forbered(rec)
            if not arr:
                continue
            for j in idx:
                for k, v in _rad(arr, int(dagar[j]), bana[j], kusk[j], auto[j]).items():
                    ut[k][j] = v
    for f, v in ut.items():
        df[f] = v
    return df
