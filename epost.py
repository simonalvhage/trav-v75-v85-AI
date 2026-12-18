"""E-post när spelfilen är klar: vad som ska markeras i ATG-appen + spelfil och txt som bilagor.

Konfiguration i config.toml under [epost]. Lösenordet läses ur en fil (en rad, chmod 600) så att
det aldrig hamnar i config eller git. För Zoho: skapa ett applösenord (Zoho Mail -> My Account ->
Security -> App Passwords) och lägg det i filen.

Testa: .venv/bin/python epost.py   (skickar ett testmejl med senaste spelfilen)
"""
from __future__ import annotations

import smtplib
import ssl
from email.message import EmailMessage
from pathlib import Path

TYPER = {".xml": ("application", "xml"), ".txt": ("text", "plain")}


def aktiv(cfg: dict) -> bool:
    e = cfg.get("epost") or {}
    return bool(e.get("till") and e.get("server"))


def bygg(cfg: dict, amne: str, text: str, bilagor=()) -> EmailMessage:
    e = cfg["epost"]
    m = EmailMessage()
    m["Subject"] = amne
    m["From"] = e.get("fran") or e["anvandare"]
    m["To"] = e["till"]
    m.set_content(text)
    for p in map(Path, bilagor):
        if p.exists():
            typ, sub = TYPER.get(p.suffix.lower(), ("application", "octet-stream"))
            m.add_attachment(p.read_bytes(), maintype=typ, subtype=sub, filename=p.name)
    return m


def skicka(cfg: dict, amne: str, text: str, bilagor=()) -> bool:
    """Skickar om [epost] är ifyllt. Returnerar True om mejlet skickades. Kastar vid fel."""
    if not aktiv(cfg):
        return False
    e = cfg["epost"]
    losen = Path(e["losenord_fil"]).read_text(encoding="utf-8").strip()
    m = bygg(cfg, amne, text, bilagor)
    port = int(e.get("port", 465))
    ctx = ssl.create_default_context()
    if port == 465:
        s = smtplib.SMTP_SSL(e["server"], port, timeout=30, context=ctx)
    else:
        s = smtplib.SMTP(e["server"], port, timeout=30)
        s.starttls(context=ctx)
    with s:
        s.login(e.get("anvandare") or e["fran"], losen)
        s.send_message(m)
    return True


def kupongtext(rubrik: str, valda: list[list[int]], tabell: list[list[dict]], samm: list[str]) -> str:
    """Mejltext: vad som ska markeras per avdelning (med hästnamn), sedan sammanfattningen."""
    rader = [rubrik, "", "Markera i ATG-appen (vanligt system, ingen fil behövs):"]
    for i, (v, avd) in enumerate(zip(valda, tabell), 1):
        namn = {h["nr"]: h["hast"] for h in avd}
        rader.append(f"Avd {i}: " + ", ".join(f"{n} {namn.get(n, '')}".strip() for n in v))
    rader += ["", "Exportrad: " + " | ".join(f"{i}: {','.join(map(str, v))}" for i, v in enumerate(valda, 1)),
              "", *samm, "", "Bilagor: spelfilen (XML, för filinlämning på atg.se) och hela analysen (txt)."]
    return "\n".join(rader)


if __name__ == "__main__":
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from common import load_config
    cfg = load_config()
    if not aktiv(cfg):
        sys.exit("[epost] är inte ifyllt i config.toml")
    ut = Path(cfg["data"]["utdata"])
    txt = max(ut.glob("*_system.txt"), key=lambda p: p.stat().st_mtime, default=None)
    xml = max(ut.glob("*.xml"), key=lambda p: p.stat().st_mtime, default=None)
    skicka(cfg, "v85: testmejl", "Testmejl från v85 (CT 110). Senaste spelfil och analys bifogade.\n\n"
           + (txt.read_text(encoding="utf-8")[:1500] if txt else ""), [p for p in (xml, txt) if p])
    print(f"Testmejl skickat till {cfg['epost']['till']}")
