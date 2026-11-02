"""Derive the MESO and MACRO timeframes from the single user-selected ENTRY timeframe."""

from __future__ import annotations

import math
import re
from collections.abc import Mapping

LADDER: tuple[str, ...] = ("M5", "M15", "M30", "H1", "H2", "H4", "D1", "W1")
LADDER_MINUTES: dict[str, int] = {
    "M5": 5,
    "M15": 15,
    "M30": 30,
    "H1": 60,
    "H2": 120,
    "H4": 240,
    "D1": 1440,
    "W1": 10080,
}
#: ``entry -> (meso, macro)``. Override by passing ``timeframe_map`` to :func:`get_timeframes`.
DEFAULT_TIMEFRAME_MAP: dict[str, tuple[str, str]] = {
    "M5": ("M15", "H1"),
    "M15": ("H1", "H4"),
    "M30": ("H2", "D1"),
    "H1": ("H4", "D1"),
    "H4": ("D1", "W1"),
}
_MINUTES_TO_NAME = {minutes: name for name, minutes in LADDER_MINUTES.items()}
_UNIT_MINUTES = {"m": 1, "h": 60, "d": 1440, "w": 10080}
_PREFIX_FORM = re.compile(r"^([MHDW])(\d+)$")
_SUFFIX_FORM = re.compile(r"^(\d+)([mhdw])$", re.IGNORECASE)
_RATIO_RANGE = (3.0, 6.0)
_RATIO_TARGET = 4.0
_FREQTRADE_UNITS = {"M": "m", "H": "h", "D": "d", "W": "w"}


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


def normalize_timeframe(timeframe: str) -> str:
    """Return the canonical ladder name (``M5`` ... ``W1``) or raise a clear error."""
    minutes = timeframe_minutes(timeframe)
    if minutes < LADDER_MINUTES["M5"]:
        raise ValueError(
            f"Entry timeframe {timeframe} is below the M5 minimum; "
            "the multi-timeframe filter needs M5 or higher"
        )
    name = _MINUTES_TO_NAME.get(minutes)
    if name is None:
        raise ValueError(
            f"Timeframe {timeframe} is not on the supported ladder: {', '.join(LADDER)}"
        )
    return name


def to_freqtrade_timeframe(timeframe: str) -> str:
    """Convert a ladder name such as ``H4`` to the freqtrade notation ``4h``."""
    name = normalize_timeframe(timeframe)
    return f"{name[1:]}{_FREQTRADE_UNITS[name[0]]}"


def _derive_above(lower: str) -> str:
    """Pick the ladder timeframe above ``lower`` whose ratio is closest to 3x-6x."""
    lower_minutes = LADDER_MINUTES[lower]
    candidates = [name for name in LADDER if LADDER_MINUTES[name] > lower_minutes]
    if not candidates:
        raise ValueError(f"No supported timeframe above {lower} (the ladder ends at W1)")
    ratios = {name: LADDER_MINUTES[name] / lower_minutes for name in candidates}
    inside = [name for name in candidates if _RATIO_RANGE[0] <= ratios[name] <= _RATIO_RANGE[1]]
    pool = inside or candidates
    return min(pool, key=lambda name: abs(math.log(ratios[name] / _RATIO_TARGET)))


def get_timeframes(
    entry_tf: str, timeframe_map: Mapping[str, tuple[str, str]] | None = None
) -> tuple[str, str]:
    """Return ``(meso_tf, macro_tf)`` for ``entry_tf``.

    ``timeframe_map`` entries override :data:`DEFAULT_TIMEFRAME_MAP`; timeframes missing from
    both are derived so that each layer is roughly 3x-6x the previous one. The result always
    satisfies ``entry < meso < macro``.
    """
    entry = normalize_timeframe(entry_tf)
    mapping = {**DEFAULT_TIMEFRAME_MAP}
    for key, value in (timeframe_map or {}).items():
        mapping[normalize_timeframe(key)] = (value[0], value[1])
    if entry in mapping:
        meso, macro = (normalize_timeframe(item) for item in mapping[entry])
    else:
        meso = _derive_above(entry)
        macro = _derive_above(meso)
    if not LADDER_MINUTES[entry] < LADDER_MINUTES[meso] < LADDER_MINUTES[macro]:
        raise ValueError(
            f"Invalid timeframe layers {entry} / {meso} / {macro}: they must be strictly increasing"
        )
    return meso, macro
