"""Skuggtest: ett andra system som INTE spelas, för att jämföra i efterhand (30 dec 2026).

Vid spelfilen (~35 min före första start) är V75/V85-strecket nästan slutligt för alla avdelningar,
men vinnaroddsen för de senare avdelningarna är tunna (deras lopp går upp till 3 h senare).
Modellen tränas på slutodds. Skuggan matar modellen med
    odds_q = vinnarodds^a · streck^(1-a)        (a = [skugga] odds_andel, standard 0.75)
i stället för bara vinnaroddsen. Allt annat (signaler, budget, strategi) är som i det riktiga spelet.
Bakgrund: /root/v85-exp/genomgang_streckodds.py (+0,033 log loss på 15 omgångar, inte synligt i systemen).

Sparas i tabellerna skuggspel och skuggprediktioner. Jämför med det spelade: python skugga.py
"""
from __future__ import annotations

import json
import sqlite3

import numpy as np

import modell
import signaler
from backtest import avdelningar
from common import log, now
from features import add_race_features
from system import bygg_system, ratt_per_klass, utdelning_kr

VARIANT = "odds_streck"
SCHEMA = """
CREATE TABLE IF NOT EXISTS skuggspel (
    game_id TEXT, variant TEXT, skapad TEXT, odds_andel REAL, rader INTEGER, kostnad_kr REAL,
    system TEXT, PRIMARY KEY (game_id, variant));
CREATE TABLE IF NOT EXISTS skuggprediktioner (
    game_id TEXT, variant TEXT, avd INTEGER, nr INTEGER, p_modell REAL, p_slutlig REAL,
    vald INTEGER, PRIMARY KEY (game_id, variant, avd, nr));
"""


def blanda_odds(df, odds_andel: float):
    """Marknadschans per häst: vinnarodds^a · streck^(1-a), normerat per lopp."""
    s = df["streck"].fillna(0).clip(lower=0.002)
    s = s / s.groupby(df["race_id"]).transform("sum")
    q = df["odds_q"] ** odds_andel * s ** (1 - odds_andel)
    return q / q.groupby(df["race_id"]).transform("sum")


def berakna(df, b, info: dict, cols: list[str], sig: dict, vikt: float, kalla: str,
            max_rader: int, R: float, cfg: dict, odds_andel: float):
    """Samma steg som spela.kor men med blandad oddsindata. df = spelas rader (utan strukna)."""
    d = df.copy()
    d["odds"] = 1.0 / blanda_odds(d, odds_andel).clip(lower=1e-4)
    d = add_race_features(d)
    d["p_modell"] = modell.prediktera(b, d, cols)
    if kalla == "benter":
        d["p_modell"] = modell.kombinera(info, d, d["p_modell"].to_numpy())
    juster = [signaler.justering(sig.get((int(a), int(n))), vikt) for a, n in zip(d["avd"], d["nr"])]
    d["p"] = d["p_modell"] * np.array(juster)
    d["p"] = d["p"] / d.groupby("race_id")["p"].transform("sum")
    avd = avdelningar(d, "p")
    val, _ = bygg_system(avd, max_rader, R, cfg["spel"]["max_hastar_per_avd"], None,
                         cfg["spel"].get("max_varde", 3.0), "traff")
    return d, avd, val, [a.nr[v].tolist() for a, v in zip(avd, val)]


def spara(conn, game_id: str, d, avd, val, valda, radpris: float, odds_andel: float) -> None:
    conn.executescript(SCHEMA)
    rader = int(np.prod([len(v) for v in valda]))
    for (_, g), a, v in zip(d.sort_values(["avd", "nr"]).groupby("avd", sort=True), avd, val):
        for i, (_, h) in enumerate(g.iterrows()):
            conn.execute("INSERT OR REPLACE INTO skuggprediktioner VALUES (?,?,?,?,?,?,?)",
                         (game_id, VARIANT, int(h["avd"]), int(h["nr"]), float(h["p_modell"]),
                          float(a.p[i]), int(i in v)))
    conn.execute("INSERT OR REPLACE INTO skuggspel VALUES (?,?,?,?,?,?,?)",
                 (game_id, VARIANT, now().isoformat(timespec="seconds"), odds_andel, rader,
                  rader * radpris, json.dumps(valda)))
    conn.commit()


def kor(conn, cfg: dict, game_id: str, df, b, info: dict, cols: list[str], sig: dict, vikt: float,
        kalla: str, max_rader: int, R: float, radpris: float, valda_spelat: list) -> list | None:
    """Anropas från spela.kor efter att det riktiga spelet sparats."""
    sk = cfg.get("skugga") or {}
    if not sk.get("aktiv", False):
        return None
    if cfg["spel"].get("mal", "traff") != "traff" or not info.get("anvand_odds"):
        log("Skugga: hoppar över (kräver mal = traff och en modell med odds)")
        return None
    a = float(sk.get("odds_andel", 0.75))
    d, avd, val, valda = berakna(df, b, info, cols, sig, vikt, kalla, max_rader, R, cfg, a)
    spara(conn, game_id, d, avd, val, valda, radpris, a)
    lika = sum(sorted(x) == sorted(y) for x, y in zip(valda, valda_spelat))
    rader = int(np.prod([len(v) for v in valda]))
    log(f"Skugga ({VARIANT}, odds {a:.2f}): {rader} rader, {rader * radpris:.2f} kr, "
        f"{lika} av {len(valda)} avd som spelat: " + " | ".join(",".join(map(str, v)) for v in valda))
    return valda


# ---------- jämförelse i efterhand ----------

def rapport(conn) -> None:
    """Skuggan mot det spelade: rätt, utdelning och log loss (vinnarens chans) per omgång."""
    try:
        rader = conn.execute("SELECT k.game_id, k.system, s.system, s.kostnad_kr, k.kostnad_kr, m.meta "
                             "FROM skuggspel k JOIN spelade s USING (game_id) JOIN spel m USING (game_id) "
                             "WHERE k.variant=? ORDER BY k.game_id", (VARIANT,)).fetchall()
    except sqlite3.OperationalError:
        print("Inga skuggspel än.")
        return
    tot = {"spelat_ins": 0.0, "spelat_kr": 0.0, "skugga_ins": 0.0, "skugga_kr": 0.0, "ll_spelat": [], "ll_skugga": []}
    print(f"{'Omgång':<22}{'Spelat':>14}{'Skugga':>14}{'LL spelat':>11}{'LL skugga':>11}")
    for gid, sys_k, sys_s, kost_s, kost_k, meta in rader:
        m = json.loads(meta)
        if not m.get("utdelning"):
            print(f"{gid:<22}{'(ej avgjord)':>14}")
            continue
        res = []
        for valda in (json.loads(sys_s), json.loads(sys_k)):
            ratt = ratt_per_klass(valda, m["vinnare"])
            res.append((max(ratt) if ratt else 0, utdelning_kr(ratt, m)))
        ll = []
        for tabell, villkor in (("prediktioner", ""), ("skuggprediktioner", " AND variant=?")):
            arg = (gid,) + ((VARIANT,) if villkor else ())
            p = {(a, n): x for a, n, x in conn.execute(
                f"SELECT avd, nr, p_slutlig FROM {tabell} WHERE game_id=?{villkor}", arg)}
            v = [max([p.get((a, n), 0.0) for n in w] + [1e-6]) for a, w in enumerate(m["vinnare"], start=1)]
            ll.append(float(-np.mean(np.log(np.clip(v, 1e-6, 1)))))
        tot["spelat_ins"] += kost_s; tot["spelat_kr"] += res[0][1]
        tot["skugga_ins"] += kost_k; tot["skugga_kr"] += res[1][1]
        tot["ll_spelat"].append(ll[0]); tot["ll_skugga"].append(ll[1])
        print(f"{gid:<22}{res[0][0]:>4} r {res[0][1]:>6.0f} kr{res[1][0]:>4} r {res[1][1]:>6.0f} kr"
              f"{ll[0]:>11.3f}{ll[1]:>11.3f}")
    if tot["ll_spelat"]:
        print(f"\nTotalt {len(tot['ll_spelat'])} omgångar: spelat {tot['spelat_ins']:.0f} kr -> {tot['spelat_kr']:.0f} kr, "
              f"skugga {tot['skugga_ins']:.0f} kr -> {tot['skugga_kr']:.0f} kr")
        print(f"Log loss (vinnarens chans efter signaler, lägre = bättre): spelat {np.mean(tot['ll_spelat']):.4f}, "
              f"skugga {np.mean(tot['ll_skugga']):.4f}")


if __name__ == "__main__":
    from common import load_config
    cfg = load_config("config.toml")
    rapport(sqlite3.connect(f"file:{cfg['data']['db']}?mode=ro", uri=True))
