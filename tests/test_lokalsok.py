"""Tester för lokal research: uppdelning per häst, datumfilter och rättvis fördelning.
Kör: .venv/bin/python -m unittest discover -s tests -v (ingen nätverkstrafik)."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import lokalsok

HASTAR = [{"nr": 2, "namn": "Lucky Silver", "tranare": ""},
          {"nr": 6, "namn": "Graces Bird", "tranare": ""},
          {"nr": 9, "namn": "Lainy K.W.", "tranare": ""}]

# Som Aftonbladets V75-analys 5 dec 2026: kommentaren om Plassen gäller Graces Bird, inte Lucky Silver.
ARTIKEL = """6 Graces Bird har gått bra och senast klättrade hon i rygg på vinnande Lucky Silver.
Jag tror Fredrik Plassen spänner bågen och laddar rejält för att köra i tät denna gången.
Lainy K.W. blev ett av omgångens stora drag senast efter ett vasst avslut i starten innan.
Medeldistans ser jag som plus och hon hanterar skor runt om på ett bra sätt. Tipsetta."""


def race(hastar=HASTAR, datum="2026-12-05"):
    return {"date": datum, "starts": [{"number": h["nr"], "horse": {"name": h["namn"]}} for h in hastar]}


class Uppdelning(unittest.TestCase):
    def test_stycke_hamnar_hos_ratt_hast(self):
        d = lokalsok.stycken_per_hast(ARTIKEL, HASTAR, 1500)
        self.assertIn("Plassen", d[6])
        self.assertIn("Tipsetta", d[9])
        self.assertNotIn("Tipsetta", d[6])           # stycket efter nämner en annan häst
        self.assertNotIn("Lainy", d[6])

    def test_fortsattning_inte_till_annan_hast(self):
        # Lucky Silver nämns bara i förbigående: får stycket, märkt, men inte Plassen-raden efter
        d = lokalsok.stycken_per_hast(ARTIKEL, HASTAR, 1500)
        self.assertTrue(d[2].startswith("[nämner även: 6 Graces Bird]"))
        self.assertNotIn("Plassen", d[2])

    def test_namn_som_ord_i_annat_ord_matchar_inte(self):
        d = lokalsok.stycken_per_hast("Graces Birdie var en helt annan häst i ett annat lopp i fjol.",
                                      HASTAR, 1500)
        self.assertEqual(d, {})

    def test_gamla_utdrag_slangs(self):
        ins = lokalsok.Insamling(HASTAR, "2026-10-06")
        self.assertEqual(ins.lagg("u1", "t", "2026-09-01", {6: "gammal text"}), 0)
        self.assertEqual(ins.lagg("u2", "t", "2026-11-30", {6: "ny text"}), 1)
        self.assertEqual(ins.lagg("u3", "t", "", {6: "odaterad text"}), 1)
        self.assertEqual(ins.antal(6), 2)


class Fordelning(unittest.TestCase):
    def test_fordela(self):
        self.assertEqual(lokalsok.fordela({1: 100, 2: 5000, 3: 5000}, 3000), {1: 100, 2: 1450, 3: 1450})
        self.assertEqual(lokalsok.fordela({1: 10, 2: 20}, 1000), {1: 10, 2: 20})

    def test_alla_hastar_far_plats(self):
        hastar = [{"nr": i, "namn": f"Häst Nummer{i}", "tranare": ""} for i in range(1, 13)]
        poster = [{"nr": i, "url": f"u{i}-{k}", "titel": "", "datum": "2026-12-01", "text": "x" * 1500}
                  for i in range(1, 13) for k in range(3)]
        text = lokalsok.underlag(poster, race(hastar), 20000)
        for i in range(1, 13):
            avsnitt = text.split(f"## {i}. Häst Nummer{i}")[1].split("## ")[0]
            self.assertIn("Källa", avsnitt, f"häst {i} fick inget")
        self.assertLess(text.count("x"), 20001)

    def test_nyaste_forst(self):
        poster = [{"nr": 6, "url": "gammal", "titel": "", "datum": "2026-11-01", "text": "A"},
                  {"nr": 6, "url": "ny", "titel": "", "datum": "2026-12-03", "text": "B"}]
        text = lokalsok.underlag(poster, race(), 20000)
        self.assertLess(text.index("ny"), text.index("gammal"))
        self.assertIn("## 2. Lucky Silver\n\nInget hittat.", text)


if __name__ == "__main__":
    unittest.main()
