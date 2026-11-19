"""Volatility-position analysis used to approve automatic long and short entries."""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta
from typing import TypedDict

import pandas as pd


class PermissionZone(TypedDict):
    side: str
    startTime: str
    endTime: str


class VolatilitySideAnalysis(TypedDict):
    approvedSide: str | None
    lowerTimeframe: str
    higherTimeframe: str
    lowerPositionPercent: float | None
    higherPositionPercent: float | None
    lowerIsNeutral: bool
    higherIsNeutral: bool
    longLowPercent: float
    longHighPercent: float
    shortLowPercent: float
    shortHighPercent: float
    lowerPermissionZones: list[PermissionZone]
    higherPermissionZones: list[PermissionZone]
    lowerNeutralZones: list[PermissionZone]
    higherNeutralZones: list[PermissionZone]
    neutralZones: list[PermissionZone]
    # Compatibility aliases for clients that have not yet moved to generic names.
    dailyPositionPercent: float | None
    dailyIsNeutral: bool
    hourlyPositionPercent: float | None
    dailyPermissionZones: list[PermissionZone]
    dailyNeutralZones: list[PermissionZone]
    hourlyPermissionZones: list[PermissionZone]
    permissionZones: list[PermissionZone]


TIMEFRAME_PAIRS: dict[str, tuple[str, str]] = {
    "M5_M15": ("M5", "M15"),
    "M15_M30": ("M15", "M30"),
    "M30_H1": ("M30", "H1"),
}
TIMEFRAME_MINUTES = {"M5": 5, "M15": 15, "M30": 30, "H1": 60}
EMA_PERIOD = 7
POSITION_LOOKBACK = 7


def validate_volatility_threshold(value: object, name: str) -> float:
    if isinstance(value, bool):
        raise ValueError(f"{name} must be a number from 0 to 100")
    try:
        threshold = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be a number from 0 to 100") from exc
    if not math.isfinite(threshold) or not 0 <= threshold <= 100:
        raise ValueError(f"{name} must be a number from 0 to 100")
    return threshold


def validate_timeframe_pair(value: object) -> tuple[str, str]:
    if not isinstance(value, str) or value not in TIMEFRAME_PAIRS:
        raise ValueError("Auto side timeframe pair must be M5_M15, M15_M30, or M30_H1")
    return TIMEFRAME_PAIRS[value]


def validate_position_ranges(
    long_low: object,
    long_high: object,
    short_low: object,
    short_high: object,
) -> dict[str, float]:
    ranges = {
        "longLowPercent": validate_volatility_threshold(long_low, "LONG lower range"),
        "longHighPercent": validate_volatility_threshold(long_high, "LONG upper range"),
        "shortLowPercent": validate_volatility_threshold(short_low, "SHORT lower range"),
        "shortHighPercent": validate_volatility_threshold(short_high, "SHORT upper range"),
    }
    if ranges["longLowPercent"] >= ranges["longHighPercent"]:
        raise ValueError("LONG range lower bound must be below its upper bound")
    if ranges["shortLowPercent"] >= ranges["shortHighPercent"]:
        raise ValueError("SHORT range lower bound must be below its upper bound")
    return ranges


def _ema_last(values: list[float], period: int) -> float | None:
    if len(values) < period or any(not math.isfinite(value) for value in values):
        return None
    ema = sum(values[:period]) / period
    multiplier = 2 / (period + 1)
    for value in values[period:]:
        ema += (value - ema) * multiplier
    return ema


def _position_percent(price: float, low: float, high: float) -> float | None:
    if not all(math.isfinite(value) for value in (price, low, high)) or low <= 0 or high <= low:
        return None
    return min(100.0, max(0.0, (price - low) / (high - low) * 100))


def _condition_sides(
    position: float | None,
    ranges: dict[str, float],
) -> tuple[str, ...]:
    if position is None:
        return ()
    sides = []
    if position < ranges["longLowPercent"] or position > ranges["longHighPercent"]:
        sides.append("LONG")
    if ranges["shortLowPercent"] < position < ranges["shortHighPercent"]:
        sides.append("SHORT")
    return tuple(sides)


def _unique_side(position: float | None, ranges: dict[str, float]) -> str | None:
    sides = _condition_sides(position, ranges)
    return sides[0] if len(sides) == 1 else None


def _is_neutral(position: float | None, ranges: dict[str, float]) -> bool:
    return len(_condition_sides(position, ranges)) != 1


def _approved_side(
    lower_position: float | None,
    higher_position: float | None,
    ranges: dict[str, float],
) -> str | None:
    lower_side = _unique_side(lower_position, ranges)
    higher_side = _unique_side(higher_position, ranges)
    return lower_side if lower_side is not None and lower_side == higher_side else None


def _zones_for_sides(
    condition_positions: list[tuple[pd.Timestamp, tuple[str, ...]]],
    end_time: pd.Timestamp,
    sides: tuple[str, ...] = ("LONG", "SHORT"),
) -> list[PermissionZone]:
    zones: list[PermissionZone] = []
    for side in sides:
        active_start: pd.Timestamp | None = None
        for timestamp, active_sides in condition_positions:
            if side in active_sides:
                if active_start is None:
                    active_start = timestamp
            elif active_start is not None:
                zones.append(
                    {
                        "side": side,
                        "startTime": active_start.isoformat(),
                        "endTime": timestamp.isoformat(),
                    }
                )
                active_start = None
        if active_start is not None:
            zones.append(
                {
                    "side": side,
                    "startTime": active_start.isoformat(),
                    "endTime": end_time.isoformat(),
                }
            )
    return sorted(zones, key=lambda zone: (zone["startTime"], zone["side"]))


def _ema_position(
    price: float,
    highs: list[float],
    lows: list[float],
) -> float | None:
    if len(highs) < POSITION_LOOKBACK or len(lows) < POSITION_LOOKBACK:
        return None
    ema_high = _ema_last(highs[-POSITION_LOOKBACK:], EMA_PERIOD)
    ema_low = _ema_last(lows[-POSITION_LOOKBACK:], EMA_PERIOD)
    if ema_high is None or ema_low is None:
        return None
    return _position_percent(price, ema_low, ema_high)


def _position_from_candles(candles: pd.DataFrame, price: float) -> float | None:
    if candles.empty:
        return None
    recent = candles.sort_values("date").tail(POSITION_LOOKBACK)
    highs = pd.to_numeric(recent["high"], errors="coerce").tolist()
    lows = pd.to_numeric(recent["low"], errors="coerce").tolist()
    if any(pd.isna(value) for value in (*highs, *lows)):
        raise ValueError("Position candles contain invalid high or low prices")
    return _ema_position(
        price,
        [float(value) for value in highs],
        [float(value) for value in lows],
    )


def _historical_permission_zones(
    lower_candles: pd.DataFrame,
    higher_candles: pd.DataFrame,
    lower_timeframe: str,
    higher_timeframe: str,
    ranges: dict[str, float],
) -> dict[str, list[PermissionZone]]:
    empty = {
        "lower": [],
        "higher": [],
        "lowerNeutral": [],
        "higherNeutral": [],
        "approved": [],
    }
    if lower_candles.empty or higher_candles.empty:
        return empty

    lower = lower_candles.sort_values("date").reset_index(drop=True)
    higher = higher_candles.sort_values("date").reset_index(drop=True)
    lower_dates = pd.to_datetime(lower["date"], utc=True)
    higher_dates = pd.to_datetime(higher["date"], utc=True)
    lower_highs = pd.to_numeric(lower["high"], errors="coerce")
    lower_lows = pd.to_numeric(lower["low"], errors="coerce")
    lower_closes = pd.to_numeric(lower["close"], errors="coerce")
    higher_highs = pd.to_numeric(higher["high"], errors="coerce")
    higher_lows = pd.to_numeric(higher["low"], errors="coerce")
    if any(
        series.isna().any()
        for series in (lower_highs, lower_lows, lower_closes, higher_highs, higher_lows)
    ):
        raise ValueError("Position candles contain invalid prices")

    lower_duration = pd.Timedelta(minutes=TIMEFRAME_MINUTES[lower_timeframe])
    higher_duration = pd.Timedelta(minutes=TIMEFRAME_MINUTES[higher_timeframe])
    lower_close_times = lower_dates + lower_duration
    higher_close_times = higher_dates + higher_duration
    lower_positions: list[tuple[pd.Timestamp, tuple[str, ...]]] = []
    higher_positions: list[tuple[pd.Timestamp, tuple[str, ...]]] = []
    lower_neutral: list[tuple[pd.Timestamp, tuple[str, ...]]] = []
    higher_neutral: list[tuple[pd.Timestamp, tuple[str, ...]]] = []
    approvals: list[tuple[pd.Timestamp, tuple[str, ...]]] = []

    for index, close_time in enumerate(lower_close_times):
        lower_start = index + 1 - POSITION_LOOKBACK
        higher_end = int((higher_close_times <= close_time).sum())
        higher_start = higher_end - POSITION_LOOKBACK
        if lower_start < 0 or higher_start < 0:
            continue
        price = float(lower_closes.iloc[index])
        lower_position = _ema_position(
            price,
            [float(value) for value in lower_highs.iloc[lower_start : index + 1]],
            [float(value) for value in lower_lows.iloc[lower_start : index + 1]],
        )
        higher_position = _ema_position(
            price,
            [float(value) for value in higher_highs.iloc[higher_start:higher_end]],
            [float(value) for value in higher_lows.iloc[higher_start:higher_end]],
        )
        if lower_position is None or higher_position is None:
            continue
        lower_side = _unique_side(lower_position, ranges)
        higher_side = _unique_side(higher_position, ranges)
        lower_positions.append((close_time, (lower_side,) if lower_side else ()))
        higher_positions.append((close_time, (higher_side,) if higher_side else ()))
        lower_neutral.append(
            (
                close_time,
                ("NEUTRAL",) if _is_neutral(lower_position, ranges) else (),
            )
        )
        higher_neutral.append(
            (
                close_time,
                ("NEUTRAL",) if _is_neutral(higher_position, ranges) else (),
            )
        )
        approved_side = lower_side if lower_side == higher_side else None
        approvals.append((close_time, (approved_side,) if approved_side else ()))

    end_time = lower_close_times.iloc[-1]
    return {
        "lower": _zones_for_sides(lower_positions, end_time),
        "higher": _zones_for_sides(higher_positions, end_time),
        "lowerNeutral": _zones_for_sides(lower_neutral, end_time, ("NEUTRAL",)),
        "higherNeutral": _zones_for_sides(higher_neutral, end_time, ("NEUTRAL",)),
        "approved": _zones_for_sides(approvals, end_time),
    }


def _extend_live_zones(
    zones: list[PermissionZone],
    active_sides: tuple[str, ...],
    start_time: pd.Timestamp,
    end_time: pd.Timestamp,
) -> None:
    start_iso = start_time.isoformat()
    end_iso = end_time.isoformat()
    for side in active_sides:
        last_zone = next(
            (zone for zone in reversed(zones) if zone["side"] == side),
            None,
        )
        if last_zone is not None and last_zone["endTime"] == start_iso:
            last_zone["endTime"] = end_iso
        else:
            zones.append(
                {
                    "side": side,
                    "startTime": start_iso,
                    "endTime": end_iso,
                }
            )


def analyze_volatility_side(
    lower_candles: pd.DataFrame,
    higher_candles: pd.DataFrame,
    latest_price: float,
    timeframe_pair: object = "M5_M15",
    long_low_percent: object = 5,
    long_high_percent: object = 70,
    short_low_percent: object = 10,
    short_high_percent: object = 55,
) -> VolatilitySideAnalysis:
    if not isinstance(timeframe_pair, str):
        raise ValueError("Auto side timeframe pair must be a supported string")
    lower_timeframe, higher_timeframe = validate_timeframe_pair(timeframe_pair)
    ranges = validate_position_ranges(
        long_low_percent,
        long_high_percent,
        short_low_percent,
        short_high_percent,
    )
    if not math.isfinite(latest_price) or latest_price <= 0:
        raise ValueError("Live market price must be a positive finite number")

    lower_position = _position_from_candles(lower_candles, latest_price)
    higher_position = _position_from_candles(higher_candles, latest_price)
    lower_neutral = _is_neutral(lower_position, ranges)
    higher_neutral = _is_neutral(higher_position, ranges)
    approved_side = _approved_side(lower_position, higher_position, ranges)
    historical_zones = _historical_permission_zones(
        lower_candles,
        higher_candles,
        lower_timeframe,
        higher_timeframe,
        ranges,
    )
    if not lower_candles.empty:
        latest_lower = pd.to_datetime(
            lower_candles.sort_values("date")["date"].iloc[-1],
            utc=True,
        )
        lower_duration = pd.Timedelta(minutes=TIMEFRAME_MINUTES[lower_timeframe])
        live_start = latest_lower + lower_duration
        live_end = max(
            live_start,
            pd.Timestamp(datetime.now(UTC) + timedelta(minutes=TIMEFRAME_MINUTES[lower_timeframe])),
        )
        _extend_live_zones(
            historical_zones["lower"],
            (_unique_side(lower_position, ranges),) if _unique_side(lower_position, ranges) else (),
            live_start,
            live_end,
        )
        higher_side = _unique_side(higher_position, ranges)
        _extend_live_zones(
            historical_zones["higher"],
            (higher_side,) if higher_side else (),
            live_start,
            live_end,
        )
        _extend_live_zones(
            historical_zones["lowerNeutral"],
            ("NEUTRAL",) if lower_neutral else (),
            live_start,
            live_end,
        )
        _extend_live_zones(
            historical_zones["higherNeutral"],
            ("NEUTRAL",) if higher_neutral else (),
            live_start,
            live_end,
        )
        _extend_live_zones(
            historical_zones["approved"],
            (approved_side,) if approved_side is not None else (),
            live_start,
            live_end,
        )
    return {
        "approvedSide": approved_side,
        "lowerTimeframe": lower_timeframe,
        "higherTimeframe": higher_timeframe,
        "lowerPositionPercent": lower_position,
        "higherPositionPercent": higher_position,
        "lowerIsNeutral": lower_neutral,
        "higherIsNeutral": higher_neutral,
        **ranges,
        "lowerPermissionZones": historical_zones["lower"],
        "higherPermissionZones": historical_zones["higher"],
        "lowerNeutralZones": historical_zones["lowerNeutral"],
        "higherNeutralZones": historical_zones["higherNeutral"],
        "neutralZones": historical_zones["higherNeutral"],
        "dailyPositionPercent": higher_position,
        "dailyIsNeutral": higher_neutral,
        "hourlyPositionPercent": lower_position,
        "dailyPermissionZones": historical_zones["higher"],
        "dailyNeutralZones": historical_zones["higherNeutral"],
        "hourlyPermissionZones": historical_zones["lower"],
        "permissionZones": historical_zones["approved"],
    }
