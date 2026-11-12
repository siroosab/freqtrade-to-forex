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
    dailyPositionPercent: float | None
    hourlyPositionPercent: float | None
    dailyThresholdPercent: float
    hourlyThresholdPercent: float
    permissionZones: list[PermissionZone]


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


def _approved_side(
    daily_position: float | None,
    hourly_position: float | None,
    daily_threshold: float,
    hourly_threshold: float,
) -> str | None:
    if daily_position is None or hourly_position is None:
        return None
    long_approved = (
        daily_position > daily_threshold and hourly_position > hourly_threshold
    )
    short_approved = (
        daily_position < 100 - daily_threshold
        and hourly_position < 100 - hourly_threshold
    )
    if long_approved == short_approved:
        return None
    if long_approved:
        return "LONG"
    if short_approved:
        return "SHORT"
    return None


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
    daily_threshold: float,
    hourly_threshold: float,
) -> list[PermissionZone]:
    if daily_candles.empty or hourly_candles.empty:
        return []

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

    positions: list[tuple[pd.Timestamp, str | None]] = []
    for index, timestamp in enumerate(hourly_dates):
        completed_daily = daily_dates + pd.Timedelta(days=1) <= timestamp
        daily_indices = daily.index[completed_daily][-7:]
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
        positions.append((
            timestamp + pd.Timedelta(hours=1),
            _approved_side(
                daily_position,
                hourly_position,
                daily_threshold,
                hourly_threshold,
            ),
        ))

    zones: list[PermissionZone] = []
    active_side: str | None = None
    active_start: pd.Timestamp | None = None
    for timestamp, side in positions:
        if side == active_side:
            continue
        if active_side is not None and active_start is not None:
            zones.append({
                "side": active_side,
                "startTime": active_start.isoformat(),
                "endTime": timestamp.isoformat(),
            })
        active_side = side
        active_start = timestamp if side is not None else None
    if active_side is not None and active_start is not None and positions:
        zones.append({
            "side": active_side,
            "startTime": active_start.isoformat(),
            "endTime": (hourly_dates.iloc[-1] + pd.Timedelta(hours=1)).isoformat(),
        })
    return zones


def analyze_volatility_side(
    daily_candles: pd.DataFrame,
    hourly_candles: pd.DataFrame,
    latest_price: float,
    daily_threshold: object = 0,
    hourly_threshold: object = 100,
) -> VolatilitySideAnalysis:
    daily_limit = validate_volatility_threshold(daily_threshold, "Daily threshold")
    hourly_limit = validate_volatility_threshold(hourly_threshold, "Hourly threshold")
    if not math.isfinite(latest_price) or latest_price <= 0:
        raise ValueError("Live market price must be a positive finite number")

    daily_position = _daily_position(daily_candles, latest_price)
    hourly_position = _hourly_position(hourly_candles, latest_price)
    approved_side = _approved_side(
        daily_position,
        hourly_position,
        daily_limit,
        hourly_limit,
    )
    permission_zones = _historical_permission_zones(
        daily_candles,
        hourly_candles,
        daily_limit,
        hourly_limit,
    )
    if approved_side is not None and not hourly_candles.empty:
        latest_hour = pd.to_datetime(
            hourly_candles.sort_values("date")["date"].iloc[-1],
            utc=True,
        )
        live_start = latest_hour + pd.Timedelta(hours=1)
        live_end = max(
            live_start,
            pd.Timestamp(datetime.now(UTC) + timedelta(hours=1)),
        )
        if permission_zones and permission_zones[-1]["side"] == approved_side:
            permission_zones[-1]["endTime"] = live_end.isoformat()
        else:
            permission_zones.append({
                "side": approved_side,
                "startTime": live_start.isoformat(),
                "endTime": live_end.isoformat(),
            })
    return {
        "approvedSide": approved_side,
        "dailyPositionPercent": daily_position,
        "hourlyPositionPercent": hourly_position,
        "dailyThresholdPercent": daily_limit,
        "hourlyThresholdPercent": hourly_limit,
        "permissionZones": permission_zones,
    }
