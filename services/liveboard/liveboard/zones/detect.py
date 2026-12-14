"""Pure detectors. Candles are 5-minute bars with t/o/h/l/c and optional fc.

Rules (cash session, confirmed swings only — a swing needs `swing_lookback`
bars on each side, so the newest bars do not repaint older swings):

- Bullish order block: last down candle (close < open) before an up move that
  closes above a prior swing high. The zone is the candle body. The move from
  that candle's low to the break close must be >= displacement_mult * average
  5m range. Bearish is the mirror.
- Mitigated when a later candle trades through the 50% level (bullish: low <=
  mid). Invalidated when a later candle closes beyond the far side.
- Bullish FVG: candle[i].low > candle[i-2].high. Filled when a later low
  reaches the far side. Bearish is the mirror.
- Liquidity: swing highs (buy-side) and swing lows (sell-side), equal
  highs/lows within equal_tolerance_pct, previous-day high/low, opening-range
  high/low. Swept when a later candle wicks through the level and closes back.
- BOS continues the current direction. CHoCH is the first break the other way.
  The first break of the session is a BOS.
"""

from __future__ import annotations

from .config import ZONE_CONFIG


def _cfg(config: dict | None) -> dict:
    out = dict(ZONE_CONFIG)
    if config:
        out.update(config)
    return out


def _avg_range(candles: list[dict], end: int) -> float:
    sl = candles[:end] if end > 0 else candles[:1]
    xs = [c["h"] - c["l"] for c in sl if c["h"] >= c["l"]]
    if not xs:
        return 0.0
    return sum(xs) / len(xs)


def find_swings(candles: list[dict], lookback: int) -> tuple[list[dict], list[dict]]:
    """Confirmed swing highs and lows. The extreme must be unique in the window
    so a flat top becomes one swing (the right edge) only if both sides dip."""
    highs, lows = [], []
    n = len(candles)
    if lookback < 1 or n < lookback * 2 + 1:
        return highs, lows
    for i in range(lookback, n - lookback):
        window = candles[i - lookback : i + lookback + 1]
        hi = candles[i]["h"]
        lo = candles[i]["l"]
        left, right = window[:lookback], window[lookback + 1 :]
        if hi == max(c["h"] for c in window) and any(c["h"] < hi for c in left) and any(c["h"] < hi for c in right):
            # rightmost bar of a plateau
            if candles[i + 1]["h"] < hi or i + 1 >= n:
                highs.append({"index": i, "price": hi, "t": candles[i]["t"]})
        if lo == min(c["l"] for c in window) and any(c["l"] > lo for c in left) and any(c["l"] > lo for c in right):
            if candles[i + 1]["l"] > lo or i + 1 >= n:
                lows.append({"index": i, "price": lo, "t": candles[i]["t"]})
    return highs, lows


def _body_zone(candle: dict) -> tuple[float, float, str] | None:
    top, bottom = max(candle["o"], candle["c"]), min(candle["o"], candle["c"])
    basis = "body"
    if top - bottom <= 1e-9:
        top, bottom = candle["h"], candle["l"]
        basis = "range"
    if top - bottom <= 1e-9:
        return None
    return top, bottom, basis


def _futures_aligned(break_c: dict, origin: dict, side: str) -> bool | None:
    a, b = break_c.get("fc"), origin.get("fc")
    if a is None or b is None:
        return None
    if side == "bullish":
        return a > b
    return a < b


def _structure_and_obs(candles: list[dict], cfg: dict) -> tuple[list[dict], list[dict], list[dict], list[dict]]:
    lookback = int(cfg["swing_lookback"])
    mult = float(cfg["displacement_mult"])
    swing_highs, swing_lows = find_swings(candles, lookback)
    events: list[dict] = []
    obs: list[dict] = []
    seen_ob: set[tuple] = set()
    bias = None
    broken_hi: set[int] = set()
    broken_lo: set[int] = set()
    hi_p = lo_p = 0
    confirmed_hi: list[dict] = []
    confirmed_lo: list[dict] = []

    for i, candle in enumerate(candles):
        while hi_p < len(swing_highs) and swing_highs[hi_p]["index"] + lookback <= i:
            confirmed_hi.append(swing_highs[hi_p])
            hi_p += 1
        while lo_p < len(swing_lows) and swing_lows[lo_p]["index"] + lookback <= i:
            confirmed_lo.append(swing_lows[lo_p])
            lo_p += 1

        sh = next((s for s in reversed(confirmed_hi) if s["index"] not in broken_hi), None)
        sl = next((s for s in reversed(confirmed_lo) if s["index"] not in broken_lo), None)

        if sh and candle["c"] > sh["price"]:
            kind = "BOS" if bias in (None, "bullish") else "CHoCH"
            bias = "bullish"
            broken_hi.add(sh["index"])
            origin = next((s for s in reversed(confirmed_lo) if s["index"] < i), None)
            ob = _bullish_ob(candles, i, origin["index"] if origin else 0, mult, float(cfg["min_zone_mult"]))
            events.append({
                "kind": kind,
                "side": "bullish",
                "t": candle["t"],
                "index": i,
                "price": candle["c"],
                "level": sh["price"],
                "level_t": sh["t"],
                "futures_aligned": _futures_aligned(candle, candles[sh["index"]], "bullish"),
            })
            if ob:
                ob["futures_aligned"] = _futures_aligned(candle, candles[ob["index"]], "bullish")
                key = (ob["side"], ob["index"])
                if key not in seen_ob:
                    seen_ob.add(key)
                    obs.append(ob)
        elif sl and candle["c"] < sl["price"]:
            kind = "BOS" if bias in (None, "bearish") else "CHoCH"
            bias = "bearish"
            broken_lo.add(sl["index"])
            origin = next((s for s in reversed(confirmed_hi) if s["index"] < i), None)
            ob = _bearish_ob(candles, i, origin["index"] if origin else 0, mult, float(cfg["min_zone_mult"]))
            events.append({
                "kind": kind,
                "side": "bearish",
                "t": candle["t"],
                "index": i,
                "price": candle["c"],
                "level": sl["price"],
                "level_t": sl["t"],
                "futures_aligned": _futures_aligned(candle, candles[sl["index"]], "bearish"),
            })
            if ob:
                ob["futures_aligned"] = _futures_aligned(candle, candles[ob["index"]], "bearish")
                key = (ob["side"], ob["index"])
                if key not in seen_ob:
                    seen_ob.add(key)
                    obs.append(ob)

    _resolve_obs(candles, obs)
    return swing_highs, swing_lows, events, obs


def _bullish_ob(candles: list[dict], break_i: int, origin_i: int, mult: float, min_zone_mult: float) -> dict | None:
    ob_i = None
    for j in range(break_i - 1, origin_i - 1, -1):
        if candles[j]["c"] < candles[j]["o"]:
            ob_i = j
            break
    if ob_i is None:
        return None
    zone = _body_zone(candles[ob_i])
    if not zone:
        return None
    top, bottom, basis = zone
    avg = _avg_range(candles, break_i)
    leg = candles[break_i]["c"] - candles[ob_i]["l"]
    if avg <= 0 or leg < mult * avg:
        return None
    if avg > 0 and (top - bottom) < min_zone_mult * avg:
        return None
    return {
        "side": "bullish",
        "basis": basis,
        "index": ob_i,
        "t": candles[ob_i]["t"],
        "break_t": candles[break_i]["t"],
        "break_index": break_i,
        "formed_t": candles[break_i]["t"],
        "top": top,
        "bottom": bottom,
        "mid": (top + bottom) / 2,
        # Displacement that created the block, in average-range units at the break.
        "impulse": (leg / avg) if avg else None,
        "mitigated": False,
        "mitigated_at": None,
        "invalidated": False,
        "invalidated_at": None,
    }


def _bearish_ob(candles: list[dict], break_i: int, origin_i: int, mult: float, min_zone_mult: float) -> dict | None:
    ob_i = None
    for j in range(break_i - 1, origin_i - 1, -1):
        if candles[j]["c"] > candles[j]["o"]:
            ob_i = j
            break
    if ob_i is None:
        return None
    zone = _body_zone(candles[ob_i])
    if not zone:
        return None
    top, bottom, basis = zone
    avg = _avg_range(candles, break_i)
    leg = candles[ob_i]["h"] - candles[break_i]["c"]
    if avg <= 0 or leg < mult * avg:
        return None
    if avg > 0 and (top - bottom) < min_zone_mult * avg:
        return None
    return {
        "side": "bearish",
        "basis": basis,
        "index": ob_i,
        "t": candles[ob_i]["t"],
        "break_t": candles[break_i]["t"],
        "break_index": break_i,
        "formed_t": candles[break_i]["t"],
        "top": top,
        "bottom": bottom,
        "mid": (top + bottom) / 2,
        "impulse": (leg / avg) if avg else None,
        "mitigated": False,
        "mitigated_at": None,
        "invalidated": False,
        "invalidated_at": None,
    }


def _resolve_obs(candles: list[dict], obs: list[dict]) -> None:
    for ob in obs:
        start = ob["break_index"] + 1
        for c in candles[start:]:
            if ob["side"] == "bullish":
                if c["c"] < ob["bottom"]:
                    ob["invalidated"] = True
                    ob["invalidated_at"] = c["t"]
                    if not ob["mitigated"]:
                        ob["mitigated"] = True
                        ob["mitigated_at"] = c["t"]
                    break
                if not ob["mitigated"] and c["l"] <= ob["mid"]:
                    ob["mitigated"] = True
                    ob["mitigated_at"] = c["t"]
            else:
                if c["c"] > ob["top"]:
                    ob["invalidated"] = True
                    ob["invalidated_at"] = c["t"]
                    if not ob["mitigated"]:
                        ob["mitigated"] = True
                        ob["mitigated_at"] = c["t"]
                    break
                if not ob["mitigated"] and c["h"] >= ob["mid"]:
                    ob["mitigated"] = True
                    ob["mitigated_at"] = c["t"]


def _fvgs(candles: list[dict], cfg: dict) -> list[dict]:
    mult = float(cfg["fvg_min_mult"])
    out = []
    for i in range(2, len(candles)):
        avg = _avg_range(candles, i)
        # bullish imbalance: low of the third candle above high of the first
        if candles[i]["l"] > candles[i - 2]["h"]:
            bottom = candles[i - 2]["h"]
            top = candles[i]["l"]
            if avg <= 0 or (top - bottom) >= mult * avg:
                move = candles[i]["c"] - candles[i - 2]["l"]
                gap = {
                    "side": "bullish", "t": candles[i]["t"], "index": i,
                    "formed_t": candles[i]["t"],
                    "top": top, "bottom": bottom, "mid": (top + bottom) / 2,
                    "impulse": (move / avg) if avg and move > 0 else None,
                    "filled": False, "filled_at": None,
                }
                for c in candles[i + 1 :]:
                    if c["l"] <= bottom:
                        gap["filled"] = True
                        gap["filled_at"] = c["t"]
                        break
                out.append(gap)
        elif candles[i]["h"] < candles[i - 2]["l"]:
            top = candles[i - 2]["l"]
            bottom = candles[i]["h"]
            if avg <= 0 or (top - bottom) >= mult * avg:
                move = candles[i - 2]["h"] - candles[i]["c"]
                gap = {
                    "side": "bearish", "t": candles[i]["t"], "index": i,
                    "formed_t": candles[i]["t"],
                    "top": top, "bottom": bottom, "mid": (top + bottom) / 2,
                    "impulse": (move / avg) if avg and move > 0 else None,
                    "filled": False, "filled_at": None,
                }
                for c in candles[i + 1 :]:
                    if c["h"] >= top:
                        gap["filled"] = True
                        gap["filled_at"] = c["t"]
                        break
                out.append(gap)
    return out


def _cluster_equals(levels: list[dict], tolerance_pct: float) -> list[dict]:
    if len(levels) < 2 or tolerance_pct <= 0:
        return []
    tol = tolerance_pct / 100.0
    ordered = sorted(levels, key=lambda x: x["price"])
    groups: list[list[dict]] = [[ordered[0]]]
    for lv in ordered[1:]:
        mean = sum(x["price"] for x in groups[-1]) / len(groups[-1])
        if mean and abs(lv["price"] - mean) / mean <= tol:
            groups[-1].append(lv)
        else:
            groups.append([lv])
    out = []
    for g in groups:
        if len(g) < 2:
            continue
        price = sum(x["price"] for x in g) / len(g)
        out.append({
            "price": price,
            "t": max(x["t"] for x in g),
            "index": max(x["index"] for x in g),
            "count": len(g),
        })
    return out


def _first_sweep(candles: list[dict], start: int, price: float, side: str) -> str | None:
    """Wick through the level and close back on the original side. A close
    beyond the level is a break, not a sweep."""
    for c in candles[start:]:
        if side == "buy":
            if c["h"] > price and c["c"] < price:
                return c["t"]
        else:
            if c["l"] < price and c["c"] > price:
                return c["t"]
    return None


def _liquidity(candles: list[dict], swing_highs: list[dict], swing_lows: list[dict], prev: dict, cfg: dict) -> list[dict]:
    levels = []
    for s in swing_highs:
        levels.append({
            "kind": "swing_high", "side": "buy", "price": s["price"], "t": s["t"],
            "index": s["index"], "count": 1,
        })
    for s in swing_lows:
        levels.append({
            "kind": "swing_low", "side": "sell", "price": s["price"], "t": s["t"],
            "index": s["index"], "count": 1,
        })
    for eq in _cluster_equals(swing_highs, float(cfg["equal_tolerance_pct"])):
        levels.append({
            "kind": "equal_highs", "side": "buy", "price": eq["price"], "t": eq["t"],
            "index": eq["index"], "count": eq["count"],
        })
    for eq in _cluster_equals(swing_lows, float(cfg["equal_tolerance_pct"])):
        levels.append({
            "kind": "equal_lows", "side": "sell", "price": eq["price"], "t": eq["t"],
            "index": eq["index"], "count": eq["count"],
        })

    ph, pl = prev.get("high"), prev.get("low")
    if ph:
        levels.append({"kind": "pdh", "side": "buy", "price": float(ph), "t": candles[0]["t"] if candles else None, "index": -1, "count": 1})
    if pl:
        levels.append({"kind": "pdl", "side": "sell", "price": float(pl), "t": candles[0]["t"] if candles else None, "index": -1, "count": 1})

    start, end = cfg["opening_range_start"], cfg["opening_range_end"]
    or_bars = [c for c in candles if start <= c["t"] < end]
    if or_bars:
        orh = max(c["h"] for c in or_bars)
        orl = min(c["l"] for c in or_bars)
        or_i = candles.index(or_bars[-1])
        levels.append({"kind": "orh", "side": "buy", "price": orh, "t": or_bars[-1]["t"], "index": or_i, "count": 1})
        levels.append({"kind": "orl", "side": "sell", "price": orl, "t": or_bars[-1]["t"], "index": or_i, "count": 1})

    by_t = {c["t"]: i for i, c in enumerate(candles)}
    for lv in levels:
        if lv["kind"] in ("pdh", "pdl"):
            start_i = 0
        else:
            start_i = lv["index"] + 1
        if lv["t"] in by_t and lv["kind"] not in ("pdh", "pdl"):
            start_i = by_t[lv["t"]] + 1
        swept = _first_sweep(candles, max(0, start_i), lv["price"], lv["side"])
        lv["swept"] = swept is not None
        lv["swept_at"] = swept
    return levels


def _dealing_range(swing_highs: list[dict], swing_lows: list[dict]) -> dict | None:
    if not swing_highs or not swing_lows:
        return None
    hi = max(swing_highs, key=lambda s: s["index"])
    lo = max(swing_lows, key=lambda s: s["index"])
    if hi["price"] <= lo["price"]:
        return None
    return {
        "high": hi["price"],
        "high_t": hi["t"],
        "low": lo["price"],
        "low_t": lo["t"],
        "equilibrium": (hi["price"] + lo["price"]) / 2,
    }


def _active_zone(z: dict, kind: str) -> bool:
    if kind == "order_block":
        return not z["mitigated"] and not z["invalidated"]
    return not z["filled"]


def evaluate_entry(det: dict, side: str | None, price: float | None, config: dict | None = None) -> dict | None:
    """Pullback-into-zone flag. `side` is the board side (bullish/bearish).

    Bullish: a sell-side sweep, then a bullish BOS or CHoCH, then price back
    inside an unmitigated bullish OB or unfilled bullish FVG whose midpoint is
    in the discount of that move (below the midpoint of the swept low and the
    high made after the sweep). Entry is the zone top, stop is beyond the
    bottom, target is the nearest unswept buy-side liquidity. Mirror for bears.
    Returned only when reward:risk >= min_rr.
    """
    cfg = _cfg(config)
    if side not in ("bullish", "bearish") or price is None:
        return None
    candles = det["candles"]
    if not candles:
        return None
    last = candles[-1]
    avg = det.get("avg_range") or 0.0
    buffer = float(cfg["stop_buffer_mult"]) * avg
    if buffer <= 0:
        buffer = abs(price) * 0.0005

    if side == "bullish":
        sweeps = [lv for lv in det["liquidity"] if lv["side"] == "sell" and lv["swept"]]
        structs = [e for e in det["structure"] if e["side"] == "bullish"]
        zones = (
            [("order_block", z) for z in det["order_blocks"] if z["side"] == "bullish"]
            + [("fvg", z) for z in det["fvgs"] if z["side"] == "bullish"]
        )
        targets = [lv for lv in det["liquidity"] if lv["side"] == "buy" and not lv["swept"]]
    else:
        sweeps = [lv for lv in det["liquidity"] if lv["side"] == "buy" and lv["swept"]]
        structs = [e for e in det["structure"] if e["side"] == "bearish"]
        zones = (
            [("order_block", z) for z in det["order_blocks"] if z["side"] == "bearish"]
            + [("fvg", z) for z in det["fvgs"] if z["side"] == "bearish"]
        )
        targets = [lv for lv in det["liquidity"] if lv["side"] == "sell" and not lv["swept"]]

    if not sweeps or not structs:
        return None
    sweep = max(sweeps, key=lambda lv: lv["swept_at"] or "")
    structs = [e for e in structs if e["t"] >= (sweep["swept_at"] or "")]
    if not structs:
        return None
    bos = max(structs, key=lambda e: e["t"])
    if last["t"] < bos["t"]:
        return None
    # Discount / premium is the dealing range of this setup, not the last
    # micro swing: swept level to the extreme printed after the sweep.
    span = [c for c in candles if c["t"] >= (sweep["swept_at"] or bos["t"])]
    if not span:
        return None
    if side == "bullish":
        lo, hi = sweep["price"], max(c["h"] for c in span)
    else:
        hi, lo = sweep["price"], min(c["l"] for c in span)
    if hi <= lo:
        return None
    eq = (hi + lo) / 2.0

    best = None
    for kind, z in zones:
        if not _active_zone(z, kind):
            continue
        if z["t"] > bos["t"]:
            continue
        if side == "bullish" and z["mid"] >= eq:
            continue
        if side == "bearish" and z["mid"] <= eq:
            continue
        # Current price is inside the near half, so 50% has not been traded
        # and an FVG has not been filled.
        if side == "bullish":
            if not (z["mid"] < price <= z["top"]):
                continue
            if last["l"] > z["top"] and price > z["top"]:
                continue
            entry = z["top"]
            stop = z["bottom"] - buffer
            risk = entry - stop
            if risk <= 0:
                continue
            above = [lv for lv in targets if lv["price"] > entry]
            if not above:
                continue
            target = min(above, key=lambda lv: lv["price"])
            reward = target["price"] - entry
        else:
            if not (z["bottom"] <= price < z["mid"]):
                continue
            if last["h"] < z["bottom"] and price < z["bottom"]:
                continue
            entry = z["bottom"]
            stop = z["top"] + buffer
            risk = stop - entry
            if risk <= 0:
                continue
            below = [lv for lv in targets if lv["price"] < entry]
            if not below:
                continue
            target = max(below, key=lambda lv: lv["price"])
            reward = entry - target["price"]
        if reward <= 0:
            continue
        rr = reward / risk
        if rr < float(cfg["min_rr"]):
            continue
        plan = {
            "flag": "pullback into zone",
            "side": side,
            "zone_kind": kind,
            "zone_t": z["t"],
            "zone_top": z["top"],
            "zone_bottom": z["bottom"],
            "entry": entry,
            "stop": stop,
            "target": target["price"],
            "target_kind": target["kind"],
            "target_t": target["t"],
            "rr": rr,
            "sweep_t": sweep["swept_at"],
            "sweep_kind": sweep["kind"],
            "structure_kind": bos["kind"],
            "structure_t": bos["t"],
        }
        if best is None or plan["rr"] > best["rr"]:
            best = plan
    return best


def nearest_zone(det: dict, price: float | None) -> dict | None:
    if price is None or price == 0:
        return None
    best = None
    best_dist = None
    for kind, rows in (("order_block", det["order_blocks"]), ("fvg", det["fvgs"])):
        for z in rows:
            if not _active_zone(z, kind):
                continue
            if z["bottom"] <= price <= z["top"]:
                dist = 0.0
            else:
                dist = min(abs(price - z["top"]), abs(price - z["bottom"]))
            pct = dist / abs(price) * 100
            if best_dist is None or pct < best_dist:
                best_dist = pct
                best = {
                    "kind": kind,
                    "side": z["side"],
                    "t": z["t"],
                    "top": z["top"],
                    "bottom": z["bottom"],
                    "distance_pct": pct,
                    "impulse": z.get("impulse"),
                    "formed_t": z.get("formed_t") or z.get("break_t") or z["t"],
                }
    return best


def analyze(candles: list[dict], prev: dict | None = None, config: dict | None = None) -> dict:
    cfg = _cfg(config)
    prev = prev or {}
    candles = [c for c in candles if c.get("o") is not None and c.get("h") is not None and c.get("l") is not None and c.get("c") is not None]
    swing_highs, swing_lows, events, obs = _structure_and_obs(candles, cfg)
    fvgs = _fvgs(candles, cfg)
    liquidity = _liquidity(candles, swing_highs, swing_lows, prev, cfg) if candles else []
    avg = _avg_range(candles, len(candles))
    return {
        "candles": candles,
        "avg_range": avg,
        "swing_highs": swing_highs,
        "swing_lows": swing_lows,
        "structure": events,
        "order_blocks": obs,
        "fvgs": fvgs,
        "liquidity": liquidity,
        "dealing_range": _dealing_range(swing_highs, swing_lows),
        "config": cfg,
    }
