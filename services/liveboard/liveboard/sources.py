"""Data sources for the Live Board API.

ReplaySource  - a completed session rebuilt from Upstox 1-minute candles
                (replay/<date>/replay.json). Used for weekend/demo and after-hours.
LiveSource    - today's session as written by the recorder:
                <livefeed>/live/state.json            latest per-symbol state (every ~3 s)
                <livefeed>/live/bars_1m_<date>.jsonl  one line per completed minute
"""
from __future__ import annotations

import json
import threading
from pathlib import Path

from .engine import MIN_INDEX, SESSION_MINUTES


def _vwap_upto(v: dict, i: int):
    """Cumulative VWAP from 1-min candles: sum(typical price * vol) / sum(vol)."""
    pv = vv = 0.0
    for j in range(i + 1):
        vol = v["v"][j]
        if not vol:
            continue
        h, l, c = v["h"][j], v["l"][j], v["c"][j]
        if h is None or l is None or c is None:
            continue
        pv += (h + l + c) / 3 * vol
        vv += vol
    return pv / vv if vv else None


class ReplaySource:
    kind = "replay"

    def __init__(self, path: Path):
        self.path = path
        d = json.loads(path.read_text())
        self.session = d["session"]
        self.minutes = d["minutes"]
        self.symbols = d["symbols"]
        self.indices = d.get("indices") or {}
        self._vwap_cache: dict[tuple[str, int], float | None] = {}

    def available_minutes(self) -> list[str]:
        return list(self.minutes)

    def clamp(self, t: str | None) -> str:
        if not t:
            return self.minutes[-1]
        t = t.strip()
        if len(t) == 4 and t.isdigit():
            t = t[:2] + ":" + t[2:]
        if t in MIN_INDEX:
            i = MIN_INDEX[t]
            return self.minutes[min(i, len(self.minutes) - 1)]
        # before open -> first minute; after close -> last
        if t < self.minutes[0]:
            return self.minutes[0]
        return self.minutes[-1]

    def frame(self, t: str | None) -> tuple[dict, dict, str]:
        m = self.clamp(t)
        i = self.minutes.index(m)
        frame = {}
        for sym, v in self.symbols.items():
            closes = v["c"]
            ltp = None
            j = i
            while j >= 0 and ltp is None:
                ltp = closes[j]
                j -= 1
            hs = [x for x in v["h"][: i + 1] if x is not None]
            ls = [x for x in v["l"][: i + 1] if x is not None]
            key = (sym, i)
            if key not in self._vwap_cache:
                self._vwap_cache[key] = _vwap_upto(v, i)
            frame[sym] = {
                "ltp": ltp,
                "open": v.get("open"),
                "high": max(hs) if hs else None,
                "low": min(ls) if ls else None,
                "atp": self._vwap_cache[key],
                "fut_ltp": v["fc"][i] if i < len(v["fc"]) else None,
                "oi": v["oi"][i] if i < len(v["oi"]) else None,
                "prev_oi": v.get("prev_oi"),
                "prev_close": v.get("prev_close"),
                "adr": v.get("adr"),
            }
        idx = {}
        for name, v in self.indices.items():
            ltp = v["c"][i] if i < len(v["c"]) else None
            pc = v.get("prev_close")
            idx[name] = {
                "ltp": ltp,
                "prev_close": pc,
                "change": round(ltp - pc, 2) if (ltp is not None and pc) else None,
                "change_pct": round((ltp - pc) / pc * 100, 3) if (ltp is not None and pc) else None,
            }
        return frame, idx, m

    def paths(self, t: str | None) -> tuple[list[str], dict[str, list]]:
        """Per-symbol % change from day open for each minute up to t."""
        m = self.clamp(t)
        i = self.minutes.index(m)
        mins = self.minutes[: i + 1]
        out = {}
        for sym, v in self.symbols.items():
            op = v.get("open")
            path = []
            last = None
            for j in range(i + 1):
                c = v["c"][j]
                if c is not None:
                    last = c
                path.append(round((last - op) / op * 100, 2) if (last is not None and op) else None)
            out[sym] = path
        return mins, out

    def candles_5m(self, sym: str, t: str | None) -> list[dict]:
        v = self.symbols.get(sym)
        if not v:
            return []
        m = self.clamp(t)
        i = self.minutes.index(m)
        return _aggregate_5m(self.minutes[: i + 1], v["o"][: i + 1], v["h"][: i + 1], v["l"][: i + 1],
                             v["c"][: i + 1], v["v"][: i + 1], v["oi"][: i + 1])


def _norm_hhmm(t: str | None) -> str | None:
    if not t:
        return None
    t = str(t).strip()
    if len(t) == 4 and t.isdigit():
        t = t[:2] + ":" + t[2:]
    return t[:5]


def _bucket_5m(minute: str) -> str:
    h, m = map(int, minute.split(":"))
    total = h * 60 + m
    start = 9 * 60 + 15
    b = start + ((total - start) // 5) * 5
    return f"{b // 60:02d}:{b % 60:02d}"


def _aggregate_5m(mins, o, h, l, c, v, oi) -> list[dict]:
    out: list[dict] = []
    cur = None
    for k, minute in enumerate(mins):
        if c[k] is None and o[k] is None:
            continue
        b = _bucket_5m(minute)
        if cur is None or cur["t"] != b:
            cur = {"t": b, "o": o[k] if o[k] is not None else c[k], "h": h[k] if h[k] is not None else c[k],
                   "l": l[k] if l[k] is not None else c[k], "c": c[k], "v": v[k] or 0, "oi": oi[k]}
            out.append(cur)
        else:
            if h[k] is not None:
                cur["h"] = max(cur["h"], h[k])
            if l[k] is not None:
                cur["l"] = min(cur["l"], l[k])
            if c[k] is not None:
                cur["c"] = c[k]
            cur["v"] += v[k] or 0
            if oi[k] is not None:
                cur["oi"] = oi[k]
    return out


class LiveSource:
    """Reads the recorder's live files. Reloads when files change."""
    kind = "live"

    def __init__(self, livefeed_root: Path, session: str, universe: dict, adr: dict):
        self.root = livefeed_root
        self.session = session
        self.uni = universe
        self.adr = adr
        self._lock = threading.Lock()
        self._state_mtime = None
        self._state = None
        self._bars_mtime = None
        self._bars: dict[str, dict[str, list]] = {}
        self._bar_minutes: list[str] = []

    # -- files --
    def state_path(self) -> Path:
        return self.root / "live" / "state.json"

    def bars_path(self) -> Path:
        return self.root / "live" / f"bars_1m_{self.session}.jsonl"

    def has_data(self) -> bool:
        p = self.state_path()
        if not p.exists():
            return False
        try:
            st = json.loads(p.read_text())
        except Exception:
            return False
        return st.get("session") == self.session and bool(st.get("symbols"))

    def state(self) -> dict:
        p = self.state_path()
        try:
            m = p.stat().st_mtime
        except FileNotFoundError:
            return {}
        with self._lock:
            if m != self._state_mtime:
                try:
                    self._state = json.loads(p.read_text())
                    self._state_mtime = m
                except Exception:
                    pass
            return self._state or {}

    def bars(self) -> tuple[list[str], dict[str, dict[str, list]]]:
        p = self.bars_path()
        try:
            m = p.stat().st_mtime
        except FileNotFoundError:
            return [], {}
        with self._lock:
            if m != self._bars_mtime:
                bars: dict[str, dict[str, list]] = {}
                minutes: list[str] = []
                try:
                    with p.open() as f:
                        for line in f:
                            line = line.strip()
                            if not line:
                                continue
                            try:
                                row = json.loads(line)
                            except Exception:
                                continue
                            mnt = row.get("m")
                            if mnt not in MIN_INDEX:
                                continue
                            if mnt not in minutes:
                                minutes.append(mnt)
                            for sym, b in (row.get("s") or {}).items():
                                bars.setdefault(sym, {})[mnt] = b
                    minutes.sort()
                    self._bars, self._bar_minutes, self._bars_mtime = bars, minutes, m
                except Exception:
                    pass
            return self._bar_minutes, self._bars

    def _minutes_to(self, t: str | None) -> tuple[list[str], dict]:
        minutes, bars = self.bars()
        nt = _norm_hhmm(t)
        if nt:
            minutes = [m for m in minutes if m <= nt]
        return minutes, bars

    # -- frames --
    def frame(self, t: str | None = None) -> tuple[dict, dict, str]:
        # No clock: the live state file, same as before.
        if not t:
            return self._frame_now()
        # Replay of a recorded session (today has bars, not a replay.json).
        minutes, bars = self._minutes_to(t)
        minute = minutes[-1] if minutes else _norm_hhmm(t)
        frame = {}
        for rec in self.uni.get("instruments") or []:
            sym = rec["symbol"]
            sb = bars.get(sym) or {}
            seq = []
            for m in minutes:
                b = sb.get(m)
                if b and len(b) > 3 and b[3] is not None:
                    seq.append(b)
            a = (self.adr.get("adr") or {}).get(sym) or {}
            f = (self.adr.get("fut") or {}).get(sym) or {}
            if not seq:
                frame[sym] = {
                    "ltp": None, "open": None, "high": None, "low": None, "atp": None,
                    "fut_ltp": None, "oi": None, "prev_oi": f.get("oi"),
                    "prev_close": a.get("last_close"), "adr": a.get("adr"),
                }
                continue
            last = seq[-1]
            hs = [b[1] for b in seq if b[1] is not None]
            ls = [b[2] for b in seq if len(b) > 2 and b[2] is not None]
            frame[sym] = {
                "ltp": last[3],
                "open": seq[0][0] if seq[0][0] is not None else last[3],
                "high": max(hs) if hs else last[3],
                "low": min(ls) if ls else last[3],
                "atp": None,
                "fut_ltp": last[5] if len(last) > 5 else None,
                "oi": last[6] if len(last) > 6 else None,
                "prev_oi": f.get("oi"),
                "prev_close": a.get("last_close"),
                "adr": a.get("adr"),
            }
        return frame, {}, minute or ""

    def _frame_now(self) -> tuple[dict, dict, str]:
        st = self.state()
        syms = st.get("symbols") or {}
        frame = {}
        for rec in self.uni["instruments"]:
            sym = rec["symbol"]
            s = syms.get(sym) or {}
            a = (self.adr.get("adr") or {}).get(sym) or {}
            f = (self.adr.get("fut") or {}).get(sym) or {}
            frame[sym] = {
                "ltp": s.get("ltp"),
                "open": s.get("open"),
                "high": s.get("high"),
                "low": s.get("low"),
                "atp": s.get("atp"),
                "fut_ltp": s.get("fut_ltp"),
                "oi": s.get("oi"),
                "prev_oi": s.get("prev_oi", f.get("oi")),
                "prev_close": s.get("cp") or a.get("last_close"),
                "adr": a.get("adr"),
            }
        return frame, st.get("indices") or {}, st.get("asof")

    def paths(self, t: str | None = None):
        minutes, bars = self._minutes_to(t)
        frame, _, _ = self.frame()
        out = {}
        for sym in frame:
            op = frame[sym].get("open")
            sb = bars.get(sym) or {}
            path = []
            last = None
            for m in minutes:
                b = sb.get(m)
                if b and b[3] is not None:
                    last = b[3]
                path.append(round((last - op) / op * 100, 2) if (last is not None and op) else None)
            out[sym] = path
        return minutes, out

    def candles_5m(self, sym: str, t: str | None = None) -> list[dict]:
        minutes, bars = self._minutes_to(t)
        sb = bars.get(sym) or {}
        o = [sb.get(m, [None] * 7)[0] for m in minutes]
        h = [sb.get(m, [None] * 7)[1] for m in minutes]
        l = [sb.get(m, [None] * 7)[2] for m in minutes]
        c = [sb.get(m, [None] * 7)[3] for m in minutes]
        v = [sb.get(m, [None] * 7)[4] for m in minutes]
        # volume in recorder bars is cumulative vtt; convert to per-minute increments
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
        oi = [sb.get(m, [None] * 7)[6] for m in minutes]
        return _aggregate_5m(minutes, o, h, l, c, vv, oi)
