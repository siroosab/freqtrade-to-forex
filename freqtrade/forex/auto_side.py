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


class VolatilityPosition(TypedDict):
    time: str
    dailyPositionPercent: float | None
    hourlyPositionPercent: float | None
    dailyTrendState: str
    dailyTrendScore: float | None
    hourlyTrendState: str
    hourlyTrendScore: float | None


class HistoricalPermissionZones(TypedDict):
    daily: list[PermissionZone]
    dailyNeutral: list[PermissionZone]
    hourly: list[PermissionZone]
    approved: list[PermissionZone]
    positionHistory: list[VolatilityPosition]


class AutoSideThresholds(TypedDict):
    dailyLongMinPercent: float
    dailyLongMaxPercent: float
    dailyShortMinPercent: float
    dailyShortMaxPercent: float
    hourlyLongMinPercent: float
    hourlyLongMaxPercent: float
    hourlyShortMinPercent: float
    hourlyShortMaxPercent: float


class AutoSideThresholdSearchRange(TypedDict):
    minPercent: float
    maxPercent: float


class AutoSideThresholdSearchBounds(TypedDict):
      dailyLongMin: AutoSideThresholdSearchRange
      dailyLongMax: AutoSideThresholdSearchRange
      dailyShortMin: AutoSideThresholdSearchRange
      dailyShortMax: AutoSideThresholdSearchRange
      hourlyLongMin: AutoSideThresholdSearchRange
      hourlyLongMax: AutoSideThresholdSearchRange
      hourlyShortMin: AutoSideThresholdSearchRange
      hourlyShortMax: AutoSideThresholdSearchRange


class VolatilitySideAnalysis(TypedDict):
    approvedSide: str | None
    dailyTrendState: str
    dailyTrendScore: float | None
    dailyPositionPercent: float | None
    dailyIsNeutral: bool
    hourlyTrendState: str
    hourlyTrendScore: float | None
    hourlyPositionPercent: float | None
    hourlyIsNeutral: bool
    dailyThresholdPercent: float
    hourlyThresholdPercent: float
    dailyLongMinPercent: float
    dailyLongMaxPercent: float
    dailyShortMinPercent: float
    dailyShortMaxPercent: float
    hourlyLongMinPercent: float
    hourlyLongMaxPercent: float
    hourlyShortMinPercent: float
    hourlyShortMaxPercent: float
    dailyPermissionZones: list[PermissionZone]
    dailyNeutralZones: list[PermissionZone]
    hourlyPermissionZones: list[PermissionZone]
    permissionZones: list[PermissionZone]
    positionHistory: list[VolatilityPosition]

_TREND_EMA_PERIOD = 20
_TREND_SLOPE_LOOKBACK = 5
_TREND_ATR_PERIOD = 14
_TREND_SLOPE_THRESHOLD_ATR = 0.25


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


def resolve_auto_side_thresholds(config: Mapping[str, object]) -> AutoSideThresholds:
    daily_legacy = validate_volatility_threshold(
        config.get("autoSideDailyThresholdPercent", 0),
        "Daily threshold",
    )
    hourly_legacy = validate_volatility_threshold(
        config.get("autoSideHourlyThresholdPercent", 100),
        "Hourly threshold",
    )
    thresholds: AutoSideThresholds = {
        "dailyLongMinPercent": validate_volatility_threshold(
            config.get("autoSideDailyLongMinPercent", daily_legacy),
            "Daily LONG minimum",
        ),
        "dailyLongMaxPercent": validate_volatility_threshold(
            config.get("autoSideDailyLongMaxPercent", 100),
            "Daily LONG maximum",
        ),
        "dailyShortMinPercent": validate_volatility_threshold(
            config.get("autoSideDailyShortMinPercent", 0),
            "Daily SHORT minimum",
        ),
        "dailyShortMaxPercent": validate_volatility_threshold(
            config.get("autoSideDailyShortMaxPercent", 100 - daily_legacy),
            "Daily SHORT maximum",
        ),
        "hourlyLongMinPercent": validate_volatility_threshold(
            config.get("autoSideHourlyLongMinPercent", hourly_legacy),
            "Hourly LONG minimum",
        ),
        "hourlyLongMaxPercent": validate_volatility_threshold(
            config.get("autoSideHourlyLongMaxPercent", 100),
            "Hourly LONG maximum",
        ),
        "hourlyShortMinPercent": validate_volatility_threshold(
            config.get("autoSideHourlyShortMinPercent", 0),
            "Hourly SHORT minimum",
        ),
        "hourlyShortMaxPercent": validate_volatility_threshold(
            config.get("autoSideHourlyShortMaxPercent", 100 - hourly_legacy),
            "Hourly SHORT maximum",
        ),
    }
    for label, minimum, maximum in (
        ("Daily LONG", thresholds["dailyLongMinPercent"], thresholds["dailyLongMaxPercent"]),
        ("Daily SHORT", thresholds["dailyShortMinPercent"], thresholds["dailyShortMaxPercent"]),
        ("Hourly LONG", thresholds["hourlyLongMinPercent"], thresholds["hourlyLongMaxPercent"]),
        ("Hourly SHORT", thresholds["hourlyShortMinPercent"], thresholds["hourlyShortMaxPercent"]),
    ):
        if minimum > maximum:
            raise ValueError(f"{label} minimum must not exceed its maximum")
    return thresholds


def resolve_auto_side_threshold_search_bounds(
    config: Mapping[str, object],
) -> AutoSideThresholdSearchBounds:
    defaults = {
        "dailyLongMin": (0, 100),
        "dailyLongMax": (0, 100),
        "dailyShortMin": (0, 100),
        "dailyShortMax": (0, 100),
        "hourlyLongMin": (0, 100),
        "hourlyLongMax": (0, 100),
        "hourlyShortMin": (0, 100),
        "hourlyShortMax": (0, 100),
    }
    bounds: dict[str, AutoSideThresholdSearchRange] = {}
    for key, (default_min, default_max) in defaults.items():
        config_key = f"autoSide{key[0].upper()}{key[1:]}Range"
        min_percent = validate_volatility_threshold(
            config.get(f"{config_key}MinPercent", default_min),
            f"{key} search minimum",
        )
        max_percent = validate_volatility_threshold(
            config.get(f"{config_key}MaxPercent", default_max),
            f"{key} search maximum",
        )
        if min_percent > max_percent:
            raise ValueError(f"{key} search minimum must not exceed its maximum")
        bounds[key] = {
            "minPercent": min_percent,
            "maxPercent": max_percent,
        }
    return {
        "dailyLongMin": bounds["dailyLongMin"],
        "dailyLongMax": bounds["dailyLongMax"],
        "dailyShortMin": bounds["dailyShortMin"],
        "dailyShortMax": bounds["dailyShortMax"],
        "hourlyLongMin": bounds["hourlyLongMin"],
        "hourlyLongMax": bounds["hourlyLongMax"],
        "hourlyShortMin": bounds["hourlyShortMin"],
        "hourlyShortMax": bounds["hourlyShortMax"],
    }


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


def _trend_state(candles: pd.DataFrame) -> tuple[str, float | None]:
    if candles.empty:
        return "NEUTRAL", None
    ordered = candles.sort_values("date")
    closes = pd.to_numeric(ordered["close"], errors="coerce").tolist()
    highs = pd.to_numeric(ordered["high"], errors="coerce").tolist()
    lows = pd.to_numeric(ordered["low"], errors="coerce").tolist()
    if any(pd.isna(value) for value in (*closes, *highs, *lows)):
        raise ValueError("Trend candles contain invalid prices")
    if len(closes) < _TREND_EMA_PERIOD + _TREND_SLOPE_LOOKBACK:
        return "NEUTRAL", None
    float_closes = [float(value) for value in closes]
    current_ema = _ema_last(float_closes, _TREND_EMA_PERIOD)
    previous_ema = _ema_last(
        float_closes[:-_TREND_SLOPE_LOOKBACK],
        _TREND_EMA_PERIOD,
    )
    true_ranges = [
        max(
            float(highs[index]) - float(lows[index]),
            abs(float(highs[index]) - float(closes[index - 1])),
            abs(float(lows[index]) - float(closes[index - 1])),
        )
        for index in range(1, len(closes))
    ]
    recent_true_ranges = true_ranges[-_TREND_ATR_PERIOD:]
    if (
        current_ema is None
        or previous_ema is None
        or len(recent_true_ranges) < _TREND_ATR_PERIOD
    ):
        return "NEUTRAL", None
    atr = sum(recent_true_ranges) / _TREND_ATR_PERIOD
    if not math.isfinite(atr) or atr <= 0:
        if current_ema == previous_ema:
            return "NEUTRAL", 0.0
        return "NEUTRAL", None
    score = (current_ema - previous_ema) / atr
    if not math.isfinite(score):
        return "NEUTRAL", None
    if score > _TREND_SLOPE_THRESHOLD_ATR:
        return "UP", score
    if score < -_TREND_SLOPE_THRESHOLD_ATR:
        return "DOWN", score
    return "NEUTRAL", score


def _side_for_trend(state: str) -> str | None:
    if state == "UP":
        return "LONG"
    if state == "DOWN":
        return "SHORT"
    return None


def _approved_side(
    daily_position: float | None,
    hourly_position: float | None,
    daily_long_min: float,
    daily_short_max: float,
    hourly_long_min: float,
    hourly_short_max: float,
    *,
    daily_long_max: float = 100,
    daily_short_min: float = 0,
    hourly_long_max: float = 100,
    hourly_short_min: float = 0,
) -> str | None:
    if daily_position is None or hourly_position is None:
        return None
    daily_long = daily_long_min < daily_position < daily_long_max
    daily_short = daily_short_min < daily_position < daily_short_max
    hourly_long = hourly_long_min < hourly_position < hourly_long_max
    hourly_short = hourly_short_min < hourly_position < hourly_short_max
    if daily_long == daily_short or hourly_long == hourly_short:
        return None
    long_approved = daily_long and hourly_long
    short_approved = daily_short and hourly_short
    if long_approved == short_approved:
        return None
    if long_approved:
        return "LONG"
    if short_approved:
        return "SHORT"
    return None


def _condition_sides(
    position: float | None,
    long_min: float,
    short_max: float,
    *,
    long_max: float = 100,
    short_min: float = 0,
) -> tuple[str, ...]:
    if position is None:
        return ()
    long = long_min < position < long_max
    short = short_min < position < short_max
    if long == short:
        return ()
    return ("LONG",) if long else ("SHORT",)


def _position_is_neutral(
    position: float | None,
    long_min: float,
    short_max: float,
    *,
    long_max: float = 100,
    short_min: float = 0,
) -> bool:
    return position is not None and (
        long_min < position < long_max
        and short_min < position < short_max
    )


def _daily_condition_sides(
    position: float | None,
    long_min: float,
    short_max: float,
    *,
    long_max: float = 100,
    short_min: float = 0,
) -> tuple[str, ...]:
    return _condition_sides(
        position,
        long_min,
        short_max,
        long_max=long_max,
        short_min=short_min,
    )


def _calculator_trade_approved(
    side: str,
    daily_position: float,
    hourly_position: float,
    daily_threshold: int,
    hourly_threshold: int,
) -> bool:
    return _approved_side(
        daily_position,
        hourly_position,
        daily_threshold,
        100 - daily_threshold,
        hourly_threshold,
        100 - hourly_threshold,
    ) == side


def _zones_for_sides(
    condition_positions: list[tuple[pd.Timestamp, tuple[str, ...]]],
    end_time: pd.Timestamp,
    sides: tuple[str, ...] = ("LONG", "SHORT"),
) -> list[PermissionZone]:
    zones: list[PermissionZone] = []
    for side in sides:
        active_start: pd.Timestamp | None = None
        for timestamp, sides in condition_positions:
            if side in sides:
                if active_start is None:
                    active_start = timestamp
            elif active_start is not None:
                zones.append({
                    "side": side,
                    "startTime": active_start.isoformat(),
                    "endTime": timestamp.isoformat(),
                })
                active_start = None
        if active_start is not None:
            zones.append({
                "side": side,
                "startTime": active_start.isoformat(),
                "endTime": end_time.isoformat(),
            })
    return sorted(zones, key=lambda zone: (zone["startTime"], zone["side"]))


def _daily_position(candles: pd.DataFrame, price: float) -> float | None:
    if candles.empty:
        return None
    recent = candles.sort_values("date").tail(7)
    highs = pd.to_numeric(recent["high"], errors="coerce")
    lows = pd.to_numeric(recent["low"], errors="coerce")
    if highs.isna().any() or lows.isna().any():
        raise ValueError("Daily candles contain invalid high or low prices")
    return _position_percent(price, float(lows.min()), float(highs.max()))


def _hourly_position(candles: pd.DataFrame, price: float) -> float | None:
    if candles.empty:
        return None
    recent = candles.sort_values("date").tail(30)
    highs = pd.to_numeric(recent["high"], errors="coerce").tolist()
    lows = pd.to_numeric(recent["low"], errors="coerce").tolist()
    if any(pd.isna(value) for value in (*highs, *lows)):
        raise ValueError("Hourly candles contain invalid high or low prices")
    ema_high = _ema_last([float(value) for value in highs], 4)
    ema_low = _ema_last([float(value) for value in lows], 4)
    if ema_high is None or ema_low is None:
        return None
    return _position_percent(price, ema_low, ema_high)


def _historical_permission_zones(
    daily_candles: pd.DataFrame,
    hourly_candles: pd.DataFrame,
    daily_long_min: float,
    daily_short_max: float,
    hourly_long_min: float,
    hourly_short_max: float,
    daily_long_max: float,
    daily_short_min: float,
    hourly_long_max: float,
    hourly_short_min: float,
) -> HistoricalPermissionZones:
    if daily_candles.empty or hourly_candles.empty:
        return {
            "daily": [],
            "dailyNeutral": [],
            "hourly": [],
            "approved": [],
            "positionHistory": [],
        }

    daily = daily_candles.sort_values("date").reset_index(drop=True)
    hourly = hourly_candles.sort_values("date").reset_index(drop=True)
    daily_dates = pd.to_datetime(daily["date"], utc=True)
    hourly_dates = pd.to_datetime(hourly["date"], utc=True)
    daily_highs = pd.to_numeric(daily["high"], errors="coerce")
    daily_lows = pd.to_numeric(daily["low"], errors="coerce")
    hourly_highs = pd.to_numeric(hourly["high"], errors="coerce")
    hourly_lows = pd.to_numeric(hourly["low"], errors="coerce")
    hourly_closes = pd.to_numeric(hourly["close"], errors="coerce")
    if daily_highs.isna().any() or daily_lows.isna().any():
        raise ValueError("Daily candles contain invalid high or low prices")
    if hourly_highs.isna().any() or hourly_lows.isna().any() or hourly_closes.isna().any():
        raise ValueError("Hourly candles contain invalid prices")

    positions: list[
        tuple[pd.Timestamp, tuple[str, ...], bool, tuple[str, ...], str | None]
    ] = []
    position_history: list[VolatilityPosition] = []
    for index, timestamp in enumerate(hourly_dates):
        candle_close = timestamp + pd.Timedelta(hours=1)
        completed_daily = daily_dates + pd.Timedelta(days=1) <= candle_close
        daily_frame = daily.loc[completed_daily]
        daily_indices = daily_frame.index[-7:]
        if not len(daily_indices):
            continue
        daily_position = _position_percent(
            float(hourly_closes.iloc[index]),
            float(daily_lows.iloc[daily_indices].min()),
            float(daily_highs.iloc[daily_indices].max()),
        )
        start = max(0, index - 29)
        ema_high = _ema_last(
            [float(value) for value in hourly_highs.iloc[start:index + 1]],
            4,
        )
        ema_low = _ema_last(
            [float(value) for value in hourly_lows.iloc[start:index + 1]],
            4,
        )
        hourly_position = (
            _position_percent(float(hourly_closes.iloc[index]), ema_low, ema_high)
            if ema_high is not None and ema_low is not None
            else None
        )
        daily_trend_state, daily_trend_score = _trend_state(daily_frame)
        hourly_trend_state, hourly_trend_score = _trend_state(hourly.iloc[:index + 1])
        daily_trend_side = _side_for_trend(daily_trend_state)
        hourly_trend_side = _side_for_trend(hourly_trend_state)
        daily_position_sides = _daily_condition_sides(
            daily_position,
            daily_long_min,
            daily_short_max,
            long_max=daily_long_max,
            short_min=daily_short_min,
        )
        hourly_position_sides = _condition_sides(
            hourly_position,
            hourly_long_min,
            hourly_short_max,
            long_max=hourly_long_max,
            short_min=hourly_short_min,
        )
        position_approved = _approved_side(
            daily_position,
            hourly_position,
            daily_long_min,
            daily_short_max,
            hourly_long_min,
            hourly_short_max,
            daily_long_max=daily_long_max,
            daily_short_min=daily_short_min,
            hourly_long_max=hourly_long_max,
            hourly_short_min=hourly_short_min,
        )
        approved_side = (
            position_approved
            if position_approved == daily_trend_side == hourly_trend_side
            else None
        )
        positions.append((
            candle_close,
            tuple(side for side in daily_position_sides if side == daily_trend_side),
            daily_trend_state == "NEUTRAL" or _position_is_neutral(
                daily_position,
                daily_long_min,
                daily_short_max,
                long_max=daily_long_max,
                short_min=daily_short_min,
            ),
            tuple(side for side in hourly_position_sides if side == hourly_trend_side),
            approved_side,
        ))
        position_history.append({
            "time": candle_close.isoformat(),
            "dailyPositionPercent": daily_position,
            "hourlyPositionPercent": hourly_position,
            "dailyTrendState": daily_trend_state,
            "dailyTrendScore": daily_trend_score,
            "hourlyTrendState": hourly_trend_state,
            "hourlyTrendScore": hourly_trend_score,
        })

    end_time = hourly_dates.iloc[-1] + pd.Timedelta(hours=1)

    return {
        "daily": _zones_for_sides(
            [(timestamp, sides) for timestamp, sides, _, _, _ in positions],
            end_time,
        ),
        "dailyNeutral": _zones_for_sides(
            [
                (timestamp, ("NEUTRAL",) if is_neutral else ())
                for timestamp, _, is_neutral, _, _ in positions
            ],
            end_time,
            ("NEUTRAL",),
        ),
        "hourly": _zones_for_sides(
            [(timestamp, sides) for timestamp, _, _, sides, _ in positions],
            end_time,
        ),
        "approved": _zones_for_sides(
            [
                (timestamp, (side,) if side is not None else ())
                for timestamp, _, _, _, side in positions
            ],
            end_time,
        ),
        "positionHistory": position_history,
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
            zones.append({
                "side": side,
                "startTime": start_iso,
                "endTime": end_iso,
            })


def analyze_volatility_side(
    daily_candles: pd.DataFrame,
    hourly_candles: pd.DataFrame,
    latest_price: float,
    daily_threshold: object = 0,
    hourly_threshold: object = 100,
    *,
    daily_long_min: object | None = None,
    daily_long_max: object | None = None,
    daily_short_min: object | None = None,
    daily_short_max: object | None = None,
    hourly_long_min: object | None = None,
    hourly_long_max: object | None = None,
    hourly_short_min: object | None = None,
    hourly_short_max: object | None = None,
) -> VolatilitySideAnalysis:
    daily_limit = validate_volatility_threshold(daily_threshold, "Daily threshold")
    hourly_limit = validate_volatility_threshold(hourly_threshold, "Hourly threshold")
    thresholds = resolve_auto_side_thresholds({
        "autoSideDailyThresholdPercent": daily_limit,
        "autoSideHourlyThresholdPercent": hourly_limit,
        "autoSideDailyLongMinPercent": daily_long_min
        if daily_long_min is not None
        else daily_limit,
        "autoSideDailyLongMaxPercent": daily_long_max
        if daily_long_max is not None
        else 100,
        "autoSideDailyShortMinPercent": daily_short_min
        if daily_short_min is not None
        else 0,
        "autoSideDailyShortMaxPercent": daily_short_max
        if daily_short_max is not None
        else 100 - daily_limit,
        "autoSideHourlyLongMinPercent": hourly_long_min
        if hourly_long_min is not None
        else hourly_limit,
        "autoSideHourlyLongMaxPercent": hourly_long_max
        if hourly_long_max is not None
        else 100,
        "autoSideHourlyShortMinPercent": hourly_short_min
        if hourly_short_min is not None
        else 0,
        "autoSideHourlyShortMaxPercent": hourly_short_max
        if hourly_short_max is not None
        else 100 - hourly_limit,
    })
    if not math.isfinite(latest_price) or latest_price <= 0:
        raise ValueError("Live market price must be a positive finite number")

    daily_position = _daily_position(daily_candles, latest_price)
    hourly_position = _hourly_position(hourly_candles, latest_price)
    daily_trend_state, daily_trend_score = _trend_state(daily_candles)
    hourly_trend_state, hourly_trend_score = _trend_state(hourly_candles)
    daily_trend_side = _side_for_trend(daily_trend_state)
    hourly_trend_side = _side_for_trend(hourly_trend_state)
    hourly_is_neutral = bool(
        hourly_trend_state == "NEUTRAL"
        or _position_is_neutral(
            hourly_position,
            thresholds["hourlyLongMinPercent"],
            thresholds["hourlyShortMaxPercent"],
            long_max=thresholds["hourlyLongMaxPercent"],
            short_min=thresholds["hourlyShortMinPercent"],
        )
    )
    daily_is_neutral = bool(
        daily_trend_state == "NEUTRAL"
        or _position_is_neutral(
            daily_position,
            thresholds["dailyLongMinPercent"],
            thresholds["dailyShortMaxPercent"],
            long_max=thresholds["dailyLongMaxPercent"],
            short_min=thresholds["dailyShortMinPercent"],
        )
    )
    position_approved = _approved_side(
        daily_position,
        hourly_position,
        thresholds["dailyLongMinPercent"],
        thresholds["dailyShortMaxPercent"],
        thresholds["hourlyLongMinPercent"],
        thresholds["hourlyShortMaxPercent"],
        daily_long_max=thresholds["dailyLongMaxPercent"],
        daily_short_min=thresholds["dailyShortMinPercent"],
        hourly_long_max=thresholds["hourlyLongMaxPercent"],
        hourly_short_min=thresholds["hourlyShortMinPercent"],
    )
    approved_side = (
        position_approved
        if position_approved == daily_trend_side == hourly_trend_side
        else None
    )
    historical_zones = _historical_permission_zones(
        daily_candles,
        hourly_candles,
        thresholds["dailyLongMinPercent"],
        thresholds["dailyShortMaxPercent"],
        thresholds["hourlyLongMinPercent"],
        thresholds["hourlyShortMaxPercent"],
        thresholds["dailyLongMaxPercent"],
        thresholds["dailyShortMinPercent"],
        thresholds["hourlyLongMaxPercent"],
        thresholds["hourlyShortMinPercent"],
    )
    if not hourly_candles.empty:
        latest_hour = pd.to_datetime(
            hourly_candles.sort_values("date")["date"].iloc[-1],
            utc=True,
        )
        live_start = latest_hour + pd.Timedelta(hours=1)
        live_end = max(
            live_start,
            pd.Timestamp(datetime.now(UTC) + timedelta(hours=1)),
        )
        live_position: VolatilityPosition = {
            "time": live_start.isoformat(),
            "dailyPositionPercent": daily_position,
            "hourlyPositionPercent": hourly_position,
            "dailyTrendState": daily_trend_state,
            "dailyTrendScore": daily_trend_score,
            "hourlyTrendState": hourly_trend_state,
            "hourlyTrendScore": hourly_trend_score,
        }
        position_history = historical_zones["positionHistory"]
        if position_history and position_history[-1]["time"] == live_position["time"]:
            position_history[-1] = live_position
        else:
            position_history.append(live_position)
        _extend_live_zones(
            historical_zones["daily"],
            tuple(side for side in _daily_condition_sides(
                daily_position,
                thresholds["dailyLongMinPercent"],
                thresholds["dailyShortMaxPercent"],
                long_max=thresholds["dailyLongMaxPercent"],
                short_min=thresholds["dailyShortMinPercent"],
            ) if side == daily_trend_side),
            live_start,
            live_end,
        )
        _extend_live_zones(
            historical_zones["dailyNeutral"],
            ("NEUTRAL",) if daily_is_neutral else (),
            live_start,
            live_end,
        )
        _extend_live_zones(
            historical_zones["hourly"],
            tuple(side for side in _condition_sides(
                hourly_position,
                thresholds["hourlyLongMinPercent"],
                thresholds["hourlyShortMaxPercent"],
                long_max=thresholds["hourlyLongMaxPercent"],
                short_min=thresholds["hourlyShortMinPercent"],
            ) if side == hourly_trend_side),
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
        "dailyTrendState": daily_trend_state,
        "dailyTrendScore": daily_trend_score,
        "dailyPositionPercent": daily_position,
        "dailyIsNeutral": daily_is_neutral,
        "hourlyTrendState": hourly_trend_state,
        "hourlyTrendScore": hourly_trend_score,
        "hourlyPositionPercent": hourly_position,
        "hourlyIsNeutral": hourly_is_neutral,
        "dailyThresholdPercent": daily_limit,
        "hourlyThresholdPercent": hourly_limit,
        "dailyLongMinPercent": thresholds["dailyLongMinPercent"],
        "dailyLongMaxPercent": thresholds["dailyLongMaxPercent"],
        "dailyShortMinPercent": thresholds["dailyShortMinPercent"],
        "dailyShortMaxPercent": thresholds["dailyShortMaxPercent"],
        "hourlyLongMinPercent": thresholds["hourlyLongMinPercent"],
        "hourlyLongMaxPercent": thresholds["hourlyLongMaxPercent"],
        "hourlyShortMinPercent": thresholds["hourlyShortMinPercent"],
        "hourlyShortMaxPercent": thresholds["hourlyShortMaxPercent"],
        "dailyPermissionZones": historical_zones["daily"],
        "dailyNeutralZones": historical_zones["dailyNeutral"],
        "hourlyPermissionZones": historical_zones["hourly"],
        "permissionZones": historical_zones["approved"],
        "positionHistory": historical_zones["positionHistory"],
    }


def optimize_auto_side_thresholds(
    signals: list[dict[str, object]],
    daily_candles: pd.DataFrame,
    hourly_candles: pd.DataFrame,
) -> tuple[int, int]:
    """Choose daily/hourly thresholds using the same split and score as the Risk calculator."""
    daily = daily_candles.sort_values("date").reset_index(drop=True)
    hourly = hourly_candles.sort_values("date").reset_index(drop=True)
    if daily.empty or hourly.empty:
        raise ValueError("Calculator needs daily and hourly candles")

    daily_times = pd.to_datetime(daily["date"], utc=True) + pd.Timedelta(days=1)
    hourly_times = pd.to_datetime(hourly["date"], utc=True) + pd.Timedelta(hours=1)
    daily_high = pd.to_numeric(daily["high"], errors="coerce")
    daily_low = pd.to_numeric(daily["low"], errors="coerce")
    hourly_high = pd.to_numeric(hourly["high"], errors="coerce")
    hourly_low = pd.to_numeric(hourly["low"], errors="coerce")
    hourly_close = pd.to_numeric(hourly["close"], errors="coerce")
    if any(
        series.isna().any()
        for series in (daily_high, daily_low, hourly_high, hourly_low, hourly_close)
    ):
        raise ValueError("Calculator candle history contains invalid prices")

    ordered_signals = []
    for index, signal in enumerate(signals):
        if signal.get("signalType") not in {
            "entry_long",
            "entry_short",
            "exit_long",
            "exit_short",
        }:
            continue
        try:
            timestamp = pd.to_datetime(
                signal.get("signalTime", signal.get("time")),
                utc=True,
            )
        except (OverflowError, TypeError, ValueError):
            continue
        if pd.isna(timestamp):
            continue
        ordered_signals.append((signal, timestamp, index))
    ordered_signals.sort(key=lambda item: (item[1], item[2]))
    trades: list[dict[str, float | str]] = []
    open_trade: dict[str, float | str] | None = None

    def historical_position(
        price: float,
        timestamp: pd.Timestamp,
        period: str,
    ) -> float | None:
        dates = daily_times if period == "daily" else hourly_times
        end = int((dates <= timestamp).sum())
        lookback = 7 if period == "daily" else 30
        if end < lookback:
            return None
        start = end - lookback
        if period == "daily":
            return _position_percent(
                price,
                float(daily_low.iloc[start:end].min()),
                float(daily_high.iloc[start:end].max()),
            )
        ema_high = _ema_last([float(value) for value in hourly_high.iloc[start:end]], 4)
        ema_low = _ema_last([float(value) for value in hourly_low.iloc[start:end]], 4)
        return (
            _position_percent(price, ema_low, ema_high)
            if ema_high is not None and ema_low is not None
            else None
        )

    def close_trade(price: float) -> None:
        nonlocal open_trade
        if open_trade is not None and math.isfinite(price) and price > 0:
            entry_price = float(open_trade["entryPrice"])
            result = (
                (price / entry_price - 1) * 100
                if open_trade["side"] == "LONG"
                else (entry_price - price) / entry_price * 100
            )
            if math.isfinite(result) and result != 0:
                trades.append({**open_trade, "returnPercent": result})
        open_trade = None

    for signal, timestamp, _ in ordered_signals:
        signal_type = signal["signalType"]
        try:
            price = float(signal.get("price", float("nan")))
        except (TypeError, ValueError):
            continue
        if signal_type in {"entry_long", "entry_short"}:
            if signal.get("repeat") is True or not math.isfinite(price) or price <= 0:
                continue
            close_trade(price)
            daily_position = historical_position(price, timestamp, "daily")
            hourly_position = historical_position(price, timestamp, "hourly")
            if daily_position is None or hourly_position is None:
                continue
            open_trade = {
                "side": "LONG" if signal_type == "entry_long" else "SHORT",
                "entryPrice": price,
                "entryTime": timestamp.isoformat(),
                "dailyPosition": daily_position,
                "hourlyPosition": hourly_position,
            }
            continue
        exit_side = "LONG" if signal_type == "exit_long" else "SHORT"
        if (
            open_trade is not None
            and open_trade["side"] == exit_side
            and timestamp > pd.Timestamp(str(open_trade["entryTime"]))
        ):
            close_trade(price)

    split_index = int(len(trades) * 0.75)
    training = trades[:split_index]
    validation = trades[split_index:]

    def validate_split(split: list[dict[str, float | str]]) -> None:
        if not any(float(trade["returnPercent"]) > 0 for trade in split) or not any(
            float(trade["returnPercent"]) < 0 for trade in split
        ):
            raise ValueError(
                "Calculator needs winning and losing completed signals in both "
                "the training and validation periods"
            )

    validate_split(training)
    validate_split(validation)

    def score(
        split: list[dict[str, float | str]],
        daily_threshold: int,
        hourly_threshold: int,
    ) -> tuple[float, int, int, int]:
        losing = winning = filtered_losing = retained_winning = correct = 0
        for trade in split:
            daily_position = float(trade["dailyPosition"])
            hourly_position = float(trade["hourlyPosition"])
            approved = _calculator_trade_approved(
                str(trade["side"]),
                daily_position,
                hourly_position,
                daily_threshold,
                hourly_threshold,
            )
            is_winner = float(trade["returnPercent"]) > 0
            if is_winner:
                winning += 1
                retained_winning += int(approved)
                correct += int(approved)
            else:
                losing += 1
                filtered_losing += int(not approved)
                correct += int(not approved)
        balanced_accuracy = (filtered_losing / losing + retained_winning / winning) / 2 * 100
        return balanced_accuracy, correct, daily_threshold + hourly_threshold, daily_threshold

    candidates = {
        (daily_threshold, hourly_threshold)
        for daily_threshold in range(0, 101, 5)
        for hourly_threshold in range(0, 101, 5)
    }

    def candidate_key(candidate: tuple[int, int]) -> tuple[float, int, int, int, int]:
        balanced_accuracy, correct, threshold_sum, daily_threshold = score(training, *candidate)
        return (
            -balanced_accuracy,
            -correct,
            threshold_sum,
            daily_threshold,
            candidate[1],
        )

    def best_candidate(values: set[tuple[int, int]]) -> tuple[int, int]:
        return min(
            values,
            key=candidate_key,
        )

    coarse_best = sorted(candidates, key=candidate_key)[:5]
    for daily_threshold, hourly_threshold in coarse_best:
        for daily_candidate in range(max(0, daily_threshold - 5), min(100, daily_threshold + 5) + 1):
            for hourly_candidate in range(max(0, hourly_threshold - 5), min(100, hourly_threshold + 5) + 1):
                candidates.add((daily_candidate, hourly_candidate))
    best = best_candidate(candidates)
    score(validation, *best)
    return best
