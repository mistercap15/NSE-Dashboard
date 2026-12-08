"""Persistent intraday signals from the zone engine.

A setup is recorded once, then kept for the session. A result counts only
after the signal was knowable (the 5-minute candle close):

  waiting_fill  limit not touched yet
  filled        a later bar touched the entry and did not also hit target or stop
  win / loss    filled, then a later bar hit the target or the stop
  missed        entry and target or stop printed in the same candle
  expired       never filled in time, the zone broke, or the clock reached 15:15

Grade A is sweep, then BOS/CHoCH, then the deep buy or sell zone
(the base of the day's range, not the gap nearest price). Grade B is the
same without the sweep. Only the top 10 names on the matching side qualify.
The 60-minute clock starts when price trades within 0.3 ADR of that zone.
"""

from __future__ import annotations

import json
from pathlib import Path

from ..engine import r2, rank_rows, split_sides
from .detect import analyze
from .service import base_zones

SIGNAL_CONFIG = {
    "top_n": 10,
    "min_rr": 1.2,
    # Stop sits this fraction of the symbol's ADR beyond the far side of the zone.
    "stop_buffer_adr": 0.05,
    "expire_minutes": 60,
    "earliest": "09:30",
    "session_close": "15:15",
    # Zone config passed through to the detectors. Same defaults as the board.
    "swing_lookback": 3,
    "displacement_mult": 1.5,
    "equal_tolerance_pct": 0.15,
    "fvg_min_mult": 0.25,
    "min_zone_mult": 0.15,
}

# waiting_fill: known, limit not touched yet
# filled: limit touched on a later bar, trade still open
# win / loss: filled, then target or stop on a bar after the fill
# missed: entry and target or stop printed inside the same candle (not a real fill)
# expired: never filled in time, zone broke, or the session closed
TERMINAL = ("win", "loss", "missed", "expired")


def _hhmm(t: str) -> str:
    t = str(t).strip()
    if len(t) == 4 and t.isdigit():
        t = t[:2] + ":" + t[2:]
    return t[:5]


def _minutes(t: str) -> int:
    h, m = _hhmm(t).split(":")
    return int(h) * 60 + int(m)


def _plus(t: str, n: int) -> str:
    x = _minutes(t) + n
    return f"{x // 60:02d}:{x % 60:02d}"


def _zone_cfg(cfg: dict) -> dict:
    keys = (
        "swing_lookback", "displacement_mult", "equal_tolerance_pct",
        "fvg_min_mult", "min_zone_mult", "stop_buffer_mult", "min_rr",
    )
    return {k: cfg[k] for k in keys if k in cfg}


def _targets(det: dict, candles: list[dict], side: str, entry: float) -> dict | None:
    levels = [dict(lv) for lv in det.get("liquidity") or []]
    if candles:
        levels.append({"kind": "day_high", "side": "buy", "price": max(c["h"] for c in candles), "swept": False, "t": candles[-1]["t"]})
        levels.append({"kind": "day_low", "side": "sell", "price": min(c["l"] for c in candles), "swept": False, "t": candles[-1]["t"]})
    want = "buy" if side == "bullish" else "sell"
    pool = []
    for lv in levels:
        if lv.get("side") != want or lv.get("swept"):
            continue
        price = lv.get("price")
        if price is None:
            continue
        if side == "bullish" and price <= entry:
            continue
        if side == "bearish" and price >= entry:
            continue
        pool.append(lv)
    if not pool:
        return None
    if side == "bullish":
        return min(pool, key=lambda lv: lv["price"])
    return max(pool, key=lambda lv: lv["price"])


def propose(det: dict, side: str, candle: dict, adr: float | None, config: dict | None = None) -> dict | None:
    """Arm a setup on the deep buy or sell zone, if one exists for this side.

    The zone is the session's base band (see base_zones), not the gap nearest
    the last price. Price does not have to be there yet. Grade A requires a
    liquidity sweep at or before the latest BOS/CHoCH.
    """
    cfg = dict(SIGNAL_CONFIG)
    if config:
        cfg.update(config)
    candles = det.get("candles") or []
    if not candles or side not in ("bullish", "bearish"):
        return None
    structs = [e for e in det.get("structure") or [] if e.get("side") == side]
    if not structs:
        return None
    bos = structs[-1]
    sweeps = [
        lv for lv in det.get("liquidity") or []
        if lv.get("swept") and lv.get("side") == ("sell" if side == "bullish" else "buy")
        and (lv.get("swept_at") or "") <= bos["t"]
    ]
    grade = "A" if sweeps else "B"
    buy, sell = base_zones(det, adr)
    zone = buy if side == "bullish" else sell
    if not zone:
        return None
    buf = None
    if adr and adr > 0:
        buf = float(cfg["stop_buffer_adr"]) * float(adr)
    if not buf or buf <= 0:
        avg = det.get("avg_range") or 0.0
        buf = 0.15 * avg if avg > 0 else abs(candle["c"]) * 0.001
    if side == "bullish":
        entry = zone["top"]
        stop = zone["bottom"] - buf
        risk = entry - stop
    else:
        entry = zone["bottom"]
        stop = zone["top"] + buf
        risk = stop - entry
    if risk <= 0:
        return None
    # Already through the stop on this bar: the base did not hold.
    if side == "bullish" and candle["c"] < zone["bottom"]:
        return None
    if side == "bearish" and candle["c"] > zone["top"]:
        return None
    target = _targets(det, candles, side, entry)
    if not target:
        return None
    reward = (target["price"] - entry) if side == "bullish" else (entry - target["price"])
    if reward <= 0:
        return None
    rr = reward / risk
    if rr < float(cfg["min_rr"]):
        return None
    sweep = max(sweeps, key=lambda lv: lv.get("swept_at") or "") if sweeps else None
    return {
        "side": side,
        "grade": grade,
        "zone_kind": zone["kind"],
        "zone_t": zone["t"],
        "zone_top": zone["top"],
        "zone_bottom": zone["bottom"],
        "zone_mid": zone["mid"],
        "entry": entry,
        "stop": stop,
        "target": target["price"],
        "target_kind": target.get("kind"),
        "rr": rr,
        "approach": (0.3 * float(adr)) if adr and adr > 0 else 0.0,
        "structure_kind": bos.get("kind"),
        "structure_t": bos.get("t"),
        "sweep_kind": None if not sweep else sweep.get("kind"),
        "sweep_t": None if not sweep else sweep.get("swept_at"),
    }


def _near_zone(sig: dict, candle: dict) -> bool:
    reach = sig.get("approach") or 0.0
    zone = sig["zone"]
    if sig["side"] == "bullish":
        return candle["l"] <= zone["top"] + reach
    return candle["h"] >= zone["bottom"] - reach


def _touched_entry(side: str, candle: dict, entry: float) -> bool:
    if side == "bullish":
        return candle["l"] <= entry
    return candle["h"] >= entry


def _hit_stop(side: str, candle: dict, stop: float) -> bool:
    if side == "bullish":
        return candle["l"] <= stop
    return candle["h"] >= stop


def _hit_target(side: str, candle: dict, target: float) -> bool:
    if side == "bullish":
        return candle["h"] >= target
    return candle["l"] <= target


def advance(sig: dict, candle: dict | None, t: str, config: dict | None = None) -> None:
    """Move one signal forward on the 5-minute candle that just closed."""
    cfg = dict(SIGNAL_CONFIG)
    if config:
        cfg.update(config)
    if sig["status"] in TERMINAL or candle is None:
        if sig["status"] not in TERMINAL and _hhmm(t) >= cfg["session_close"]:
            sig["status"] = "expired"
            sig["status_time"] = _hhmm(t)
        return
    t = _hhmm(t)
    if t >= cfg["session_close"]:
        sig["status"] = "expired"
        sig["status_time"] = t
        return
    side = sig["side"]
    entry, stop, target = sig["entry"], sig["stop"], sig["target"]
    zone = sig["zone"]
    knowable = sig.get("shown_at") or _plus(sig.get("time") or t, 5)
    # The signal candle itself is not a fill. If it already ran entry and
    # the target or the stop, the move was over before it could be traded.
    if t == sig.get("time"):
        if _touched_entry(side, candle, entry) and (
            _hit_stop(side, candle, stop) or _hit_target(side, candle, target)
        ):
            sig["status"] = "missed"
            sig["status_time"] = knowable
        elif not sig.get("expire_at") and _near_zone(sig, candle):
            sig["clock_started"] = knowable
            sig["expire_at"] = _plus(knowable, int(cfg["expire_minutes"]))
        return
    if sig["status"] == "waiting_fill":
        if not sig.get("expire_at") and _near_zone(sig, candle):
            sig["clock_started"] = _plus(t, 5)
            sig["expire_at"] = _plus(sig["clock_started"], int(cfg["expire_minutes"]))
        # A limit that trades on this bar is a fill even if the hour also ends here.
        # A close through the zone without a fill, or a clock that runs out, expires it.
        if _touched_entry(side, candle, entry):
            if _hit_stop(side, candle, stop) or _hit_target(side, candle, target):
                sig["status"] = "missed"
            else:
                sig["status"] = "filled"
                sig["fill_time"] = _plus(t, 5)
            sig["status_time"] = _plus(t, 5)
            return
        if (side == "bullish" and candle["c"] < zone["bottom"]) or (side == "bearish" and candle["c"] > zone["top"]):
            sig["status"] = "expired"
            sig["status_time"] = _plus(t, 5)
            return
        if sig.get("expire_at") and _plus(t, 5) >= sig["expire_at"] and _plus(t, 5) != sig.get("clock_started"):
            sig["status"] = "expired"
            sig["status_time"] = _plus(t, 5)
        return
    if sig["status"] == "filled":
        if _hit_stop(side, candle, stop):
            sig["status"] = "loss"
        elif _hit_target(side, candle, target):
            sig["status"] = "win"
        if sig["status"] != "filled":
            sig["status_time"] = _plus(t, 5)


def _new_signal(session: str, sym: str, rank: int, t: str, plan: dict, cfg: dict) -> dict:
    return {
        "id": f"{session}:{sym}:{t}:{plan['side']}",
        "session": session,
        "symbol": sym,
        "side": plan["side"],
        "grade": plan["grade"],
        "rank": rank,
        "time": t,
        "zone": {
            "kind": plan["zone_kind"],
            "t": plan["zone_t"],
            "top": plan["zone_top"],
            "bottom": plan["zone_bottom"],
        },
        "entry": plan["entry"],
        "stop": plan["stop"],
        "target": plan["target"],
        "target_kind": plan["target_kind"],
        "rr": plan["rr"],
        "structure_kind": plan["structure_kind"],
        "structure_t": plan["structure_t"],
        "sweep_kind": plan["sweep_kind"],
        "sweep_t": plan["sweep_t"],
        "status": "waiting_fill",
        "status_time": _plus(t, 5),
        "shown_at": _plus(t, 5),
        "fill_time": None,
        "approach": plan.get("approach") or 0.0,
        "clock_started": None,
        "expire_at": None,
    }


def run_session(book: dict[str, dict], session: str, config: dict | None = None, through: str | None = None) -> list[dict]:
    """Walk one session in time order. `book` maps symbol to open/adr/prev/candles.

    Candles are 5-minute bars. `through` stops the walk at that HH:MM (inclusive).
    """
    cfg = dict(SIGNAL_CONFIG)
    if config:
        cfg.update(config)
    zcfg = _zone_cfg(cfg)
    times = sorted({c["t"] for s in book.values() for c in (s.get("candles") or [])})
    if through:
        cap = _hhmm(through)
        times = [t for t in times if t <= cap]
    prefix: dict[str, list] = {sym: [] for sym in book}
    cursor = {sym: 0 for sym in book}
    ordered = {sym: list(s.get("candles") or []) for sym, s in book.items()}
    by_t = {sym: {c["t"]: c for c in ordered[sym]} for sym in book}
    signals: list[dict] = []
    seen: set[str] = set()
    for t in times:
        for sym, candles in ordered.items():
            i = cursor[sym]
            while i < len(candles) and candles[i]["t"] <= t:
                prefix[sym].append(candles[i])
                i += 1
            cursor[sym] = i
        for sig in signals:
            if sig["status"] in TERMINAL:
                continue
            advance(sig, by_t.get(sig["symbol"], {}).get(t), t, cfg)
        if t < cfg["earliest"] or t >= cfg["session_close"]:
            continue
        frame = {}
        for sym, s in book.items():
            bars = prefix[sym]
            if not bars:
                continue
            last = bars[-1]
            if last["t"] != t:
                # No print this bucket; rank off the last close we do have.
                pass
            op = s.get("open")
            if op is None:
                op = bars[0]["o"]
            frame[sym] = {
                "ltp": last["c"],
                "open": op,
                "high": max(c["h"] for c in bars),
                "low": min(c["l"] for c in bars),
                "adr": s.get("adr"),
            }
        ranked, _, _ = rank_rows(frame, {})
        bull, bear = split_sides(ranked, int(cfg["top_n"]))
        for side, group in (("bullish", bull), ("bearish", bear)):
            for rank, row in enumerate(group, 1):
                sym = row["symbol"]
                if sym in seen:
                    continue
                bars = prefix.get(sym) or []
                if len(bars) < 5 or bars[-1]["t"] != t:
                    continue
                det = analyze(bars, book[sym].get("prev") or {}, zcfg)
                plan = propose(det, side, bars[-1], book[sym].get("adr"), cfg)
                if not plan:
                    continue
                sig = _new_signal(session, sym, rank, t, plan, cfg)
                signals.append(sig)
                seen.add(sym)
                advance(sig, bars[-1], t, cfg)
    return signals


def summary(signals: list[dict]) -> dict:
    """Wins and losses count only trades that filled on a later bar."""
    wins = sum(1 for s in signals if s["status"] == "win")
    losses = sum(1 for s in signals if s["status"] == "loss")
    return {
        "count": len(signals),
        "wins": wins,
        "losses": losses,
        "open": sum(1 for s in signals if s["status"] in ("waiting_fill", "filled")),
        "filled": wins + losses + sum(1 for s in signals if s["status"] == "filled"),
        "missed": sum(1 for s in signals if s["status"] == "missed"),
        "expired": sum(1 for s in signals if s["status"] == "expired"),
    }


def _pub(sig: dict) -> dict:
    zone = sig["zone"]
    return {
        "id": sig["id"],
        "symbol": sig["symbol"],
        "side": sig["side"],
        "grade": sig["grade"],
        "rank": sig["rank"],
        "time": sig["time"],
        "shown_at": sig.get("shown_at") or _plus(sig["time"], 5),
        "zone": {
            "kind": zone["kind"],
            "t": zone["t"],
            "top": r2(zone["top"]),
            "bottom": r2(zone["bottom"]),
        },
        "entry": r2(sig["entry"]),
        "stop": r2(sig["stop"]),
        "target": r2(sig["target"]),
        "target_kind": sig.get("target_kind"),
        "rr": r2(sig["rr"], 2),
        "structure_kind": sig.get("structure_kind"),
        "structure_t": sig.get("structure_t"),
        "sweep_kind": sig.get("sweep_kind"),
        "sweep_t": sig.get("sweep_t"),
        "status": sig["status"],
        "status_time": sig.get("status_time"),
        "fill_time": sig.get("fill_time"),
    }


def store_path(data_root: Path | str, session: str) -> Path:
    d = Path(data_root) / "signals"
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{session}.json"


def save_signals(data_root: Path | str, session: str, through: str | None, signals: list[dict]) -> None:
    path = store_path(data_root, session)
    body = {
        "session": session,
        "through": through,
        "summary": summary(signals),
        "signals": [_pub(s) for s in signals],
    }
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(body, separators=(",", ":")))
    tmp.replace(path)


def book_from_source(src, t: str | None, book_prev: dict | None) -> tuple[dict, str | None]:
    """5-minute books for every symbol visible at t."""
    from .service import bars_5m, load_1m

    names: list[str] = []
    if getattr(src, "kind", None) == "replay":
        names = list(src.symbols)
        end = src.clamp(t) if t else src.minutes[-1]
    else:
        uni = getattr(src, "uni", None) or {}
        names = [r["symbol"] for r in uni.get("instruments") or []]
        minutes, _ = src.bars()
        nt = _hhmm(t) if t else None
        if nt:
            minutes = [m for m in minutes if m <= nt]
        end = minutes[-1] if minutes else nt
        if not names:
            names = list((src.bars()[1] or {}))
    prevs = (book_prev or {}).get("symbols") or {}
    out = {}
    for sym in names:
        loaded = load_1m(src, sym, end)
        if not loaded or not loaded["minutes"]:
            continue
        vol = loaded["v"]
        if loaded.get("volume_cumulative"):
            from .service import _minute_volume
            vol = _minute_volume(vol)
        candles = bars_5m(loaded["minutes"], loaded["o"], loaded["h"], loaded["l"], loaded["c"], vol, loaded["fc"])
        if not candles:
            continue
        meta_open = None
        meta_adr = None
        if getattr(src, "kind", None) == "replay":
            raw = src.symbols.get(sym) or {}
            meta_open = raw.get("open")
            meta_adr = raw.get("adr")
        else:
            meta_open = candles[0]["o"]
            a = ((getattr(src, "adr", None) or {}).get("adr") or {}).get(sym) or {}
            meta_adr = a.get("adr")
        prev_row = prevs.get(sym) or {}
        prev = {
            "open": prev_row.get("open"),
            "high": prev_row.get("high"),
            "low": prev_row.get("low"),
            "close": prev_row.get("close"),
        }
        if prev["close"] is None and getattr(src, "kind", None) == "replay":
            prev["close"] = (src.symbols.get(sym) or {}).get("prev_close")
        out[sym] = {
            "open": meta_open if meta_open is not None else candles[0]["o"],
            "adr": meta_adr,
            "prev": prev,
            "candles": [{"t": c["t"], "o": c["o"], "h": c["h"], "l": c["l"], "c": c["c"]} for c in candles],
        }
    return out, end


_PACK: dict[tuple, dict] = {}


def session_minute(src, t: str | None) -> str:
    """Latest completed bar minute, without building 5-minute books."""
    if getattr(src, "kind", None) == "replay":
        minutes = getattr(src, "minutes", None) or []
        if not minutes:
            return _hhmm(t) if t else ""
        return src.clamp(t) if t else minutes[-1]
    minutes: list[str] = []
    if hasattr(src, "bars"):
        minutes, _ = src.bars()
    nt = _hhmm(t) if t else None
    if nt:
        minutes = [m for m in minutes if m <= nt]
    if minutes:
        return minutes[-1]
    if not t and hasattr(src, "state"):
        asof = (src.state() or {}).get("asof") or ""
        if isinstance(asof, str) and "T" in asof:
            return asof.split("T")[1][:5]
    return _hhmm(t) if t else ""


def _trim_pack(session: str, key: tuple) -> None:
    if len(_PACK) <= 8:
        return
    for old in list(_PACK):
        if old[1] == session and old != key:
            _PACK.pop(old, None)


def load_pack(src, mode: str, session: str, t: str | None, book_prev: dict | None, data_root: Path | str | None) -> dict:
    """Walk the session once per (mode, session, minute). Later polls reuse it."""
    minute = session_minute(src, t)
    key = (mode, session, minute or "")
    hit = _PACK.get(key)
    if hit is not None and "signals" in hit:
        return hit
    book, end = book_from_source(src, t, book_prev)
    through = minute or end
    if through and end and through > end:
        through = end
    signals = run_session(book, session, through=through or end)
    payload = {
        "session": session,
        "mode": mode,
        "replay_time": through if mode == "replay" else None,
        "through": through or end,
        "updated_at": through or end,
        "summary": summary(signals),
        "signals": [_pub(s) for s in signals],
    }
    slot = {"book": book, "raw": signals, "signals": payload, "through": through or end}
    _PACK[key] = slot
    _trim_pack(session, key)
    if data_root is not None and session:
        try:
            save_signals(data_root, session, through or end, signals)
        except Exception:
            pass
    return slot


def feed(src, mode: str, session: str, t: str | None, book_prev: dict | None, data_root: Path | str | None) -> dict:
    slot = load_pack(src, mode, session, t, book_prev, data_root)
    out = dict(slot["signals"])
    out["mode"] = mode
    return out
