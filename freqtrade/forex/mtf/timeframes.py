"""Timeframe helpers for the higher-timeframe EMA filter."""

from __future__ import annotations

import re

#: Higher timeframes the filter can use, in ascending order.
FILTER_TIMEFRAMES: tuple[str, ...] = ("M30", "H1", "H4")
FILTER_MINUTES: dict[str, int] = {"M30": 30, "H1": 60, "H4": 240}
_UNIT_MINUTES = {"m": 1, "h": 60, "d": 1440, "w": 10080}
_PREFIX_FORM = re.compile(r"^([MHDW])(\d+)$")
_SUFFIX_FORM = re.compile(r"^(\d+)([mhdw])$", re.IGNORECASE)


def timeframe_minutes(timeframe: str) -> int:
    """Return the duration of a timeframe (``M15``, ``15m``, ``H1``, ``1h`` ...) in minutes."""
    if not isinstance(timeframe, str):
        raise ValueError("timeframe must be a string")
    text = timeframe.strip()
    prefix = _PREFIX_FORM.match(text.upper()) if text[:1].isalpha() else None
    if prefix:
        return int(prefix.group(2)) * _UNIT_MINUTES[prefix.group(1).lower()]
    suffix = _SUFFIX_FORM.match(text)
    if suffix:
        return int(suffix.group(1)) * _UNIT_MINUTES[suffix.group(2).lower()]
    raise ValueError(f"Unsupported timeframe: {timeframe!r}")
