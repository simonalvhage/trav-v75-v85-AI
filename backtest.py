"""Simulerar tidigare omgångar som om du hade spelat dem.

För varje månad tränas modellen BARA på data före månaden (walk-forward), sedan byggs
system för månadens V85/V75-omgångar och rättas mot verkligt facit och verklig utdelning.
Strategier på samma budget:
  modell_traff  modellens chans, flest rätt
  benter_traff  Benter-kombinerad chans (modell + odds + streck), flest rätt
  benter_ev     Benter-chans, störst förväntad utdelning över alla vinstnivåer
  odds_ev       NOLLTEST: vinnaroddsens chans med EV-byggaren. Ska ge högst ca 65 %.
                Ger den klart mer finns ett fel (t.ex. läckage) eller bara tur.
  streck        spela som folket: flest rätt enligt strecken (referens)
"""
from __future__ import annotations

import csv
import zlib
from pathlib import Path

import numpy as np
import pandas as pd

import db
import modell
import spelformer
from common import log
from features import add_race_features, features
from system import Avd, EVModell, bygg_system, ratt_per_klass, utdelning_kr

# strategi: (kolumn med vinstchans, mål)
STRATEGIER = {
    "modell_traff": ("p_modell", "traff"),
    "benter_traff": ("p_benter", "traff"),
    "benter_ev": ("p_benter", "ev"),
    "odds_ev": ("p_odds", "ev"),
    "streck": ("p_streck", "traff"),
}


def avdelningar(rad: pd.DataFrame, pkol: str) -> list[Avd]:
    """Gör om en omgångs starter (utan strukna) till Avd-objekt per avdelning."""
    ut = []
    for _, g in rad.sort_values(["avd", "nr"]).groupby("avd", sort=True):
        s = g["streck"].fillna(0).clip(lower=0.001).to_numpy()
        p = g[pkol].fillna(0).clip(lower=1e-6).to_numpy()
        ut.append(Avd(nr=g["nr"].to_numpy().astype(int), p=p / p.sum(), s=s / s.sum(),
                      namn=g["hast"].tolist()))
    return ut


def ev_modell(avd: list[Avd], regel: dict, oms_kr: float, cfg: dict, seed: int,
              potter: dict[int, float] | None = None, budget_kr: float = 100.0) -> EVModell:
    evc = cfg.get("ev", {})
    if potter is None:
        potter = spelformer.potter_kr(regel, oms_kr)
    tak = float(evc.get("tak_ggr_insats", 50)) * budget_kr or None
    return EVModell(avd, potter, oms_kr / regel["radpris"], regel["jackpot"], regel["flytt"],
                    n=int(evc.get("simuleringar", 10000)), seed=seed, tak=tak,
                    max_varde=float(evc.get("max_varde", 2.0)) or None)


def _verkliga_potter(m: dict, regel: dict) -> dict[int, float]:
    """Omgångens verkliga vinstpotter i kr (inkl. eventuell jackpot), annars enligt reglerna."""
    p = {int(k): v / 100 for k, v in (m.get("potter") or {}).items() if v}
    return p or spelformer.potter_kr(regel, m["omsattning_ore"] / 100)


def kor(conn, cfg: dict, fran: str, till: str, budget: float, omtraning: str = "manad") -> Path:
    alla = db.starter(conn, str(Path(cfg["data"]["db"]).parent))
    if alla.empty:
        raise SystemExit("Ingen data. Kör backfill först.")
    anvand_odds = cfg["modell"]["anvand_odds"]
    cols = features(anvand_odds)
    evc = cfg.get("ev", {})
    rundor = [m for m in db.omgangar(conn, ("V85", "V75"), fran, till)
              if m["utdelning"] and m["omsattning_ore"] > 0]
    if not rundor:
        raise SystemExit(f"Inga avgjorda V85/V75-omgångar {fran}..{till} i databasen.")
    nyckel = (lambda d: d[:7]) if omtraning == "manad" else (lambda d: d[:4] + "Q" + str((int(d[5:7]) - 1) // 3 + 1))
    perioder: dict[str, list[dict]] = {}
    for m in rundor:
        perioder.setdefault(nyckel(m["datum"]), []).append(m)

    utfil = Path(cfg["data"]["utdata"]) / f"backtest_{fran}_{till}_{int(budget)}kr.csv"
    utfil.parent.mkdir(parents=True, exist_ok=True)
    resultat, eval_rader, vikter = [], [], []
    hoppade = {"saknar starter": 0, "saknar odds": 0}
    for period, ms in sorted(perioder.items()):
        forsta = min(m["datum"] for m in ms)
        tran = alla[alla["datum"] < forsta]
        try:
            b, info = modell.tran(tran, anvand_odds, hela=True)
        except ValueError as e:
            log(f"{period}: hoppar över ({e})")
            continue
        if info.get("benter"):
            vikter.append(info["benter"])
        for m in ms:
            r = alla[(alla["game_id"] == m["game_id"]) & (alla["struken"] == 0)]
            if r.empty or r["avd"].nunique() != m["avdelningar"]:
                hoppade["saknar starter"] += 1
                continue
            r = add_race_features(r)
            if anvand_odds and r["odds_q"].isna().any():
                hoppade["saknar odds"] += 1
                continue
            pm = modell.prediktera(b, r, cols)
            r = r.assign(p_modell=pm, p_benter=modell.kombinera(info, r, pm), p_odds=r["odds_q"],
                         p_streck=r["streck"])
            eval_rader.append(r)
            regel = spelformer.regel(m["speltyp"], m["datum"])
            radpris = regel["radpris"]
            oms_kr = m["omsattning_ore"] / 100
            R = oms_kr / radpris
            max_rader = int(budget // radpris)
            potter = _verkliga_potter(m, regel)
            seed = zlib.crc32(m["game_id"].encode())
            modeller: dict[str, tuple[EVModell, EVModell]] = {}
            for strat, (pkol, mal) in STRATEGIER.items():
                avd = avdelningar(r, pkol)
                if pkol not in modeller:      # (för bygget, för oberoende utvärdering)
                    modeller[pkol] = (ev_modell(avd, regel, oms_kr, cfg, seed, potter, budget),
                                      ev_modell(avd, regel, oms_kr, cfg, seed + 1, potter, budget))
                evm, evm_ut = modeller[pkol]
                if mal == "ev":
                    val, _ = evm.bygg(max_rader, radpris, cfg["spel"]["max_hastar_per_avd"],
                                      int(evc.get("kandidater_per_avd", 6)))
                else:
                    val, _ = bygg_system(avd, max_rader, R, cfg["spel"]["max_hastar_per_avd"], None,
                                         cfg["spel"].get("max_varde", 3.0), mal)
                forv = evm_ut.ev(val)
                valda = [a.nr[v].tolist() for a, v in zip(avd, val)]
                rader = int(np.prod([len(v) for v in valda]))
                ratt = ratt_per_klass(valda, m["vinnare"])
                kr = utdelning_kr(ratt, m)
                resultat.append({
                    "datum": m["datum"], "game_id": m["game_id"], "strategi": strat,
                    "rader": rader, "kostnad": rader * radpris, "utdelning": round(kr, 2),
                    "forvantad": round(forv, 2), "basta_ratt": max(ratt) if ratt else 0,
                    "system": " | ".join(",".join(map(str, v)) for v in valda),
                })
        log(f"{period}: {len(ms)} omgångar simulerade (modell tränad på {info['lopp']} lopp)")

    if any(hoppade.values()):
        log("Överhoppade omgångar: " + ", ".join(f"{k} {v}" for k, v in hoppade.items() if v))
    if not resultat:
        raise SystemExit("Inget kunde simuleras. Backfilla längre bakåt än testperioden.")
    with open(utfil, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(resultat[0].keys()))
        w.writeheader()
        w.writerows(resultat)
    sammanfatta(pd.DataFrame(resultat), pd.concat(eval_rader) if eval_rader else None, vikter)
    return utfil


# ---------- statistik ----------

def bootstrap(res: pd.DataFrame, B: int = 2000, seed: int = 0, ref: str = "streck") -> pd.DataFrame:
    """Drar om omgångarna B gånger (samma dragning för alla strategier).
    Ger 90 %-intervall för återbetalningen, P(> 100 %) och P(bättre än ref)."""
    kost = res.pivot_table(index="game_id", columns="strategi", values="kostnad", aggfunc="sum")
    utd = res.pivot_table(index="game_id", columns="strategi", values="utdelning", aggfunc="sum")
    kost, utd = kost.fillna(0), utd.reindex_like(kost).fillna(0)
    C, U = kost.to_numpy(), utd.to_numpy()
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, len(C), size=(B, len(C)))
    aterb = U[idx].sum(axis=1) / np.maximum(C[idx].sum(axis=1), 1e-9)
    strat = list(kost.columns)
    j_ref = strat.index(ref) if ref in strat else None
    rader = []
    for j, s in enumerate(strat):
        rader.append({"strategi": s, "aterbet": U[:, j].sum() / max(C[:, j].sum(), 1e-9),
                      "lag": float(np.percentile(aterb[:, j], 5)),
                      "hog": float(np.percentile(aterb[:, j], 95)),
                      "p_over_100": float((aterb[:, j] > 1).mean()),
                      "p_battre_an_ref": float((aterb[:, j] > aterb[:, j_ref]).mean())
                      if j_ref is not None and j != j_ref else float("nan")})
    return pd.DataFrame(rader).set_index("strategi")


def sammanfatta(res: pd.DataFrame, ev: pd.DataFrame | None, vikter: list | None = None) -> None:
    ordning = [s for s in STRATEGIER if s in set(res["strategi"])]
    n_omg = res["game_id"].nunique()
    bs = bootstrap(res)
    print(f"\n=== Backtest: {n_omg} omgångar, {res['datum'].min()} .. {res['datum'].max()} ===")
    print(f"{'Strategi':<14}{'Insats':>9}{'Utdeln.':>10}{'Återbet.':>9}{'90%-intervall':>16}"
          f"{'P(>100%)':>10}{'P(>streck)':>11}{'Utan topp3':>11}{'Vinstomg':>9}{'Förväntat':>10}"
          f"{'Utfall/förv':>12}")
    for strat in ordning:
        g = res[res["strategi"] == strat]
        ins, utd, forv = g["kostnad"].sum(), g["utdelning"].sum(), g["forvantad"].sum()
        utan3 = g["utdelning"].sort_values().iloc[:-3].sum() / ins
        b = bs.loc[strat]
        pref = "-" if np.isnan(b["p_battre_an_ref"]) else f"{b['p_battre_an_ref']:.0%}"
        print(f"{strat:<14}{ins:>9,.0f}{utd:>10,.0f}{utd / ins:>9.0%}{b['lag']:>9.0%} – {b['hog']:<4.0%}"
              f"{b['p_over_100']:>10.0%}{pref:>11}{utan3:>11.0%}{(g['utdelning'] > 0).sum():>9}"
              f"{forv / ins:>10.0%}{utd / forv if forv else float('nan'):>12.2f}")
    print("90%-intervall: där återbetalningen hamnar 90 % av gångerna om omgångarna dras om.\n"
          "P(>100%): andel av omdragningarna med vinst. P(>streck): andel där strategin slår folket.\n"
          "Förväntat: vad strategin själv trodde (EV-modellen med utdelningstak och värdetak, "
          "försiktig). Utfall/förv < 1: den överskattar sig.")

    print("\nPer speltyp:")
    for typ, gt in res.groupby(res["game_id"].str[:3]):
        bst = bootstrap(gt)
        delar = [f"{s} {bst.loc[s, 'aterbet']:.0%} ({bst.loc[s, 'lag']:.0%}–{bst.loc[s, 'hog']:.0%})"
                 for s in ordning if s in bst.index]
        print(f"  {typ} ({gt['game_id'].nunique()} omg): " + " | ".join(delar))

    for strat in ("modell_traff", "benter_ev"):
        m = res[res["strategi"] == strat]
        if m.empty:
            continue
        print(f"\nPer år ({strat}):")
        for ar, g in m.groupby(m["datum"].str[:4]):
            print(f"  {ar}: {len(g):>3} omg, insats {g['kostnad'].sum():>8,.0f}, utdelning "
                  f"{g['utdelning'].sum():>9,.0f}, återbet. {g['utdelning'].sum() / g['kostnad'].sum():.0%}")

    if ev is not None and len(ev):
        print("\nTräffsäkerhet per lopp (log loss, lägre = bättre):")
        ll_odds = modell.lopp_logloss(ev, ev["p_odds"].fillna(1e-6).to_numpy())
        for k, namn in (("p_modell", "Modell"), ("p_benter", "Benter"), ("p_odds", "Vinnarodds"),
                        ("p_streck", "Streck")):
            ll = modell.lopp_logloss(ev, ev[k].fillna(1e-6).to_numpy())
            print(f"  {namn:<11}{ll:.4f}   ({100 * (1 - ll / ll_odds):+.2f} % mot vinnarodds)")
    if vikter:
        v = pd.DataFrame([x["vikter"] for x in vikter])
        print(f"\nBenter-vikter (snitt över {len(v)} träningar): modell {v['modell'].mean():.2f}, "
              f"odds {v['odds'].mean():.2f}, streck {v['streck'].mean():.2f}")
        print("  Hög modellvikt = modellen tillför något utöver marknaden. Negativ streckvikt = "
              "folket överstreckar.")
    print("\nObs: få omgångar ger stor slump. Lita på intervallen, inte på enskilda siffror.")
