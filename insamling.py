"""Datainsamling: historik (backfill), löpande uppdatering och snapshots av streck/odds."""
from __future__ import annotations

from datetime import date, timedelta

import db
from atg import Atg
from common import log, now


def backfill(conn, atg: Atg, speltyper: list[str], fran: str, till: str) -> int:
    """Hämtar alla avgjorda spel av valda typer mellan två datum. Kan avbrytas och startas om."""
    d0, d1 = date.fromisoformat(fran), date.fromisoformat(till)
    idag = now().date()
    dagar = (d1 - d0).days + 1
    nya = 0
    log(f"Backfill {fran} .. {till} ({dagar} dagar, typer {', '.join(speltyper)})")
    if atg.min_interval and dagar > 60:
        log(f"Beräknad tid: ca {dagar * 1.35 * atg.min_interval / 60:.0f} min. Avbryt med Ctrl+C, "
            "kör samma kommando igen för att fortsätta.")
    for i in range(dagar):
        d = (d0 + timedelta(days=i)).isoformat()
        if db.dag_klar(conn, d):
            continue
        kal = atg.kalender(d) or {}
        allt_klart = True
        for typ in speltyper:
            for g in (kal.get("games") or {}).get(typ) or []:
                gid = g.get("id")
                if not gid or db.har_spel(conn, gid):
                    continue
                if g.get("status") != "results":
                    allt_klart = False
                    continue
                spel = atg.spel(gid)
                if spel and spel.get("status") == "results":
                    db.spara_spel(conn, spel)
                    nya += 1
                else:
                    allt_klart = False
        if allt_klart and date.fromisoformat(d) < idag:
            db.markera_dag(conn, d)
        if i % 30 == 0 or i == dagar - 1:
            log(f"  {d}: {i + 1}/{dagar} dagar, {nya} nya spel, {atg.anrop} anrop")
    log(f"Klart: {nya} nya spel sparade.")
    return nya


def uppdatera(conn, atg: Atg, speltyper: list[str]) -> int:
    """Hämtar nya avgjorda spel sedan senaste körning (tre dagars överlapp)."""
    senast = db.senaste_dag(conn)
    igar = (now().date() - timedelta(days=1)).isoformat()
    if not senast:
        fran = (now().date() - timedelta(days=14)).isoformat()
    else:
        fran = (date.fromisoformat(senast) - timedelta(days=3)).isoformat()
    for d in range((date.fromisoformat(igar) - date.fromisoformat(fran)).days + 1):
        dag = (date.fromisoformat(fran) + timedelta(days=d)).isoformat()
        conn.execute("DELETE FROM dagar WHERE datum=?", (dag,))   # titta igen på överlappet
    conn.commit()
    return backfill(conn, atg, speltyper, fran, igar)


def snapshot(conn, atg: Atg, game_id: str | None = None) -> dict | None:
    """Sparar en omgångs streck/odds/omsättning just nu (standard: nästa V75/V85)."""
    import spelformer
    if game_id is None:
        nasta = spelformer.nasta_spel(atg)
        if not nasta:
            log("Ingen kommande omgång.")
            return None
        game_id = nasta["id"]
    spel = atg.spel(game_id)
    if spel:
        db.spara_snapshot(conn, spel)
        log(f"Snapshot sparad för {game_id}")
    return spel


def sena_snapshots(conn, atg: Atg, game_id: str, minuter=(60, 30, 15, 10, 5, 2)) -> int:
    """Väntar och sparar snapshots X minuter före första start. Avslutas efter sista."""
    import time

    from common import parse_atg_time
    sparade = 0
    kvar = sorted(minuter, reverse=True)
    while kvar:
        spel = atg.spel(game_id) or {}
        race0 = (spel.get("races") or [{}])[0]
        start_s = race0.get("startTime") or race0.get("scheduledStartTime")
        if not start_s or spel.get("status") == "results":
            break
        start = parse_atg_time(start_s)          # läses om varje varv (starttiden kan flyttas)
        kvar_min = (start - now()).total_seconds() / 60
        while kvar and kvar_min < kvar[0] - 1:   # passerade mål hoppas över
            kvar.pop(0)
        if not kvar or kvar_min <= 0:
            break
        if kvar_min <= kvar[0]:
            db.spara_snapshot(conn, spel)
            sparade += 1
            log(f"Snapshot T-{kvar[0]} min ({game_id})")
            kvar.pop(0)
            continue
        time.sleep(min(300, max(5, (kvar_min - kvar[0]) * 60)))   # högst ett anrop per 5 min
    return sparade
