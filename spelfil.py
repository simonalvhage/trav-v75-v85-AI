"""Export: ATG-spelfil (XML för filinlämning) och läsbar txt med systemet.

Format enligt ATG:s filbetting-schema (atg_filebetting.xsd 1.8.x) så som öppna projekt
använder det: v85Coupon (8 avd) / v75Coupon (7 avd), 15 positioner per avdelning,
inget trackcode, CRC-16/ARC-checksumma sist i filnamnet. Radpriset står inte i filen.
Ladda upp på atg.se/spel/reducerat -> Filinlämning. ATG kontrollerar filen innan du betalar.
"""
from __future__ import annotations

import itertools
from pathlib import Path

from common import now
from system import MAX_NR

XSD = "https://www.atg.se/services/schemas/filebet/1.8.4/atg_filebetting.xsd"
KUPONG = {"V85": ("v85Coupon", 8), "V75": ("v75Coupon", 7)}


def crc16_arc(data: bytes) -> int:
    crc = 0
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return crc


def marks(valda: list[int]) -> str:
    for n in valda:
        if not 1 <= n <= MAX_NR:
            raise ValueError(f"Startnummer {n} går inte att lämna in (max {MAX_NR}).")
    return "".join("1" if n in valda else "0" for n in range(1, MAX_NR + 1))


def xml(game_id: str, valda_nr: list[list[int]]) -> str:
    typ, datum = game_id.split("_")[0], game_id.split("_")[1]
    if typ not in KUPONG:
        raise ValueError(f"Spelfil stöds bara för {', '.join(KUPONG)}.")
    element, avd = KUPONG[typ]
    if len(valda_nr) != avd:
        raise ValueError(f"{typ} kräver {avd} avdelningar, fick {len(valda_nr)}.")
    t = now()
    legs = "\n".join(f'      <leg legno="{i}" marks="{marks(v)}"/>' for i, v in enumerate(valda_nr, 1))
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<issuer xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" '
        f'xsi:noNamespaceSchemaLocation="{XSD}" company="Privat" product="v85" version="1.0" '
        f'createddate="{t:%Y-%m-%d}" createdtime="{t:%H:%M:%S}" '
        f'schemaversion="ATG File Betting XSD ver 1.8">\n'
        '  <betcoupons>\n'
        f'    <{element} couponid="1" date="{datum}" betmultiplier="1">\n'
        f'{legs}\n'
        f'    </{element}>\n'
        '  </betcoupons>\n'
        '</issuer>\n')


def skriv_xml(game_id: str, valda_nr: list[list[int]], mapp: str) -> Path:
    innehall = xml(game_id, valda_nr).encode("utf-8")
    typ, datum = game_id.split("_")[0].lower(), game_id.split("_")[1]
    Path(mapp).mkdir(parents=True, exist_ok=True)
    p = Path(mapp) / f"{typ}_{datum}_{crc16_arc(innehall):04x}.xml"
    p.write_bytes(innehall)
    return p


def exportrad(valda_nr: list[list[int]]) -> str:
    return " | ".join(f"{i}: {','.join(map(str, v))}" for i, v in enumerate(valda_nr, 1))


def skriv_txt(game_id: str, rubrik: str, valda_nr: list[list[int]], tabell: list[list[dict]],
              sammanfattning: list[str], mapp: str) -> Path:
    """tabell: per avdelning en lista av {'nr','hast','kusk','p','s','odds','vald','signal'}."""
    rader = [rubrik, *sammanfattning, "", f"Exportrad: {exportrad(valda_nr)}", ""]
    for i, avd in enumerate(tabell, 1):
        rader.append(f"Avd {i}")
        rader.append(f"  {'':2}{'Nr':>3}  {'Häst':<22}{'Modell':>7}{'Streck':>8}{'Odds':>9}{'Värde':>7}  Signal")
        for h in sorted(avd, key=lambda x: -x["p"]):
            varde = h["p"] / h["s"] if h["s"] > 0 else float("inf")
            rader.append(
                f"  {'*' if h['vald'] else ' ':2}{h['nr']:>3}  {h['hast'][:21]:<22}{h['p']:>7.1%}"
                f"{h['s']:>8.1%}{h['odds']:>9.2f}{varde:>7.2f}  {h.get('signal', '')}")
        rader.append("")
    rader.append("* = med i systemet. Värde = modell/streck (>1 = understreckad enligt modellen).")
    Path(mapp).mkdir(parents=True, exist_ok=True)
    p = Path(mapp) / f"{game_id}_system.txt"
    p.write_text("\n".join(rader) + "\n", encoding="utf-8")
    return p


def skriv_radfil(game_id: str, valda_nr: list[list[int]], mapp: str) -> Path:
    """Alla rader i systemet, en per rad: 4,1,2,6,1,3,4,1"""
    p = Path(mapp) / f"{game_id}_rader.txt"
    with open(p, "w", encoding="utf-8") as f:
        for rad in itertools.product(*valda_nr):
            f.write(",".join(map(str, rad)) + "\n")
    return p
