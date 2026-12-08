#!/usr/bin/env python3
"""V85-verktyget. Kör `python v85.py --help` för alla kommandon.

  backfill      samla historik från ATG (första gången, tar ca 1 h)
  historik      hämta hästarnas tidigare lopp (formindata, ca 4-8 h första gången)
  uppdatera     hämta nya resultat + rätta dina spelade system
  traena        träna modellen på all historik
  backtest      simulera tidigare omgångar med riktig utdelning
  info          visa nästa V75/V85 med streck, odds och modellens chans
  signaler      textsignaler: SearXNG/Claude researchar, Aros gör JSON (en runda)
  spela         bygg system och skriv spelfil (XML) + txt
  snapshot      spara streck/odds för nästa omgång just nu
  sentsnapshot  spara streck/odds 60, 30, 15, 10, 5 och 2 min före start (startas av auto)
  signalrapport utvärdera textsignalerna mot facit
  status        visa databas, modell och senaste spel
  auto          gör rätt sak vid rätt tid (kör från cron var 15:e minut)
"""
from __future__ import annotations

import argparse
import fcntl
import sys
import traceback
from datetime import timedelta
from pathlib import Path

import db
import spelformer
from atg import Atg
from common import ROOT, load_config, load_env, log, now, parse_atg_time

INGEN_OMGANG = "Ingen kommande V75/V85 publicerad än (ATG brukar publicera lördagens omgång under veckan)."


def _nasta(cfg, atg) -> dict | None:
    return spelformer.nasta_spel(atg, cfg["spel"].get("speltyper", spelformer.SPELBARA))


def _modellmapp(cfg) -> str:
    return str(Path(cfg["data"]["db"]).parent / "modell")


def cmd_backfill(cfg, conn, atg, a):
    import insamling
    till = a.till or (now().date() - timedelta(days=1)).isoformat()
    insamling.backfill(conn, atg, cfg["data"]["speltyper"], a.fran, till)


def cmd_uppdatera(cfg, conn, atg, a):
    import historik
    import insamling
    import spela
    insamling.uppdatera(conn, atg, cfg["data"]["speltyper"])
    spela.facit(conn)
    if conn.execute("SELECT COUNT(*) FROM hasthistorik").fetchone()[0]:
        historik.uppdatera(conn, atg, db.starter(conn, str(Path(cfg["data"]["db"]).parent)))
    db.meta_set(conn, "uppdaterad", now().date().isoformat())


def cmd_historik(cfg, conn, atg, a):
    import historik
    alla = db.starter(conn, str(Path(cfg["data"]["db"]).parent))
    if alla.empty:
        sys.exit("Ingen data. Kör backfill först.")
    historik.uppdatera(conn, atg, alla, a.fran, a.max)
    log("Klart. Kör `traena` igen så att modellen använder historiken.")


def cmd_traena(cfg, conn, atg, a):
    import modell
    alla = db.starter(conn, str(Path(cfg["data"]["db"]).parent))
    if alla.empty:
        sys.exit("Ingen data. Kör: python v85.py backfill --fran 2020-01-01")
    log(f"Tränar på {len(alla)} starter ...")
    b, info = modell.tran(alla, cfg["modell"]["anvand_odds"])
    p = modell.spara(b, info, _modellmapp(cfg))
    log(f"Modell sparad: {p} ({info['lopp']} lopp {info['fran']}..{info['till']}, {info['rundor']} träd)")
    imp = sorted(zip(b.feature_name(), b.feature_importance("gain")), key=lambda x: -x[1])[:10]
    print("Viktigaste indata:", ", ".join(n for n, _ in imp))


def cmd_backtest(cfg, conn, atg, a):
    import backtest
    till = a.till or now().date().isoformat()
    p = backtest.kor(conn, cfg, a.fran, till, a.budget or cfg["spel"]["budget_kr"], a.omtraning)
    log(f"Detaljer per omgång: {p}")


def cmd_info(cfg, conn, atg, a):
    import pandas as pd

    import modell
    from features import add_race_features, fyll_odds_med_streck, parse_game
    gid = a.game_id or (_nasta(cfg, atg) or {}).get("id")
    if not gid:
        print(INGEN_OMGANG)
        return
    import historik
    game = atg.spel(gid)
    if historik.for_spel(conn, atg, game):
        log("Hämtade hästhistorik för omgången")
    df = pd.DataFrame(parse_game(game))
    df = historik.add_historik_features(df, db.historik(conn, set(df["hast_id"].dropna().astype(int))))
    df = df[df["struken"] == 0]
    b, info = modell.ladda(_modellmapp(cfg))
    if b is not None:
        if info["anvand_odds"]:
            df, _ = fyll_odds_med_streck(df)
        df = add_race_features(df)
        df["p"] = modell.prediktera(b, df, info["features"])
        if cfg["modell"].get("sannolikhet", "modell") == "benter":
            df["p"] = modell.kombinera(info, df, df["p"].to_numpy())
    print(gid)
    for avd, g in df.sort_values(["avd", "nr"]).groupby("avd"):
        r0 = g.iloc[0]
        print(f"\nAvd {avd} (lopp {r0['lopp']}, {int(r0['distans'])} m, {'auto' if r0['autostart'] else 'volte'})")
        for _, h in g.iterrows():
            p = f"  modell {h['p']:5.1%}" if "p" in g else ""
            print(f"  {int(h['nr']):>2} {str(h['hast'])[:22]:<23} streck {h['streck']:5.1%}  "
                  f"odds {h['odds']:6.2f}{p}")


def _signallas(cfg):
    """Lås så att bara en signalrunda i taget använder Aros. None om en runda redan körs."""
    lasfil = open(Path(cfg["data"]["db"]).parent / "signaler.lock", "w")
    try:
        fcntl.flock(lasfil, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return lasfil
    except BlockingIOError:
        lasfil.close()
        return None


def cmd_signaler(cfg, conn, atg, a):
    import signaler
    gid = a.game_id or (_nasta(cfg, atg) or {}).get("id")
    if not gid:
        print(INGEN_OMGANG)
        return
    las = _signallas(cfg)
    if las is None:
        log("En signalrunda körs redan, hoppar över")
        return
    usd = signaler.kor(conn, cfg, atg.spel(gid), a.avd, a.runda, False if a.utan_claude else None)
    log(f"Textsignaler klara för {gid} (runda {a.runda}). Kostnad ca ${usd:.2f}")


def cmd_spela(cfg, conn, atg, a):
    import spela
    spela.kor(conn, cfg, atg, a.budget, a.game_id, a.fyll_budget, a.jackpot or 0.0)


def cmd_snapshot(cfg, conn, atg, a):
    import insamling
    insamling.snapshot(conn, atg, a.game_id)


def cmd_sentsnapshot(cfg, conn, atg, a):
    import insamling
    gid = a.game_id or (_nasta(cfg, atg) or {}).get("id")
    if not gid:
        print(INGEN_OMGANG)
        return
    n = insamling.sena_snapshots(conn, atg, gid)
    log(f"Sena snapshots klara: {n} st för {gid}")


def cmd_signalrapport(cfg, conn, atg, a):
    import signaler
    signaler.rapport(conn, db.starter(conn, str(Path(cfg["data"]["db"]).parent)))


def cmd_status(cfg, conn, atg, a):
    import json
    n, d0, d1 = conn.execute("SELECT COUNT(*), MIN(datum), MAX(datum) FROM spel").fetchone()
    print(f"Databas: {cfg['data']['db']}")
    print(f"Sparade spel: {n} ({d0} .. {d1})")
    for typ, antal in conn.execute("SELECT speltyp, COUNT(*) FROM spel GROUP BY speltyp"):
        print(f"  {typ}: {antal}")
    mf = Path(_modellmapp(cfg)) / "modell.json"
    if mf.exists():
        info = json.loads(mf.read_text())
        print(f"Modell: tränad {info['tranad'][:16]} på {info['lopp']} lopp ({info['fran']}..{info['till']})")
    else:
        print("Modell: saknas (kör traena)")
    nh, hmin = conn.execute("SELECT COUNT(*), MIN(senaste) FROM hasthistorik").fetchone()
    print(f"Hästhistorik: {nh} hästar" + ("" if nh else " (kör `historik` för formindata)"))
    if mf.exists() and info.get("benter"):
        bv = info["benter"]
        print(f"Benter-vikter: modell {bv['vikter']['modell']}, odds {bv['vikter']['odds']}, "
              f"streck {bv['vikter']['streck']} ({bv['battre_an_odds_pct']:+.2f} % log loss mot odds)")
    print(f"Senaste uppdatering: {db.meta_get(conn, 'uppdaterad') or '-'}")
    pp = db.papperspel(conn)
    if len(pp):
        avg = pp[pp["facit_kr"].notna()]
        print(f"Papperspel: {len(pp)} system, {len(avg)} avgjorda")
        if len(avg):
            ins, utd = avg["kostnad_kr"].sum(), avg["facit_kr"].sum()
            forv = avg["forvantad_kr"].sum()
            rad = f"  insats {ins:,.0f} kr, utdelning {utd:,.0f} kr, återbet. {utd / ins:.0%}"
            if forv and avg["forvantad_kr"].notna().all():
                rad += f", förväntat {forv / ins:.0%}, utfall/förv {utd / forv:.2f}"
            print(rad)
        for r in pp.tail(5).iloc[::-1].itertuples():
            facit = f"{int(r.facit_ratt)} rätt, {r.facit_kr:,.0f} kr" if r.facit_kr == r.facit_kr \
                and r.facit_kr is not None else "ej avgjord"
            print(f"  {r.game_id}: {r.rader} rader, {r.kostnad_kr:.0f} kr -> {facit}")


def _forsok(namn: str, f, *args) -> bool:
    """Kör ett steg i auto. Ett fel loggas men stoppar inte övriga steg."""
    try:
        f(*args)
        return True
    except (Exception, SystemExit) as e:
        log(f"{namn} misslyckades: {e}")
        if not isinstance(e, SystemExit):
            traceback.print_exc()
        return False


def cmd_auto(cfg, conn, atg, a):
    """Körs var 15:e minut. Gör bara det som behövs just nu."""
    import json

    import insamling
    import spela
    t = now()
    # 1) natt: hämta resultat och träna om vid behov
    if t.hour >= cfg["auto"]["uppdatera_klockan"] and db.meta_get(conn, "uppdaterad") != t.date().isoformat():
        _forsok("Uppdatering", cmd_uppdatera, cfg, conn, atg, a)
        mf = Path(_modellmapp(cfg)) / "modell.json"
        alder = (t - parse_atg_time(json.loads(mf.read_text())["tranad"])).days if mf.exists() else 999
        if alder >= cfg["modell"]["omtraning_dagar"]:
            _forsok("Träning", cmd_traena, cfg, conn, atg, a)
    # 2) nästa omgång (V75 eller V85)
    nasta = _nasta(cfg, atg)
    if not nasta:
        return
    gid, start = nasta["id"], parse_atg_time(nasta["startTime"])
    kvar_min = (start - t).total_seconds() / 60
    if kvar_min <= 0:
        return
    if kvar_min <= cfg["auto"]["snapshot_timmar_fore"] * 60:
        senast = db.senaste_snapshot_ts(conn, gid)
        if not senast or (t - parse_atg_time(senast)).total_seconds() > 55 * 60:
            _forsok("Snapshot", insamling.snapshot, conn, atg, gid)
    # sena snapshots: eget bakgrundsjobb som väntar till T-60 ... T-2
    if 2 < kvar_min <= 65 and not db.steg_klart(conn, gid, "sentsnapshot"):
        import subprocess
        logg = open(Path(cfg["data"]["db"]).parent / "sentsnapshot.log", "a")
        subprocess.Popen([sys.executable, str(ROOT / "v85.py"), "--config", str(a.config),
                          "sentsnapshot", "--game-id", gid], cwd=ROOT, stdout=logg, stderr=logg,
                         start_new_session=True)
        db.markera_steg(conn, gid, "sentsnapshot")
        log(f"Startade sena snapshots för {gid}")
    spela_fore = cfg["auto"]["spela_minuter_fore"]
    # textsignaler: en runda per tidpunkt i signaler_timmar_fore, som eget bakgrundsjobb så att
    # auto (snapshots, spela) inte blockeras. Aldrig Claude här, så rundorna kostar inget.
    timmar = cfg["auto"]["signaler_timmar_fore"]
    timmar = timmar if isinstance(timmar, list) else [timmar]
    if cfg["signaler"]["aktiv"] and kvar_min > spela_fore + 30:
        aktuella = [h for h in timmar if kvar_min <= h * 60 and not db.steg_klart(conn, gid, f"signaler_{h}")]
        las = _signallas(cfg) if aktuella else None
        if las is not None:                              # förra rundan klar: starta närmast start
            las.close()
            h = min(aktuella)                            # missade äldre rundor hoppas över
            import subprocess
            logg = open(Path(cfg["data"]["db"]).parent / "signaler.log", "a")
            subprocess.Popen([sys.executable, str(ROOT / "v85.py"), "--config", str(a.config),
                              "signaler", "--game-id", gid, "--runda", str(h), "--utan-claude"],
                             cwd=ROOT, stdout=logg, stderr=logg, start_new_session=True)
            for x in aktuella:
                db.markera_steg(conn, gid, f"signaler_{x}")
            log(f"Startade signalrunda {h} h före start för {gid}")
    if 5 < kvar_min <= spela_fore and not db.steg_klart(conn, gid, "spela"):
        if _forsok("Spela", spela.kor, conn, cfg, atg, None, gid):
            db.markera_steg(conn, gid, "spela")


def main(argv=None):
    load_env()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", type=Path, default=ROOT / "config.toml")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("backfill", help="samla historik")
    p.add_argument("--fran", default="2020-01-01")
    p.add_argument("--till", help="standard: igår")
    sub.add_parser("uppdatera", help="hämta nya resultat och rätta spelade system")
    p = sub.add_parser("historik", help="hämta varje hästs tidigare lopp (ett anrop per häst)")
    p.add_argument("--fran", help="bara hästar som startat sedan detta datum")
    p.add_argument("--max", type=int, help="högst så här många hästar (test)")
    sub.add_parser("traena", help="träna modellen")
    p = sub.add_parser("backtest", help="simulera tidigare omgångar")
    p.add_argument("--fran", default="2022-01-01")
    p.add_argument("--till")
    p.add_argument("--budget", type=float)
    p.add_argument("--omtraning", choices=["manad", "kvartal"], default="manad")
    for namn in ("info", "signaler", "spela", "snapshot", "sentsnapshot"):
        p = sub.add_parser(namn)
        p.add_argument("--game-id", help="t.ex. V75_2026-11-28_1_5 (standard: nästa omgång)")
        if namn == "signaler":
            p.add_argument("--avd", type=int, help="bara en avdelning (test)")
            p.add_argument("--runda", default="manuell", help="namn i signalhistoriken")
            p.add_argument("--utan-claude", action="store_true", help="använd aldrig Claude (kostar inget)")
        if namn == "spela":
            p.add_argument("--budget", type=float)
            p.add_argument("--fyll-budget", action="store_true", help="använd hela budgeten")
            p.add_argument("--jackpot", type=float, help="överförd jackpot i kr (läggs på toppotten)")
    sub.add_parser("signalrapport")
    sub.add_parser("status", help="visa databas, modell och senaste spel")
    sub.add_parser("auto", help="för cron var 15:e minut")
    a = ap.parse_args(argv)

    cfg = load_config(a.config)
    conn = db.connect(cfg["data"]["db"])
    atg = Atg(cfg["data"]["anrop_per_sekund"])
    if a.cmd == "auto":
        lasfil = open(Path(cfg["data"]["db"]).parent / "auto.lock", "w")
        try:
            fcntl.flock(lasfil, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            log("auto körs redan, hoppar över")
            return
    globals()[f"cmd_{a.cmd}"](cfg, conn, atg, a)


if __name__ == "__main__":
    main()
