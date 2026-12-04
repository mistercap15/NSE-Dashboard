"""Intraday order blocks, fair value gaps, liquidity and market structure.

Detection runs on cash 5-minute candles. The order-block zone is the candle
body (see config.ZONE_CONFIG). Futures closes are carried alongside for a
direction check; the recorder does not store futures high/low.
"""

from .config import ZONE_CONFIG
from .detect import analyze
from .service import ZoneCache, zone_board, zone_symbol

__all__ = ["ZONE_CONFIG", "ZoneCache", "analyze", "zone_board", "zone_symbol"]
