"""Chart patterns on an OHLC series. Same families as the daily scanner.

W / double bottom, M / double top, head and shoulders, inverse head and
shoulders, bull flag, bear flag, cup and handle. The hit object matches
GET /api/patterns so the app can draw it without a new parser.
"""
from __future__ import annotations


def _pivots(rows: list[dict], n: int = 3):
    highs, lows = [], []
    for i in range(n, len(rows) - n):
        h = rows[i]["h"]
        l = rows[i]["l"]
        if all(h >= rows[j]["h"] for j in range(i - n, i + n + 1) if j != i):
            highs.append((i, h))
        if all(l <= rows[j]["l"] for j in range(i - n, i + n + 1) if j != i):
            lows.append((i, l))
    return highs, lows


def _hit(symbol, pattern, direction, stage, neck, target, inv, last, start, end, quality, notes):
    risk = (last - inv) if direction == "long" else (inv - last)
    reward = (target - last) if direction == "long" else (last - target)
    rr = round(reward / risk, 2) if risk and risk > 0 and reward else None
    return {
        "symbol": symbol,
        "pattern": pattern,
        "direction": direction,
        "stage": stage,
        "neckline": round(neck, 2),
        "target": round(target, 2),
        "invalidation": round(inv, 2),
        "last_close": round(last, 2),
        "rr": rr,
        "start": start,
        "end": end,
        "quality": round(quality, 1),
        "notes": notes,
        "breakout_date": end if stage != "forming" else None,
        "points": {"kind": pattern, "neck": round(neck, 2), "target": round(target, 2), "inv": round(inv, 2)},
    }


def _stage(direction, close, neck, inv):
    if direction == "long":
        if close < inv:
            return None
        if close >= neck:
            return "breakout"
        if close >= neck * 0.97:
            return "retest"
        return "forming"
    if close > inv:
        return None
    if close <= neck:
        return "breakout"
    if close <= neck * 1.03:
        return "retest"
    return "forming"


def scan_patterns(symbol: str, rows: list[dict]) -> list[dict]:
    if len(rows) < 20:
        return []
    highs, lows = _pivots(rows, 3)
    last = rows[-1]["c"]
    hits = []
    for i in range(len(lows) - 1):
        a, b = lows[i], lows[i + 1]
        if b[0] - a[0] < 4:
            continue
        similar = abs(a[1] - b[1]) / max(a[1], b[1])
        if similar > 0.03:
            continue
        between = rows[a[0]:b[0] + 1]
        neck = max(r["h"] for r in between)
        height = (neck - min(a[1], b[1])) / neck if neck else 0
        if height < 0.03:
            continue
        inv = min(a[1], b[1])
        target = neck + (neck - inv)
        stage = _stage("long", last, neck, inv)
        if stage is None or stage == "forming":
            continue
        hits.append(_hit(
            symbol, "W / double bottom", "long", stage, neck, target, inv, last,
            rows[a[0]]["t"], rows[b[0]]["t"], 70 + (1 - similar) * 20,
            f"bottoms {a[1]:.2f} / {b[1]:.2f}",
        ))
        break
    for i in range(len(highs) - 1):
        a, b = highs[i], highs[i + 1]
        if b[0] - a[0] < 4:
            continue
        similar = abs(a[1] - b[1]) / max(a[1], b[1])
        if similar > 0.03:
            continue
        between = rows[a[0]:b[0] + 1]
        neck = min(r["l"] for r in between)
        height = (max(a[1], b[1]) - neck) / max(a[1], b[1])
        if height < 0.03:
            continue
        inv = max(a[1], b[1])
        target = neck - (inv - neck)
        if target <= 0:
            continue
        stage = _stage("short", last, neck, inv)
        if stage is None or stage == "forming":
            continue
        hits.append(_hit(
            symbol, "M / double top", "short", stage, neck, target, inv, last,
            rows[a[0]]["t"], rows[b[0]]["t"], 70 + (1 - similar) * 20,
            f"tops {a[1]:.2f} / {b[1]:.2f}",
        ))
        break
    if len(highs) >= 3:
        a, b, c = highs[-3], highs[-2], highs[-1]
        if b[1] > a[1] * 1.02 and b[1] > c[1] * 1.02 and abs(a[1] - c[1]) / b[1] < 0.04:
            left = min(r["l"] for r in rows[a[0]:b[0] + 1])
            right = min(r["l"] for r in rows[b[0]:c[0] + 1])
            neck = (left + right) / 2
            inv = b[1]
            target = neck - (inv - neck)
            if target > 0:
                stage = _stage("short", last, neck, inv)
                if stage and stage != "forming":
                    hits.append(_hit(
                        symbol, "Head and shoulders", "short", stage, neck, target, inv, last,
                        rows[a[0]]["t"], rows[c[0]]["t"], 75,
                        f"head {b[1]:.2f}",
                    ))
    if len(lows) >= 3:
        a, b, c = lows[-3], lows[-2], lows[-1]
        if b[1] < a[1] * 0.98 and b[1] < c[1] * 0.98 and abs(a[1] - c[1]) / a[1] < 0.04:
            left = max(r["h"] for r in rows[a[0]:b[0] + 1])
            right = max(r["h"] for r in rows[b[0]:c[0] + 1])
            neck = (left + right) / 2
            inv = b[1]
            target = neck + (neck - inv)
            stage = _stage("long", last, neck, inv)
            if stage and stage != "forming":
                hits.append(_hit(
                    symbol, "Inverse head and shoulders", "long", stage, neck, target, inv, last,
                    rows[a[0]]["t"], rows[c[0]]["t"], 75,
                    f"head {b[1]:.2f}",
                ))
    # Flag: a pole of at least 4%, then a tight last-8-bar range.
    if len(rows) >= 16:
        pole_start, pole_end = rows[-16], rows[-8]
        pole = (pole_end["c"] - pole_start["c"]) / pole_start["c"] if pole_start["c"] else 0
        window = rows[-8:]
        hi, lo = max(r["h"] for r in window), min(r["l"] for r in window)
        tight = (hi - lo) / hi if hi else 1
        if pole >= 0.04 and tight <= 0.035 and last >= lo:
            neck = hi
            inv = lo
            target = neck + (pole_end["c"] - pole_start["c"])
            stage = _stage("long", last, neck, inv)
            if stage and stage != "forming":
                hits.append(_hit(
                    symbol, "Bull flag", "long", stage, neck, target, inv, last,
                    pole_start["t"], window[-1]["t"], 72, f"pole {pole * 100:.1f}%",
                ))
        if pole <= -0.04 and tight <= 0.035 and last <= hi:
            neck = lo
            inv = hi
            target = neck - (pole_start["c"] - pole_end["c"])
            if target > 0:
                stage = _stage("short", last, neck, inv)
                if stage and stage != "forming":
                    hits.append(_hit(
                        symbol, "Bear flag", "short", stage, neck, target, inv, last,
                        pole_start["t"], window[-1]["t"], 72, f"pole {pole * 100:.1f}%",
                    ))
    # Cup: a deep round low in the middle third, then a shallow handle.
    if len(rows) >= 30:
        left, mid, right = rows[0], rows[len(rows) // 2], rows[-1]
        cup_low = min(rows, key=lambda r: r["l"])
        depth = (max(left["h"], right["h"]) - cup_low["l"]) / max(left["h"], right["h"])
        if 0.08 <= depth <= 0.45 and left["c"] > cup_low["l"] * 1.05 and abs(left["c"] - right["c"]) / left["c"] < 0.08:
            neck = max(left["h"], right["h"])
            handle = rows[-6:]
            handle_low = min(r["l"] for r in handle)
            if handle_low > cup_low["l"] * 1.03:
                inv = handle_low
                target = neck + (neck - cup_low["l"])
                stage = _stage("long", last, neck, inv)
                if stage and stage != "forming":
                    hits.append(_hit(
                        symbol, "Cup and handle", "long", stage, neck, target, inv, last,
                        left["t"], right["t"], 74, f"depth {depth * 100:.1f}%",
                    ))
    hits.sort(key=lambda h: (-{"retest": 0, "breakout": 1}.get(h["stage"], 9), -h["quality"], h["symbol"]))
    return hits[:2]
