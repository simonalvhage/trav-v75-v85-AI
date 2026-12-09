"""Webbgränssnitt för v85.py. Starta:  streamlit run webb.py --server.address 0.0.0.0

Fyra sidor: Nästa omgång (det du behöver inför ett spel), Resultat (spelade system),
Modell & test, Drift (jobb, loggar, inställningar).
Alla kommandon körs som bakgrundsjobb (fortsätter även om du stänger sidan).
Loggar sparas i data/jobb/. Ingen inloggning: kör bara på ditt eget nät.
"""
from __future__ import annotations

import json
import os
import shlex
import signal
import sqlite3
import subprocess
import sys
import tomllib
from datetime import date, datetime
from pathlib import Path

import altair as alt
import pandas as pd
import streamlit as st

ROOT = Path(__file__).resolve().parent
CONFIG = Path(os.environ.get("V85_CONFIG", ROOT / "config.toml"))
sys.path.insert(0, str(ROOT))
from common import load_config, now  # noqa: E402

st.set_page_config(page_title="V75 / V85", page_icon="🐎", layout="wide")

# Färger: referenspaletten (kategorisk ordning, ljus/mörk-validerad) + grått för referenser.
SERIE = ["#2a78d6", "#eb6834", "#1baf7a", "#eda100"]
REFERENS = "#8a8984"
SIGNAL = {"mycket_positiv": "▲▲ mycket positiv", "positiv": "▲ positiv", "neutral": "– neutral",
          "negativ": "▼ negativ", "mycket_negativ": "▼▼ mycket negativ"}
SAKERHET = {"hog": "hög", "medel": "medel", "lag": "låg"}
DAGAR = ["mån", "tis", "ons", "tor", "fre", "lör", "sön"]

st.markdown("""
<style>
.block-container {padding-top: 2.2rem; max-width: 1400px;}
.hero {font-size: 1.9rem; font-weight: 700; line-height: 1.2; margin: 0;}
.hero-sub {font-size: 1.05rem; opacity: .75; margin: .2rem 0 0 0;}
.nedrakning {font-size: 1.9rem; font-weight: 700; text-align: right; margin: 0;}
.steg {display: flex; flex-wrap: wrap; gap: .45rem; margin: .4rem 0 .2rem 0;}
.chip {padding: .3rem .7rem; border-radius: 999px; font-size: .88rem; white-space: nowrap;
       border: 1px solid rgba(128,128,128,.28);}
.chip.klar {background: rgba(27,175,122,.16); border-color: rgba(27,175,122,.55);}
.chip.kor {background: rgba(237,161,0,.18); border-color: rgba(237,161,0,.7);}
.chip.miss {background: rgba(227,73,72,.12); border-color: rgba(227,73,72,.5);}
.chip.vanta {opacity: .7;}
.hjalp {font-size: .85rem; opacity: .7; margin-top: -.4rem;}
</style>""", unsafe_allow_html=True)


# ---------- grund: config, jobb ----------

def cfg() -> dict:
    return load_config(CONFIG)


def datamapp() -> Path:
    return Path(cfg()["data"]["db"]).parent


def jobbmapp() -> Path:
    p = datamapp() / "jobb"
    p.mkdir(parents=True, exist_ok=True)
    return p


def starta(args: list[str]) -> str:
    namn = f"{datetime.now():%Y%m%d-%H%M%S}_{args[0]}"
    log = jobbmapp() / f"{namn}.log"
    cmd = (f"{shlex.quote(sys.executable)} -u v85.py --config {shlex.quote(str(CONFIG))} "
           f"{' '.join(shlex.quote(a) for a in args)} > {shlex.quote(str(log))} 2>&1; "
           f"echo $? > {shlex.quote(str(log))}.exit")
    p = subprocess.Popen(["sh", "-c", cmd], cwd=ROOT, start_new_session=True)
    (jobbmapp() / f"{namn}.json").write_text(json.dumps(
        {"args": args, "pid": p.pid, "start": datetime.now().isoformat(timespec="seconds")}))
    return namn


def _lever(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def jobb() -> list[dict]:
    ut = []
    for f in sorted(jobbmapp().glob("*.json"), reverse=True)[:30]:
        info = json.loads(f.read_text())
        log = f.with_suffix(".log")
        ext = Path(str(log) + ".exit")
        if ext.exists():
            kod = ext.read_text().strip()
            status = "✅ klar" if kod == "0" else f"❌ fel ({kod})"
        elif _lever(info["pid"]):
            status = "⏳ kör"
        else:
            status = "⛔ avbruten"
        ut.append({"namn": f.stem, "kommando": " ".join(info["args"]), "status": status,
                   "start": info["start"].replace("T", " "), "pid": info["pid"], "log": log})
    return ut


def kor_nu(args: list[str], timeout: int = 60) -> str:
    """Snabba kommandon som visas direkt (t.ex. status)."""
    r = subprocess.run([sys.executable, "v85.py", "--config", str(CONFIG), *args], cwd=ROOT,
                       capture_output=True, text=True, timeout=timeout)
    return (r.stdout + r.stderr).strip()


def signalrunda_pagar() -> bool:
    r = subprocess.run(["pgrep", "-f", "v85.py .*signaler"], capture_output=True, text=True)
    return bool(r.stdout.strip())


def knapp(etikett: str, args: list[str], hjalp: str = "", typ: str = "secondary", nyckel: str = "") -> None:
    """Stor knapp som startar ett bakgrundsjobb, med en rad förklaring under."""
    if st.button(etikett, type=typ, key=f"btn_{nyckel or etikett}", width="stretch"):
        if any(j["status"] == "⏳ kör" and j["kommando"].split()[0] == args[0] for j in jobb()) \
                or (args[0] == "signaler" and signalrunda_pagar()):
            st.toast(f"{etikett}: körs redan – se Drift.", icon="⏳")
        else:
            starta(args)
            st.toast(f"Startade: {etikett}. Följ förloppet under Drift.", icon="🚀")
    if hjalp:
        st.markdown(f'<p class="hjalp">{hjalp}</p>', unsafe_allow_html=True)


def db_las(sql: str, params: tuple = ()) -> pd.DataFrame:
    try:
        with sqlite3.connect(cfg()["data"]["db"], timeout=10) as c:
            return pd.read_sql(sql, c, params=params)
    except Exception:
        return pd.DataFrame()


# ---------- data om omgången ----------

@st.cache_data(ttl=300, show_spinner=False)
def nasta_omgang() -> dict | None:
    import spelformer
    from atg import Atg
    return spelformer.nasta_spel(Atg(0, forsok=1, timeout=5),
                                 cfg()["spel"].get("speltyper", spelformer.SPELBARA))


@st.cache_data(ttl=300, show_spinner="Hämtar omgången från ATG och räknar modellens chanser ...")
def omgang(gid: str) -> tuple[dict, pd.DataFrame]:
    """(info om omgången, en rad per häst med streck, odds och modellens chans)."""
    import db
    import historik
    import modell
    from atg import Atg
    from features import add_race_features, fyll_odds_med_streck, parse_game
    game = Atg(0, forsok=1, timeout=10).spel(gid)
    races = game.get("races") or []
    info = {"bana": ((races[0].get("track") or {}).get("name") if races else "") or "",
            "lopp": [{"avd": i, "namn": r.get("name") or "", "distans": r.get("distance"),
                      "start": "autostart" if r.get("startMethod") == "auto" else "voltstart",
                      "tid": str(r.get("startTime") or "")[11:16]} for i, r in enumerate(races, 1)]}
    df = pd.DataFrame(parse_game(game))
    conn = db.connect(cfg()["data"]["db"])
    df = historik.add_historik_features(df, db.historik(conn, set(df["hast_id"].dropna().astype(int))))
    df = df[df["struken"] == 0].copy()
    b, minfo = modell.ladda(str(datamapp() / "modell"))
    if b is not None:
        if minfo["anvand_odds"]:
            df, _ = fyll_odds_med_streck(df)
        df = add_race_features(df)
        df["p"] = modell.prediktera(b, df, minfo["features"])
        if cfg()["modell"].get("sannolikhet", "modell") == "benter":
            df["p"] = modell.kombinera(minfo, df, df["p"].to_numpy())
    return info, df[[c for c in ("avd", "nr", "hast", "kusk", "tranare", "streck", "odds", "p")
                     if c in df]].sort_values(["avd", "nr"])


def spelfil(gid: str) -> Path | None:
    typ, datum = gid.split("_")[0].lower(), gid.split("_")[1]
    filer = sorted(Path(cfg()["data"]["utdata"]).glob(f"{typ}_{datum}_*.xml"),
                   key=lambda p: p.stat().st_mtime, reverse=True)
    return filer[0] if filer else None


def tidstext(start: datetime) -> str:
    kvar = start - now()
    if kvar.total_seconds() <= 0:
        return "pågår"
    if kvar.days:
        return f"om {kvar.days} d {kvar.seconds // 3600} h"
    return f"om {kvar.seconds // 3600} h {kvar.seconds % 3600 // 60} min"


def stegrad(gid: str, start: datetime) -> str:
    """Chips för auto:s steg: signalrundorna, spelfilen och resultatet."""
    timmar = cfg()["auto"]["signaler_timmar_fore"]
    timmar = sorted(timmar if isinstance(timmar, list) else [timmar], reverse=True)
    klara = set(db_las("SELECT DISTINCT runda FROM signalhistorik WHERE game_id=?", (gid,)).get("runda", []))
    startade = set(db_las("SELECT steg FROM steg WHERE game_id=?", (gid,)).get("steg", []))
    pagar = signalrunda_pagar()
    kvar_h = (start - now()).total_seconds() / 3600
    chips = []
    for h in timmar:
        if str(h) in klara:
            chips.append(("klar", f"✔ Signaler {h} h"))
        elif f"signaler_{h}" in startade:
            nyast = min((x for x in timmar if f"signaler_{x}" in startade), default=None)
            chips.append(("kor", f"⏳ Signaler {h} h") if pagar and h == nyast
                         else ("miss", f"✖ Signaler {h} h"))
        else:
            chips.append(("vanta", f"○ Signaler {h} h" + ("" if kvar_h > h else " (missad)")))
    if "manuell" in klara or "test" in klara:
        chips.insert(0, ("klar", "✔ Manuell signalkörning"))
    fil = spelfil(gid)
    chips.append(("klar", "✔ Spelfil klar") if fil else ("vanta", f"○ Spelfil {cfg()['auto']['spela_minuter_fore']} min före"))
    chips.append(("vanta", "○ Resultat efter loppen"))
    return '<div class="steg">' + "".join(f'<span class="chip {k}">{t}</span>' for k, t in chips) + "</div>"


# ---------- sida: nästa omgång ----------

def sida_omgang():
    try:
        nasta = nasta_omgang()
    except Exception as e:
        st.error(f"Kunde inte nå ATG: {e}")
        return
    if not nasta:
        st.info("Ingen kommande V75/V85 publicerad än. ATG brukar publicera lördagens omgång under veckan.")
        return
    gid = nasta["id"]
    start = datetime.fromisoformat(nasta["startTime"][:19])
    try:
        info, df = omgang(gid)
    except Exception as e:
        info, df = {"bana": "", "lopp": []}, pd.DataFrame()
        st.warning(f"Kunde inte räkna fram hästarna: {e}")

    with st.container(border=True):
        v, h = st.columns([3, 1])
        v.markdown(f'<p class="hero">{gid.split("_")[0]} · {info["bana"]}</p>'
                   f'<p class="hero-sub">{DAGAR[start.weekday()]} {start:%-d/%-m} kl {start:%H:%M} · '
                   f'{len(info["lopp"])} avdelningar · {gid}</p>', unsafe_allow_html=True)
        h.markdown(f'<p class="nedrakning">{tidstext(start)}</p>', unsafe_allow_html=True)
        st.markdown(stegrad(gid, start), unsafe_allow_html=True)

    budget = cfg()["spel"]["budget_kr"]
    k1, k2, k3 = st.columns(3)
    with k1:
        fil = spelfil(gid)
        if fil:
            st.download_button("⬇️  Ladda ner spelfilen", fil.read_bytes(), file_name=fil.name,
                               mime="application/xml", type="primary", width="stretch")
            st.markdown(f'<p class="hjalp">{fil.name} · ladda upp på atg.se → Reducerat → Filinlämning</p>',
                        unsafe_allow_html=True)
        else:
            st.button("⬇️  Ingen spelfil än", disabled=True, width="stretch")
            st.markdown(f'<p class="hjalp">Auto bygger den {cfg()["auto"]["spela_minuter_fore"]} min före '
                        f'start, eller tryck på knappen bredvid.</p>', unsafe_allow_html=True)
    with k2:
        knapp(f"🎯  Bygg spelfil nu ({budget:.0f} kr)", ["spela", "--game-id", gid],
              f"Bygger systemet med dagens streck och odds. Budget {budget:.0f} kr.",
              typ="secondary" if fil else "primary", nyckel="spela")
    with k3:
        knapp("🔎  Samla signaler nu", ["signaler", "--game-id", gid, "--utan-claude"],
              "Söker nyheter om alla hästar (gratis, ca 10 min per avdelning).", nyckel="signaler")

    if df.empty:
        return
    sig = db_las("SELECT avd, nr, signal, sakerhet, notering FROM signaler WHERE game_id=?", (gid,))
    vald = db_las("SELECT avd, nr, vald FROM prediktioner WHERE game_id=?", (gid,))
    d = df.merge(sig, on=["avd", "nr"], how="left")
    if not vald.empty:
        d = d.merge(vald, on=["avd", "nr"], how="left")

    st.subheader("Avdelningar")
    avdelningar = sorted(d["avd"].unique())
    avd = st.segmented_control("Avdelning", avdelningar, default=avdelningar[0], key="avdval",
                               format_func=lambda a: f"Avd {a}", label_visibility="collapsed") or avdelningar[0]
    lopp = next((x for x in info["lopp"] if x["avd"] == avd), {})
    st.caption(" · ".join(str(x) for x in (lopp.get("namn"), f'{lopp.get("distans")} m', lopp.get("start"),
                                           f'start {lopp.get("tid")}') if x))
    g = d[d["avd"] == avd].copy()
    tabell = pd.DataFrame({
        "Nr": g["nr"].astype(int),
        "Häst": g["hast"],
        "Kusk": g["kusk"],
        "Folket (streck)": g["streck"],
        "Modellen": g["p"] if "p" in g else None,
        "Värde": (g["p"] / g["streck"].clip(lower=0.005)) if "p" in g else None,
        "Odds": g["odds"].where(g["odds"] < 99.99),          # 99,99 = ATG:s platshållare tidigt
        "Signal": g["signal"].map(SIGNAL).fillna(""),
        "Säkerhet": g["sakerhet"].map(SAKERHET).fillna(""),
        "Vad signalerna säger": g["notering"].fillna(""),
    })
    if "vald" in g:
        tabell.insert(0, "I system", g["vald"].map({1: "✔"}).fillna(""))
    try:                                   # nya signaler och streckrörelser (bara info)
        import rorelse
        with sqlite3.connect(cfg()["data"]["db"], timeout=10) as c:
            nya, ror = rorelse.nya_signaler(c, gid), rorelse.rorelser(c, gid)
        ny_flagga = [(nya.get((avd, int(n))) or {}).get("ny", False) for n in g["nr"]]
        tabell["Signal"] = ["🆕 " + t if f and t else t for t, f in zip(tabell["Signal"], ny_flagga)]
        if ror:
            h = next(iter(ror.values()))["timmar"]
            tabell.insert(tabell.columns.get_loc("Odds"), f"Streck ±{h:.0f} h", [
                (lambda v: v["streck_nu"] - v["streck_fore"] if v else None)(ror.get((avd, int(n)))) for n in g["nr"]])
    except Exception as e:                 # rörelserna får aldrig stoppa sidan
        st.caption(f"Rörelser kunde inte visas: {e}")
    st.dataframe(tabell, hide_index=True, width="stretch", height=38 + 35 * len(tabell), column_config={
        "Folket (streck)": st.column_config.ProgressColumn(format="percent", min_value=0, max_value=1,
                                                           help="Andel av folket som spelat hästen"),
        "Modellen": st.column_config.ProgressColumn(format="percent", min_value=0, max_value=1,
                                                    help="Modellens vinstchans"),
        "Värde": st.column_config.NumberColumn(format="%.2f×", help="Modellen delat med strecket. Över 1 = "
                                               "modellen tror mer på hästen än folket gör."),
        "Odds": st.column_config.NumberColumn(format="%.2f"),
        **{k: st.column_config.NumberColumn(format="percent", help="Strecket nu minus strecket så här många "
                                            "timmar tidigare (procentenheter). Stor ökning sent = någon vet något?")
           for k in tabell.columns if k.startswith("Streck ±")},
        "Vad signalerna säger": st.column_config.TextColumn(width="large"),
    })
    st.caption("🆕 = signalen kom i senaste signalrundan (publiken har troligen inte hunnit reagera). "
               "Värde över 1: modellen tror mer på hästen än folket. Signalerna påverkar inte systemet "
               f"förrän signal_vikt höjs (nu {cfg()['modell'].get('signal_vikt', 0)}).")

    hist = db_las("SELECT nr, runda, signal FROM signalhistorik WHERE game_id=? AND avd=?", (gid, avd))
    if not hist.empty:
        with st.expander("Hur signalerna ändrats mellan rundorna"):
            ordning = sorted(hist["runda"].unique(), key=lambda r: -float(r) if r.isdigit() else 0)
            pv = hist.assign(signal=hist["signal"].map(SIGNAL)).pivot(index="nr", columns="runda", values="signal")
            pv = pv[ordning].rename(columns=lambda r: f"{r} h före" if r.isdigit() else r)
            pv.index = [f'{n}. {g.set_index("nr")["hast"].get(n, "")}' for n in pv.index]
            st.dataframe(pv, width="stretch")
    text = db_las("SELECT text, skapad FROM researchtext WHERE game_id=? AND avd=?", (gid, avd))
    if not text.empty:
        with st.expander(f"Underlaget Qwen läste ({text['skapad'][0].replace('T', ' ')})"):
            st.markdown(text["text"][0].replace("\n- Källa:", "\n\n**Källa:**"))


# ---------- sida: resultat ----------

def sida_resultat():
    pp = db_las("SELECT * FROM spelade ORDER BY game_id")
    if pp.empty:
        st.info("Inga system skapade än. Varje gång spela körs (även av auto) sparas systemet här och "
                "rättas automatiskt efter omgången, oavsett om du laddade upp filen eller inte.")
        return
    avg = pp[pp["facit_kr"].notna()].copy()
    k1, k2, k3, k4 = st.columns(4)
    k1.metric("Spelade system", len(pp), f"{len(avg)} avgjorda", delta_color="off", border=True)
    if len(avg):
        ins, utd = avg["kostnad_kr"].sum(), avg["facit_kr"].sum()
        k2.metric("Insats", f"{ins:,.0f} kr".replace(",", " "), border=True)
        k3.metric("Utdelning", f"{utd:,.0f} kr".replace(",", " "), f"{utd - ins:+,.0f} kr".replace(",", " "),
                  border=True)
        k4.metric("Återbetalning", f"{utd / ins:.0%}", help="100 % = break-even. Folket får ca 65 %.",
                  border=True)
        avg["netto"] = (avg["facit_kr"] - avg["kostnad_kr"]).cumsum()
        avg["datum"] = pd.to_datetime(avg["game_id"].str.split("_").str[1])
        bas = alt.Chart(avg).encode(x=alt.X("datum:T", title=None, axis=alt.Axis(format="%-d/%-m", grid=False)))
        linje = bas.mark_line(strokeWidth=2, color=SERIE[0]).encode(
            y=alt.Y("netto:Q", title="kr", axis=alt.Axis(gridOpacity=.35)))
        punkter = bas.mark_circle(size=70, color=SERIE[0]).encode(
            y="netto:Q", tooltip=[alt.Tooltip("game_id:N", title="Omgång"),
                                  alt.Tooltip("facit_ratt:Q", title="Bästa rätt"),
                                  alt.Tooltip("facit_kr:Q", title="Utdelning (kr)", format=",.0f"),
                                  alt.Tooltip("netto:Q", title="Netto hittills (kr)", format="+,.0f")])
        noll = alt.Chart(pd.DataFrame({"y": [0]})).mark_rule(color=REFERENS, strokeDash=[4, 4]).encode(y="y:Q")
        st.markdown("**Netto över tid**")
        st.altair_chart((noll + linje + punkter).properties(height=260), width="stretch")
    visa = pp[["game_id", "rader", "kostnad_kr", "facit_ratt", "facit_kr"]].iloc[::-1].copy()
    visa["netto"] = visa["facit_kr"] - visa["kostnad_kr"]
    st.markdown("**Alla system**")
    st.dataframe(visa, hide_index=True, width="stretch", column_config={
        "game_id": "Omgång", "rader": "Rader",
        "kostnad_kr": st.column_config.NumberColumn("Insats", format="%.0f kr"),
        "facit_ratt": st.column_config.NumberColumn("Bästa rätt", format="%d"),
        "facit_kr": st.column_config.NumberColumn("Utdelning", format="%.0f kr"),
        "netto": st.column_config.NumberColumn("Netto", format="%+.0f kr"),
    })
    val = st.selectbox("Visa systemet för", visa["game_id"].tolist())
    rad = pp[pp["game_id"] == val].iloc[0]
    c1, c2 = st.columns(2)
    if rad.get("xml"):
        c1.download_button("⬇️  Spelfil (XML)", str(rad["xml"]).encode(), width="stretch",
                           file_name=f"{val.split('_')[0].lower()}_{val.split('_')[1]}.xml", mime="application/xml")
    if rad.get("txt"):
        c2.download_button("⬇️  Systemet som text", str(rad["txt"]).encode(), width="stretch",
                           file_name=f"{val}_system.txt", mime="text/plain")
        st.code(rad["txt"], language=None)


# ---------- sida: modell & test ----------

def ki_tabell(d: pd.DataFrame) -> pd.DataFrame:
    """Återbetalning med 90 %-intervall per strategi (bootstrap över omgångar)."""
    from backtest import bootstrap
    bs = bootstrap(d)
    ut = pd.DataFrame({
        "återbet. %": (100 * bs["aterbet"]).round(),
        "90 %-intervall": [f"{100 * a:.0f}–{100 * b:.0f} %" for a, b in zip(bs["lag"], bs["hog"])],
        "P(>100 %)": (100 * bs["p_over_100"]).round().astype(int).astype(str) + " %",
        "P(>streck)": [("–" if pd.isna(v) else f"{100 * v:.0f} %") for v in bs["p_battre_an_ref"]],
    }, index=bs.index)
    if "forvantad" in d:
        g = d.groupby("strategi")
        ut["förväntat %"] = (100 * g["forvantad"].sum() / g["kostnad"].sum()).round()
        ut["utfall/förv"] = (g["utdelning"].sum() / g["forvantad"].sum()).round(2)
    return ut


def sida_modell():
    mf = datamapp() / "modell" / "modell.json"
    k1, k2, k3 = st.columns(3)
    if mf.exists():
        info = json.loads(mf.read_text())
        k1.metric("Modellen tränad", info["tranad"][:10], border=True)
        k2.metric("Tränad på", f'{info["lopp"]:,} lopp'.replace(",", " "), f'{info["fran"]} – {info["till"]}',
                  delta_color="off", border=True)
        k3.metric("Använder odds", "ja" if info.get("anvand_odds") else "nej",
                  f'omtränas var {cfg()["modell"]["omtraning_dagar"]}:e dag', delta_color="off", border=True)
    else:
        k1.warning("Ingen modell tränad än.")

    c1, c2, c3 = st.columns(3)
    with c1:
        knapp("🧠  Träna om modellen", ["traena"], "Tar några minuter. Auto gör det själv varje vecka.")
    with c2:
        knapp("🔄  Hämta nya resultat", ["uppdatera"], "Resultat + rättning av spelade system. Auto gör det varje natt.")
    with c3:
        knapp("📊  Utvärdera signalerna", ["signalrapport"], "Vann hästar med positiva signaler oftare än väntat?")

    st.subheader("Backtest")
    with st.expander("Kör en ny backtest"):
        b1, b2, b3 = st.columns(3)
        bt_fran = b1.date_input("Från", date(2022, 1, 1), key="bt_fran")
        bt_budget = b2.number_input("Budget per omgång (kr)", 1, 5000, int(cfg()["spel"]["budget_kr"]),
                                    step=50, key="bt_budget")
        bt_om = b3.selectbox("Omträning", ["manad", "kvartal"], key="bt_om",
                             format_func=lambda x: {"manad": "varje månad", "kvartal": "varje kvartal (snabbare)"}[x])
        knapp("▶️  Starta backtest", ["backtest", "--fran", bt_fran.isoformat(), "--budget", str(bt_budget),
                                     "--omtraning", bt_om], "Simulerar tidigare omgångar med riktig utdelning. "
              "Tar lång tid.", typ="primary", nyckel="backtest")
    filer = sorted(Path(cfg()["data"]["utdata"]).glob("backtest_*.csv"), key=lambda p: p.stat().st_mtime,
                   reverse=True)
    if not filer:
        st.info("Ingen backtest än.")
    else:
        fil = st.selectbox("Visa backtest", filer, format_func=lambda p: p.stem.replace("backtest_", ""))
        d = pd.read_csv(fil)
        d["netto"] = d["utdelning"] - d["kostnad"]
        st.markdown("**Hur säkert är resultatet?**")
        st.dataframe(ki_tabell(d), width="stretch")
        st.caption("90 %-intervall: där återbetalningen hamnar 90 % av gångerna om omgångarna dras om. "
                   "Bara om hela intervallet ligger över 100 % finns en trolig vinst. "
                   "Utfall/förv under 1 betyder att strategin överskattar sig själv.")
        kurva = (d.groupby(["datum", "strategi"])["netto"].sum().unstack(fill_value=0).cumsum()
                 .reset_index().melt("datum", var_name="strategi", value_name="netto"))
        kurva["datum"] = pd.to_datetime(kurva["datum"])
        strat = [s for s in d["strategi"].unique() if s != "streck"]
        doman = strat[:len(SERIE)] + (["streck"] if "streck" in d["strategi"].unique() else [])
        farger = SERIE[:len(doman) - ("streck" in doman)] + ([REFERENS] if "streck" in doman else [])
        diagram = alt.Chart(kurva[kurva["strategi"].isin(doman)]).mark_line(strokeWidth=2).encode(
            x=alt.X("datum:T", title=None, axis=alt.Axis(grid=False)),
            y=alt.Y("netto:Q", title="Netto (kr)", axis=alt.Axis(gridOpacity=.35)),
            color=alt.Color("strategi:N", scale=alt.Scale(domain=doman, range=farger),
                            legend=alt.Legend(orient="top", title=None)),
            strokeDash=alt.condition(alt.datum.strategi == "streck", alt.value([5, 4]), alt.value([1, 0])),
            tooltip=["strategi:N", alt.Tooltip("datum:T", format="%Y-%m-%d"),
                     alt.Tooltip("netto:Q", format="+,.0f", title="netto (kr)")])
        st.markdown("**Netto över tid per strategi** (streckad grå = spela som folket)")
        st.altair_chart(diagram.properties(height=300), width="stretch")
        with st.expander("Alla omgångar i backtesten"):
            st.dataframe(d, hide_index=True, width="stretch")
    analyser = sorted(Path(cfg()["data"]["utdata"]).glob("analys_*.txt"), reverse=True)
    if analyser:
        with st.expander(f"Senaste träffsäkerhetsanalys ({analyser[0].stem.replace('analys_', '')})"):
            st.code(analyser[0].read_text(encoding="utf-8"), language=None)


# ---------- sida: drift ----------

@st.fragment(run_every=3)
def visa_jobb():
    lista = jobb()
    if not lista:
        st.info("Inga jobb än.")
        return
    st.dataframe(pd.DataFrame(lista)[["status", "kommando", "start"]], hide_index=True, width="stretch",
                 height=min(38 + 35 * len(lista), 320))
    namn = st.selectbox("Visa logg för", [j["namn"] for j in lista],
                        format_func=lambda n: next(f"{j['status']}  {j['kommando']}  ({j['start']})"
                                                   for j in lista if j["namn"] == n), key="jobbval")
    valt = next(j for j in lista if j["namn"] == namn)
    if valt["status"] == "⏳ kör" and st.button("⏹  Stoppa jobbet", key=f"stopp_{namn}"):
        try:
            os.killpg(valt["pid"], signal.SIGTERM)
            st.warning("Stoppsignal skickad.")
        except OSError as e:
            st.error(str(e))
    text = valt["log"].read_text(errors="replace") if valt["log"].exists() else ""
    st.code("\n".join(text.splitlines()[-300:]) or "(ingen utskrift än)", language=None)


def logg(namn: str, rader: int = 60) -> str:
    p = datamapp() / namn
    return "\n".join(p.read_text(errors="replace").splitlines()[-rader:]) if p.exists() else "(tom)"


def sida_drift():
    st.subheader("Jobb")
    st.caption("Allt du startar här och på andra sidor körs i bakgrunden och syns i listan.")
    visa_jobb()
    st.subheader("Automatiken")
    a1, a2 = st.columns(2)
    with a1, st.expander("Auto (cron var 15:e min)"):
        st.code(logg("auto.log"), language=None)
    with a2, st.expander("Signalrundor"):
        st.code(logg("signaler.log"), language=None)
    with st.expander("Status"):
        try:
            st.code(kor_nu(["status"]), language=None)
        except subprocess.TimeoutExpired:
            st.warning("Status tog för lång tid.")

    st.subheader("Data")
    with st.expander("Hämta historik (sällan behövs)"):
        d1, d2, d3 = st.columns(3)
        with d1:
            fran = st.date_input("Spel från", date(2016, 1, 1), key="bf_fran")
            knapp("Hämta historiska spel", ["backfill", "--fran", fran.isoformat()], "Lång körning.",
                  nyckel="backfill")
        with d2:
            bara_nya = st.checkbox("Bara hästar sedan datum", key="hist_cb")
            hfran = st.date_input("Hästar från", date(2020, 1, 1), key="h_fran", disabled=not bara_nya)
            knapp("Hämta hästhistorik", ["historik"] + (["--fran", hfran.isoformat()] if bara_nya else []),
                  "Ett anrop per häst, flera timmar första gången.", nyckel="historik")
        with d3:
            knapp("Spara streck/odds nu", ["snapshot"], "Auto gör det varje timme de sista 72 h.",
                  nyckel="snapshot")
            jp = st.number_input("Överförd jackpot (kr) för manuellt spel", 0, 100_000_000, 0, step=100_000)
            knapp("Bygg spelfil med jackpot", ["spela"] + (["--jackpot", str(jp)] if jp else []),
                  "Bara om ATG har en överförd jackpot.", nyckel="spela_jp")

    st.subheader("Inställningar")
    with st.expander(f"Redigera config.toml ({CONFIG})"):
        text = st.text_area("config.toml", CONFIG.read_text(encoding="utf-8"), height=600, key="cfgtext",
                            label_visibility="collapsed")
        if st.button("💾  Spara inställningar", type="primary"):
            try:
                tomllib.loads(text)
                CONFIG.write_text(text, encoding="utf-8")
                st.success("Sparat. Gäller från nästa körning.")
            except tomllib.TOMLDecodeError as e:
                st.error(f"Fel i filen, inte sparad: {e}")
    env = ROOT / ".env"
    st.caption("Claude API-nyckel: " + ("✅ finns i .env" if env.exists() and "ANTHROPIC_API_KEY=sk-" in
                                       env.read_text() else "❌ saknas (behövs bara för research/extraktion med Claude)"))


# ---------- navigering ----------

sidor = st.navigation([
    st.Page(sida_omgang, title="Nästa omgång", icon="🏁", url_path="omgang", default=True),
    st.Page(sida_resultat, title="Resultat", icon="📈", url_path="resultat"),
    st.Page(sida_modell, title="Modell & test", icon="🧠", url_path="modell"),
    st.Page(sida_drift, title="Drift", icon="⚙️", url_path="drift"),
], position="top")
sidor.run()
