"""Mätning av modellens träffsäkerhet per lopp. Ändrar ingenting (ingen modell sparas).

    .venv/bin/python analys.py [--fran 2022] [--till 2026]

1. Walk-forward per år: modellen tränas bara på data före året och testas på årets
   V75/V85-lopp. Varianter:
     slutodds     dagens modell med slutodds som indata (= det backtesten mäter)
     streckodds   samma modell, men oddsen ersatta med odds härledda ur strecken
                  (som live när vinnarodds saknas 75 min före start)
     streckmodell modell tränad med strecken i oddsens ställe (samma indata vid träning och spel)
     utan_odds    modell tränad helt utan odds
     benter       slutodds-modellen kombinerad med odds och streck
   Referenser: vinnarodds och streck som de är. Obs: även strecken här är slutstreck.
2. Kalibrering: stämmer modellens procent med hur ofta hästarna faktiskt vinner?
3. Spelade omgångar: det modellen såg vid spelläggning jämfört med slutodds.
"""
from __future__ import annotations

import argparse
from pathlib import Path

import numpy as np
import pandas as pd

import db
import modell
from common import load_config, log
from features import add_race_features

ROOT = Path(__file__).resolve().parent
SPELTYPER = ("V75_", "V85_")
KLASSER = [0, 0.02, 0.05, 0.10, 0.20, 0.30, 0.50, 1.0001]


def per_lopp(d: pd.DataFrame, p: np.ndarray) -> pd.Series:
    """-log(sannolikhet för vinnaren) per lopp (samma mått som modell.lopp_logloss)."""
    t = d.assign(_p=np.clip(p, 1e-6, 1))
    return -np.log(t[t["vinnare"] == 1].groupby("race_id")["_p"].mean())


def normera(v: pd.Series, race: pd.Series) -> np.ndarray:
    return (v / v.groupby(race).transform("sum")).to_numpy()


def favorit_vinner(d: pd.DataFrame, p: np.ndarray) -> float:
    t = d.assign(_p=p)
    return float(t.loc[t.groupby("race_id")["_p"].idxmax(), "vinnare"].mean())


def mot_referens(ll: pd.Series, ref: pd.Series, B: int = 2000, seed: int = 0) -> tuple[float, float, float]:
    """Förbättring i % mot referensen (positivt = bättre) med 90 %-intervall, lopp dras om parvis."""
    a, r = ll.to_numpy(), ref.reindex(ll.index).to_numpy()
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, len(a), size=(B, len(a)))
    kvot = 100 * (1 - a[idx].mean(axis=1) / r[idx].mean(axis=1))
    return float(100 * (1 - a.mean() / r.mean())), float(np.quantile(kvot, 0.05)), float(np.quantile(kvot, 0.95))


def streck_som_odds(d: pd.DataFrame) -> pd.DataFrame:
    d = d.copy()
    d["odds"] = (1.0 / d["streck"].clip(lower=0.002)).round(2)
    return d


def testlopp(alla: pd.DataFrame, fran: str, till: str) -> pd.DataFrame:
    t = alla[(alla["datum"] >= fran) & (alla["datum"] <= till) & (alla["struken"] == 0)
             & alla["game_id"].str.startswith(SPELTYPER)]
    t = add_race_features(t)
    ok = (t.groupby("race_id")["vinnare"].transform("sum") >= 1) \
        & t.groupby("race_id")["odds_q"].transform(lambda x: x.notna().all())
    return t[ok]


def walk_forward(alla: pd.DataFrame, fran: int, till: int) -> pd.DataFrame:
    delar = []
    for ar in range(fran, till + 1):
        te = testlopp(alla, f"{ar}-01-01", f"{ar}-12-31")
        if te.empty:
            continue
        tr = alla[alla["datum"] < f"{ar}-01-01"]
        bm, im = modell.tran(tr, True)
        bu, iu = modell.tran(tr, False)
        bs, is_ = modell.tran(streck_som_odds(tr), True)
        p = modell.prediktera(bm, te, im["features"])
        te2 = add_race_features(streck_som_odds(te))
        s = te["streck"].fillna(0).clip(lower=0.002)
        delar.append(te.assign(
            ar=ar, slutodds=p,
            streckodds=modell.prediktera(bm, te2, im["features"]),
            streckmodell=modell.prediktera(bs, te2, is_["features"]),
            utan_odds=modell.prediktera(bu, te, iu["features"]),
            benter=modell.kombinera(im, te, p),
            vinnarodds=te["odds_q"], streckref=normera(s, te["race_id"])))
        log(f"{ar}: {te['race_id'].nunique()} lopp testade (tränad på {im['lopp']} lopp)")
    return pd.concat(delar)


def rapport(r: pd.DataFrame) -> None:
    kol = ["slutodds", "streckodds", "streckmodell", "utan_odds", "benter", "vinnarodds", "streckref"]
    ll = {k: per_lopp(r, r[k].to_numpy()) for k in kol}
    print(f"\n=== Träffsäkerhet per lopp, {r['race_id'].nunique()} lopp "
          f"({r['datum'].min()} .. {r['datum'].max()}) ===")
    print(f"{'Variant':<13}{'Log loss':>9}{'Mot vinnarodds':>16}{'90%-intervall':>18}{'Favorit vinner':>16}")
    for k in kol:
        d, lo, hi = mot_referens(ll[k], ll["vinnarodds"])
        print(f"{k:<13}{ll[k].mean():>9.4f}{d:>+15.2f}%{f'{lo:+.2f}% .. {hi:+.2f}%':>18}"
              f"{favorit_vinner(r, r[k].to_numpy()):>15.1%}")
    print("Mot vinnarodds: positivt = bättre än marknaden. Intervall som korsar 0 = ingen säker skillnad.")
    print("\nPer år (log loss):")
    print(f"{'År':<6}{'Lopp':>6}" + "".join(f"{k:>13}" for k in kol))
    for ar, g in r.groupby("ar"):
        print(f"{ar:<6}{g['race_id'].nunique():>6}"
              + "".join(f"{per_lopp(g, g[k].to_numpy()).mean():>13.4f}" for k in kol))
    for k in ("slutodds", "streckodds", "streckmodell", "vinnarodds"):
        print(f"\nKalibrering – {k} (modellen säger X %, hur ofta vinner hästen?)")
        print(f"{'Klass':<10}{'Hästar':>8}{'Säger':>8}{'Vinner':>8}{'Kvot':>7}")
        klass = pd.cut(r[k], KLASSER, right=False)
        for iv, g in r.groupby(klass, observed=True):
            print(f"{f'{iv.left:.0%}-{min(iv.right, 1):.0%}':<10}{len(g):>8}{g[k].mean():>8.1%}"
                  f"{g['vinnare'].mean():>8.1%}{g['vinnare'].mean() / g[k].mean():>7.2f}")
    print("Kvot nära 1.00 = välkalibrerad. Under 1 = modellen överskattar hästarna i klassen.")


def spelade(conn, alla: pd.DataFrame) -> None:
    pred = pd.read_sql_query(
        "SELECT game_id, avd, nr, p_modell AS p_live, streck AS streck_live, odds AS odds_live "
        "FROM prediktioner", conn)
    if pred.empty:
        return
    m = pred.merge(alla[["game_id", "avd", "nr", "race_id", "odds", "streck", "vinnare", "struken"]],
                   on=["game_id", "avd", "nr"])
    m = m[(m["struken"] == 0) & m["odds"].notna() & m["odds_live"].notna()]
    m = m[m.groupby("race_id")["vinnare"].transform("sum") >= 1]
    if m.empty:
        return
    race = m["race_id"]
    m = m.assign(p_live=normera(m["p_live"], race), q_live=normera(1 / m["odds_live"], race),
                 q_slut=normera(1 / m["odds"], race),
                 s_live=normera(m["streck_live"].clip(lower=0.002), race),
                 s_slut=normera(m["streck"].fillna(0).clip(lower=0.002), race))
    print(f"\n=== Spelade omgångar: {m['game_id'].nunique()} omgångar, {race.nunique()} lopp ===")
    print("Hur mycket marknaden rörde sig från spelläggning till start (snitt |log-kvot|, 0 = ingen rörelse):")
    print(f"  vinnarodds {np.abs(np.log(m['q_live'] / m['q_slut'])).mean():.3f}"
          f"   streck {np.abs(np.log(m['s_live'] / m['s_slut'])).mean():.3f}")
    print("Log loss på dessa lopp (få lopp = mycket slump):")
    for namn, k in [("modellen vid spelläggning", "p_live"), ("odds vid spelläggning", "q_live"),
                    ("slutodds", "q_slut"), ("streck vid spelläggning", "s_live"), ("slutstreck", "s_slut")]:
        print(f"  {namn:<26}{per_lopp(m, m[k].to_numpy()).mean():.4f}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--fran", type=int, default=2022)
    ap.add_argument("--till", type=int, default=2026)
    a = ap.parse_args()
    cfg = load_config(ROOT / "config.toml")
    conn = db.connect(cfg["data"]["db"])
    alla = db.starter(conn, str(Path(cfg["data"]["db"]).parent))
    rapport(walk_forward(alla, a.fran, a.till))
    spelade(conn, alla)


if __name__ == "__main__":
    main()
