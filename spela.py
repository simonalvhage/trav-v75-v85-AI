"""Skarp körning: nästa V75/V85 -> vinstchans -> system -> spelfil (XML) + txt."""
from __future__ import annotations

import json
import statistics
import urllib.request
from pathlib import Path

import numpy as np
import pandas as pd

import db
import epost
import modell
import rorelse
import signaler
import spelfil
import spelformer
from backtest import avdelningar, ev_modell
from common import log, now
from features import add_race_features, fyll_odds_med_streck, parse_game
from system import bygg_system, chans_ratt, ratt_per_klass, utdelning_kr

MAL_NAMN = {"traff": "flest rätt", "ev": "förväntad utdelning", "varde": "värde (topp)"}


def _historik_oms(conn, speltyp: str) -> float | None:
    """Median-omsättning (kr) för speltypen, senaste 10 omgångarna."""
    ms = [m for m in db.omgangar(conn, (speltyp,)) if m["omsattning_ore"] > 0][-10:]
    return statistics.median(m["omsattning_ore"] for m in ms) / 100 if ms else None


def kor(conn, cfg: dict, atg, budget: float | None = None, game_id: str | None = None,
        fyll_budget: bool = False, jackpot_kr: float = 0.0) -> dict:
    budget = budget or cfg["spel"]["budget_kr"]
    if game_id is None:
        nasta = spelformer.nasta_spel(atg, cfg["spel"].get("speltyper", spelformer.SPELBARA))
        if not nasta:
            raise SystemExit("Ingen kommande V75/V85-omgång hittades.")
        game_id = nasta["id"]
    typ = spelformer.speltyp(game_id)
    regel = spelformer.regel(typ, spelformer.datum(game_id))
    game = atg.spel(game_id)
    if not game:
        raise SystemExit(f"Kunde inte hämta {game_id}.")
    db.spara_snapshot(conn, game)

    modellmapp = str(Path(cfg["data"]["db"]).parent / "modell")
    b, info = modell.ladda(modellmapp)
    if b is None:
        raise SystemExit("Ingen tränad modell. Kör: python v85.py traena")
    cols = info["features"]

    import historik
    nya = historik.for_spel(conn, atg, game)
    if nya:
        log(f"Hämtade historik för {nya} hästar")
    df = pd.DataFrame(parse_game(game))
    df = historik.add_historik_features(df, db.historik(conn, set(df["hast_id"].dropna().astype(int))))
    strukna = df[df["struken"] == 1]
    df = df[df["struken"] == 0]
    fyllda = 0
    if info["anvand_odds"]:
        df, fyllda = fyll_odds_med_streck(df)
    df = add_race_features(df)
    df["p_modell"] = modell.prediktera(b, df, cols)
    kalla = cfg["modell"].get("sannolikhet", "modell")
    if kalla == "benter" and info.get("benter"):
        df["p_modell"] = modell.kombinera(info, df, df["p_modell"].to_numpy())
    else:
        kalla = "modell"

    sig = signaler.hamta(conn, game_id)
    vikt = cfg["modell"]["signal_vikt"]
    juster = [signaler.justering(sig.get((int(a), int(n))), vikt) for a, n in zip(df["avd"], df["nr"])]
    df["p"] = df["p_modell"] * np.array(juster)
    df["p"] = df["p"] / df.groupby("race_id")["p"].transform("sum")

    avd = avdelningar(df, "p")
    if len(avd) != regel["avd"]:
        raise SystemExit(f"{game_id} har {len(avd)} avdelningar, {typ} ska ha {regel['avd']}.")
    radpris = regel["radpris"]
    nu_oms = ((game.get("pools") or {}).get(typ) or {}).get("turnover") or 0
    oms_kr = max(nu_oms / 100, _historik_oms(conn, typ) or 0) or 50_000_000
    R = oms_kr / radpris
    potter = spelformer.potter_kr(regel, oms_kr, jackpot_kr)
    evm = ev_modell(avd, regel, oms_kr, cfg, seed=1, potter=potter, budget_kr=budget)
    evm_ut = ev_modell(avd, regel, oms_kr, cfg, seed=2, potter=potter, budget_kr=budget)  # oberoende
    mal = cfg["spel"].get("mal", "traff")
    max_rader = int(budget // radpris)
    if mal == "ev":
        min_kvot = cfg["spel"].get("min_ev_kvot")
        val, _ = evm.bygg(max_rader, radpris, cfg["spel"]["max_hastar_per_avd"],
                          int(cfg.get("ev", {}).get("kandidater_per_avd", 6)),
                          None if fyll_budget or not min_kvot else float(min_kvot))
    else:
        min_idx = cfg["spel"].get("min_marginalindex", 0)
        min_idx = None if fyll_budget or not min_idx or mal != "varde" else min_idx
        val, _ = bygg_system(avd, max_rader, R, cfg["spel"]["max_hastar_per_avd"], min_idx,
                             cfg["spel"].get("max_varde", 3.0), mal)
    forv = evm_ut.ev(val)
    valda = [a.nr[v].tolist() for a, v in zip(avd, val)]
    rader = int(np.prod([len(v) for v in valda]))
    kostnad = rader * radpris
    chans = chans_ratt(avd, val)
    topp = regel["avd"]

    def _ch(k: int) -> str:
        c = chans.get(k, 0.0)
        return f"{c:.1%}" if c >= 0.01 else (f"1 på {1 / c:,.0f}".replace(",", " ") if c > 0 else "0")

    # ----- utdata -----
    utmapp = cfg["data"]["utdata"]
    xml_p = spelfil.skriv_xml(game_id, valda, utmapp)
    starttid = (game.get("races") or [{}])[0].get("startTime", "")[:16].replace("T", " ")
    bana = ((game.get("races") or [{}])[0].get("track") or {}).get("name", "")
    rubrik = f"{game_id}  {bana}  första start {starttid}"
    andelar = " / ".join(f"{k} rätt {a:.0%}" for k, a in sorted(regel["andelar"].items(), reverse=True))
    samm = [
        f"System: {rader} rader x {radpris:.2f} kr = {kostnad:.2f} kr (budget {budget:.0f} kr, "
        f"strategi {MAL_NAMN.get(mal, mal)}, sannolikhet {kalla})",
        f"Chans enligt modellen: {topp} rätt {_ch(topp)}, "
        + ", ".join(f"minst {k} rätt {_ch(k)}" for k in range(topp - 1, 4, -1)),
        f"Förväntad utdelning enligt modellen: {forv:,.0f} kr = {forv / kostnad:.0%} av insatsen "
        "(modellens egen bedömning, inte facit; jämför med backtestens Utfall/förv)",
        f"Modell tränad {info.get('tranad', '?')[:10]} på {info['lopp']} lopp. "
        f"Omsättning antagen {oms_kr / 1e6:.1f} Mkr. Potter: {andelar}"
        + (f", jackpot {jackpot_kr:,.0f} kr" if jackpot_kr else "") + ".",
    ]
    if fyllda:
        samm.append(f"OBS: {fyllda} lopp saknade vinnarodds, strecken användes i stället.")
    if len(strukna):
        samm.append("Strukna: " + ", ".join(f"avd {a} nr {n}" for a, n in zip(strukna["avd"], strukna["nr"])))
    nya = rorelse.nya_signaler(conn, game_id)
    if sig:
        antal_nya = sum(1 for x in nya.values() if x["ny"])
        samm.append(f"Textsignaler: {len(sig)} hästar, vikt {vikt}"
                    + (" (bara info, påverkar inte systemet)" if vikt == 0 else "")
                    + (f". {antal_nya} nya i senaste rundan (NY)" if antal_nya else ""))
    ror = rorelse.rorelser(conn, game_id)
    storst = rorelse.storsta_rorelser(ror)
    if storst:
        h = next(iter(ror.values()))["timmar"]
        samm.append(f"Största streckrörelser senaste {h:.0f} h: " + ", ".join(
            f"avd {a} nr {n} {v['streck_fore']:.0%}→{v['streck_nu']:.0%}" for (a, n), v in storst))
    tabell = []
    for (_, g), a, v in zip(df.sort_values(["avd", "nr"]).groupby("avd", sort=True), avd, val):
        rad = []
        for i, (_, h) in enumerate(g.iterrows()):
            s = sig.get((int(h["avd"]), int(h["nr"])))
            stext = ""
            if s and s["signal"] != "neutral":
                ny = nya.get((int(h["avd"]), int(h["nr"])), {})
                nytt = ", NY" if ny.get("ny") else (f", sedan {rorelse.runda_text(ny['sedan'])}" if ny else "")
                stext = f"{s['signal']} ({s['sakerhet']}{nytt}): {s['notering']}"
            rad.append({"nr": int(h["nr"]), "hast": str(h["hast"]), "kusk": h["kusk"],
                        "p": float(a.p[i]), "s": float(a.s[i]), "odds": float(h["odds"]),
                        "vald": i in v, "signal": stext})
        tabell.append(rad)
    txt_p = spelfil.skriv_txt(game_id, rubrik, valda, tabell, samm, utmapp)
    rad_p = spelfil.skriv_radfil(game_id, valda, utmapp) if cfg["spel"].get("skriv_radfil") else None

    ts = now().isoformat(timespec="seconds")
    for (_, g), a, v in zip(df.sort_values(["avd", "nr"]).groupby("avd", sort=True), avd, val):
        for i, (_, h) in enumerate(g.iterrows()):
            conn.execute("INSERT OR REPLACE INTO prediktioner VALUES (?,?,?,?,?,?,?,?,?)",
                         (game_id, int(h["avd"]), int(h["nr"]), float(h["p_modell"]), float(a.p[i]),
                          float(a.s[i]), float(h["odds"]), int(i in v), ts))
    conn.execute("INSERT OR REPLACE INTO spelade (game_id, skapad, rader, kostnad_kr, system, index8, "
                 "xml, txt, facit_ratt, facit_kr, forvantad_kr) VALUES (?,?,?,?,?,?,?,?,NULL,NULL,?)",
                 (game_id, ts, rader, kostnad, json.dumps(valda), forv / kostnad, str(xml_p), str(txt_p),
                  forv))
    conn.commit()

    print(txt_p.read_text(encoding="utf-8"))
    log(f"Spelfil: {xml_p}")
    log(f"Txt:     {txt_p}")
    if rad_p:
        log(f"Rader:   {rad_p}")
    notis(cfg, f"{typ} klar: {rader} rader, {kostnad:.0f} kr",
          f"{spelfil.exportrad(valda)}\nFörväntat {forv / kostnad:.0%}. Fil: {xml_p.name}")
    try:                                   # mejlet får aldrig stoppa spelet
        if epost.skicka(cfg, f"{typ} {starttid[:10]} {bana}: {rader} rader, {kostnad:.0f} kr",
                        epost.kupongtext(rubrik, valda, tabell, samm), [xml_p, txt_p]):
            log(f"Mejl skickat till {cfg['epost']['till']}")
    except Exception as e:
        log(f"Mejl misslyckades: {e}")
    try:                                   # skuggtestet (spelas inte) får aldrig stoppa spelet
        import skugga
        skugga.kor(conn, cfg, game_id, df, b, info, cols, sig, vikt, kalla, max_rader, R, radpris, valda)
    except Exception as e:
        log(f"Skugga misslyckades: {e}")
    return {"game_id": game_id, "rader": rader, "kostnad": kostnad, "forvantad": forv,
            "xml": str(xml_p), "txt": str(txt_p), "valda": valda}


def facit(conn) -> None:
    """Rättar spelade system när resultaten finns i databasen."""
    for gid, system in conn.execute(
            "SELECT game_id, system FROM spelade WHERE facit_kr IS NULL").fetchall():
        r = conn.execute("SELECT meta FROM spel WHERE game_id=?", (gid,)).fetchone()
        if not r:
            continue
        meta = json.loads(r[0])
        valda = json.loads(system)
        ratt = ratt_per_klass(valda, meta["vinnare"])
        kr = utdelning_kr(ratt, meta)
        basta = max(ratt) if ratt else 0
        conn.execute("UPDATE spelade SET facit_ratt=?, facit_kr=? WHERE game_id=?", (basta, kr, gid))
        conn.commit()
        log(f"Facit {gid}: bästa {basta} rätt, utdelning {kr:,.0f} kr")
    tot = conn.execute("SELECT COUNT(*), SUM(kostnad_kr), SUM(facit_kr) FROM spelade "
                       "WHERE facit_kr IS NOT NULL").fetchone()
    if tot[0]:
        log(f"Totalt {tot[0]} spelade omgångar: insats {tot[1]:,.0f} kr, utdelning {tot[2]:,.0f} kr")


def notis(cfg: dict, titel: str, text: str) -> None:
    url = (cfg.get("notis") or {}).get("url")
    if not url:
        return
    try:
        req = urllib.request.Request(url, data=json.dumps({"title": titel, "message": text}).encode(),
                                     headers={"Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=10).close()
    except Exception as e:  # notis får aldrig stoppa spelet
        log(f"Notis misslyckades: {e}")
