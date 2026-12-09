"""Tester för rorelse.py: nya signaler och streckrörelser. Ingen nätverkstrafik, databas i minnet."""
import sqlite3
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import db
import rorelse

GID = "V75_2026-12-12_1_1"


def conn():
    c = sqlite3.connect(":memory:")
    c.executescript(db.SCHEMA)
    return c


def signal(c, avd, nr, runda, sig, ts):
    c.execute("INSERT INTO signalhistorik VALUES (?,?,?,?,?,?,?,?,?,?)",
              (GID, avd, nr, runda, sig, "lag", "[]", "", "[]", ts))


def spel(streck_odds):
    """streck_odds: {nr: (streck_andel, odds)} i en avdelning."""
    return {"id": GID, "races": [{"id": "2026-12-12_1_1", "date": "2026-12-12", "starts": [
        {"id": nr, "number": nr, "horse": {"id": nr, "name": f"H{nr}"},
         "pools": {"vinnare": {"odds": int(o * 100)}, "V75": {"betDistribution": int(s * 10000)}}}
        for nr, (s, o) in streck_odds.items()]}]}


def snapshot(c, ts, streck_odds):
    c.execute("INSERT INTO snapshots VALUES (?,?,?)", (GID, ts, db.pack(spel(streck_odds))))


class NyaSignaler(unittest.TestCase):
    def test_ny_i_senaste_rundan(self):
        c = conn()
        signal(c, 1, 1, "24", "neutral", "2026-12-11T15:00")
        signal(c, 1, 1, "3", "positiv", "2026-12-12T12:00")
        self.assertEqual(rorelse.nya_signaler(c, GID)[(1, 1)], {"signal": "positiv", "sedan": "3", "ny": True})

    def test_gammal_signal_ar_inte_ny(self):
        c = conn()
        for r, ts in (("48", "2026-12-10T15:00"), ("24", "2026-12-11T15:00"), ("3", "2026-12-12T12:00")):
            signal(c, 1, 2, r, "positiv", ts)
        self.assertEqual(rorelse.nya_signaler(c, GID)[(1, 2)], {"signal": "positiv", "sedan": "48", "ny": False})

    def test_bytt_riktning_rakna_fran_bytet(self):
        c = conn()
        signal(c, 1, 3, "48", "negativ", "2026-12-10T15:00")
        signal(c, 1, 3, "24", "positiv", "2026-12-11T15:00")
        signal(c, 1, 3, "3", "positiv", "2026-12-12T12:00")
        self.assertEqual(rorelse.nya_signaler(c, GID)[(1, 3)]["sedan"], "24")

    def test_neutral_nu_och_testrundor_ignoreras(self):
        c = conn()
        signal(c, 1, 4, "test", "positiv", "2026-12-09T10:00")
        signal(c, 1, 4, "3", "neutral", "2026-12-12T12:00")
        self.assertEqual(rorelse.nya_signaler(c, GID), {})

    def test_en_enda_runda_ar_inte_ny(self):
        c = conn()
        signal(c, 1, 5, "3", "positiv", "2026-12-12T12:00")
        self.assertFalse(rorelse.nya_signaler(c, GID)[(1, 5)]["ny"])


class Rorelser(unittest.TestCase):
    def test_streck_och_odds_fore_och_nu(self):
        c = conn()
        snapshot(c, "2026-12-11T14:00:00", {1: (0.10, 8.0), 2: (0.90, 1.2)})
        snapshot(c, "2026-12-12T02:00:00", {1: (0.12, 7.0), 2: (0.88, 1.2)})
        snapshot(c, "2026-12-12T14:00:00", {1: (0.20, 4.0), 2: (0.80, 1.4)})
        r = rorelse.rorelser(c, GID, timmar=24)
        self.assertAlmostEqual(r[(1, 1)]["streck_fore"], 0.10)
        self.assertAlmostEqual(r[(1, 1)]["streck_nu"], 0.20)
        self.assertAlmostEqual(r[(1, 1)]["odds_nu"], 4.0)
        self.assertAlmostEqual(r[(1, 1)]["timmar"], 24)
        storst = rorelse.storsta_rorelser(r)
        self.assertEqual([k for k, _ in storst], [(1, 1), (1, 2)])

    def test_platshallarodds_blir_nan(self):
        c = conn()
        snapshot(c, "2026-12-11T14:00:00", {1: (0.5, 99.99), 2: (0.5, 99.99)})
        snapshot(c, "2026-12-12T14:00:00", {1: (0.5, 2.0), 2: (0.5, 2.0)})
        r = rorelse.rorelser(c, GID)
        self.assertNotEqual(r[(1, 1)]["odds_fore"], r[(1, 1)]["odds_fore"])   # NaN

    def test_for_fa_snapshots(self):
        c = conn()
        snapshot(c, "2026-12-12T14:00:00", {1: (0.5, 2.0)})
        self.assertEqual(rorelse.rorelser(c, GID), {})


if __name__ == "__main__":
    unittest.main()
