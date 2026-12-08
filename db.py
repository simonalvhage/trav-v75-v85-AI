"""SQLite-lagring. Rå JSON sparas komprimerad så att features kan byggas om utan ny hämtning."""
from __future__ import annotations

import json
import pickle
import sqlite3
import zlib
from pathlib import Path

import pandas as pd

from common import now
from features import game_meta, parse_game

SCHEMA = """
CREATE TABLE IF NOT EXISTS dagar (datum TEXT PRIMARY KEY, hamtad TEXT);
CREATE TABLE IF NOT EXISTS spel (
    game_id TEXT PRIMARY KEY, speltyp TEXT, datum TEXT, meta TEXT, raw BLOB, hamtad TEXT);
CREATE TABLE IF NOT EXISTS snapshots (game_id TEXT, ts TEXT, raw BLOB, PRIMARY KEY (game_id, ts));
CREATE TABLE IF NOT EXISTS signaler (
    game_id TEXT, avd INTEGER, nr INTEGER, signal TEXT, sakerhet TEXT, kategorier TEXT,
    notering TEXT, kallor TEXT, skapad TEXT, PRIMARY KEY (game_id, avd, nr));
CREATE TABLE IF NOT EXISTS researchtext (game_id TEXT, avd INTEGER, text TEXT, skapad TEXT,
    PRIMARY KEY (game_id, avd));
CREATE TABLE IF NOT EXISTS researchutdrag (
    game_id TEXT, avd INTEGER, nr INTEGER, url TEXT, titel TEXT, datum TEXT, text TEXT, hamtad TEXT,
    PRIMARY KEY (game_id, avd, nr, url));
CREATE TABLE IF NOT EXISTS signalhistorik (
    game_id TEXT, avd INTEGER, nr INTEGER, runda TEXT, signal TEXT, sakerhet TEXT, kategorier TEXT,
    notering TEXT, kallor TEXT, skapad TEXT, PRIMARY KEY (game_id, avd, nr, runda));
CREATE TABLE IF NOT EXISTS prediktioner (
    game_id TEXT, avd INTEGER, nr INTEGER, p_modell REAL, p_slutlig REAL, streck REAL,
    odds REAL, vald INTEGER, skapad TEXT, PRIMARY KEY (game_id, avd, nr));
CREATE TABLE IF NOT EXISTS spelade (
    game_id TEXT PRIMARY KEY, skapad TEXT, rader INTEGER, kostnad_kr REAL, system TEXT,
    index8 REAL, xml TEXT, txt TEXT, facit_ratt INTEGER, facit_kr REAL);
CREATE TABLE IF NOT EXISTS steg (game_id TEXT, steg TEXT, klar TEXT, PRIMARY KEY (game_id, steg));
CREATE TABLE IF NOT EXISTS meta (nyckel TEXT PRIMARY KEY, varde TEXT);
CREATE TABLE IF NOT EXISTS hasthistorik (
    hast_id INTEGER PRIMARY KEY, senaste TEXT, antal INTEGER, raw BLOB, hamtad TEXT);
"""


def connect(path: str) -> sqlite3.Connection:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=300)          # vänta upp till 5 min på en annan skrivare
    conn.execute("PRAGMA journal_mode=WAL")             # läsare och skrivare blockerar inte varandra
    conn.executescript(SCHEMA)
    kolumner = {r[1] for r in conn.execute("PRAGMA table_info(spelade)")}
    if "forvantad_kr" not in kolumner:                      # nytt fält (papperspel)
        conn.execute("ALTER TABLE spelade ADD COLUMN forvantad_kr REAL")
        conn.commit()
    return conn


def pack(obj) -> bytes:
    return zlib.compress(json.dumps(obj, ensure_ascii=False).encode(), 6)


def unpack(blob: bytes):
    return json.loads(zlib.decompress(blob))


# ---------- spel ----------

def har_spel(conn, game_id: str) -> bool:
    return conn.execute("SELECT 1 FROM spel WHERE game_id=?", (game_id,)).fetchone() is not None


def spara_spel(conn, game: dict) -> None:
    m = game_meta(game)
    conn.execute("INSERT OR REPLACE INTO spel VALUES (?,?,?,?,?,?)",
                 (m["game_id"], m["speltyp"], m["datum"], json.dumps(m), pack(game),
                  now().isoformat(timespec="seconds")))
    conn.commit()


def hamta_spel(conn, game_id: str) -> dict | None:
    r = conn.execute("SELECT raw FROM spel WHERE game_id=?", (game_id,)).fetchone()
    return unpack(r[0]) if r else None


def omgangar(conn, speltyper=("V85", "V75"), fran: str = "0000", till: str = "9999") -> list[dict]:
    rows = conn.execute(
        f"SELECT meta FROM spel WHERE speltyp IN ({','.join('?' * len(speltyper))}) "
        "AND datum >= ? AND datum <= ? ORDER BY datum", (*speltyper, fran, till)).fetchall()
    return [json.loads(r[0]) for r in rows]


def dag_klar(conn, datum: str) -> bool:
    return conn.execute("SELECT 1 FROM dagar WHERE datum=?", (datum,)).fetchone() is not None


def markera_dag(conn, datum: str) -> None:
    conn.execute("INSERT OR REPLACE INTO dagar VALUES (?,?)", (datum, now().isoformat(timespec="seconds")))
    conn.commit()


def senaste_dag(conn) -> str | None:
    r = conn.execute("SELECT MAX(datum) FROM dagar").fetchone()
    return r[0] if r else None


# ---------- alla starter som DataFrame (med cache) ----------

def starter(conn, cache_dir: str) -> pd.DataFrame:
    """Alla starter i alla sparade spel, med formindata från hästhistoriken.
    Cachas i data/starter.pkl tills nya spel eller ny historik tillkommer."""
    from historik import add_historik_features
    nyckel = list(conn.execute("SELECT COUNT(*), MAX(hamtad) FROM spel").fetchone())
    nyckel += list(conn.execute("SELECT COUNT(*), MAX(hamtad) FROM hasthistorik").fetchone())
    cache = Path(cache_dir) / "starter.pkl"
    if cache.exists():
        with open(cache, "rb") as f:
            sparad = pickle.load(f)
        if sparad.get("nyckel") == nyckel and sparad.get("version") == 2:
            return sparad["df"]
    rader = []
    for (blob,) in conn.execute("SELECT raw FROM spel ORDER BY datum"):
        rader.extend(parse_game(unpack(blob)))
    df = pd.DataFrame(rader)
    if len(df):
        df = df.drop_duplicates("start_id", keep="last").reset_index(drop=True)
        df = add_historik_features(df, historik(conn, set(df["hast_id"].dropna().astype(int))))
    with open(cache, "wb") as f:
        pickle.dump({"nyckel": nyckel, "version": 2, "df": df}, f)
    return df


# ---------- hästhistorik ----------

def spara_historik(conn, hast_id: int, records: list, senaste: str) -> None:
    conn.execute("INSERT OR REPLACE INTO hasthistorik VALUES (?,?,?,?,?)",
                 (int(hast_id), senaste, len(records), pack(records),
                  now().isoformat(timespec="seconds")))


def historik_status(conn) -> dict[int, tuple[str, str]]:
    """hast_id -> (senaste lopp i historiken, hämtad)."""
    return {h: (s, t) for h, s, t in conn.execute("SELECT hast_id, senaste, hamtad FROM hasthistorik")}


def historik(conn, hastar: set[int] | None = None) -> dict[int, list]:
    """hast_id -> lista med tidigare lopp (rådata från ATG)."""
    ut = {}
    for h, blob in conn.execute("SELECT hast_id, raw FROM hasthistorik"):
        if hastar is None or h in hastar:
            ut[h] = unpack(blob)
    return ut


# ---------- övrigt ----------

def papperspel(conn) -> pd.DataFrame:
    """Alla system som spela har skapat, med facit när omgången är avgjord."""
    return pd.read_sql("SELECT game_id, skapad, rader, kostnad_kr, forvantad_kr, facit_ratt, facit_kr "
                       "FROM spelade ORDER BY game_id", conn)


def spara_snapshot(conn, game: dict) -> None:
    conn.execute("INSERT OR REPLACE INTO snapshots VALUES (?,?,?)",
                 (game["id"], now().isoformat(timespec="seconds"), pack(game)))
    conn.commit()


def senaste_snapshot_ts(conn, game_id: str) -> str | None:
    r = conn.execute("SELECT MAX(ts) FROM snapshots WHERE game_id=?", (game_id,)).fetchone()
    return r[0] if r else None


def steg_klart(conn, game_id: str, steg: str) -> bool:
    return conn.execute("SELECT 1 FROM steg WHERE game_id=? AND steg=?", (game_id, steg)).fetchone() is not None


def markera_steg(conn, game_id: str, steg: str) -> None:
    conn.execute("INSERT OR REPLACE INTO steg VALUES (?,?,?)", (game_id, steg, now().isoformat(timespec="seconds")))
    conn.commit()


def meta_get(conn, nyckel: str) -> str | None:
    r = conn.execute("SELECT varde FROM meta WHERE nyckel=?", (nyckel,)).fetchone()
    return r[0] if r else None


def meta_set(conn, nyckel: str, varde: str) -> None:
    conn.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (nyckel, varde))
    conn.commit()
