"""Paper-test scorecard for confirm-v1. Files live under the data dir, not in git."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from .engine import now_ist

RULE_VERSION = "confirm-v1"
TARGET_TRADES = 100
COST_R = 0.1


def paper_dir(data_root: Path | str) -> Path:
    d = Path(data_root) / "papertest"
    d.mkdir(parents=True, exist_ok=True)
    return d


def paper_path(data_root: Path | str, session: str) -> Path:
    return paper_dir(data_root) / f"{session}.json"


def idea_record(sig: dict) -> dict:
    side = sig.get("side")
    if side == "bullish":
        side = "long"
    elif side == "bearish":
        side = "short"
    filled = bool(sig.get("fill_time"))
    return {
        "symbol": sig.get("symbol"),
        "side": side,
        "grade": sig.get("grade"),
        "shown_at": sig.get("shown_at"),
        "confirm_time": sig.get("confirm_time"),
        "entry_time": sig.get("entry_time") if filled else None,
        "entry": sig.get("entry") if filled else None,
        "stop": sig.get("stop"),
        "target": sig.get("target") if filled else None,
        "rr": None if sig.get("rr") is None or not filled else round(float(sig["rr"]), 2),
        "exit_time": sig.get("exit_time"),
        "exit_price": sig.get("exit_price"),
        "result": sig.get("result") or "expired",
        "r": sig.get("r") if sig.get("r") is not None else 0.0,
        "filled": filled,
        "status": sig.get("status"),
        "reason": sig.get("reason"),
        "quality": sig.get("quality"),
    }


def snapshot_stored(data_root: Path | str, session: str) -> list[str]:
    """Copy existing papertest and signals files before an intentional rewrite.

    Snapshots sit in a subdirectory, so the scorecard does not read them back.
    A missing file is skipped. Two snapshots in the same second get a suffix.
    """
    stamp = now_ist().strftime("%Y%m%dT%H%M%S")
    saved = []
    sources = (
        ("papertest", paper_path(data_root, session)),
        ("signals", Path(data_root) / "signals" / f"{session}.json"),
    )
    for kind, src in sources:
        if not src.is_file():
            continue
        dest_dir = Path(data_root) / kind / "snapshots"
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest = dest_dir / f"{session}-{stamp}.json"
        n = 1
        while dest.exists():
            dest = dest_dir / f"{session}-{stamp}-{n}.json"
            n += 1
        shutil.copy2(src, dest)
        saved.append(str(dest))
    return saved


def save_paper(data_root: Path | str, session: str, signals: list, through: str | None, backfilled: bool | None = None) -> Path:
    # An explicit backfill is the only rewrite of a day that is allowed to
    # replace a file on purpose. Copy what is there first. A live save passes
    # backfilled=None and does not snapshot on every minute.
    if backfilled is True:
        snapshot_stored(data_root, session)
    path = paper_path(data_root, session)
    if backfilled is None and path.exists():
        try:
            backfilled = bool(json.loads(path.read_text()).get("backfilled"))
        except Exception:
            backfilled = False
    if backfilled is None:
        backfilled = False
    body = {
        "session": session,
        "rule_version": RULE_VERSION,
        "backfilled": backfilled,
        "updated_at": through,
        "closed": bool(through and through >= "15:15"),
        "ideas": [idea_record(s) for s in signals],
    }
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(body, separators=(",", ":")))
    tmp.replace(path)
    return path


def _round(n, places=2):
    if n is None:
        return None
    return round(n, places)


def _stats(ideas: list) -> dict:
    fills = [i for i in ideas if i.get("filled")]
    wins = [i for i in fills if i.get("result") == "W"]
    losses = [i for i in fills if i.get("result") == "L"]
    expired = [i for i in ideas if i.get("result") == "expired"]
    net = sum(float(i.get("r") or 0) for i in fills)
    return {
        "ideas": len(ideas),
        "fills": len(fills),
        "wins": len(wins),
        "losses": len(losses),
        "expired": len(expired),
        "net_r": _round(net),
        "net_r_after_costs": _round(net - COST_R * len(fills)),
    }


def _losing_streak(fills: list) -> int:
    streak = best = 0
    for idea in fills:
        lost = idea.get("result") == "L" or (idea.get("result") == "expired" and float(idea.get("r") or 0) < 0)
        if lost:
            streak += 1
            best = max(best, streak)
        else:
            streak = 0
    return best


def load_scorecard(data_root: Path | str) -> dict:
    root = paper_dir(data_root)
    days = []
    fills = []
    for path in sorted(root.glob("*.json")):
        try:
            body = json.loads(path.read_text())
        except Exception:
            continue
        if not isinstance(body, dict) or "ideas" not in body:
            continue
        ideas = body.get("ideas") or []
        stats = _stats(ideas)
        stats.update({
            "session": body.get("session") or path.stem,
            "backfilled": bool(body.get("backfilled")),
            "closed": bool(body.get("closed")),
            "updated_at": body.get("updated_at"),
        })
        days.append(stats)
        for idea in ideas:
            if idea.get("filled"):
                fills.append((stats["session"], idea.get("entry_time") or "", idea))
    fills.sort(key=lambda item: (item[0], item[1]))
    ordered = [item[2] for item in fills]
    all_ideas = []
    for path in sorted(root.glob("*.json")):
        try:
            all_ideas.extend(json.loads(path.read_text()).get("ideas") or [])
        except Exception:
            pass
    totals = _stats(all_ideas)
    fills_n = totals["fills"] or 0
    wins = totals["wins"]
    return {
        "rule_version": RULE_VERSION,
        "paper_test": True,
        "target_trades": TARGET_TRADES,
        "sessions": len(days),
        "ideas": totals["ideas"],
        "fills": totals["fills"],
        "wins": wins,
        "losses": totals["losses"],
        "expired": totals["expired"],
        "net_r": totals["net_r"],
        "net_r_after_costs": totals["net_r_after_costs"],
        "win_rate": None if not fills_n else _round(wins / fills_n, 3),
        "avg_r": None if not fills_n else _round((totals["net_r"] or 0) / fills_n),
        "max_losing_streak": _losing_streak(ordered),
        "days": days,
    }
