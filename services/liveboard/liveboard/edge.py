"""Read-only edge report for confirm-v1 paper-test fills.

For each fill, measure the price path on stored 1-minute bars: change at +5,
+15, +30 and +60 minutes and at the session close, the most favorable and
adverse excursion in R and in percent, and whether the target or the stop
printed first. Group those fills by grade, time of day, sector, side and the
zone-quality tags.

This module never writes papertest or signals files. A 12:00 entry cutoff is
computed beside the live 11:30 rule and reported under `shadow`. Sessions
2026-12-07 and 2026-12-08 are labelled `recomputed` because those stored
records were rebuilt after the originals were overwritten.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

from .engine import r2
from .zones.quality import impulse_bucket, time_bucket, width_bucket

log = logging.getLogger("liveboard.edge")

LIVE_CUTOFF = "11:30"
SHADOW_CUTOFF = "12:00"
HORIZONS = (5, 15, 30, 60)
RECOMPUTED_SESSIONS = frozenset({"2026-12-07", "2026-12-08"})
SESSION_LAST = "15:29"


def _hhmm(t: str | None) -> str:
    t = str(t or "").strip()
    if len(t) == 4 and t.isdigit():
        t = t[:2] + ":" + t[2:]
    return t[:5]


def _minutes(t: str) -> int:
    h, m = _hhmm(t).split(":")
    return int(h) * 60 + int(m)


def _plus(t: str, n: int) -> str:
    x = _minutes(t) + n
    return f"{x // 60:02d}:{x % 60:02d}"


def _side(value: str | None) -> str:
    if value in ("short", "bearish"):
        return "short"
    if value in ("long", "bullish"):
        return "long"
    return value or "unknown"


def _round(n, places=3):
    if n is None:
        return None
    return r2(n, places)


def _mean(xs: list) -> float | None:
    vals = [float(x) for x in xs if x is not None]
    if not vals:
        return None
    return _round(sum(vals) / len(vals))


def in_shadow_window(entry_time: str | None) -> bool:
    """A fill the 12:00 cutoff would take and the live 11:30 cutoff would not."""
    t = _hhmm(entry_time)
    return bool(t) and LIVE_CUTOFF <= t < SHADOW_CUTOFF


def _close_at(bars: list[dict], t: str) -> float | None:
    """Close of the 1-minute bar labelled `t`. Missing minutes stay missing."""
    want = _hhmm(t)
    for bar in bars:
        if _hhmm(bar.get("t")) == want and bar.get("c") is not None:
            return float(bar["c"])
    return None


def _bars_from(bars: list[dict], entry_time: str) -> list[dict]:
    start = _hhmm(entry_time)
    out = []
    for bar in bars:
        t = _hhmm(bar.get("t"))
        if not t or t < start or t > SESSION_LAST:
            continue
        if None in (bar.get("h"), bar.get("l"), bar.get("c")):
            continue
        out.append(bar)
    return out


def _first_hit(side: str, stop, target, bars: list[dict]) -> str | None:
    """Stop before target on a bar, unless that bar closes through the target.

    Same bar rule as confirm-v1, applied to each 1-minute bar from the fill.
    """
    if stop is None or target is None or not bars:
        return None
    stop = float(stop)
    target = float(target)
    for bar in bars:
        hi, lo, cl = float(bar["h"]), float(bar["l"]), float(bar["c"])
        if side == "long":
            hit_stop = lo <= stop
            hit_target = hi >= target
            closed_through = cl >= target
        else:
            hit_stop = hi >= stop
            hit_target = lo <= target
            closed_through = cl <= target
        if hit_stop and not (hit_target and closed_through):
            return "stop"
        if hit_target:
            return "target"
    return "neither"


def _favorable(side: str, raw_pct):
    if raw_pct is None:
        return None
    return raw_pct if side == "long" else -raw_pct


def fill_path(fill: dict, bars: list[dict] | None) -> dict:
    """Path stats for one fill. `bars` are that symbol's 1-minute OHLC rows."""
    side = _side(fill.get("side"))
    entry = fill.get("entry")
    stop = fill.get("stop")
    entry_time = _hhmm(fill.get("entry_time") or fill.get("fill_time"))
    out = {
        "chg_5_pct": None, "chg_15_pct": None, "chg_30_pct": None, "chg_60_pct": None,
        "chg_close_pct": None,
        "edge_5_pct": None, "edge_15_pct": None, "edge_30_pct": None, "edge_60_pct": None,
        "edge_close_pct": None,
        "mfe_pct": None, "mae_pct": None, "mfe_r": None, "mae_r": None,
        "first_hit": None,
        "path": False,
    }
    if entry in (None, 0) or not entry_time or not bars:
        return out
    entry = float(entry)
    path_bars = _bars_from(bars, entry_time)
    if not path_bars:
        return out
    out["path"] = True

    def chg(px):
        if px is None:
            return None
        return (px - entry) / abs(entry) * 100.0

    for n in HORIZONS:
        raw = chg(_close_at(bars, _plus(entry_time, n)))
        out[f"chg_{n}_pct"] = _round(raw)
        out[f"edge_{n}_pct"] = _round(_favorable(side, raw))
    last = path_bars[-1]["c"]
    raw_close = chg(float(last) if last is not None else None)
    out["chg_close_pct"] = _round(raw_close)
    out["edge_close_pct"] = _round(_favorable(side, raw_close))

    hi = max(float(b["h"]) for b in path_bars)
    lo = min(float(b["l"]) for b in path_bars)
    if side == "long":
        mfe = max(0.0, hi - entry)
        mae = max(0.0, entry - lo)
        risk = None if stop is None else entry - float(stop)
    else:
        mfe = max(0.0, entry - lo)
        mae = max(0.0, hi - entry)
        risk = None if stop is None else float(stop) - entry
    out["mfe_pct"] = _round(mfe / abs(entry) * 100.0)
    out["mae_pct"] = _round(mae / abs(entry) * 100.0)
    if risk and risk > 0:
        out["mfe_r"] = _round(mfe / risk, 2)
        out["mae_r"] = _round(mae / risk, 2)
    out["first_hit"] = _first_hit(side, stop, fill.get("target"), path_bars)
    return out


def _quality_keys(fill: dict) -> dict:
    q = fill.get("quality") or {}
    clock = q.get("time_bucket") or time_bucket(fill.get("entry_time") or fill.get("shown_at"))
    age = q.get("age") or "unknown"
    vwap = q.get("vwap_side") or "unknown"
    touched = q.get("touched_before")
    touched_key = "unknown" if touched is None else ("touched" if touched else "untouched")
    return {
        "time": clock or "unknown",
        "age": age,
        "vwap_side": vwap,
        "touched_before": touched_key,
        "width": width_bucket(q.get("width_atr")),
        "impulse": impulse_bucket(q.get("impulse")),
    }


def _blank_bucket() -> dict:
    return {
        "n": 0,
        "n_path": 0,
        "target_first": 0,
        "stop_first": 0,
        "neither": 0,
        "_chg_5": [], "_chg_15": [], "_chg_30": [], "_chg_60": [], "_chg_close": [],
        "_edge_5": [], "_edge_15": [], "_edge_30": [], "_edge_60": [], "_edge_close": [],
        "_mfe_r": [], "_mae_r": [], "_mfe_pct": [], "_mae_pct": [],
    }


def _finish_bucket(b: dict) -> dict:
    known = b["target_first"] + b["stop_first"] + b["neither"]
    return {
        "n": b["n"],
        "n_path": b["n_path"],
        "avg_chg_5_pct": _mean(b["_chg_5"]),
        "avg_chg_15_pct": _mean(b["_chg_15"]),
        "avg_chg_30_pct": _mean(b["_chg_30"]),
        "avg_chg_60_pct": _mean(b["_chg_60"]),
        "avg_chg_close_pct": _mean(b["_chg_close"]),
        "avg_edge_5_pct": _mean(b["_edge_5"]),
        "avg_edge_15_pct": _mean(b["_edge_15"]),
        "avg_edge_30_pct": _mean(b["_edge_30"]),
        "avg_edge_60_pct": _mean(b["_edge_60"]),
        "avg_edge_close_pct": _mean(b["_edge_close"]),
        "avg_mfe_r": _mean(b["_mfe_r"]),
        "avg_mae_r": _mean(b["_mae_r"]),
        "avg_mfe_pct": _mean(b["_mfe_pct"]),
        "avg_mae_pct": _mean(b["_mae_pct"]),
        "target_first": b["target_first"],
        "stop_first": b["stop_first"],
        "neither": b["neither"],
        "target_first_rate": None if not known else _round(b["target_first"] / known),
    }


def _add(b: dict, row: dict) -> None:
    b["n"] += 1
    if row.get("path"):
        b["n_path"] += 1
    hit = row.get("first_hit")
    if hit == "target":
        b["target_first"] += 1
    elif hit == "stop":
        b["stop_first"] += 1
    elif hit == "neither":
        b["neither"] += 1
    for n in ("5", "15", "30", "60", "close"):
        b[f"_chg_{n}"].append(row.get(f"chg_{n}_pct"))
        b[f"_edge_{n}"].append(row.get(f"edge_{n}_pct"))
    b["_mfe_r"].append(row.get("mfe_r"))
    b["_mae_r"].append(row.get("mae_r"))
    b["_mfe_pct"].append(row.get("mfe_pct"))
    b["_mae_pct"].append(row.get("mae_pct"))


def aggregate(rows: list[dict]) -> dict:
    """Group path rows. `chg_*` is the raw percent move. `edge_*` favors the side."""
    groups = {
        "summary": _blank_bucket(),
        "by_grade": {},
        "by_time": {},
        "by_sector": {},
        "by_side": {},
        "by_age": {},
        "by_vwap_side": {},
        "by_touched_before": {},
        "by_width": {},
        "by_impulse": {},
    }

    def bucket(name, key):
        groups[name].setdefault(key, _blank_bucket())
        return groups[name][key]

    for row in rows:
        _add(groups["summary"], row)
        keys = _quality_keys(row)
        _add(bucket("by_grade", row.get("grade") or "unknown"), row)
        _add(bucket("by_time", keys["time"]), row)
        _add(bucket("by_sector", row.get("sector") or "unknown"), row)
        _add(bucket("by_side", row.get("side") or "unknown"), row)
        _add(bucket("by_age", keys["age"]), row)
        _add(bucket("by_vwap_side", keys["vwap_side"]), row)
        _add(bucket("by_touched_before", keys["touched_before"]), row)
        _add(bucket("by_width", keys["width"]), row)
        _add(bucket("by_impulse", keys["impulse"]), row)
    out = {"summary": _finish_bucket(groups["summary"])}
    for name in (
        "by_grade", "by_time", "by_sector", "by_side", "by_age",
        "by_vwap_side", "by_touched_before", "by_width", "by_impulse",
    ):
        out[name] = {k: _finish_bucket(v) for k, v in sorted(groups[name].items())}
    return out


def _paper_files(data_root: Path) -> list[Path]:
    root = data_root / "papertest"
    if not root.is_dir():
        return []
    return sorted(p for p in root.glob("*.json") if p.is_file())


def _read_json(path: Path) -> dict | None:
    try:
        body = json.loads(path.read_text())
    except Exception:
        return None
    return body if isinstance(body, dict) else None


def _bars_from_replay(path: Path) -> dict[str, list[dict]]:
    body = _read_json(path)
    if not body:
        return {}
    minutes = body.get("minutes") or []
    out = {}
    for sym, v in (body.get("symbols") or {}).items():
        rows = []
        o, h, l, c = v.get("o") or [], v.get("h") or [], v.get("l") or [], v.get("c") or []
        vol = v.get("v") or []
        for i, m in enumerate(minutes):
            if i >= len(o) or i >= len(h) or i >= len(l) or i >= len(c):
                continue
            if None in (o[i], h[i], l[i], c[i]):
                continue
            rows.append({
                "t": m, "o": o[i], "h": h[i], "l": l[i], "c": c[i],
                "v": vol[i] if i < len(vol) and vol[i] else 0,
            })
        if rows:
            out[sym] = rows
    return out


def _bars_from_jsonl(path: Path) -> dict[str, list[dict]]:
    from .scan.bars import load_symbol_minutes
    minutes, by_sym = load_symbol_minutes(path, None)
    out = {}
    for sym, bars in by_sym.items():
        rows = []
        for m in minutes:
            b = bars.get(m)
            if not b or len(b) < 4 or b[3] is None:
                continue
            rows.append({
                "t": m,
                "o": b[0] if b[0] is not None else b[3],
                "h": b[1] if b[1] is not None else b[3],
                "l": b[2] if b[2] is not None else b[3],
                "c": b[3],
                "v": b[4] if len(b) > 4 and b[4] else 0,
            })
        if rows:
            out[sym] = rows
    return out


def load_session_bars(data_root: Path, livefeed_root: Path, session: str) -> dict[str, list[dict]]:
    """1-minute bars for one session. Replay file first, then the recorder jsonl."""
    replay = data_root / "replay" / session / "replay.json"
    if replay.is_file():
        return _bars_from_replay(replay)
    recorded = livefeed_root / "live" / f"bars_1m_{session}.jsonl"
    if recorded.is_file():
        return _bars_from_jsonl(recorded)
    return {}


def _book_from_bars(by_sym: dict[str, list[dict]], adr: dict | None) -> dict:
    from .zones.service import _minute_volume, bars_5m
    adr = adr or {}
    book = {}
    for sym, rows in by_sym.items():
        if len(rows) < 3:
            continue
        vol = _minute_volume([r.get("v") or 0 for r in rows])
        candles = bars_5m(
            [r["t"] for r in rows],
            [r["o"] for r in rows],
            [r["h"] for r in rows],
            [r["l"] for r in rows],
            [r["c"] for r in rows],
            vol,
            [None] * len(rows),
        )
        if not candles:
            continue
        book[sym] = {
            "open": rows[0]["o"],
            "adr": adr.get(sym),
            "prev": {},
            "candles": candles,
        }
    return book


def _adr_map(livefeed_root: Path) -> dict:
    path = livefeed_root / "adr.json"
    body = _read_json(path) if path.is_file() else None
    out = {}
    for sym, row in ((body or {}).get("adr") or {}).items():
        if isinstance(row, dict) and row.get("adr"):
            out[sym] = row["adr"]
    return out


def _is_fill(idea: dict) -> bool:
    if idea.get("filled"):
        return True
    return idea.get("entry") is not None and bool(idea.get("entry_time") or idea.get("fill_time"))


def _annotate(fill: dict, bars_for_symbol: list[dict] | None, sector: str | None, provenance: str, shadow: bool) -> dict:
    side = _side(fill.get("side"))
    row = {
        "session": fill.get("session"),
        "symbol": fill.get("symbol"),
        "side": side,
        "grade": fill.get("grade"),
        "sector": sector or "unknown",
        "entry_time": _hhmm(fill.get("entry_time") or fill.get("fill_time")) or None,
        "shown_at": fill.get("shown_at"),
        "entry": fill.get("entry"),
        "stop": fill.get("stop"),
        "target": fill.get("target"),
        "result": fill.get("result"),
        "r": fill.get("r"),
        "quality": fill.get("quality"),
        "provenance": provenance,
        "shadow": shadow,
    }
    row.update(fill_path(row, bars_for_symbol))
    return row


def _signal_fill(sig: dict, session: str) -> dict:
    return {
        "session": session,
        "symbol": sig.get("symbol"),
        "side": sig.get("side"),
        "grade": sig.get("grade"),
        "shown_at": sig.get("shown_at"),
        "entry_time": sig.get("entry_time") or sig.get("fill_time"),
        "entry": sig.get("entry"),
        "stop": sig.get("stop"),
        "target": sig.get("target"),
        "result": sig.get("result"),
        "r": sig.get("r"),
        "quality": sig.get("quality"),
        "filled": bool(sig.get("fill_time")),
    }


def provenance_for(session: str, source: str) -> str:
    if source == "missing":
        return "missing"
    if session in RECOMPUTED_SESSIONS:
        return "recomputed"
    if source == "papertest":
        return "stored"
    if source == "bars":
        return "from_bars"
    return "missing"


def _has_bars(data_root: Path, livefeed_root: Path, session: str) -> bool:
    replay = data_root / "replay" / session / "replay.json"
    recorded = livefeed_root / "live" / f"bars_1m_{session}.jsonl"
    return replay.is_file() or recorded.is_file()


def _shadow_signals(book: dict, session: str) -> list[dict]:
    from .zones.actions import walk_session
    signals, _rows = walk_session(book, session, through=SESSION_LAST, entry_deadline=SHADOW_CUTOFF)
    kept = []
    for sig in signals:
        if not sig.get("fill_time"):
            continue
        if in_shadow_window(sig.get("entry_time") or sig.get("fill_time")):
            kept.append(sig)
    return kept


def _session_report(session: str, ideas: list[dict], source: str, bars: dict[str, list[dict]],
                    sectors: dict, book: dict | None) -> dict:
    provenance = provenance_for(session, source)
    fills = []
    for idea in ideas:
        if not _is_fill(idea):
            continue
        idea = dict(idea)
        idea["session"] = session
        sym = idea.get("symbol")
        fills.append(_annotate(idea, bars.get(sym) if sym else None, (sectors or {}).get(sym), provenance, False))
    shadow = {"available": False, "n_fills": 0, "fills": [], "error": None}
    if book:
        try:
            extra = _shadow_signals(book, session)
            shadow_rows = []
            for sig in extra:
                row = _signal_fill(sig, session)
                sym = row.get("symbol")
                shadow_rows.append(_annotate(
                    row, bars.get(sym) if sym else None, (sectors or {}).get(sym), provenance, True,
                ))
            shadow = {"available": True, "n_fills": len(shadow_rows), "fills": shadow_rows, "error": None}
        except Exception as exc:
            log.exception("shadow walk failed for %s", session)
            shadow = {"available": False, "n_fills": 0, "fills": [], "error": f"{type(exc).__name__}: {exc}"}
    elif bars:
        shadow["error"] = "no 5-minute book"
    else:
        shadow["error"] = "no 1-minute bars"
    return {
        "session": session,
        "provenance": provenance,
        "source": source,
        "bars": bool(bars),
        "n_fills": len(fills),
        "fills": fills,
        "shadow": shadow,
    }


def build_edge(data_root: Path | str, livefeed_root: Path | str | None = None,
               session: str | None = None, sectors: dict | None = None) -> dict:
    """Assemble the report. Reads files. Does not write them."""
    data_root = Path(data_root)
    livefeed_root = Path(livefeed_root) if livefeed_root else Path("/opt/livefeed")
    sectors = sectors or {}
    papers = {p.stem: p for p in _paper_files(data_root)}
    if session:
        wanted = [session]
    else:
        wanted = set(papers)
        for day in RECOMPUTED_SESSIONS:
            if day not in wanted and _has_bars(data_root, livefeed_root, day):
                wanted.add(day)
        wanted = sorted(wanted)
    adr = _adr_map(livefeed_root)
    sessions = []
    all_fills = []
    all_shadow = []
    for day in wanted:
        path = papers.get(day)
        ideas = []
        source = "missing"
        if path is not None:
            body = _read_json(path) or {}
            ideas = list(body.get("ideas") or [])
            source = "papertest"
        bars = load_session_bars(data_root, livefeed_root, day)
        book = _book_from_bars(bars, adr) if bars else None
        if source == "missing" and bars:
            source = "bars"
            try:
                from .zones.actions import walk_session
                signals, _rows = walk_session(book or {}, day, through=SESSION_LAST)
                ideas = [_signal_fill(s, day) for s in signals if s.get("fill_time")]
            except Exception:
                log.exception("could not read fills from bars for %s", day)
                ideas = []
        report = _session_report(day, ideas, source, bars, sectors, book)
        sessions.append(report)
        all_fills.extend(report["fills"])
        all_shadow.extend(report["shadow"]["fills"])
    grouped = aggregate(all_fills)
    shadow_grouped = aggregate(all_shadow)
    return {
        "paper_test": True,
        "read_only": True,
        "live_entry_cutoff": LIVE_CUTOFF,
        "shadow_entry_cutoff": SHADOW_CUTOFF,
        "recomputed_sessions": sorted(RECOMPUTED_SESSIONS),
        "note": (
            "Price change is (later - entry) / entry, in percent, positive when price rose. "
            "edge_* is that change in the trade's favor. "
            "MFE and MAE run from the fill minute through 15:29. "
            "The live entry cutoff stays 11:30. shadow is what would have filled from 11:30 until 12:00."
        ),
        "sessions": sessions,
        "summary": grouped["summary"],
        "by_grade": grouped["by_grade"],
        "by_time": grouped["by_time"],
        "by_sector": grouped["by_sector"],
        "by_side": grouped["by_side"],
        "by_age": grouped["by_age"],
        "by_vwap_side": grouped["by_vwap_side"],
        "by_touched_before": grouped["by_touched_before"],
        "by_width": grouped["by_width"],
        "by_impulse": grouped["by_impulse"],
        "shadow": {
            "cutoff": SHADOW_CUTOFF,
            "live_cutoff": LIVE_CUTOFF,
            "window": [LIVE_CUTOFF, SHADOW_CUTOFF],
            "note": "Fills between 11:30 and 12:00 under a 12:00 entry cutoff. The live rule is unchanged.",
            "summary": shadow_grouped["summary"],
            "by_grade": shadow_grouped["by_grade"],
            "by_time": shadow_grouped["by_time"],
            "by_sector": shadow_grouped["by_sector"],
            "by_side": shadow_grouped["by_side"],
            "by_age": shadow_grouped["by_age"],
            "by_vwap_side": shadow_grouped["by_vwap_side"],
            "by_touched_before": shadow_grouped["by_touched_before"],
            "by_width": shadow_grouped["by_width"],
            "by_impulse": shadow_grouped["by_impulse"],
        },
    }
