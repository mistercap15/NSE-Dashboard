#!/usr/bin/env python3
"""Plain-words summary of a live-feed session. No secrets, no tables."""
from __future__ import annotations

import datetime as dt
import gzip
import os
import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(os.environ.get("LIVEFEED_ROOT") or Path(__file__).resolve().parent)


def session_dir(session: str) -> Path:
    """New layout is ROOT/sessions/<date>; fall back to the old ROOT/<date>."""
    new = ROOT / "sessions" / session
    if new.exists():
        return new
    old = ROOT / session
    return old if old.exists() else new


def _load(path: Path):
    if not path.exists():
        return None
    if path.suffix == ".gz":
        with gzip.open(path, "rt", encoding="utf-8") as f:
            return f.read()
    return path.read_text(encoding="utf-8")


def _boards(session_dir: Path) -> list[dict]:
    out = []
    bdir = session_dir / "board"
    if not bdir.exists():
        return out
    for p in sorted(bdir.glob("board_*.json")):
        try:
            out.append(json.loads(p.read_text()))
        except Exception:
            continue
    return out


def _tick_stats(session_dir: Path) -> dict:
    n = 0
    by_sym = Counter()
    by_kind = Counter()
    files = 0
    bytes_ = 0
    tdir = session_dir / "ticks"
    if not tdir.exists():
        return {"lines": 0, "files": 0, "bytes": 0, "by_kind": {}, "symbols": 0}
    for p in sorted(tdir.glob("ticks_*.jsonl.gz")):
        files += 1
        bytes_ += p.stat().st_size
        with gzip.open(p, "rt", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                n += 1
                try:
                    rec = json.loads(line)
                except Exception:
                    continue
                by_sym[rec.get("s") or "?"] += 1
                by_kind[rec.get("k") or "?"] += 1
    return {
        "lines": n,
        "files": files,
        "bytes": bytes_,
        "by_kind": dict(by_kind),
        "symbols": len(by_sym),
        "busiest": by_sym.most_common(5),
        "quietest_nonzero": sorted((c, s) for s, c in by_sym.items())[:5],
    }


def _pick_names(board: dict, side: str) -> list[str]:
    key = "picks_bull" if side == "bull" else "picks_bear"
    return [x.get("symbol") for x in (board.get(key) or []) if x.get("symbol")]


def _fmt_list(names: list[str], n=5) -> str:
    if not names:
        return "none"
    return ", ".join(names[:n])


def build_report(session: str) -> str:
    sdir = session_dir(session)
    status = {}
    sp = sdir / "status.json"
    if not sp.exists():
        sp = ROOT / "status.json"
    if sp.exists():
        status = json.loads(sp.read_text())
    boards = _boards(sdir)
    ticks = _tick_stats(sdir)
    uni = {}
    if (ROOT / "universe.json").exists():
        uni = json.loads((ROOT / "universe.json").read_text())

    uptime = status.get("uptime_s") or 0
    hours, rem = divmod(int(uptime), 3600)
    mins, secs = divmod(rem, 60)
    uptime_s = f"{hours}h {mins}m {secs}s" if hours else f"{mins}m {secs}s"

    disconnects = status.get("disconnects") or 0
    reconnects = status.get("reconnects") or 0
    gaps = status.get("gaps") or []
    lat = status.get("latency") or {}
    n_cash = status.get("cash_with_ltp")
    n_fut = status.get("fut_with_ltp")
    uni_n = status.get("universe") or uni.get("n_symbols") or 0
    no_cash = status.get("no_data_cash") or []
    no_fut = status.get("no_data_fut") or []
    tick_n = status.get("ticks") or ticks["lines"]

    lines = []
    lines.append(f"Live-feed summary for {session} (Asia/Calcutta).")
    lines.append("")
    lines.append(
        f"The recorder ran for {uptime_s}, ending in state '{status.get('state') or 'unknown'}'. "
        f"It opened the websocket {status.get('connects') or 0} time(s), "
        f"recorded {disconnects} disconnect(s) and {reconnects} reconnect(s), "
        f"and saw {len(gaps)} gap(s) of silence during market hours."
    )
    if gaps:
        bits = []
        for g in gaps[:6]:
            bits.append(f"{g.get('start', '?')} ({g.get('silent_s', '?')}s)")
        lines.append("Gap starts: " + "; ".join(bits) + ("." if len(gaps) <= 6 else " (and more)."))

    if lat.get("n"):
        lines.append(
            f"Feed-to-box latency over {lat['n']} stamped messages: "
            f"median {lat.get('p50_ms')} ms, 95th percentile {lat.get('p95_ms')} ms, "
            f"range {lat.get('min_ms')} to {lat.get('max_ms')} ms."
        )
    else:
        lines.append("No feed timestamps were available to measure latency.")

    lines.append(
        f"Total ticks stored: {tick_n} "
        f"({ticks['files']} hourly gzip files, {ticks['bytes'] / 1_000_000:.1f} MB compressed). "
        f"Cash names with at least one LTP: {n_cash} of {uni_n}. "
        f"Futures with at least one LTP: {n_fut} of {uni_n}."
    )
    if no_cash:
        show = ", ".join(no_cash[:15])
        extra = f" and {len(no_cash) - 15} more" if len(no_cash) > 15 else ""
        lines.append(f"Cash instruments with no data: {show}{extra}.")
    else:
        lines.append("Every cash name in the universe received at least one tick.")
    if no_fut:
        show = ", ".join(no_fut[:12])
        extra = f" and {len(no_fut) - 12} more" if len(no_fut) > 12 else ""
        lines.append(f"Stock futures with no data: {show}{extra}.")

    if boards:
        first, last = boards[0], boards[-1]
        lines.append("")
        lines.append(
            f"The strength board was snapshotted {len(boards)} time(s) from "
            f"{first.get('asof', '?')} to {last.get('asof', '?')}. "
            f"On the last snapshot, {last.get('n_ranked', 0)} names passed the chop filter "
            f"and {last.get('n_choppy', 0)} were dropped as two-sided."
        )
        lines.append(
            "Last bullish top 5: "
            + _fmt_list(_pick_names(last, 'bull'))
            + ". Last bearish top 5: "
            + _fmt_list(_pick_names(last, 'bear'))
            + "."
        )
        # How often did early leaders stay in the top 5?
        def stay(side: str) -> str:
            early = _pick_names(first, side)
            if not early or len(boards) < 2:
                return ""
            still = [s for s in early if s in set(_pick_names(last, side))]
            return (
                f"{len(still)} of the first {side} picks "
                f"({_fmt_list(early)}) were still in the last top 5"
            )
        bits = [x for x in (stay("bull"), stay("bear")) if x]
        if bits:
            lines.append("Through the day, " + "; ".join(bits) + ".")

        # Mention a couple of recurring names
        bull_c = Counter()
        bear_c = Counter()
        for b in boards:
            for s in _pick_names(b, "bull")[:3]:
                bull_c[s] += 1
            for s in _pick_names(b, "bear")[:3]:
                bear_c[s] += 1
        if bull_c:
            topb = ", ".join(f"{s} ({c} snapshots)" for s, c in bull_c.most_common(3))
            tope = ", ".join(f"{s} ({c} snapshots)" for s, c in bear_c.most_common(3))
            lines.append(f"Most frequent early bullish leaders: {topb}. Most frequent bearish leaders: {tope}.")
    else:
        lines.append("No board snapshots were written (none expected before 9:20, or the feed never produced day opens).")

    lines.append("")
    # Reliability verdict
    mid_session = (status.get("state") == "stopped" and tick_n > 0)
    problems = []
    if disconnects > 6:
        problems.append(f"it reconnected a lot ({disconnects} disconnects)")
    if len(gaps) > 20:
        problems.append(f"there were many silence gaps ({len(gaps)})")
    if uni_n and n_cash is not None and n_cash < 0.9 * uni_n:
        problems.append(f"fewer than 90% of cash names got ticks ({n_cash}/{uni_n})")
    if status.get("decode_errors"):
        problems.append(f"{status['decode_errors']} protobuf decode errors")
    if tick_n == 0:
        problems.append("no ticks were stored")

    if tick_n == 0 and (status.get("connects") or 0) > 0:
        verdict = (
            "The socket could connect, but no ticks were stored. "
            "If this was an after-hours test that is expected; if it was a market session, the feed is not yet reliable enough for a live board."
        )
    elif problems:
        verdict = (
            "The feed ran, but it is not yet reliable enough to trust as a live board: "
            + "; ".join(problems)
            + ". Review the gaps and no-data lists before building on this."
        )
    elif mid_session or tick_n > 0:
        verdict = (
            "On this run the feed looks reliable enough to use as the data layer for a live board: "
            "broad coverage, a usable board, and only light connection noise. "
            "Treat tomorrow as a forward test, not a trading signal."
        )
    else:
        verdict = "Not enough evidence yet to judge reliability."
    lines.append(verdict)
    lines.append("")
    lines.append(f"Files: {sdir}/status.json, {sdir}/board/, {sdir}/ticks/, {sdir}/summary.txt")
    return "\n".join(lines) + "\n"


def write_summary(session: str) -> Path:
    sdir = session_dir(session)
    sdir.mkdir(parents=True, exist_ok=True)
    text = build_report(session)
    path = sdir / "summary.txt"
    path.write_text(text, encoding="utf-8")
    return path


def main() -> None:
    if len(sys.argv) > 1:
        session = sys.argv[1]
    else:
        session = dt.datetime.now(dt.timezone(dt.timedelta(hours=5, minutes=30))).date().isoformat()
    path = write_summary(session)
    sys.stdout.write(path.read_text())
    print(f"(wrote {path})", file=sys.stderr)


if __name__ == "__main__":
    main()
