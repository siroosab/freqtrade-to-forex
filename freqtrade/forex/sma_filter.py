"""Higher-timeframe SMA direction filter for automatic entries."""

from __future__ import annotations

import math
from bisect import bisect_right
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import TypedDict

import pandas as pd

from freqtrade.timeframe import timeframe_to_seconds


FILTER_TIMEFRAMES = {
    "H1": 60 * 60,
    "H4": 4 * 60 * 60,
    "D": 24 * 60 * 60,
}
DEFAULT_FILTER_TIMEFRAME = "H1"
DEFAULT_SMA_PERIOD = 9
MAX_SMA_PERIOD = 500


class SmaFilterPoint(TypedDict):
    time: str
    endTime: str
    sma: float | None
    primarySmaLow: float | None
    primarySmaHigh: float | None
    side: str


class SmaFilterZone(TypedDict):
    side: str
    startTime: str
    endTime: str


class SmaFilterAnalysis(TypedDict):
    filterTimeframe: str
    smaPeriod: int
    currentSma: float | None
    currentPrimarySmaLow: float | None
    currentPrimarySmaHigh: float | None
    currentSide: str
    points: list[SmaFilterPoint]
    zones: list[SmaFilterZone]


def validate_filter_timeframe(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("SMA filter timeframe must be H1, H4, or D")
    normalized = value.strip().upper()
    aliases = {"1H": "H1", "4H": "H4", "1D": "D", "D1": "D"}
    normalized = aliases.get(normalized, normalized)
    if normalized not in FILTER_TIMEFRAMES:
        raise ValueError("SMA filter timeframe must be H1, H4, or D")
    return normalized


def validate_sma_period(value: object) -> int:
    if isinstance(value, bool):
        raise ValueError(f"SMA period must be an integer from 1 to {MAX_SMA_PERIOD}")
    try:
        period = int(value)  # type: ignore[arg-type]
        numeric_value = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(
            f"SMA period must be an integer from 1 to {MAX_SMA_PERIOD}"
        ) from exc
    if (
        not math.isfinite(numeric_value)
        or numeric_value != period
        or not 1 <= period <= MAX_SMA_PERIOD
    ):
        raise ValueError(f"SMA period must be an integer from 1 to {MAX_SMA_PERIOD}")
    return period


def _timeframe_duration(timeframe: str) -> int:
    try:
        return int(timeframe_to_seconds(timeframe))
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


def _completed_sma_series(
    candles: pd.DataFrame,
    value_column: str,
    period: int,
    timeframe_seconds: int,
) -> tuple[list[datetime], list[float]]:
    if candles.empty:
        return [], []
    candle_times = [_utc_datetime(value) for value in candles["date"]]
    try:
        values = [
            float(value)
            for value in pd.to_numeric(candles[value_column], errors="coerce").tolist()
        ]
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"SMA candles contain invalid {value_column} prices") from exc
    if any(not math.isfinite(value) for value in values):
        raise ValueError(f"SMA candles contain invalid {value_column} prices")

    sma_values: list[float] = []
    rolling_sum = 0.0
    for index, value in enumerate(values):
        rolling_sum += value
        if index >= period:
            rolling_sum -= values[index - period]
        sma_values.append(
            rolling_sum / period if index >= period - 1 else math.nan
        )
    candle_ends = [
        timestamp + timedelta(seconds=timeframe_seconds)
        for timestamp in candle_times
    ]
    return candle_ends, sma_values


def _classify_sma(
    sma: float,
    primary_sma_low: float,
    primary_sma_high: float,
) -> tuple[str, float | None, float | None, float | None]:
    displayed_sma = sma if math.isfinite(sma) else None
    displayed_primary_sma_low = (
        primary_sma_low if math.isfinite(primary_sma_low) else None
    )
    displayed_primary_sma_high = (
        primary_sma_high if math.isfinite(primary_sma_high) else None
    )
    if not all(
        math.isfinite(value)
        for value in (sma, primary_sma_low, primary_sma_high)
    ):
        return (
            "NEUTRAL",
            displayed_sma,
            displayed_primary_sma_low,
            displayed_primary_sma_high,
        )
    if sma < primary_sma_low:
        side = "LONG"
    elif sma > primary_sma_high:
        side = "SHORT"
    else:
        side = "NEUTRAL"
    return (
        side,
        displayed_sma,
        displayed_primary_sma_low,
        displayed_primary_sma_high,
    )


def _sma_zones(points: list[SmaFilterPoint]) -> list[SmaFilterZone]:
    zones: list[SmaFilterZone] = []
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


def analyze_sma_filter(
    primary_candles: pd.DataFrame,
    filter_candles: pd.DataFrame,
    primary_timeframe: str,
    filter_timeframe: object = DEFAULT_FILTER_TIMEFRAME,
    sma_period: object = DEFAULT_SMA_PERIOD,
) -> SmaFilterAnalysis:
    """Compare the HTF close SMA with same-period primary low/high SMAs."""
    normalized_filter_timeframe = validate_filter_timeframe(filter_timeframe)
    period = validate_sma_period(sma_period)
    primary_seconds = _timeframe_duration(primary_timeframe)
    filter_seconds = FILTER_TIMEFRAMES[normalized_filter_timeframe]
    required_columns = {"date", "high", "low"}
    if not required_columns.issubset(primary_candles.columns):
        raise ValueError("Primary candles must include date, high, and low")
    if not {"date", "close"}.issubset(filter_candles.columns):
        raise ValueError("Higher-timeframe SMA candles must include date and close")

    primary = primary_candles.copy()
    higher = filter_candles.copy()
    if "complete" in primary:
        primary = primary[primary["complete"] != False]  # noqa: E712
    if "complete" in higher:
        higher = higher[higher["complete"] != False]  # noqa: E712
    primary = primary.sort_values("date").reset_index(drop=True)
    higher = higher.sort_values("date").reset_index(drop=True)

    high_ends, sma_values = _completed_sma_series(
        higher,
        "close",
        period,
        filter_seconds,
    )
    _, primary_sma_low_values = _completed_sma_series(
        primary,
        "low",
        period,
        primary_seconds,
    )
    _, primary_sma_high_values = _completed_sma_series(
        primary,
        "high",
        period,
        primary_seconds,
    )

    points: list[SmaFilterPoint] = []
    for index, row in enumerate(primary.itertuples(index=False)):
        start_time = _utc_datetime(row.date)
        candle_high = float(row.high)
        candle_low = float(row.low)
        if not math.isfinite(candle_high) or not math.isfinite(candle_low):
            raise ValueError("Primary candles contain invalid high or low prices")
        end_time = start_time + timedelta(seconds=primary_seconds)
        higher_index = bisect_right(high_ends, end_time) - 1
        sma = sma_values[higher_index] if higher_index >= 0 else math.nan
        primary_sma_low = primary_sma_low_values[index]
        primary_sma_high = primary_sma_high_values[index]
        side, displayed_sma, displayed_primary_sma_low, displayed_primary_sma_high = (
            _classify_sma(sma, primary_sma_low, primary_sma_high)
        )
        points.append({
            "time": _isoformat(start_time),
            "endTime": _isoformat(end_time),
            "sma": displayed_sma,
            "primarySmaLow": displayed_primary_sma_low,
            "primarySmaHigh": displayed_primary_sma_high,
            "side": side,
        })

    zones = _sma_zones(points)
    latest = points[-1] if points else None
    return {
        "filterTimeframe": normalized_filter_timeframe,
        "smaPeriod": period,
        "currentSma": latest["sma"] if latest else None,
        "currentPrimarySmaLow": latest["primarySmaLow"] if latest else None,
        "currentPrimarySmaHigh": latest["primarySmaHigh"] if latest else None,
        "currentSide": latest["side"] if latest else "NEUTRAL",
        "points": points,
        "zones": zones,
    }


def required_filter_candle_count(
    primary_timeframe: str,
    filter_timeframe: object,
    sma_period: object,
    primary_count: int,
) -> int:
    normalized_filter_timeframe = validate_filter_timeframe(filter_timeframe)
    period = validate_sma_period(sma_period)
    primary_seconds = _timeframe_duration(primary_timeframe)
    filter_seconds = FILTER_TIMEFRAMES[normalized_filter_timeframe]
    coverage = math.ceil(primary_seconds * max(primary_count, 1) / filter_seconds)
    return period + coverage + 2


def sma_filter_settings(config: Mapping[str, object]) -> tuple[str, int]:
    return (
        validate_filter_timeframe(
            config.get("smaFilterTimeframe", DEFAULT_FILTER_TIMEFRAME)
        ),
        validate_sma_period(config.get("smaFilterPeriod", DEFAULT_SMA_PERIOD)),
    )
