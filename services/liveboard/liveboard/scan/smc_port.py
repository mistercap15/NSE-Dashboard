"""Faithful Python port of SMC (Khilan) v3, Clean preset, swing structure only.

Bar order matches the Pine script: pivots, trailing range, OB/FVG upkeep,
sweeps, structure breaks (and the OB they create), then a new FVG.
`swingLen` is 15, the current indicator default. Internal structure stays off.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

P = dict(
    swingLen=15, intLen=5, maxStruct=3, obShow=1, maxDistAtr=4.0, extBars=15, obLook=150,
    fvgMin=0.5, fvgShow=1, maxSweeps=2, pdDepth=25.0, pdBars=60, zoneTr=82, fvgTr=90,
)
MAX_TRACK = 20
MINTICK = 0.1


def pivots(h, l, n):
    N = len(h)
    ph = [None] * N
    pl = [None] * N
    for i in range(2 * n, N):
        c = i - n
        if h[c] > max(h[c - n:c]) and h[c] >= max(h[c + 1:i + 1]):
            ph[i] = h[c]
        if l[c] < min(l[c - n:c]) and l[c] <= min(l[c + 1:i + 1]):
            pl[i] = l[c]
    return ph, pl


def atr14(rows):
    N = len(rows)
    tr = [0.0] * N
    for i, r in enumerate(rows):
        tr[i] = r["h"] - r["l"] if i == 0 else max(
            r["h"] - r["l"], abs(r["h"] - rows[i - 1]["c"]), abs(r["l"] - rows[i - 1]["c"])
        )
    out = [0.0] * N
    if N >= 14:
        out[13] = sum(tr[:14]) / 14
        for i in range(14, N):
            out[i] = (tr[i] + 13 * out[i - 1]) / 14
    return out


@dataclass
class Sw:
    price: float = math.nan
    idx: int = -1
    crossed: bool = True
    swept: bool = True


@dataclass
class Z:
    top: float
    bot: float
    t: int
    born: int = -1


def run(rows, p=None):
    p = p or P
    SL = p["swingLen"]
    N = len(rows)
    o = [r["o"] for r in rows]
    h = [r["h"] for r in rows]
    l = [r["l"] for r in rows]
    c = [r["c"] for r in rows]
    atr = atr14(rows)
    phS, plS = pivots(h, l, SL)
    swHi = Sw()
    swLo = Sw()
    trend = 0
    bullOB: list[Z] = []
    bearOB: list[Z] = []
    bullF: list[Z] = []
    bearF: list[Z] = []
    trTop = trBot = math.nan
    structs = []
    sweeps = []
    sigs = []

    def find_ob(bull, fromIdx, i):
        span = 0 if fromIdx < 0 else min(i - fromIdx, p["obLook"])
        best = None
        for k in range(1, span + 1):
            j = i - k
            opp = c[j] < o[j] if bull else c[j] > o[j]
            if opp and (best is None or (l[j] < l[best] if bull else h[j] > h[best])):
                best = j
        return best

    def add_zone(arr, top, bot, t, i):
        for z in reversed(arr):
            overlap = top >= z.bot and bot <= z.top
            uh = max(z.top, top) - min(z.bot, bot)
            if overlap and uh <= max(atr[i] * 3.0, MINTICK):
                z.top = max(z.top, top)
                z.bot = min(z.bot, bot)
                z.t = min(z.t, t)
                return
        arr.append(Z(top, bot, t, i))
        if len(arr) > MAX_TRACK:
            arr.pop(0)

    for i in range(N):
        if phS[i] is not None:
            swHi = Sw(phS[i], i - SL, False, False)
            trTop = phS[i]
        if plS[i] is not None:
            swLo = Sw(plS[i], i - SL, False, False)
            trBot = plS[i]
        if not math.isnan(trTop):
            trTop = max(trTop, h[i])
        if not math.isnan(trBot):
            trBot = min(trBot, l[i])
        for arr, bull in ((bullOB, True), (bearOB, False)):
            for z in reversed(list(arr)):
                gone = c[i] < z.bot if bull else c[i] > z.top
                if gone:
                    arr.remove(z)
        for z in reversed(list(bullF)):
            if l[i] <= z.bot:
                bullF.remove(z)
            elif l[i] < z.top:
                z.top = l[i]
        for z in reversed(list(bearF)):
            if h[i] >= z.top:
                bearF.remove(z)
            elif h[i] > z.bot:
                z.bot = h[i]
        bearSweep = (not math.isnan(swHi.price)) and (not swHi.crossed) and (not swHi.swept) and h[i] > swHi.price and c[i] < swHi.price
        bullSweep = (not math.isnan(swLo.price)) and (not swLo.crossed) and (not swLo.swept) and l[i] < swLo.price and c[i] > swLo.price
        if bearSweep:
            swHi.swept = True
            sweeps.append((i, -1, swHi.price, swHi.idx))
        if bullSweep:
            swLo.swept = True
            sweeps.append((i, 1, swLo.price, swLo.idx))
        hiIdx, loIdx = swHi.idx, swLo.idx
        evU = evD = 0
        if (not math.isnan(swHi.price)) and (not swHi.crossed) and c[i] > swHi.price:
            swHi.crossed = True
            evU = 2 if trend == -1 else 1
        if (not math.isnan(swLo.price)) and (not swLo.crossed) and c[i] < swLo.price:
            swLo.crossed = True
            evD = 2 if trend == 1 else 1
        if evU:
            trend = 1
            structs.append((i, "CHoCH" if evU == 2 else "BOS", 1, swHi.price, hiIdx))
            j = find_ob(True, hiIdx, i)
            if j is not None:
                add_zone(bullOB, h[j], l[j], j, i)
        if evD:
            trend = -1
            structs.append((i, "CHoCH" if evD == 2 else "BOS", -1, swLo.price, loIdx))
            j = find_ob(False, loIdx, i)
            if j is not None:
                add_zone(bearOB, h[j], l[j], j, i)
        if i >= 2:
            if l[i] > h[i - 2] and (l[i] - h[i - 2]) >= atr[i] * p["fvgMin"] and c[i - 1] > h[i - 2]:
                add_zone(bullF, l[i], h[i - 2], i - 1, i)
            if h[i] < l[i - 2] and (l[i - 2] - h[i]) >= atr[i] * p["fvgMin"] and c[i - 1] < l[i - 2]:
                add_zone(bearF, l[i - 2], h[i], i - 1, i)
    rng = trTop - trBot
    eq = (trTop + trBot) / 2 if rng == rng else math.nan
    zone = "-"
    if rng == rng and rng > 0:
        last = c[-1]
        zone = "Premium" if last > eq + rng * 0.05 else "Discount" if last < eq - rng * 0.05 else "EQ"
    return dict(
        rows=rows, N=N, atr=atr, trend=trend, bullOB=bullOB, bearOB=bearOB, bullF=bullF, bearF=bearF,
        trTop=trTop, trBot=trBot, eq=eq, zone=zone, structs=structs, sweeps=sweeps, sigs=sigs,
        swHi=swHi, swLo=swLo,
    )
