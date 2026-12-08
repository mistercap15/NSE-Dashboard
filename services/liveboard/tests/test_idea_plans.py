"""Ideas use the action plan, and the approach clock does not fire while price is there."""

import json
from pathlib import Path

from liveboard.zones.actions import walk_session


def _book():
    raw = json.loads((Path(__file__).parent / "fixtures" / "ideas_2026-12-08_kei_godrejcp.json").read_text())
    return {
        sym: {
            "open": row["open"],
            "adr": row["adr"],
            "prev": row["prev"],
            "candles": row["candles"],
        }
        for sym, row in raw.items()
    }


def test_kei_and_godrejcp_produce_ideas_on_8_dec():
    signals, _rows = walk_session(_book(), "2026-12-08", through="15:15")
    kei = [s for s in signals if s["symbol"] == "KEI" and abs(s["entry"] - 3925.0) < 0.1]
    godrej = [s for s in signals if s["symbol"] == "GODREJCP" and abs(s["entry"] - 926.0) < 0.1]
    assert kei and kei[0]["side"] == "bullish"
    assert godrej and godrej[0]["side"] == "bearish"
    assert kei[0]["rr"] >= 1.2 and godrej[0]["rr"] >= 1.2
    # Armed when price was at the zone, not an hour before.
    assert kei[0]["clock_started"] == kei[0]["shown_at"]
    assert godrej[0]["clock_started"] == godrej[0]["shown_at"]


def test_enter_and_in_trade_quote_the_same_idea():
    book = _book()
    for stamp, symbol, entry in (("11:30", "GODREJCP", 926.0), ("13:00", "KEI", 3925.0)):
        signals, rows = walk_session(book, "2026-12-08", through=stamp)
        row = next(r for r in rows if r["symbol"] == symbol)
        assert row["state"] in ("ENTER", "IN_TRADE", "WATCH")
        assert row["plan"] and abs(row["plan"]["entry"] - entry) < 0.1
        side = "bullish" if row["side"] == "long" else "bearish"
        live = [
            s for s in signals
            if s["symbol"] == symbol and s["side"] == side and s["status"] in ("waiting_fill", "filled")
        ]
        assert live
        assert abs(live[-1]["entry"] - row["plan"]["entry"]) < 0.02
        assert abs(live[-1]["stop"] - row["plan"]["stop"]) < 0.02
        assert abs(live[-1]["target"] - row["plan"]["target"]) < 0.02


def test_an_enter_row_always_has_a_live_idea():
    book = _book()
    stamps = sorted({c["t"] for row in book.values() for c in row["candles"]})
    for stamp in stamps:
        if stamp < "09:45":
            continue
        signals, rows = walk_session(book, "2026-12-08", through=stamp)
        for row in rows:
            if row["state"] != "ENTER":
                continue
            side = "bullish" if row["side"] == "long" else "bearish"
            match = [
                s for s in signals
                if s["symbol"] == row["symbol"] and s["side"] == side
                and s["status"] in ("waiting_fill", "filled")
                and row["plan"] and abs(s["entry"] - row["plan"]["entry"]) < 0.02
            ]
            assert match, (stamp, row["symbol"], row["state"])
