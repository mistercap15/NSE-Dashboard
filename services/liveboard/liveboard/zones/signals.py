"""Persistent intraday signals from the same plan as /api/actions.

An idea is recorded when a top-10 name's action first becomes WATCH or ENTER.
The plan is that pullback zone (entry, stop, target, reward:risk). The deep
zone is stored beside it as the better-price reference. A result counts only
after the signal was knowable (the 5-minute candle close):

  waiting_fill  limit not touched yet
  filled        a later bar touched the entry and did not also hit target or stop
  win / loss    filled, then a later bar hit the target or the stop
  missed        entry and target or stop printed in the same candle
  expired       zone broke, the plan died, price left and the hour elapsed,
                or the clock reached 15:15. `reason` says which.

Grade A had a liquidity sweep before the latest BOS/CHoCH. Grade B did not.
The 60-minute clock starts at the first approach (the WATCH/ENTER close).
It does not expire the idea while price is still within 0.3 ADR and the plan
is valid. No new idea at or after 14:30. Open ideas expire at 15:15.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

from ..engine import now_ist, r2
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
    """Deep-zone plan. The session walk does not call this.

    Ideas are recorded by walk_session when the action is WATCH or ENTER.
    Arm a setup on the deep buy or sell zone, if one exists for this side.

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


def _close_gap(candle: dict, zone: dict) -> float:
    """Distance from the candle close to the band. 0 when the close is inside."""
    c = candle.get("c")
    if c is None:
        return float("inf")
    if zone["bottom"] <= c <= zone["top"]:
        return 0.0
    return min(abs(c - zone["top"]), abs(c - zone["bottom"]))


def _still_near(sig: dict, candle: dict) -> bool:
    """Close is within the approach distance. A wick alone does not count."""
    return _close_gap(candle, sig["zone"]) <= (sig.get("approach") or 0.0)


def _expire(sig: dict, when: str, reason: str) -> None:
    sig["status"] = "expired"
    sig["status_time"] = when
    sig["reason"] = reason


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
            _expire(sig, _hhmm(t), "Session closed")
        return
    t = _hhmm(t)
    if t >= cfg["session_close"]:
        _expire(sig, t, "Session closed")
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
            sig["reason"] = "Entry and target or stop on the signal candle"
        elif not sig.get("expire_at") and _still_near(sig, candle):
            # First approach is this close, not the candle's wick and not
            # the moment a far zone was first noticed.
            sig["clock_started"] = knowable
            sig["expire_at"] = _plus(knowable, int(cfg["expire_minutes"]))
        return
    if sig["status"] == "waiting_fill":
        if not sig.get("expire_at") and _still_near(sig, candle):
            sig["clock_started"] = _plus(t, 5)
            sig["expire_at"] = _plus(sig["clock_started"], int(cfg["expire_minutes"]))
        if _touched_entry(side, candle, entry):
            if _hit_stop(side, candle, stop) or _hit_target(side, candle, target):
                sig["status"] = "missed"
                sig["reason"] = "Entry and target or stop on the same candle"
            else:
                sig["status"] = "filled"
                sig["fill_time"] = _plus(t, 5)
            sig["status_time"] = _plus(t, 5)
            return
        if (side == "bullish" and candle["c"] < zone["bottom"]) or (side == "bearish" and candle["c"] > zone["top"]):
            _expire(sig, _plus(t, 5), "Zone broken")
            return
        # Still at the zone: the hour does not cancel a live, valid plan.
        if _still_near(sig, candle):
            return
        if sig.get("expire_at") and _plus(t, 5) >= sig["expire_at"] and _plus(t, 5) != sig.get("clock_started"):
            _expire(sig, _plus(t, 5), "Left the zone")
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
        "deep_zone": plan.get("deep_zone"),
        "approach": plan.get("approach") or 0.0,
        "clock_started": plan.get("clock_started"),
        "expire_at": plan.get("expire_at"),
        "reason": None,
        "quality": plan.get("quality"),
    }


def run_session(book: dict[str, dict], session: str, config: dict | None = None, through: str | None = None) -> list[dict]:
    """Walk one session. Ideas come from the same plan as /api/actions."""
    from .actions import walk_session
    signals, _rows = walk_session(book, session, config=config, through=through)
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
        "reason": sig.get("reason"),
        "confirm_time": sig.get("confirm_time"),
        "entry_time": sig.get("entry_time"),
        "exit_time": sig.get("exit_time"),
        "exit_price": r2(sig.get("exit_price")),
        "r": sig.get("r"),
        "result": sig.get("result"),
        "deep_zone": None if not sig.get("deep_zone") else {
            "top": r2(sig["deep_zone"].get("top")),
            "bottom": r2(sig["deep_zone"].get("bottom")),
        },
        "quality": sig.get("quality"),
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
            "candles": [{
                "t": c["t"], "o": c["o"], "h": c["h"], "l": c["l"], "c": c["c"], "v": c.get("v") or 0,
            } for c in candles],
        }
    return out, end


_PACK: dict[tuple, dict] = {}
log = logging.getLogger("liveboard.signals")


def clear_pack_cache() -> None:
    _PACK.clear()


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


def session_is_closed_past(session: str | None, today: str | None = None) -> bool:
    """A session before today is closed. A request must not rewrite its stored files.

    Today's live session, and a replay of today, still save. The tracker writes
    today the same way. An intentional backfill calls save_paper itself and is
    not gated here.
    """
    if not session:
        return False
    today = today or now_ist().date().isoformat()
    return session < today


def _persist(slot: dict, data_root, session: str, through, stamp) -> None:
    """Write the signals and paper-test files. A failure is logged and retried on the next call."""
    if data_root is None or not session:
        return
    slot["save_failed"] = False
    signals = slot["raw"]
    try:
        save_signals(data_root, session, through, signals)
    except Exception:
        slot["save_failed"] = True
        log.exception("could not save signals file for %s", session)
    try:
        from ..papertest import save_paper
        save_paper(data_root, session, signals, stamp)
    except Exception:
        slot["save_failed"] = True
        log.exception("could not save paper-test file for %s", session)


def load_pack(src, mode: str, session: str, t: str | None, book_prev: dict | None, data_root: Path | str | None) -> dict:
    """Walk the session once per (mode, session, minute). Later polls reuse it."""
    minute = session_minute(src, t)
    key = (mode, session, minute or "")
    protect = session_is_closed_past(session)
    hit = _PACK.get(key)
    if hit is not None and "signals" in hit:
        if hit.get("save_failed") and not hit.get("protect"):
            _persist(hit, data_root, session, hit.get("through"), hit.get("through"))
        return hit
    book, end = book_from_source(src, t, book_prev)
    through = minute or end
    if through and end and through > end:
        through = end
    from .actions import walk_session
    signals, rows = walk_session(book, session, through=through or end)
    stamp = through or end
    for row in rows:
        row["updated_at"] = stamp
    payload = {
        "session": session,
        "mode": mode,
        "replay_time": through if mode == "replay" else None,
        "through": through or end,
        "updated_at": stamp,
        "rule_version": "confirm-v1",
        "paper_test": True,
        "summary": summary(signals),
        "signals": [_pub(s) for s in signals],
    }
    slot = {
        "book": book, "raw": signals, "signals": payload, "actions": rows,
        "through": stamp, "protect": protect,
    }
    _PACK[key] = slot
    _trim_pack(session, key)
    # A replay (or a stale live view) of a closed past day is read-only.
    # Rebuilding it from current inputs used to replace data/papertest and
    # data/signals, which is how the 7 and 8 Dec 2026 trade records were lost.
    if not protect:
        _persist(slot, data_root, session, through or end, stamp)
    return slot


def feed(src, mode: str, session: str, t: str | None, book_prev: dict | None, data_root: Path | str | None) -> dict:
    slot = load_pack(src, mode, session, t, book_prev, data_root)
    out = dict(slot["signals"])
    out["mode"] = mode
    return out
