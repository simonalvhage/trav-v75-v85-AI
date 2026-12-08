"""Tester för spelregler och spelfil. Kör: .venv/bin/python -m unittest discover -s tests -v

Reglerna är kontrollerade mot ATG 16 nov 2026 (pressmeddelande 17/9 2026 om V75, atg.se/V85).
Spelfilen: V75 enligt ATG:s XSD 1.8.4 (v75Coupon, 7 leg, marks [0-1]{15}); V85 finns inte i
XSD:n men v85-filen från 14/11 2026 är uppladdad och godkänd hos ATG.
"""
import re
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import spelfil
import spelformer

XSD_FIL = Path(__file__).resolve().parent / "atg_filebetting.xsd"


class Regler(unittest.TestCase):
    def test_nya_v75(self):
        r = spelformer.regel("V75", "2026-11-28")
        self.assertEqual(r["avd"], 7)
        self.assertEqual(r["radpris"], 0.60)
        self.assertEqual(r["andelar"], {7: 0.40, 6: 0.20, 5: 0.40})
        self.assertEqual(r["jackpot"], {7: 15.0, 6: 15.0, 5: 15.0})

    def test_gamla_v75(self):
        self.assertEqual(spelformer.regel("V75", "2025-10-18")["radpris"], 0.50)
        self.assertEqual(spelformer.regel("V75", "2026-11-27")["radpris"], 0.50)

    def test_v85(self):
        r = spelformer.regel("V85", "2026-11-21")
        self.assertEqual(r["avd"], 8)
        self.assertEqual(r["radpris"], 0.50)
        self.assertEqual(r["andelar"], {8: 0.30, 7: 0.20, 6: 0.15, 5: 0.35})
        self.assertEqual(spelformer.regel("V85", "2025-11-01")["andelar"][8], 0.35)

    def test_andelar_summerar_till_ett(self):
        for perioder in spelformer.REGLER.values():
            for r in perioder:
                self.assertAlmostEqual(sum(r["andelar"].values()), 1.0)
                self.assertEqual(max(r["andelar"]), r["avd"])

    def test_potter(self):
        r = spelformer.regel("V75", "2026-11-28")
        pot = spelformer.potter_kr(r, 100e6, jackpot_kr=10e6)
        self.assertAlmostEqual(pot[7], 100e6 * 0.65 * 0.40 + 10e6)
        self.assertAlmostEqual(sum(pot.values()), 100e6 * 0.65 + 10e6)

    def test_okand_spelform(self):
        with self.assertRaises(ValueError):
            spelformer.regel("V86", "2026-11-18")


class Spelfil(unittest.TestCase):
    V75 = [[1, 3, 6], [4], [2, 4], [3, 4, 7], [3], [3, 10, 11], [15]]
    # Systemet 14/11 2026 – filen som laddades upp och godkändes hos ATG.
    V85 = [[1, 3, 6], [4], [2, 4], [3, 4, 7], [3], [3, 10, 11], [1, 3, 6], [3]]
    V85_MARKS = ["101001000000000", "000100000000000", "010100000000000", "001100100000000",
                 "001000000000000", "001000000110000", "101001000000000", "001000000000000"]

    def _kupong(self, game_id, valda, element, avd):
        rot = ET.fromstring(spelfil.xml(game_id, valda))
        self.assertEqual(rot.tag, "issuer")
        self.assertEqual(rot.get("schemaversion"), "ATG File Betting XSD ver 1.8")
        kuponger = list(rot.find("betcoupons"))
        self.assertEqual([k.tag for k in kuponger], [element])
        k = kuponger[0]
        self.assertEqual(k.get("date"), game_id.split("_")[1])
        self.assertEqual(k.get("couponid"), "1")
        self.assertEqual(k.get("betmultiplier"), "1")
        self.assertIsNone(k.get("trackcode"))
        legs = k.findall("leg")
        self.assertEqual([l.get("legno") for l in legs], [str(i) for i in range(1, avd + 1)])
        for l, v in zip(legs, valda):
            self.assertRegex(l.get("marks"), r"^[01]{15}$")
            self.assertEqual([i + 1 for i, c in enumerate(l.get("marks")) if c == "1"], sorted(v))
        return legs

    def test_v75_kupong(self):
        self._kupong("V75_2026-11-28_5_5", self.V75, "v75Coupon", 7)

    def test_v85_kupong_som_godkand_fil(self):
        legs = self._kupong("V85_2026-11-14_14_5", self.V85, "v85Coupon", 8)
        self.assertEqual([l.get("marks") for l in legs], self.V85_MARKS)

    def test_fel_antal_avdelningar(self):
        with self.assertRaises(ValueError):
            spelfil.xml("V75_2026-11-28_5_5", self.V85)
        with self.assertRaises(ValueError):
            spelfil.xml("V86_2026-11-18_40_1", self.V85)

    def test_startnummer_over_15(self):
        with self.assertRaises(ValueError):
            spelfil.marks([16])

    def test_crc16_arc(self):
        self.assertEqual(spelfil.crc16_arc(b"123456789"), 0xBB3D)   # standardens kontrollvärde

    def test_filnamn_har_checksumma(self):
        with tempfile.TemporaryDirectory() as mapp:
            p = spelfil.skriv_xml("V75_2026-11-28_5_5", self.V75, mapp)
            m = re.fullmatch(r"v75_2026-11-28_([0-9a-f]{4})\.xml", p.name)
            self.assertTrue(m, p.name)
            self.assertEqual(int(m.group(1), 16), spelfil.crc16_arc(p.read_bytes()))

    def test_v75_mot_atg_xsd(self):
        """Validerar mot ATG:s officiella schema om xmlschema och tests/atg_filebetting.xsd finns."""
        try:
            import xmlschema
        except ImportError:
            self.skipTest("xmlschema inte installerat")
        if not XSD_FIL.exists():
            self.skipTest(f"{XSD_FIL.name} saknas")
        xmlschema.XMLSchema(str(XSD_FIL)).validate(spelfil.xml("V75_2026-11-28_5_5", self.V75))


if __name__ == "__main__":
    unittest.main()
