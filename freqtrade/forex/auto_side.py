"""Volatility-position analysis used to approve automatic long and short entries."""

from __future__ import annotations

import math
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import TypedDict

import pandas as pd


class PermissionZone(TypedDict):
    side: str
    startTime: str
    endTime: str


class VolatilitySideAnalysis(TypedDict):
    approvedSide: str | None
    approvedSides: list[str]
    lowerTimeframe: str
    higherTimeframe: str
    lowerPositionPercent: float | None
    higherPositionPercent: float | None
    lowerIsNeutral: bool
    higherIsNeutral: bool
    lowerIsAmbiguous: bool
    higherIsAmbiguous: bool
    lowerMinPercent: float
    lowerMaxPercent: float
    higherMinPercent: float
    higherMaxPercent: float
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
    "M15_H1": ("M15", "H1"),
    "M30_H4": ("M30", "H4"),
    "H1_H8": ("H1", "H8"),
    "H4_H12": ("H4", "H12"),
}
LEGACY_TIMEFRAME_PAIR_ALIASES = {
    "M5_M15": "M15_H1",
    "M15_M30": "M15_H1",
    "M30_H1": "M15_H1",
    "M15_H4": "M30_H4",
    "M15_H8": "H1_H8",
    "M15_H12": "H4_H12",
}
TIMEFRAME_MINUTES = {
    "M15": 15,
    "M30": 30,
    "H1": 60,
    "H4": 240,
    "H8": 480,
    "H12": 720,
}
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
    if not isinstance(value, str):
        raise ValueError(
            "Auto side timeframe pair must be M15_H1, M30_H4, H1_H8, or H4_H12"
        )
    canonical_pair = LEGACY_TIMEFRAME_PAIR_ALIASES.get(value, value)
    if canonical_pair not in TIMEFRAME_PAIRS:
        raise ValueError(
            "Auto side timeframe pair must be M15_H1, M30_H4, H1_H8, or H4_H12"
        )
    return TIMEFRAME_PAIRS[canonical_pair]


def validate_position_ranges(
    lower_min: object,
    lower_max: object,
    higher_min: object,
    higher_max: object,
) -> dict[str, float]:
    ranges = {
        "lowerMinPercent": validate_volatility_threshold(lower_min, "Lower timeframe minimum"),
        "lowerMaxPercent": validate_volatility_threshold(lower_max, "Lower timeframe maximum"),
        "higherMinPercent": validate_volatility_threshold(higher_min, "Higher timeframe minimum"),
        "higherMaxPercent": validate_volatility_threshold(higher_max, "Higher timeframe maximum"),
    }
    if ranges["lowerMinPercent"] >= ranges["lowerMaxPercent"]:
        raise ValueError("Lower timeframe minimum must be below its maximum")
    if ranges["higherMinPercent"] >= ranges["higherMaxPercent"]:
        raise ValueError("Higher timeframe minimum must be below its maximum")
    return ranges


def position_ranges_from_config(config: Mapping[str, object]) -> dict[str, float]:
    legacy_minimum = config.get("autoSideShortLowPercent", 30)
    legacy_maximum = config.get("autoSideShortHighPercent", 80)
    return validate_position_ranges(
        config.get("autoSideLowerMinPercent", legacy_minimum),
        config.get("autoSideLowerMaxPercent", legacy_maximum),
        config.get("autoSideHigherMinPercent", legacy_minimum),
        config.get("autoSideHigherMaxPercent", legacy_maximum),
    )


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


def _matching_sides(
    position: float | None,
    minimum: float,
    maximum: float,
) -> tuple[str, ...]:
    if position is None:
        return ()
    long = 100 - maximum < position < 100 - minimum
    short = minimum < position < maximum
    return tuple(side for side, matches in (("LONG", long), ("SHORT", short)) if matches)


def _condition_sides(
    position: float | None,
    minimum: float,
    maximum: float,
) -> tuple[str, ...]:
    matches = _matching_sides(position, minimum, maximum)
    return matches if len(matches) == 1 else ()


def _is_neutral(position: float | None, minimum: float, maximum: float) -> bool:
    return not _matching_sides(position, minimum, maximum)


def _is_ambiguous(position: float | None, minimum: float, maximum: float) -> bool:
    return len(_matching_sides(position, minimum, maximum)) > 1


def _approved_sides(
    lower_position: float | None,
    higher_position: float | None,
    ranges: dict[str, float],
) -> list[str]:
    lower_sides = _condition_sides(
        lower_position,
        ranges["lowerMinPercent"],
        ranges["lowerMaxPercent"],
    )
    higher_sides = _condition_sides(
        higher_position,
        ranges["higherMinPercent"],
        ranges["higherMaxPercent"],
    )
    return [side for side in ("LONG", "SHORT") if side in lower_sides and side in higher_sides]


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
        lower_sides = _condition_sides(
            lower_position,
            ranges["lowerMinPercent"],
            ranges["lowerMaxPercent"],
        )
        higher_sides = _condition_sides(
            higher_position,
            ranges["higherMinPercent"],
            ranges["higherMaxPercent"],
        )
        lower_positions.append((close_time, lower_sides))
        higher_positions.append((close_time, higher_sides))
        lower_neutral.append(
            (
                close_time,
                ("NEUTRAL",)
                if _is_neutral(
                    lower_position,
                    ranges["lowerMinPercent"],
                    ranges["lowerMaxPercent"],
                )
                else (),
            )
        )
        higher_neutral.append(
            (
                close_time,
                ("NEUTRAL",)
                if _is_neutral(
                    higher_position,
                    ranges["higherMinPercent"],
                    ranges["higherMaxPercent"],
                )
                else (),
            )
        )
        approved_sides = tuple(side for side in lower_sides if side in higher_sides)
        approvals.append((close_time, approved_sides))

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
    timeframe_pair: object = "M15_H1",
    lower_min_percent: object = 30,
    lower_max_percent: object = 80,
    higher_min_percent: object = 30,
    higher_max_percent: object = 80,
) -> VolatilitySideAnalysis:
    if not isinstance(timeframe_pair, str):
        raise ValueError("Auto side timeframe pair must be a supported string")
    lower_timeframe, higher_timeframe = validate_timeframe_pair(timeframe_pair)
    ranges = validate_position_ranges(
        lower_min_percent,
        lower_max_percent,
        higher_min_percent,
        higher_max_percent,
    )
    if not math.isfinite(latest_price) or latest_price <= 0:
        raise ValueError("Live market price must be a positive finite number")

    lower_position = _position_from_candles(lower_candles, latest_price)
    higher_position = _position_from_candles(higher_candles, latest_price)
    lower_neutral = _is_neutral(
        lower_position,
        ranges["lowerMinPercent"],
        ranges["lowerMaxPercent"],
    )
    higher_neutral = _is_neutral(
        higher_position,
        ranges["higherMinPercent"],
        ranges["higherMaxPercent"],
    )
    lower_ambiguous = _is_ambiguous(
        lower_position,
        ranges["lowerMinPercent"],
        ranges["lowerMaxPercent"],
    )
    higher_ambiguous = _is_ambiguous(
        higher_position,
        ranges["higherMinPercent"],
        ranges["higherMaxPercent"],
    )
    approved_sides = _approved_sides(lower_position, higher_position, ranges)
    approved_side = approved_sides[0] if len(approved_sides) == 1 else None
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
        lower_sides = _condition_sides(
            lower_position,
            ranges["lowerMinPercent"],
            ranges["lowerMaxPercent"],
        )
        _extend_live_zones(
            historical_zones["lower"],
            lower_sides,
            live_start,
            live_end,
        )
        higher_sides = _condition_sides(
            higher_position,
            ranges["higherMinPercent"],
            ranges["higherMaxPercent"],
        )
        _extend_live_zones(
            historical_zones["higher"],
            higher_sides,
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
            tuple(approved_sides),
            live_start,
            live_end,
        )
    return {
        "approvedSide": approved_side,
        "approvedSides": approved_sides,
        "lowerTimeframe": lower_timeframe,
        "higherTimeframe": higher_timeframe,
        "lowerPositionPercent": lower_position,
        "higherPositionPercent": higher_position,
        "lowerIsNeutral": lower_neutral,
        "higherIsNeutral": higher_neutral,
        "lowerIsAmbiguous": lower_ambiguous,
        "higherIsAmbiguous": higher_ambiguous,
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
