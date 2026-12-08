"""Test av live-oddsen: ATG:s platshållare 99,99 tidigt i veckan."""
import math
import sys
import unittest
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from features import fyll_odds_med_streck


class Platshallare(unittest.TestCase):
    def test_9999_med_streck_ersatts_i_hela_loppet(self):
        df = pd.DataFrame({"race_id": [1, 1, 1, 2, 2], "odds": [99.99, 3.36, 4.52, 2.0, 99.99],
                           "streck": [0.123, 0.436, 0.064, 0.6, 0.003]})
        ut, n = fyll_odds_med_streck(df)
        self.assertEqual(n, 1)                                       # bara lopp 1
        self.assertAlmostEqual(ut["odds"][0], round(1 / 0.123, 2))
        self.assertAlmostEqual(ut["odds"][1], round(1 / 0.436, 2))
        self.assertEqual(ut["odds"][4], 99.99)                       # riktig skräll i lopp 2 behålls

    def test_saknade_odds_som_forut(self):
        df = pd.DataFrame({"race_id": [1, 1], "odds": [math.nan, 5.0], "streck": [0.3, 0.25]})
        ut, n = fyll_odds_med_streck(df)
        self.assertEqual(n, 1)
        self.assertAlmostEqual(ut["odds"][1], 4.0)                   # hela loppet från strecken


if __name__ == "__main__":
    unittest.main()
