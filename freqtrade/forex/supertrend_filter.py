"""Higher-timeframe Supertrend direction filter for automatic entries."""

from __future__ import annotations

import math
from bisect import bisect_right
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import TypedDict

import pandas as pd

from freqtrade.forex.features import add_supertrend
from freqtrade.forex.strategy_execution import freqtrade_timeframe
from freqtrade.timeframe import timeframe_to_seconds


SUPERTREND_TIMEFRAMES = {
    "M5": "5m",
    "M15": "15m",
    "M30": "30m",
    "H1": "1h",
    "H4": "4h",
    "H12": "12h",
    "D": "1d",
    "W": "1w",
    "M": "1M",
}
DEFAULT_SUPERTREND_TIMEFRAME = "H1"
SUPERTREND_ATR_PERIOD = 10
SUPERTREND_MULTIPLIER = 3.0
SUPERTREND_MINIMUM_HISTORY_CANDLES = 200
SUPERTREND_INCOMPLETE_CANDLE_BUFFER = 1


class SupertrendPoint(TypedDict):
    time: str
    endTime: str
    supertrend: float | None
    side: str


class SupertrendZone(TypedDict):
    side: str
    startTime: str
    endTime: str


class SupertrendAnalysis(TypedDict):
    supertrendTimeframe: str
    atrPeriod: int
    multiplier: float
    currentSupertrend: float | None
    currentSide: str
    points: list[SupertrendPoint]
    zones: list[SupertrendZone]


def validate_supertrend_timeframe(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError(
            "Supertrend timeframe must be 5m, 15m, 30m, 1h, 4h, 12h, 1d, 1w, or 1M"
        )
    normalized = value.strip().upper()
    aliases = {
        "5": "M5",
        "5M": "M5",
        "15": "M15",
        "15M": "M15",
        "30": "M30",
        "30M": "M30",
        "1H": "H1",
        "4H": "H4",
        "12H": "H12",
        "1D": "D",
        "D1": "D",
        "1W": "W",
        "W1": "W",
        "1M": "M",
        "1MO": "M",
        "MN1": "M",
    }
    normalized = aliases.get(normalized, normalized)
    if normalized not in SUPERTREND_TIMEFRAMES:
        raise ValueError(
            "Supertrend timeframe must be 5m, 15m, 30m, 1h, 4h, 12h, 1d, 1w, or 1M"
        )
    return normalized


def _timeframe_duration(timeframe: str) -> int:
    try:
        return int(timeframe_to_seconds(freqtrade_timeframe(timeframe)))
    except (KeyError, ValueError, TypeError) as exc:
        raise ValueError(f"Unsupported primary timeframe: {timeframe}") from exc


def _utc_datetime(value: object) -> datetime:
    timestamp = pd.Timestamp(value)
    if timestamp.tzinfo is None:
        timestamp = timestamp.tz_localize(UTC)
    else:
        timestamp = timestamp.tz_convert(UTC)
    return timestamp.to_pydatetime()


def _isoformat(value: datetime) -> str:
    return value.isoformat().replace("+00:00", "Z")


def _candle_end(timestamp: datetime, timeframe: str) -> datetime:
    if timeframe == "M":
        return (pd.Timestamp(timestamp) + pd.DateOffset(months=1)).to_pydatetime()
    return timestamp + timedelta(seconds=_timeframe_duration(timeframe))


def candle_end_time(timestamp: object, timeframe: object) -> datetime:
    selected_timeframe = validate_supertrend_timeframe(timeframe)
    return _candle_end(_utc_datetime(timestamp), selected_timeframe)


def _supertrend_zones(points: list[SupertrendPoint]) -> list[SupertrendZone]:
    zones: list[SupertrendZone] = []
    for point in points:
        if zones and zones[-1]["side"] == point["side"]:
            zones[-1]["endTime"] = point["endTime"]
        else:
            zones.append({
                "side": point["side"],
                "startTime": point["time"],
                "endTime": point["endTime"],
            })
    return zones


def analyze_supertrend_filter(
    primary_candles: pd.DataFrame,
    filter_candles: pd.DataFrame,
    primary_timeframe: str,
    supertrend_timeframe: object = DEFAULT_SUPERTREND_TIMEFRAME,
) -> SupertrendAnalysis:
    """Align the latest completed Supertrend direction to each primary candle."""
    selected_timeframe = validate_supertrend_timeframe(supertrend_timeframe)
    normalized_primary_timeframe = freqtrade_timeframe(primary_timeframe)
    required = {"date", "high", "low"}
    if not required.issubset(primary_candles.columns):
        raise ValueError("Primary candles must include date, high, and low")
    if not {"date", "high", "low", "close"}.issubset(filter_candles.columns):
        raise ValueError("Supertrend candles must include date, high, low, and close")

    primary = primary_candles.copy()
    higher = filter_candles.copy()
    if "complete" in primary:
        primary = primary[primary["complete"] != False]  # noqa: E712
    if "complete" in higher:
        higher = higher[higher["complete"] != False]  # noqa: E712
    primary = primary.sort_values("date").reset_index(drop=True)
    higher = higher.sort_values("date").reset_index(drop=True)

    has_sufficient_history = len(higher) >= SUPERTREND_MINIMUM_HISTORY_CANDLES
    if has_sufficient_history:
        add_supertrend(higher, SUPERTREND_ATR_PERIOD, SUPERTREND_MULTIPLIER)
    higher_ends = [
        _candle_end(_utc_datetime(value), selected_timeframe)
        for value in higher["date"]
    ]
    values = (
        pd.to_numeric(higher["supertrend"], errors="coerce").tolist()
        if has_sufficient_history
        else [math.nan] * len(higher)
    )
    directions = (
        pd.to_numeric(higher["st_dir"], errors="coerce").tolist()
        if has_sufficient_history
        else [0] * len(higher)
    )

    points: list[SupertrendPoint] = []
    for row in primary.itertuples(index=False):
        start_time = _utc_datetime(row.date)
        end_time = _candle_end(start_time, normalized_primary_timeframe)
        filter_index = bisect_right(higher_ends, end_time) - 1
        line = float(values[filter_index]) if filter_index >= 0 else math.nan
        direction = int(directions[filter_index]) if filter_index >= 0 else 0
        side = "LONG" if direction > 0 else "SHORT" if direction < 0 else "NEUTRAL"
        points.append({
            "time": _isoformat(start_time),
            "endTime": _isoformat(end_time),
            "supertrend": line if math.isfinite(line) else None,
            "side": side if math.isfinite(line) else "NEUTRAL",
        })

    zones = _supertrend_zones(points)
    latest = points[-1] if points else None
    return {
        "supertrendTimeframe": selected_timeframe,
        "atrPeriod": SUPERTREND_ATR_PERIOD,
        "multiplier": SUPERTREND_MULTIPLIER,
        "currentSupertrend": latest["supertrend"] if latest else None,
        "currentSide": latest["side"] if latest else "NEUTRAL",
        "points": points,
        "zones": zones,
    }


def required_supertrend_candle_count(
    primary_timeframe: str,
    supertrend_timeframe: object,
    primary_count: int,
) -> int:
    selected_timeframe = validate_supertrend_timeframe(supertrend_timeframe)
    primary_seconds = _timeframe_duration(freqtrade_timeframe(primary_timeframe))
    filter_seconds = _timeframe_duration(SUPERTREND_TIMEFRAMES[selected_timeframe])
    coverage = math.ceil(primary_seconds * max(primary_count, 1) / filter_seconds)
    return max(
        SUPERTREND_MINIMUM_HISTORY_CANDLES + SUPERTREND_INCOMPLETE_CANDLE_BUFFER,
        SUPERTREND_ATR_PERIOD + coverage + 2,
    )


def supertrend_filter_settings(config: Mapping[str, object]) -> str:
    return validate_supertrend_timeframe(
        config.get("supertrendTimeframe", DEFAULT_SUPERTREND_TIMEFRAME)
    )


def supertrend_granularity(timeframe: object) -> str:
    return validate_supertrend_timeframe(timeframe)
