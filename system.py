"""Systembyggare och rättning.

Tre sätt att bygga system:
  traff  störst chans till flest rätt (ingen hänsyn till utdelning)
  ev     störst förväntad utdelning över ALLA vinstnivåer (EVModell, Monte Carlo)
  varde  äldre metod, bara toppnivån (se nedan)

Värdemetoden maximerar förväntad utdelning på högsta vinstklassen per satsad krona:
    EV(rad) = P(raden vinner) * andel_av_potten
P kommer från modellen (oberoende avdelningar). Andelen av potten beror på hur många
andra som har samma rad: förväntat antal = R * produkt(streck), där R = antal rader
som spelas totalt. Med Poisson-antagande blir förväntad andel (1 - e^-λ)/λ.

Värdeindex = R * EV / rader. 1.0 = samma förväntade 8-rättsvärde som folket i snitt.
I värdeberäkningen räknas vinstchansen som högst max_varde x streck (standard 3), så att
skrällar med nästan noll streck inte tar över systemet.
Lägre vinstklasser optimeras inte, men räknas med i backtest (med verklig utdelning).
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

MAX_NR = 15            # ATG-filen har 15 positioner per avdelning för V85
MAX_RADER_KUPONG = 5000


@dataclass
class Avd:
    nr: np.ndarray            # startnummer
    p: np.ndarray             # vinstchans enligt strategin (summa 1)
    s: np.ndarray             # streck (summa 1)
    namn: list[str] = field(default_factory=list)


def andel(lam: np.ndarray) -> np.ndarray:
    """E[1/(X+1)] för X ~ Poisson(lam): förväntad andel av potten om raden vinner."""
    lam = np.asarray(lam, dtype=float)
    ut = np.ones_like(lam)
    m = lam > 1e-9
    ut[m] = -np.expm1(-lam[m]) / lam[m]
    return ut


def _pv(a: Avd, max_varde: float) -> np.ndarray:
    """Vinstchans som används i värdeberäkningen: högst max_varde x streck.
    Skyddar mot att små felskattningar på skrällar med nästan noll streck dominerar."""
    return np.minimum(a.p, max_varde * a.s) if max_varde else a.p


def _kombinationer(avd: list[Avd], val: list[list[int]], hoppa: int | None = None,
                   max_varde: float = 0):
    P, S = np.array([1.0]), np.array([1.0])
    for j, (a, v) in enumerate(zip(avd, val)):
        if j == hoppa:
            continue
        P = np.outer(P, _pv(a, max_varde)[v]).ravel()
        S = np.outer(S, a.s[v]).ravel()
    return P, S


def ev_topp(avd: list[Avd], val: list[list[int]], R: float, max_varde: float = 0) -> float:
    """Förväntad andel av toppotten (summa över systemets rader)."""
    P, S = _kombinationer(avd, val, max_varde=max_varde)
    return float((P * andel(R * S)).sum())


def chans_ratt(avd: list[Avd], val: list[list[int]]) -> dict[int, float]:
    """Modellens chans att systemets bästa rad får minst k rätt."""
    poly = np.array([1.0])
    for a, v in zip(avd, val):
        h = float(a.p[v].sum())
        poly = np.convolve(poly, [1 - h, h])
    return {k: float(poly[k:].sum()) for k in range(len(poly))}


def antal_rader(val: list[list[int]]) -> int:
    n = 1
    for v in val:
        n *= len(v)
    return n


def bygg_system(avd: list[Avd], max_rader: int, R: float, max_per_avd: int = 8,
                min_index: float | None = None, max_varde: float = 3.0, mal: str = "varde"
                ) -> tuple[list[list[int]], float]:
    """Girig systembyggare. Börjar med mest sannolika hästen per avdelning och lägger sedan
    till den häst som ger mest per ny rad, tills budgeten är slut.
      mal="varde": mest förväntat 8-rättsvärde (stannar om värdet per rad < min_index)
      mal="traff": störst chans att få alla rätt (ingen hänsyn till utdelning)
    Returnerar (index per avdelning, värdeindex)."""
    max_rader = min(max_rader, MAX_RADER_KUPONG)
    ok = [np.where(a.nr <= MAX_NR)[0] for a in avd]
    if any(len(o) == 0 for o in ok):
        raise ValueError("En avdelning saknar hästar som kan lämnas in.")
    val = [[int(o[np.argmax(a.p[o])])] for a, o in zip(avd, ok)]
    rader = 1
    while True:
        bast = None
        for j, (a, o) in enumerate(zip(avd, ok)):
            if len(val[j]) >= max_per_avd:
                continue
            ovriga = rader // len(val[j])
            if rader + ovriga > max_rader:
                continue
            kand = np.array([h for h in o if h not in val[j]], dtype=int)
            if len(kand) == 0:
                continue
            if mal == "traff":
                P, _ = _kombinationer(avd, val, hoppa=j)
                marg = a.p[kand] * P.sum() / ovriga
            else:
                P, S = _kombinationer(avd, val, hoppa=j, max_varde=max_varde)
                pv = _pv(a, max_varde)
                dev = (pv[kand, None] * P[None, :] * andel(R * a.s[kand, None] * S[None, :])).sum(axis=1)
                marg = dev * R / ovriga
            k = int(np.argmax(marg))
            if bast is None or marg[k] > bast[2]:
                bast = (j, int(kand[k]), float(marg[k]), ovriga)
        if bast is None or (mal == "varde" and min_index is not None and bast[2] < min_index):
            break
        val[bast[0]].append(bast[1])
        rader += bast[3]
    for v in val:
        v.sort()
    idx = ev_topp(avd, val, R, max_varde) * R / rader
    return val, idx


# ---------- förväntad utdelning över alla vinstnivåer (Monte Carlo) ----------

def _steg(poly: np.ndarray, miss: np.ndarray, traff: np.ndarray) -> np.ndarray:
    """Ett avdelningssteg i polynomet 'antal rader med k rätt' (en rad per simulering)."""
    ut = np.zeros((poly.shape[0], poly.shape[1] + 1))
    ut[:, :-1] += poly * miss[:, None]
    ut[:, 1:] += poly * traff[:, None]
    return ut


class EVModell:
    """Förväntad utdelning för ett system, simulerad över N tänkta utfall.

    Varje utfall drar en vinnare per avdelning enligt vinstchansen p. Publikens antal
    vinnande rader per nivå skattas som R * P(slumprad enligt strecken får k rätt).
    Utdelning per rad = pott_k / (publikens rader + dina rader), 0 om under jackpotgränsen.
    Samma simuleringar används för alla system i en omgång (rättvis jämförelse).

    tak: högsta utdelning per omgång som räknas (kr). Utan tak domineras förväntan av
    utfall som är 1 på tiotusentals där nästan ingen annan har raden. Där är modellens
    sannolikheter som mest osäkra, och byggaren skulle bara jaga brus.
    max_varde: vinstchansen räknas som högst max_varde x strecket (samma skäl).
    """

    def __init__(self, avd: list[Avd], potter: dict[int, float], R: float, jackpot: dict[int, float],
                 flytt: dict | None = None, n: int = 4000, seed: int = 1, tak: float | None = None,
                 max_varde: float | None = None):
        if max_varde:      # försiktig vinstchans: högst max_varde x streck per häst
            avd = [Avd(nr=a.nr, p=(lambda q: q / q.sum())(np.minimum(a.p, max_varde * a.s)), s=a.s,
                       namn=a.namn) for a in avd]
        self.avd, self.potter, self.jackpot, self.flytt = avd, potter, jackpot, flytt or {}
        self.tak = tak
        self.n, self.L = n, len(avd)
        rng = np.random.default_rng(seed)
        self.W = np.stack([rng.choice(len(a.p), n, p=a.p) for a in avd], axis=1)
        poly = np.ones((n, 1))
        for j, a in enumerate(avd):
            s = a.s[self.W[:, j]]
            poly = _steg(poly, 1 - s, s)
        self.publik = R * poly
        self.nivaer = sorted(potter)

    def _traff(self, j: int, val_j) -> np.ndarray:
        mask = np.zeros(len(self.avd[j].p))
        mask[list(val_j)] = 1.0
        return mask[self.W[:, j]]

    def _ut(self, vara: np.ndarray) -> np.ndarray:
        tot = np.zeros(self.n)
        extra: dict[int, np.ndarray] = {}
        for k in self.nivaer:
            if k >= vara.shape[1]:
                continue
            pott = self.potter[k] + extra.get(k, 0.0)
            per = pott / np.maximum(self.publik[:, k] + vara[:, k], 1e-9)
            if k in self.flytt:
                grans, till = self.flytt[k]
                lag = per < grans
                extra[till] = extra.get(till, 0.0) + np.where(lag, pott, 0.0)
                per = np.where(lag, 0.0, per)
            elif k in self.jackpot:
                per = np.where(per < self.jackpot[k], 0.0, per)
            tot += vara[:, k] * per
        return np.minimum(tot, self.tak) if self.tak else tot

    def _poly(self, val, hoppa: int | None = None, A: list | None = None) -> np.ndarray:
        poly = np.ones((self.n, 1))
        for j in range(self.L):
            if j == hoppa:
                continue
            a = A[j] if A is not None else self._traff(j, val[j])
            poly = _steg(poly, len(val[j]) - a, a)
        return poly

    def ev(self, val: list[list[int]]) -> float:
        """Förväntad utdelning i kr för systemet (index per avdelning)."""
        return float(self._ut(self._poly(val)).mean())

    def bygg(self, max_rader: int, radpris: float, max_per_avd: int = 8, kandidater: int = 6,
             min_kvot: float | None = None) -> tuple[list[list[int]], float]:
        """Girig: lägg till den häst som ger mest förväntad utdelning per satsad krona."""
        max_rader = min(max_rader, MAX_RADER_KUPONG)
        ok = [np.where(a.nr <= MAX_NR)[0] for a in self.avd]
        if any(len(o) == 0 for o in ok):
            raise ValueError("En avdelning saknar hästar som kan lämnas in.")
        val = [[int(o[np.argmax(a.p[o])])] for a, o in zip(self.avd, ok)]
        rader = 1
        nu = self.ev(val)
        while True:
            A = [self._traff(j, val[j]) for j in range(self.L)]
            bast = None
            for j, (a, o) in enumerate(zip(self.avd, ok)):
                if len(val[j]) >= max_per_avd:
                    continue
                nya_rader = rader // len(val[j])
                if rader + nya_rader > max_rader:
                    continue
                rest = [h for h in o if h not in val[j]]
                if not rest:
                    continue
                rest = np.array(rest)
                ordn = list(rest[np.argsort(-a.p[rest])][:kandidater])
                ordn += [h for h in rest[np.argsort(-(a.p[rest] / a.s[rest]))][:3] if h not in ordn]
                utan = self._poly(val, hoppa=j, A=A)
                for h in ordn:
                    a2 = A[j] + (self.W[:, j] == h)
                    e = float(self._ut(_steg(utan, len(val[j]) + 1 - a2, a2)).mean())
                    kvot = (e - nu) / (nya_rader * radpris)
                    if bast is None or kvot > bast[2]:
                        bast = (j, int(h), kvot, nya_rader, e)
            if bast is None or (min_kvot is not None and bast[2] < min_kvot):
                break
            val[bast[0]].append(bast[1])
            rader += bast[3]
            nu = bast[4]
        for v in val:
            v.sort()
        return val, nu


def ratt_per_klass(valda_nr: list[list[int]], vinnare: list[list[int]]) -> dict[int, int]:
    """Antal rader med exakt k rätt, för alla k. Hanterar dött lopp (flera vinnare)."""
    poly = np.array([1.0])
    for S, W in zip(valda_nr, vinnare):
        a = len(set(S) & set(W))
        poly = np.convolve(poly, [len(S) - a, a])
    return {k: int(round(c)) for k, c in enumerate(poly) if round(c) > 0}


def utdelning_kr(ratt: dict[int, int], meta: dict) -> float:
    """Utdelning i kr enligt verklig utdelning, med vår egen andel av potten inräknad."""
    tot = 0.0
    for k, n in ratt.items():
        u = meta["utdelning"].get(str(k))
        if not u or n == 0:
            continue
        system, payout = u["systems"], u["payout"]
        pott = payout * system if system > 0 else meta["potter"].get(str(k), 0)
        tot += pott * n / (system + n)
    return tot / 100.0
