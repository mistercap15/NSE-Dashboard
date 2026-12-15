"""Load 1-minute bars, resample, cache a symbol until its bars change.

Detectors rerun only when that symbol's completed 1-minute series grows
(a new line in bars_1m, or a later replay minute). Distance and the entry
flag are applied on each request from the cached zones plus the latest LTP,
so the board can move between minutes without scanning every symbol again.
"""

from __future__ import annotations

import datetime as dt
import threading

from ..engine import r2, rank_rows, split_sides
from ..sources import _aggregate_5m, _norm_hhmm
from .config import ZONE_CONFIG
from .detect import analyze, evaluate_entry, nearest_zone
from .prevday import load_prev_book, previous_trading_day
from .quality import public_quality, zone_quality

_CACHE = None


def get_cache() -> "ZoneCache":
    global _CACHE
    if _CACHE is None:
        _CACHE = ZoneCache()
    return _CACHE


class ZoneCache:
    def __init__(self):
        self._lock = threading.Lock()
        self._items: dict[tuple, tuple] = {}
        self.hits = 0
        self.misses = 0

    def get(self, session: str, sym: str, sig: tuple, build):
        key = (session, sym)
        with self._lock:
            hit = self._items.get(key)
            if hit and hit[0] == sig:
                self.hits += 1
                return hit[1]
        payload = build()
        with self._lock:
            self.misses += 1
            self._items[key] = (sig, payload)
            if len(self._items) > 400:
                self._items = {k: v for k, v in self._items.items() if k[0] == session}
        return payload

    def clear(self):
        with self._lock:
            self._items.clear()
            self.hits = 0
            self.misses = 0


def bars_5m(minutes, o, h, l, c, v, fc) -> list[dict]:
    """Cash 5m OHLC plus the futures close in the same bucket (fc may be close-only)."""
    n = len(minutes)
    if n == 0:
        return []
    cash = _aggregate_5m(minutes, o, h, l, c, v, [None] * n)
    fut_by_t = {}
    if fc and any(x is not None for x in fc):
        # Futures are stored as a close (live bar slot 5, replay fc[]), not OHLC.
        fut = _aggregate_5m(minutes, fc, fc, fc, fc, [0] * n, [None] * n)
        fut_by_t = {b["t"]: b["c"] for b in fut}
    out = []
    for b in cash:
        if None in (b["o"], b["h"], b["l"], b["c"]):
            continue
        hh = max(b["h"], b["o"], b["c"])
        ll = min(b["l"], b["o"], b["c"])
        out.append({
            "t": b["t"],
            "o": b["o"],
            "h": hh,
            "l": ll,
            "c": b["c"],
            "v": b["v"] or 0,
            "fc": fut_by_t.get(b["t"]),
        })
    return out


def _minute_volume(v):
    """Live bars store cumulative vtt. A series that only rises is cumulative."""
    if not v:
        return []
    nums = [x for x in v if x is not None]
    if len(nums) >= 3 and all(nums[i] <= nums[i + 1] for i in range(len(nums) - 1)):
        vv = []
        prev = None
        for x in v:
            if x is None:
                vv.append(0)
            elif prev is None:
                vv.append(x)
                prev = x
            else:
                vv.append(max(0, x - prev))
                prev = x
        return vv
    return [x or 0 for x in v]


def load_1m(src, sym: str, t: str | None) -> dict | None:
    """Return the 1-minute arrays visible at t, or None if the symbol is unknown."""
    if getattr(src, "kind", None) == "replay":
        v = src.symbols.get(sym)
        if not v:
            return None
        minute = src.clamp(t)
        i = src.minutes.index(minute)
        sl = slice(0, i + 1)
        return {
            "minute": minute,
            "minutes": src.minutes[sl],
            "o": v["o"][sl],
            "h": v["h"][sl],
            "l": v["l"][sl],
            "c": v["c"][sl],
            "v": v["v"][sl],
            "fc": v["fc"][sl],
            "prev_close": v.get("prev_close"),
            "volume_cumulative": False,
        }
    uni = getattr(src, "uni", None) or {}
    known = {rec.get("symbol") for rec in uni.get("instruments") or []}
    minutes, bars = src.bars()
    if known and sym not in known and sym not in bars:
        return None
    if not known and sym not in bars and not minutes:
        return None
    nt = _norm_hhmm(t)
    if nt:
        minutes = [m for m in minutes if m <= nt]
    sb = bars.get(sym) or {}
    o, h, l, c, vol, fc = [], [], [], [], [], []
    for m in minutes:
        b = sb.get(m) or [None] * 7
        o.append(b[0] if len(b) > 0 else None)
        h.append(b[1] if len(b) > 1 else None)
        l.append(b[2] if len(b) > 2 else None)
        c.append(b[3] if len(b) > 3 else None)
        vol.append(b[4] if len(b) > 4 else None)
        fc.append(b[5] if len(b) > 5 else None)
    last = minutes[-1] if minutes else None
    return {
        "minute": last,
        "minutes": minutes,
        "o": o, "h": h, "l": l, "c": c, "v": vol, "fc": fc,
        "prev_close": None,
        "volume_cumulative": True,
    }


def resolve_prev(prev_close, adr: dict | None, sym: str, book: dict | None = None, session: str | None = None) -> dict:
    """Previous trading day's OHLC. The daily bar wins over a lone prev_close.

    `book` is load_prev_book() (prev_ohlc.json, then adr, then session bars).
    A direct adr lookup is the same rule when the caller did not pass a book:
    use last_open/high/low/close only when that bar's date is the previous
    trading day. A close that differs from the replay prev_close does not
    drop the high and low.
    """
    row = ((book or {}).get("symbols") or {}).get(sym)
    if row and row.get("high") is not None and row.get("low") is not None:
        close = row.get("close")
        if close is None:
            close = prev_close
        return {
            "date": row.get("date") or (book or {}).get("date"),
            "open": row.get("open"),
            "high": row.get("high"),
            "low": row.get("low"),
            "close": close,
            "source": row.get("source"),
        }
    a = ((adr or {}).get("adr") or {}).get(sym) or {}
    prev_day = None
    if session:
        try:
            prev_day = previous_trading_day(dt.date.fromisoformat(session[:10])).isoformat()
        except ValueError:
            prev_day = None
    if prev_day and a.get("to") == prev_day and a.get("last_high") is not None and a.get("last_low") is not None:
        close = a.get("last_close")
        if close is None:
            close = prev_close
        return {
            "date": prev_day,
            "open": a.get("last_open"),
            "high": a["last_high"],
            "low": a["last_low"],
            "close": close,
            "source": "adr",
        }
    return {
        "date": None,
        "open": None,
        "high": None,
        "low": None,
        "close": prev_close,
        "source": None,
    }


def _sig(minute: str | None, minutes: list[str], prev: dict) -> tuple:
    return (minute, len(minutes), prev.get("date"), prev.get("high"), prev.get("low"))


def _detect_cached(cache: ZoneCache, session: str, sym: str, bars: list[dict], prev: dict, minute: str | None, minutes: list[str]) -> dict:
    sig = _sig(minute, minutes, prev)

    def build():
        return analyze(bars, prev)

    return cache.get(session, sym, sig, build)


def _status_ob(z: dict) -> str:
    if z["invalidated"]:
        return "invalidated"
    if z["mitigated"]:
        return "mitigated"
    return "active"


def _status_fvg(z: dict) -> str:
    return "filled" if z["filled"] else "active"


def _pub_candle(c: dict) -> dict:
    return {"t": c["t"], "o": r2(c["o"]), "h": r2(c["h"]), "l": r2(c["l"]), "c": r2(c["c"]), "v": r2(c["v"], 0), "fc": r2(c.get("fc"))}


def _candle_close(t: str | None) -> str | None:
    """A 5-minute candle labeled by its open is knowable at the close, five minutes later."""
    if not t or len(str(t)) < 4:
        return t
    h, m = str(t)[:5].split(":")
    total = int(h) * 60 + int(m) + 5
    return f"{total // 60:02d}:{total % 60:02d}"


def _pub_zone(z: dict, kind: str, n: int) -> dict:
    base = {
        "id": f"{'ob' if kind == 'order_block' else 'fvg'}{n}",
        "kind": kind,
        "side": z["side"],
        "t": z["t"],
        "first_seen": _candle_close(z.get("t")),
        "top": r2(z["top"]),
        "bottom": r2(z["bottom"]),
        "mid": r2(z["mid"]),
    }
    if kind == "order_block":
        base.update({
            "basis": z["basis"],
            "break_t": z["break_t"],
            "status": _status_ob(z),
            "mitigated": z["mitigated"],
            "mitigated_at": z["mitigated_at"],
            "invalidated": z["invalidated"],
            "invalidated_at": z["invalidated_at"],
            "futures_aligned": z.get("futures_aligned"),
        })
    else:
        base.update({
            "status": _status_fvg(z),
            "filled": z["filled"],
            "filled_at": z["filled_at"],
        })
    return base


def _pub_level(lv: dict, n: int) -> dict:
    return {
        "id": f"lq{n}",
        "kind": lv["kind"],
        "side": lv["side"],
        "price": r2(lv["price"]),
        "t": lv["t"],
        "count": lv.get("count") or 1,
        "swept": lv["swept"],
        "swept_at": lv["swept_at"],
    }


def _pub_event(e: dict, n: int) -> dict:
    return {
        "id": f"ms{n}",
        "kind": e["kind"],
        "side": e["side"],
        "t": e["t"],
        "price": r2(e["price"]),
        "level": r2(e["level"]),
        "level_t": e["level_t"],
        "futures_aligned": e.get("futures_aligned"),
    }


def _pub_entry(plan: dict | None, zone_ids: dict) -> dict | None:
    if not plan:
        return None
    zid = zone_ids.get((plan["zone_kind"], plan["zone_t"], plan["side"]))
    return {
        "flag": plan["flag"],
        "side": plan["side"],
        "zone_kind": plan["zone_kind"],
        "zone_id": zid,
        "entry": r2(plan["entry"]),
        "stop": r2(plan["stop"]),
        "target": r2(plan["target"]),
        "target_kind": plan["target_kind"],
        "target_t": plan["target_t"],
        "rr": r2(plan["rr"], 2),
        "sweep_kind": plan["sweep_kind"],
        "sweep_t": plan["sweep_t"],
        "structure_kind": plan["structure_kind"],
        "structure_t": plan["structure_t"],
    }


def _merge_gap(zones: list[dict], tol: float) -> list[dict]:
    """Cluster zones that overlap or sit within `tol` of each other."""
    if not zones:
        return []
    ordered = sorted(zones, key=lambda z: (z["bottom"], z["top"], z["t"]))
    groups = [[ordered[0]]]
    for z in ordered[1:]:
        top = max(x["top"] for x in groups[-1])
        if z["bottom"] <= top + tol:
            groups[-1].append(z)
        else:
            groups.append([z])
    bands = []
    for group in groups:
        kind = group[0]["kind"] if len(group) == 1 else "merged"
        bottom = min(x["bottom"] for x in group)
        top = max(x["top"] for x in group)
        impulses = [x["impulse"] for x in group if x.get("impulse") is not None]
        formed = [x.get("formed_t") or x["t"] for x in group if x.get("formed_t") or x.get("t")]
        bands.append({
            "kind": kind,
            "t": min(x["t"] for x in group),
            "formed_t": max(formed) if formed else min(x["t"] for x in group),
            "impulse": max(impulses) if impulses else None,
            "top": top,
            "bottom": bottom,
            "mid": (top + bottom) / 2.0,
            "members": [
                {
                    "kind": x["kind"], "t": x["t"], "top": x["top"], "bottom": x["bottom"],
                    "impulse": x.get("impulse"), "formed_t": x.get("formed_t") or x["t"],
                }
                for x in sorted(group, key=lambda x: (x["t"], x["bottom"]))
            ],
        })
    return bands


def base_zones(det: dict, adr: float | None) -> tuple[dict | None, dict | None]:
    """Deepest buy band and highest sell band, using only candles already in `det`.

    A bullish zone qualifies only when its own top is at or below the session's
    50% level so far. Qualifying zones that overlap, or sit within 10% of ADR,
    merge. The deepest of those bands is the buy zone. The sell zone is the
    mirror: bottoms at or above the 50% level, highest band.
    """
    candles = [c for c in (det.get("candles") or []) if c.get("h") is not None and c.get("l") is not None]
    if not candles:
        return None, None
    lo = min(c["l"] for c in candles)
    hi = max(c["h"] for c in candles)
    if hi < lo:
        return None, None
    half = (lo + hi) / 2.0
    tol = 0.1 * float(adr) if adr and adr > 0 else 0.0
    buys, sells = [], []
    for z in det.get("order_blocks") or []:
        if z.get("invalidated") or z.get("mitigated"):
            continue
        item = {
            "kind": "order_block", "side": z.get("side"), "t": z["t"],
            "top": z["top"], "bottom": z["bottom"],
            "impulse": z.get("impulse"), "formed_t": z.get("formed_t") or z.get("break_t") or z["t"],
        }
        (buys if z.get("side") == "bullish" else sells).append(item)
    for z in det.get("fvgs") or []:
        if z.get("filled"):
            continue
        item = {
            "kind": "fvg", "side": z.get("side"), "t": z["t"],
            "top": z["top"], "bottom": z["bottom"],
            "impulse": z.get("impulse"), "formed_t": z.get("formed_t") or z["t"],
        }
        (buys if z.get("side") == "bullish" else sells).append(item)
    # A zone qualifies on its own side of the session midpoint first. Merging
    # after that cannot let a shallow gap above the line glue onto the base
    # and drag the base out of the book.
    buy_bands = _merge_gap([z for z in buys if z["top"] <= half], tol)
    sell_bands = _merge_gap([z for z in sells if z["bottom"] >= half], tol)
    buy = min(buy_bands, key=lambda b: (b["bottom"], b["top"])) if buy_bands else None
    sell = max(sell_bands, key=lambda b: (b["top"], b["bottom"])) if sell_bands else None
    return buy, sell


def _pub_band(band: dict | None) -> dict | None:
    if not band:
        return None
    return {
        "kind": band["kind"],
        "t": band["t"],
        "first_seen": _candle_close(band.get("t")),
        "top": r2(band["top"]),
        "bottom": r2(band["bottom"]),
        "mid": r2(band["mid"]),
        "members": [
            {"kind": m["kind"], "t": m["t"], "top": r2(m["top"]), "bottom": r2(m["bottom"])}
            for m in band["members"]
        ],
    }


def _pub_nearest(nz: dict | None, zone_ids: dict) -> dict | None:
    if not nz:
        return None
    out = {
        "kind": nz["kind"],
        "side": nz["side"],
        "t": nz["t"],
        "first_seen": _candle_close(nz.get("t")),
        "top": r2(nz["top"]),
        "bottom": r2(nz["bottom"]),
        "distance_pct": r2(nz["distance_pct"], 3),
        "zone_id": zone_ids.get((nz["kind"], nz["t"], nz["side"])),
    }
    return out


def _stamp_quality(pub: dict | None, raw: dict | None, det: dict, price: float | None) -> dict | None:
    if pub is None or raw is None:
        return pub
    candles = det.get("candles") or []
    asof = candles[-1]["t"] if candles else None
    px = price if price is not None else (candles[-1]["c"] if candles else None)
    clock = _candle_close(asof) if asof else None
    pub["quality"] = public_quality(zone_quality(raw, candles, det.get("avg_range"), px, asof, clock=clock))
    return pub


def _public(det: dict, prev: dict, price: float | None, side: str | None, adr: float | None = None) -> dict:
    obs = [_pub_zone(z, "order_block", i) for i, z in enumerate(det["order_blocks"], 1)]
    fvgs = [_pub_zone(z, "fvg", i) for i, z in enumerate(det["fvgs"], 1)]
    for pub, raw in zip(obs, det["order_blocks"]):
        _stamp_quality(pub, raw, det, price)
    for pub, raw in zip(fvgs, det["fvgs"]):
        _stamp_quality(pub, raw, det, price)
    levels = [_pub_level(lv, i) for i, lv in enumerate(det["liquidity"], 1)]
    events = [_pub_event(e, i) for i, e in enumerate(det["structure"], 1)]
    zone_ids = {}
    for z in obs:
        zone_ids[("order_block", z["t"], z["side"])] = z["id"]
    for z in fvgs:
        zone_ids[("fvg", z["t"], z["side"])] = z["id"]
    # Raw entry uses unrounded prices. Ids match on side + time + kind.
    plan = evaluate_entry(det, side, price)
    nz = nearest_zone(det, price)
    buy, sell = base_zones(det, adr)
    dr = det.get("dealing_range")
    return {
        "tf": "5m",
        "ob_basis": ZONE_CONFIG["ob_basis"],
        "prev_ohlc": {
            "date": prev.get("date"),
            "open": r2(prev.get("open")),
            "high": r2(prev.get("high")),
            "low": r2(prev.get("low")),
            "close": r2(prev.get("close")),
            "source": prev.get("source"),
        },
        "dealing_range": None if not dr else {
            "high": r2(dr["high"]),
            "high_t": dr["high_t"],
            "low": r2(dr["low"]),
            "low_t": dr["low_t"],
            "equilibrium": r2(dr["equilibrium"]),
        },
        "candles_5m": [_pub_candle(c) for c in det["candles"]],
        "order_blocks": obs,
        "fvgs": fvgs,
        "liquidity": levels,
        "structure": events,
        "nearest_zone": _stamp_quality(_pub_nearest(nz, zone_ids), nz, det, price),
        "buy_zone": _stamp_quality(_pub_band(buy), buy, det, price),
        "sell_zone": _stamp_quality(_pub_band(sell), sell, det, price),
        "entry": _pub_entry(plan, zone_ids),
        "entry_flag": bool(plan),
    }


def _frame_map(src, t):
    # t is only passed by the route when the caller asked for a replay clock,
    # including today's recorded bars. A live board with no t stays on state.json.
    if getattr(src, "kind", None) == "replay" or t:
        frame, _, minute = src.frame(t)
        return frame, minute
    frame, _, _ = src.frame()
    return frame, None


def _one(cache, src, session, sym, t, adr, side, ltp, prev_close_hint=None, book=None, adr_value=None):
    loaded = load_1m(src, sym, t)
    if loaded is None:
        return None
    prev = resolve_prev(
        prev_close_hint if prev_close_hint is not None else loaded.get("prev_close"),
        adr, sym, book=book, session=session,
    )
    vol = _minute_volume(loaded["v"]) if loaded.get("volume_cumulative") else [x or 0 for x in loaded["v"]]
    bars = bars_5m(loaded["minutes"], loaded["o"], loaded["h"], loaded["l"], loaded["c"], vol, loaded["fc"])
    det = _detect_cached(cache, session, sym, bars, prev, loaded["minute"], loaded["minutes"])
    pub = _public(det, prev, ltp, side, adr=adr_value)
    pub["bar_time"] = loaded["minute"]
    return pub


def zone_symbol(src, mode: str, session: str, sym: str, t: str | None, sectors: dict, adr: dict | None, cache: ZoneCache | None = None, book: dict | None = None) -> dict | None:
    sym = sym.upper()
    cache = cache or get_cache()
    frame, minute = _frame_map(src, t)
    if sym not in frame and load_1m(src, sym, t) is None:
        return None
    row = None
    side = None
    rank = None
    if frame:
        ranked, chopped, _ = rank_rows(frame, sectors or {})
        bull, bear = split_sides(ranked, 20)
        for i, r in enumerate(bull, 1):
            if r["symbol"] == sym:
                side, rank, row = "bullish", i, r
        for i, r in enumerate(bear, 1):
            if r["symbol"] == sym:
                side, rank, row = "bearish", i, r
        if row is None:
            row = next((r for r in ranked + chopped if r["symbol"] == sym), None)
    quote = frame.get(sym) or {}
    ltp = quote.get("ltp")
    pub = _one(cache, src, session, sym, t, adr, side, ltp, quote.get("prev_close"), book=book, adr_value=quote.get("adr"))
    if pub is None:
        return None
    asof_minute = minute if mode == "replay" else pub.get("bar_time")
    pub.update({
        "symbol": sym,
        "sector": (sectors or {}).get(sym),
        "session": session,
        "mode": mode,
        "replay_time": minute if mode == "replay" else None,
        "updated_at": asof_minute or pub.get("bar_time"),
        "asof": f"{session}T{asof_minute}:00+05:30" if asof_minute else None,
        "board_side": side,
        "board_rank": rank,
        "ltp": r2(ltp),
        "strength": None if not row else row.get("strength"),
    })
    return pub


def zone_board(src, mode: str, session: str, t: str | None, sectors: dict, adr: dict | None, cache: ZoneCache | None = None, book: dict | None = None) -> dict:
    cache = cache or get_cache()
    frame, minute = _frame_map(src, t)
    ranked, _, _ = rank_rows(frame, sectors or {})
    bull, bear = split_sides(ranked, 20)
    rows = []
    for side, group in (("bullish", bull), ("bearish", bear)):
        for rank, row in enumerate(group, 1):
            sym = row["symbol"]
            px = (frame.get(sym) or {}).get("adr")
            pub = _one(cache, src, session, sym, t, adr, side, row.get("ltp"), row.get("prev_close"), book=book, adr_value=px)
            if pub is None:
                continue
            rows.append({
                "symbol": sym,
                "side": side,
                "rank": rank,
                "ltp": row.get("ltp"),
                "strength": row.get("strength"),
                "bar_time": pub.get("bar_time"),
                "nearest_zone": pub["nearest_zone"],
                "buy_zone": pub.get("buy_zone"),
                "sell_zone": pub.get("sell_zone"),
                "entry_flag": pub["entry_flag"],
                "entry": pub["entry"],
            })
    bar_time = next((r["bar_time"] for r in rows if r.get("bar_time")), None)
    asof_minute = minute or bar_time
    return {
        "session": session,
        "mode": mode,
        "tf": "5m",
        "replay_time": minute if mode == "replay" else None,
        "updated_at": asof_minute,
        "asof": f"{session}T{asof_minute}:00+05:30" if asof_minute else None,
        "counts": {
            "bullish": len(bull),
            "bearish": len(bear),
            "entry_flags": sum(1 for r in rows if r["entry_flag"]),
        },
        "symbols": rows,
    }
