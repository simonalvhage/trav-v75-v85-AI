"""Tester för epost.py (skickar inget, ingen nätverkstrafik)."""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import epost

CFG = {"epost": {"server": "smtp.example.se", "port": 465, "anvandare": "a@example.se",
                 "fran": "a@example.se", "till": "b@example.se", "losenord_fil": "/finns/inte"}}


class Epost(unittest.TestCase):
    def test_inaktiv_utan_mottagare(self):
        self.assertFalse(epost.aktiv({}))
        self.assertFalse(epost.skicka({"epost": {"server": "x", "till": ""}}, "a", "b"))

    def test_bilagor_och_rubriker(self):
        with tempfile.TemporaryDirectory() as d:
            x = Path(d) / "v75_2026-12-19_abcd.xml"; x.write_text("<xml/>")
            t = Path(d) / "V75_system.txt"; t.write_text("system")
            m = epost.bygg(CFG, "V75 klar", "text", [x, t, Path(d) / "saknas.xml"])
        self.assertEqual(m["To"], "b@example.se")
        namn = [a.get_filename() for a in m.iter_attachments()]
        self.assertEqual(namn, ["v75_2026-12-19_abcd.xml", "V75_system.txt"])

    def test_kupongtext_med_hastnamn(self):
        tabell = [[{"nr": 8, "hast": "Åtta"}, {"nr": 2, "hast": "Två"}], [{"nr": 5, "hast": "Fem"}, {"nr": 8, "hast": "Ätta"}]]
        t = epost.kupongtext("V75 Solvalla", [[8], [5, 8]], tabell, ["144 rader"])
        self.assertIn("Avd 1: 8 Åtta", t)
        self.assertIn("Avd 2: 5 Fem, 8 Ätta", t)
        self.assertIn("Exportrad: 1: 8 | 2: 5,8", t)


if __name__ == "__main__":
    unittest.main()
