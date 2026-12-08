"""Klient för ATG:s (inofficiella) racinginfo-API, med hastighetsbegränsning och omförsök."""
from __future__ import annotations

import gzip
import json
import time
import urllib.error
import urllib.request

API = "https://www.atg.se/services/racinginfo/v1/api"
UA = "Mozilla/5.0 (compatible; v85-hobbyprojekt/1.0)"


class Atg:
    def __init__(self, per_sekund: float = 1.0, forsok: int = 5, timeout: int = 30):
        self.min_interval = 1.0 / per_sekund if per_sekund > 0 else 0.0
        self.forsok = forsok
        self.timeout = timeout
        self._last = 0.0
        self.anrop = 0

    def get(self, path: str):
        """GET mot API:t. Returnerar tolkad JSON, eller None vid 404."""
        for forsok in range(self.forsok):
            vanta = self.min_interval - (time.monotonic() - self._last)
            if vanta > 0:
                time.sleep(vanta)
            self._last = time.monotonic()
            self.anrop += 1
            req = urllib.request.Request(
                f"{API}/{path}",
                headers={"User-Agent": UA, "Accept": "application/json",
                         "Accept-Encoding": "gzip"})
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as r:
                    data = r.read()
                    if r.headers.get("Content-Encoding") == "gzip":
                        data = gzip.decompress(data)
                    return json.loads(data)
            except urllib.error.HTTPError as e:
                if e.code == 404:
                    return None
                if e.code in (429, 500, 502, 503, 504) and forsok + 1 < self.forsok:
                    time.sleep(10 * (forsok + 1))
                    continue
                raise
            except (urllib.error.URLError, TimeoutError, ConnectionError):
                if forsok + 1 < self.forsok:
                    time.sleep(10 * (forsok + 1))
        raise RuntimeError(f"ATG svarar inte på {path}")

    def kalender(self, datum: str) -> dict | None:
        return self.get(f"calendar/day/{datum}")

    def spel(self, game_id: str) -> dict | None:
        return self.get(f"games/{game_id}")

    def nasta(self, speltyp: str = "V85") -> dict | None:
        """Nästa kommande omgång: {'id', 'startTime', ...} eller None."""
        data = self.get(f"products/{speltyp}") or {}
        kommande = data.get("upcoming") or []
        return kommande[0] if kommande else None
