"""ML-modellen: LightGBM som skattar vinstchans per häst. Ingen LLM, körs lokalt på CPU.

Steg 2 (Benter 1994): modellens chans, vinnaroddsens chans och strecken vägs ihop per lopp:
    z = a*log(p_modell) + b*log(p_odds) + c*log(streck),   p = softmax(z) inom loppet
Vikterna skattas på valideringsåren (som modellen inte tränats på). De visar hur mycket
modellen tillför utöver marknaden, och a+b+c fungerar som kalibrering (temperatur).
"""
from __future__ import annotations

import json
from pathlib import Path

import lightgbm as lgb
import numpy as np
import pandas as pd

from common import now
from features import KATEGORISKA, add_race_features, features

PARAMS = {
    "objective": "binary", "learning_rate": 0.03, "num_leaves": 31,
    "min_data_in_leaf": 40, "feature_fraction": 0.8, "bagging_fraction": 0.8,
    "bagging_freq": 1, "lambda_l2": 1.0, "verbose": -1, "seed": 42,
}


def traningsdata(df: pd.DataFrame, anvand_odds: bool) -> pd.DataFrame:
    """Tar bort strukna och lopp utan vinnare, lägger till lopp-relativa indata."""
    d = df[df["struken"] == 0]
    d = add_race_features(d)
    ok = d.groupby("race_id")["vinnare"].transform("sum") >= 1
    d = d[ok]
    if anvand_odds:
        d = d[d.groupby("race_id")["odds_q"].transform(lambda x: x.notna().all())]
    return d


def _fit(d: pd.DataFrame, cols: list[str], rundor: int | None = None):
    X, y = d[cols], d["vinnare"].astype(int)
    if rundor is not None:
        return lgb.train(PARAMS, lgb.Dataset(X, y, categorical_feature=KATEGORISKA), rundor), rundor
    datum = np.sort(d["datum"].unique())
    grans = datum[int(len(datum) * 0.85)]
    tr, va = d[d["datum"] < grans], d[d["datum"] >= grans]
    dtr = lgb.Dataset(tr[cols], tr["vinnare"].astype(int), categorical_feature=KATEGORISKA)
    dva = lgb.Dataset(va[cols], va["vinnare"].astype(int), reference=dtr)
    b = lgb.train(PARAMS, dtr, 3000, valid_sets=[dva],
                  callbacks=[lgb.early_stopping(100, verbose=False)])
    return b, max(b.best_iteration or 0, 50), va


def tran(df: pd.DataFrame, anvand_odds: bool, hela: bool = True):
    """Tränar. hela=True: tränar om på all data med bästa antal rundor (för skarp modell)."""
    cols = features(anvand_odds)
    d = traningsdata(df, anvand_odds)
    if d["race_id"].nunique() < 200:
        raise ValueError(f"För lite data ({d['race_id'].nunique()} lopp). Kör backfill längre bakåt.")
    b, rundor, va = _fit(d, cols)
    info = {"rundor": rundor, "lopp": int(d["race_id"].nunique()), "starter": int(len(d)),
            "fran": str(d["datum"].min()), "till": str(d["datum"].max()),
            "anvand_odds": anvand_odds, "features": cols}
    try:
        info["benter"] = benter_fit(va, prediktera(b, va, cols))
    except Exception as e:  # kalibreringen får aldrig stoppa träningen
        info["benter_fel"] = str(e)
    if hela:
        b, _ = _fit(d, cols, rundor)
    return b, info


def prediktera(b: lgb.Booster, d: pd.DataFrame, cols: list[str]) -> np.ndarray:
    """Vinstchans normerad så att summan är 1 per lopp."""
    raw = b.predict(d[cols])
    s = pd.Series(raw, index=d.index)
    return (s / s.groupby(d["race_id"]).transform("sum")).to_numpy()


# ---------- Benter steg 2 ----------

def _benter_X(d: pd.DataFrame, p: np.ndarray) -> np.ndarray:
    lp = np.log(np.clip(p, 1e-6, 1))
    q = d["odds_q"].to_numpy(dtype=float) if "odds_q" in d else np.full(len(d), np.nan)
    lq = np.where(np.isnan(q), lp, np.log(np.clip(q, 1e-6, 1)))
    s = d["streck"].to_numpy(dtype=float) if "streck" in d else np.full(len(d), np.nan)
    s = pd.Series(np.clip(np.nan_to_num(s, nan=0.0), 0.002, 1), index=d.index)
    s = (s / s.groupby(d["race_id"]).transform("sum")).to_numpy()
    ls = np.log(s)
    ls = np.where(np.isnan(d["streck"].to_numpy(dtype=float)) if "streck" in d else True, lq, ls)
    return np.column_stack([lp, lq, ls])


def _softmax_lopp(z: np.ndarray, race: pd.Series) -> np.ndarray:
    z = pd.Series(z, index=race.index)
    e = np.exp(z - z.groupby(race).transform("max"))
    return (e / e.groupby(race).transform("sum")).to_numpy()


def benter_fit(d: pd.DataFrame, p: np.ndarray) -> dict:
    """Skattar vikterna (a, b, c) med maximum likelihood på vinnarna."""
    from scipy.optimize import minimize
    d = d.assign(_p=p).sort_values("race_id")
    X = _benter_X(d, d["_p"].to_numpy())
    kod = pd.factorize(d["race_id"])[0]
    start = np.flatnonzero(np.r_[True, kod[1:] != kod[:-1]])
    vinn = d["vinnare"].to_numpy() == 1
    n_vinn = np.add.reduceat(vinn.astype(float), start)
    ok = n_vinn > 0

    def nll(w):
        z = X @ w
        mx = np.maximum.reduceat(z, start)
        lse = mx + np.log(np.add.reduceat(np.exp(z - np.repeat(mx, np.diff(np.r_[start, len(z)]))), start))
        zv = np.add.reduceat(np.where(vinn, z, 0.0), start) / np.maximum(n_vinn, 1)
        return float(-(zv - lse)[ok].mean())

    res = minimize(nll, x0=np.array([1.0, 0.0, 0.0]), method="L-BFGS-B")
    w = res.x
    ll = {"modell": nll(np.array([1.0, 0, 0])), "odds": nll(np.array([0, 1.0, 0])),
          "streck": nll(np.array([0, 0, 1.0])), "benter": float(res.fun)}
    return {"vikter": {"modell": round(float(w[0]), 4), "odds": round(float(w[1]), 4),
                       "streck": round(float(w[2]), 4)},
            "logloss": {k: round(v, 5) for k, v in ll.items()},
            "battre_an_odds_pct": round(100 * (1 - ll["benter"] / ll["odds"]), 3),
            "lopp": int(ok.sum())}


def kombinera(info: dict | None, d: pd.DataFrame, p: np.ndarray) -> np.ndarray:
    """Benter-kombinerad vinstchans. Utan skattade vikter returneras modellens chans."""
    vikt = ((info or {}).get("benter") or {}).get("vikter")
    if not vikt:
        return p
    w = np.array([vikt["modell"], vikt["odds"], vikt["streck"]])
    return _softmax_lopp(_benter_X(d, p) @ w, d["race_id"])


def lopp_logloss(d: pd.DataFrame, p: np.ndarray) -> float:
    """Medel av -log(sannolikhet för vinnaren) per lopp. Lägre = bättre."""
    t = d.assign(_p=np.clip(p, 1e-6, 1))
    w = t[t["vinnare"] == 1]
    return float(-np.log(w.groupby("race_id")["_p"].mean()).mean())


def spara(b: lgb.Booster, info: dict, mapp: str) -> Path:
    Path(mapp).mkdir(parents=True, exist_ok=True)
    b.save_model(str(Path(mapp) / "modell.txt"))
    info = {**info, "tranad": now().isoformat(timespec="seconds")}
    (Path(mapp) / "modell.json").write_text(json.dumps(info, indent=2, ensure_ascii=False))
    return Path(mapp) / "modell.txt"


def ladda(mapp: str):
    p = Path(mapp) / "modell.txt"
    if not p.exists():
        return None, None
    return lgb.Booster(model_file=str(p)), json.loads((Path(mapp) / "modell.json").read_text())
