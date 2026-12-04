"""Tunables for the zone engine. One block so a live tweak is a one-line change.

Order-block zone = the candle body (max(open, close) to min(open, close)).
A doji (no body) falls back to the full high-low range and is marked
basis "range". This matches the usual order-block drawing: the body of the
last opposite candle, not the wicks.
"""

ZONE_CONFIG = {
    # Bars each side of a 5m candle required before a swing is confirmed.
    "swing_lookback": 3,
    # Rally off the order-block low (or drop off the high) must be at least
    # this multiple of the average 5m high-low so far. Smaller breaks are
    # structure only, with no order block.
    "displacement_mult": 1.5,
    # Equal highs / equal lows: |p1-p2| / mean(p) * 100 <= this value.
    "equal_tolerance_pct": 0.15,
    # Ignore fair-value gaps thinner than this multiple of the average 5m range.
    "fvg_min_mult": 0.25,
    # Ignore an order-block body thinner than this multiple of the average 5m
    # range. The zone is still the body; a hairline body is not a zone.
    "min_zone_mult": 0.15,
    # Stop sits this multiple of the average 5m range beyond the far side.
    "stop_buffer_mult": 0.15,
    # Pullback flag is withheld below this reward:risk.
    "min_rr": 1.2,
    # First 15 minutes of the cash session (09:15 inclusive, 09:30 exclusive).
    "opening_range_start": "09:15",
    "opening_range_end": "09:30",
    "ob_basis": "body",
}
