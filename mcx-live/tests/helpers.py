from __future__ import annotations

import datetime as dt

import pandas as pd

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))


def make_bars(session: str, rows: list[tuple]) -> pd.DataFrame:
    """rows: (hour, minute, open, high, low, close)."""
    idx = []
    data = []
    day = dt.date.fromisoformat(session)
    for hh, mm, o, h, l, c in rows:
        idx.append(pd.Timestamp(dt.datetime(day.year, day.month, day.day, hh, mm, tzinfo=IST)))
        data.append(dict(open=o, high=h, low=l, close=c, volume=1.0))
    df = pd.DataFrame(data, index=pd.DatetimeIndex(idx, name="ts"))
    return df


def long_plan(session="2026-12-21", trigger=100000.0, atr=1000.0):
    stop = trigger - 0.35 * atr
    return dict(
        symbol="GOLDM",
        session=session,
        ok=True,
        bias=1,
        trigger=trigger,
        stop=stop,
        atr=atr,
        contract_expiry="2027-02-05",
        bias_label="Long",
    )
