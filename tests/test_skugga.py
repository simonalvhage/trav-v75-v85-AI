"""Tester för skugga.py: blandad oddsindata och att skuggsystemet sparas. Ingen nätverkstrafik, databas i minnet."""
import sqlite3
import sys
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import db
import skugga
from features import RELATIVA

CFG = {"spel": {"mal": "traff", "max_hastar_per_avd": 8, "max_varde": 3.0},
       "skugga": {"aktiv": True, "odds_andel": 0.75}}


class Falsk:
    """Låtsasmodell: vinstchansen = oddsindatan (odds_q)."""
    def predict(self, X):
        return X["odds_q"].to_numpy()


def omgang(avd=7, hastar=6, seed=0):
    rng = np.random.default_rng(seed)
    rader = []
    for a in range(1, avd + 1):
        odds = rng.uniform(2, 30, hastar)
        streck = rng.dirichlet(np.ones(hastar))
        for i in range(hastar):
            rader.append({"race_id": f"r{a}", "avd": a, "nr": i + 1, "hast": f"H{a}{i}", "odds": odds[i],
                          "streck": streck[i], **{f: 0.0 for f in RELATIVA}})
    df = pd.DataFrame(rader)
    inv = 1 / df["odds"]
    df["odds_q"] = inv / inv.groupby(df["race_id"]).transform("sum")
    return df


class BlandaOdds(unittest.TestCase):
    def test_hela_vikten_pa_odds_ger_oddschansen(self):
        df = omgang()
        np.testing.assert_allclose(skugga.blanda_odds(df, 1.0), df["odds_q"])

    def test_ingen_vikt_pa_odds_ger_strecket(self):
        df = omgang()
        s = df["streck"].clip(lower=0.002)          # samma golv som i resten av koden
        s = s / s.groupby(df["race_id"]).transform("sum")
        np.testing.assert_allclose(skugga.blanda_odds(df, 0.0), s)

    def test_summa_ett_per_lopp(self):
        df = omgang()
        q = skugga.blanda_odds(df, 0.75)
        np.testing.assert_allclose(q.groupby(df["race_id"]).sum(), 1.0)
        self.assertTrue((q > 0).all())


class Kor(unittest.TestCase):
    def setUp(self):
        self.c = sqlite3.connect(":memory:")
        self.c.executescript(db.SCHEMA)

    def tearDown(self):
        self.c.close()

    def kor(self, cfg):
        df = omgang()
        spelat = [[1]] * 7
        return skugga.kor(self.c, cfg, "V75_2026-12-30_1_1", df, Falsk(), {"anvand_odds": True}, ["odds_q"],
                          {}, 1.0, "modell", 200, 1e6, 0.5, spelat)

    def test_sparar_system_och_prediktioner(self):
        valda = self.kor(CFG)
        self.assertEqual(len(valda), 7)
        rader, kostnad = self.c.execute("SELECT rader, kostnad_kr FROM skuggspel").fetchone()
        self.assertEqual(rader, int(np.prod([len(v) for v in valda])))
        self.assertLessEqual(kostnad, 100)
        p = pd.read_sql("SELECT avd, p_slutlig, vald FROM skuggprediktioner", self.c)
        self.assertEqual(len(p), 42)
        np.testing.assert_allclose(p.groupby("avd").p_slutlig.sum(), 1.0)
        self.assertEqual(int(p.vald.sum()), sum(len(v) for v in valda))

    def test_avstangd_gor_ingenting(self):
        self.assertIsNone(self.kor({**CFG, "skugga": {"aktiv": False}}))
        self.assertIsNone(self.c.execute("SELECT name FROM sqlite_master WHERE name='skuggspel'").fetchone())


if __name__ == "__main__":
    unittest.main()
