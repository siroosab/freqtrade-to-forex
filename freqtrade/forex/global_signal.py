"""Global, strategy-independent Supertrend signal rules."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import TypedDict

from freqtrade.forex.strategy_execution import freqtrade_timeframe
from freqtrade.forex.supertrend_filter import (
    candle_end_time,
    validate_supertrend_timeframe,
)
from freqtrade.timeframe import timeframe_to_seconds


GLOBAL_SIGNAL_DEFAULTS = {
    "globalSignalEnabled": False,
    "globalSignalPrimaryTimeframe": "M15",
    "globalSignalAuxiliaryTimeframe": "H1",
    "globalSignalLongThresholdPercent": 55.0,
    "globalSignalShortThresholdPercent": 45.0,
    "globalSignalExitMode": "normal",
    "globalSignalMinZoneCandles": 15,
    "globalSignalEntryMode": "trailing",
    "globalSignalEntryTrackingSeconds": 900,
}
GLOBAL_SIGNAL_MIN_ZONE_CANDLES = 1000
GLOBAL_SIGNAL_MIN_ENTRY_TRACKING_SECONDS = 15
GLOBAL_SIGNAL_MAX_ENTRY_TRACKING_SECONDS = 3600


class GlobalSignalSettings(TypedDict):
    enabled: bool
    primary_timeframe: str
    auxiliary_timeframe: str
    long_threshold_percent: float
    short_threshold_percent: float
    exit_mode: str
    min_zone_candles: int
    entry_mode: str
    entry_tracking_seconds: int


class GlobalSignalTransition(TypedDict):
    index: int
    side: str
    previous_side: str


def _timeframe_seconds(timeframe: str) -> int:
    try:
        return int(timeframe_to_seconds(freqtrade_timeframe(timeframe)))
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"Unsupported Global Signal timeframe: {timeframe}") from exc


def _threshold_percent(config: Mapping[str, object], key: str) -> float:
    value = config.get(key, GLOBAL_SIGNAL_DEFAULTS[key])
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{key} must be a number between 0 and 100")
    threshold = float(value)
    if not math.isfinite(threshold) or not 0 <= threshold <= 100:
        raise ValueError(f"{key} must be a number between 0 and 100")
    return threshold


def validate_global_signal_settings(
    config: Mapping[str, object],
) -> GlobalSignalSettings:
    enabled = config.get("globalSignalEnabled", GLOBAL_SIGNAL_DEFAULTS["globalSignalEnabled"])
    if not isinstance(enabled, bool):
        raise ValueError("globalSignalEnabled must be a boolean")

    try:
        primary_timeframe = validate_supertrend_timeframe(
            config.get(
                "globalSignalPrimaryTimeframe",
                GLOBAL_SIGNAL_DEFAULTS["globalSignalPrimaryTimeframe"],
            )
        )
        auxiliary_timeframe = validate_supertrend_timeframe(
            config.get(
                "globalSignalAuxiliaryTimeframe",
                GLOBAL_SIGNAL_DEFAULTS["globalSignalAuxiliaryTimeframe"],
            )
        )
    except ValueError as exc:
        raise ValueError(f"Global Signal {exc}") from exc
    if _timeframe_seconds(auxiliary_timeframe) < _timeframe_seconds(primary_timeframe):
        raise ValueError(
            "Global Signal auxiliary timeframe must be equal to or higher than "
            "the primary timeframe"
        )

    long_threshold_percent = _threshold_percent(
        config, "globalSignalLongThresholdPercent"
    )
    short_threshold_percent = _threshold_percent(
        config, "globalSignalShortThresholdPercent"
    )
    if long_threshold_percent <= short_threshold_percent:
        raise ValueError(
            "Global Signal long threshold must be greater than the short threshold"
        )

    exit_mode = config.get(
        "globalSignalExitMode", GLOBAL_SIGNAL_DEFAULTS["globalSignalExitMode"]
    )
    if not isinstance(exit_mode, str) or exit_mode not in {"normal", "signal"}:
        raise ValueError("globalSignalExitMode must be normal or signal")

    min_zone_candles = config.get(
        "globalSignalMinZoneCandles",
        GLOBAL_SIGNAL_DEFAULTS["globalSignalMinZoneCandles"],
    )
    if (
        isinstance(min_zone_candles, bool)
        or not isinstance(min_zone_candles, int)
        or not 1 <= min_zone_candles <= GLOBAL_SIGNAL_MIN_ZONE_CANDLES
    ):
        raise ValueError(
            "globalSignalMinZoneCandles must be an integer between 1 and 1000"
        )

    entry_mode = config.get(
        "globalSignalEntryMode",
        GLOBAL_SIGNAL_DEFAULTS["globalSignalEntryMode"],
    )
    if not isinstance(entry_mode, str) or entry_mode not in {"immediate", "trailing"}:
        raise ValueError("globalSignalEntryMode must be immediate or trailing")
    entry_tracking_seconds = config.get(
        "globalSignalEntryTrackingSeconds",
        GLOBAL_SIGNAL_DEFAULTS["globalSignalEntryTrackingSeconds"],
    )
    if (
        isinstance(entry_tracking_seconds, bool)
        or not isinstance(entry_tracking_seconds, int)
        or not GLOBAL_SIGNAL_MIN_ENTRY_TRACKING_SECONDS
        <= entry_tracking_seconds
        <= GLOBAL_SIGNAL_MAX_ENTRY_TRACKING_SECONDS
    ):
        raise ValueError(
            "globalSignalEntryTrackingSeconds must be an integer between 15 and 3600"
        )

    return {
        "enabled": enabled,
        "primary_timeframe": primary_timeframe,
        "auxiliary_timeframe": auxiliary_timeframe,
        "long_threshold_percent": long_threshold_percent,
        "short_threshold_percent": short_threshold_percent,
        "exit_mode": exit_mode,
        "min_zone_candles": min_zone_candles,
        "entry_mode": entry_mode,
        "entry_tracking_seconds": entry_tracking_seconds,
    }


def _daily_ema_inputs(
    daily_candles: Sequence[Mapping[str, object]],
) -> list[tuple[datetime, Decimal, Decimal]]:
    daily_values: list[tuple[datetime, Decimal, Decimal]] = []
    for candle in daily_candles:
        if candle.get("complete") is False:
            continue
        raw_time = candle.get("date", candle.get("time"))
        try:
            candle_time = _parse_utc_datetime(raw_time)
            high = Decimal(str(candle["high"]))
            low = Decimal(str(candle["low"]))
        except (KeyError, InvalidOperation, TypeError, ValueError) as exc:
            raise ValueError("Global Signal daily candle data is invalid") from exc
        if (
            not high.is_finite()
            or not low.is_finite()
            or low <= 0
            or high < low
        ):
            raise ValueError("Global Signal daily candle data is invalid")
        daily_values.append((candle_time, high, low))
    daily_values.sort(key=lambda candle: candle[0])
    if len(daily_values) < 7:
        raise ValueError("At least seven completed daily candles are required")
    return daily_values


def _daily_ema_series(
    daily_values: Sequence[tuple[datetime, Decimal, Decimal]],
) -> list[tuple[datetime, Decimal, Decimal]]:
    alpha = Decimal(2) / Decimal(8)
    ema_high = daily_values[0][1]
    ema_low = daily_values[0][2]
    ema_values: list[tuple[datetime, Decimal, Decimal]] = []
    for index, (candle_time, high, low) in enumerate(daily_values):
        if index:
            ema_high = alpha * high + (Decimal(1) - alpha) * ema_high
            ema_low = alpha * low + (Decimal(1) - alpha) * ema_low
        ema_values.append((candle_time + timedelta(days=1), ema_high, ema_low))
    return ema_values


def global_signal_ema_band_series(
    primary_candle_times: Sequence[object],
    primary_timeframe: object,
    daily_candles: Sequence[Mapping[str, object]],
) -> list[tuple[Decimal, Decimal] | None]:
    """Return the completed D1 EMA band available at each primary candle close."""
    ema_values = _daily_ema_series(_daily_ema_inputs(daily_candles))
    bands: list[tuple[Decimal, Decimal] | None] = []
    daily_index = -1
    for raw_time in primary_candle_times:
        try:
            end_time = candle_end_time(raw_time, primary_timeframe)
        except (TypeError, ValueError) as exc:
            raise ValueError("Global Signal primary candle time is invalid") from exc
        while (
            daily_index + 1 < len(ema_values)
            and ema_values[daily_index + 1][0] <= end_time
        ):
            daily_index += 1
        if daily_index < 6:
            bands.append(None)
        else:
            _, ema_high, ema_low = ema_values[daily_index]
            bands.append((ema_high, ema_low))
    return bands


def _ema_band_position(
    raw_close: object,
    raw_end_time: object,
    ema_values: Sequence[tuple[datetime, Decimal, Decimal]],
    daily_index: int,
) -> tuple[float | None, int]:
    try:
        close = Decimal(str(raw_close))
        end_time = _parse_utc_datetime(raw_end_time)
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError("Global Signal primary candle data is invalid") from exc
    if not close.is_finite() or close <= 0:
        raise ValueError("Global Signal primary candle data is invalid")

    while (
        daily_index + 1 < len(ema_values)
        and ema_values[daily_index + 1][0] <= end_time
    ):
        daily_index += 1
    if daily_index < 6:
        return None, daily_index
    _, high_ema, low_ema = ema_values[daily_index]
    width = high_ema - low_ema
    if width <= 0:
        return None, daily_index
    position = (close - low_ema) * Decimal(100) / width
    return float(min(Decimal(100), max(Decimal(0), position))), daily_index


def global_signal_ema_band_positions(
    primary_closes: Sequence[object],
    primary_end_times: Sequence[object],
    daily_candles: Sequence[Mapping[str, object]],
) -> list[float | None]:
    """Return each completed primary close's position in the completed D1 EMA band."""
    if len(primary_closes) != len(primary_end_times):
        raise ValueError(
            "Global Signal primary closes and times must have equal lengths"
        )

    ema_values = _daily_ema_series(_daily_ema_inputs(daily_candles))
    positions: list[float | None] = []
    daily_index = -1
    for close, end_time in zip(primary_closes, primary_end_times, strict=True):
        position, daily_index = _ema_band_position(
            close,
            end_time,
            ema_values,
            daily_index,
        )
        positions.append(position)
    return positions


def global_signal_ema_gate_points(
    positions: Sequence[float | None],
    long_threshold_percent: float,
    short_threshold_percent: float,
) -> list[dict[str, str]]:
    """Represent EMA-band-qualified directions in the existing signal gate shape."""
    return [
        {
            "side": (
                "LONG"
                if position is not None and position > long_threshold_percent
                else (
                    "SHORT"
                    if position is not None and position < short_threshold_percent
                    else "NEUTRAL"
                )
            )
        }
        for position in positions
    ]


def _parse_utc_datetime(value: object) -> datetime:
    if isinstance(value, datetime):
        parsed = value
    else:
        raw_value = str(value)
        if raw_value.endswith("Z"):
            raw_value = f"{raw_value[:-1]}+00:00"
        parsed = datetime.fromisoformat(raw_value)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def global_signal_regime_allows_side(
    regime_points: Sequence[Mapping[str, object]] | None,
    side: str,
    index: int = -1,
) -> bool:
    if regime_points is None:
        return True
    if not regime_points:
        return False
    try:
        regime_side = regime_points[index].get("side")
    except IndexError:
        return False
    return regime_side == side


def global_signal_transition_allowed_by_regime(
    transition: GlobalSignalTransition,
    regime_points: Sequence[Mapping[str, object]] | None,
) -> bool:
    return global_signal_regime_allows_side(
        regime_points,
        transition["side"],
        transition["index"],
    )


def _validate_global_signal_tracking_context(
    *,
    side: str,
    signal_time: str,
    settings_key: str,
    now: datetime,
    quote_time: str,
    display_precision: int,
) -> None:
    if side not in {"LONG", "SHORT"}:
        raise ValueError("Global Signal entry side must be LONG or SHORT")
    if not isinstance(signal_time, str) or not signal_time:
        raise ValueError("Global Signal entry signal time is unavailable")
    if now.tzinfo is None:
        raise ValueError("Global Signal tracking time must include a timezone")
    if not isinstance(quote_time, str) or not quote_time:
        raise ValueError("Global Signal quote time is unavailable")
    try:
        parsed_quote_time = datetime.fromisoformat(
            quote_time.replace("Z", "+00:00")
        )
    except ValueError as exc:
        raise ValueError("Global Signal quote time is invalid") from exc
    if parsed_quote_time.tzinfo is None:
        raise ValueError("Global Signal quote time must include a timezone")
    if not isinstance(settings_key, str) or not settings_key:
        raise ValueError("Global Signal entry settings are invalid")
    if (
        isinstance(display_precision, bool)
        or not isinstance(display_precision, int)
        or display_precision < 0
    ):
        raise ValueError("Global Signal instrument precision is invalid")


def _parse_global_signal_quote(bid: object, ask: object) -> tuple[Decimal, Decimal]:
    try:
        bid_price = Decimal(str(bid))
        ask_price = Decimal(str(ask))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError("Global Signal quote is invalid") from exc
    if (
        not bid_price.is_finite()
        or not ask_price.is_finite()
        or bid_price <= 0
        or ask_price < bid_price
    ):
        raise ValueError("Global Signal quote is invalid")
    return bid_price, ask_price


def _adaptive_retracement_distance(
    minute_candles: Sequence[Mapping[str, object]],
    *,
    spread: Decimal,
    pip_size: Decimal,
) -> Decimal:
    ranges: list[Decimal] = []
    for candle in minute_candles[-20:]:
        try:
            high = Decimal(str(candle["high"]))
            low = Decimal(str(candle["low"]))
        except (KeyError, InvalidOperation, TypeError, ValueError):
            continue
        if high.is_finite() and low.is_finite() and high >= low > 0:
            ranges.append(high - low)
    if not ranges:
        raise ValueError("Completed one-minute candle history is unavailable")

    ranges.sort()
    middle = len(ranges) // 2
    median_range = (
        ranges[middle]
        if len(ranges) % 2
        else (ranges[middle - 1] + ranges[middle]) / Decimal(2)
    )
    return max(median_range, spread, pip_size)


def _sharp_trend_entry_trigger(
    minute_candles: Sequence[Mapping[str, object]],
    side: str,
) -> bool:
    if len(minute_candles) < 23:
        return False

    baseline_ranges: list[Decimal] = []
    for candle in minute_candles[-23:-3]:
        try:
            high = Decimal(str(candle["high"]))
            low = Decimal(str(candle["low"]))
        except (KeyError, InvalidOperation, TypeError, ValueError):
            continue
        if high.is_finite() and low.is_finite() and high >= low > 0:
            baseline_ranges.append(high - low)
    if len(baseline_ranges) != 20:
        return False

    recent_candles = minute_candles[-3:]
    try:
        first_open = Decimal(str(recent_candles[0]["open"]))
        last_close = Decimal(str(recent_candles[-1]["close"]))
    except (KeyError, InvalidOperation, TypeError, ValueError):
        return False
    if (
        not first_open.is_finite()
        or not last_close.is_finite()
        or first_open <= 0
        or last_close <= 0
    ):
        return False

    baseline_ranges.sort()
    median_index = len(baseline_ranges) // 2
    median_range = (
        baseline_ranges[median_index]
        if len(baseline_ranges) % 2
        else (
            baseline_ranges[median_index - 1]
            + baseline_ranges[median_index]
        ) / Decimal(2)
    )
    threshold = median_range * Decimal("1.5")
    movement = (
        last_close - first_open
        if side == "LONG"
        else first_open - last_close
    )
    return median_range > 0 and movement > 0 and movement >= threshold


def _minute_extreme_after_start(
    minute_candles: Sequence[Mapping[str, object]],
    *,
    side: str,
    started_at: datetime,
) -> tuple[Decimal, datetime] | None:
    first_full_minute = started_at.replace(second=0, microsecond=0)
    if first_full_minute < started_at:
        first_full_minute += timedelta(minutes=1)

    extremes: list[tuple[Decimal, datetime]] = []
    for candle in minute_candles:
        candle_time = candle.get("date", candle.get("time"))
        try:
            candle_started_at = datetime.fromisoformat(
                str(candle_time).replace("Z", "+00:00")
            )
            candle_high = Decimal(str(candle["high"]))
            candle_low = Decimal(str(candle["low"]))
        except (KeyError, InvalidOperation, TypeError, ValueError):
            continue
        if (
            candle_started_at.tzinfo is not None
            and candle_started_at.astimezone(UTC) >= first_full_minute
            and candle_high.is_finite()
            and candle_low.is_finite()
            and candle_low > 0
        ):
            candle_end = candle_started_at.astimezone(UTC) + timedelta(minutes=1)
            extremes.append((
                candle_low if side == "LONG" else candle_high,
                candle_end,
            ))

    if not extremes:
        return None
    return (
        min(extremes, key=lambda item: item[0])
        if side == "LONG"
        else max(extremes, key=lambda item: item[0])
    )


def _minute_structure_break_after_best(
    minute_candles: Sequence[Mapping[str, object]],
    *,
    side: str,
    best_price_time: datetime,
) -> bool:
    parsed_candles: list[tuple[datetime, Decimal, Decimal, Decimal]] = []
    for candle in minute_candles:
        candle_time = candle.get("date", candle.get("time"))
        try:
            candle_started_at = datetime.fromisoformat(
                str(candle_time).replace("Z", "+00:00")
            )
            candle_high = Decimal(str(candle["high"]))
            candle_low = Decimal(str(candle["low"]))
            candle_close = Decimal(str(candle["close"]))
        except (KeyError, InvalidOperation, TypeError, ValueError):
            continue
        if (
            candle_started_at.tzinfo is not None
            and candle_high.is_finite()
            and candle_low.is_finite()
            and candle_close.is_finite()
            and candle_low > 0
        ):
            parsed_candles.append((
                candle_started_at.astimezone(UTC),
                candle_high,
                candle_low,
                candle_close,
            ))

    parsed_candles.sort(key=lambda candle: candle[0])
    for previous, current in zip(parsed_candles, parsed_candles[1:]):
        candle_end = current[0] + timedelta(minutes=1)
        if candle_end <= best_price_time:
            continue
        if side == "SHORT" and current[3] < previous[2]:
            return True
        if side == "LONG" and current[3] > previous[1]:
            return True
    return False


def _trailing_entry_levels(
    *,
    side: str,
    current_price: Decimal,
    current_time: datetime,
    best_price: Decimal,
    best_price_time: datetime,
    minute_candles: Sequence[Mapping[str, object]],
    started_at: datetime,
    spread: Decimal,
    pip_size: Decimal,
) -> tuple[Decimal, datetime, Decimal, Decimal, bool]:
    distance = _adaptive_retracement_distance(
        minute_candles,
        spread=spread,
        pip_size=pip_size,
    )
    minute_extreme = _minute_extreme_after_start(
        minute_candles,
        side=side,
        started_at=started_at,
    )
    candidates = [
        (best_price, best_price_time),
        (current_price, current_time),
    ]
    if minute_extreme is not None:
        candidates.append(minute_extreme)
    best_price, best_price_time = (
        min(candidates, key=lambda item: item[0])
        if side == "LONG"
        else max(candidates, key=lambda item: item[0])
    )
    trigger_price = (
        best_price + distance if side == "LONG" else best_price - distance
    )
    price_retraced = (
        current_price >= trigger_price
        if side == "LONG"
        else current_price <= trigger_price
    )
    structure_broken = _minute_structure_break_after_best(
        minute_candles,
        side=side,
        best_price_time=best_price_time,
    )
    return (
        best_price,
        best_price_time,
        distance,
        trigger_price,
        price_retraced and structure_broken,
    )


def _cancel_global_signal_tracking(
    state: dict[str, object],
    now: datetime,
    reason: str,
) -> dict[str, object]:
    state["status"] = "cancelled"
    state["completedAt"] = now.astimezone(UTC).isoformat()
    state["cancelReason"] = reason
    return state


def _parse_global_signal_tracking_state(
    state: dict[str, object],
) -> tuple[Decimal, Decimal, datetime, datetime, list[dict[str, str]]]:
    try:
        best_price = Decimal(str(state["bestPrice"]))
        pip_size = Decimal(str(state["pipSize"]))
        started_at = datetime.fromisoformat(str(state["startedAt"]))
        best_price_time = datetime.fromisoformat(str(state["bestPriceTime"]))
        samples = state["samples"]
    except (KeyError, InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError("Persisted Global Signal entry state is invalid") from exc
    if (
        not best_price.is_finite()
        or best_price <= 0
        or not pip_size.is_finite()
        or pip_size <= 0
        or started_at.tzinfo is None
        or best_price_time.tzinfo is None
        or not isinstance(samples, list)
        or len(samples) > 256
        or any(
            not isinstance(sample, dict)
            or any(
                not isinstance(sample.get(key), str)
                for key in ("time", "price", "bestPrice", "triggerPrice")
            )
            for sample in samples
        )
    ):
        raise ValueError("Persisted Global Signal entry state is invalid")
    return (
        best_price,
        pip_size,
        started_at,
        best_price_time.astimezone(UTC),
        samples,
    )


def _resume_global_signal_tracking(
    state: dict[str, object],
    *,
    side: str,
    signal_time: str,
    settings_key: str,
    pip_size: object | None,
    now: datetime,
) -> tuple[
    dict[str, object],
    tuple[Decimal, Decimal, datetime, datetime, list[dict[str, str]]] | None,
    bool,
]:
    state_signal_time = state.get("signalTime")
    status = state.get("status")
    if (
        not isinstance(state_signal_time, str)
        or not state_signal_time
        or not isinstance(state.get("side"), str)
        or state.get("side") not in {"LONG", "SHORT"}
        or not isinstance(status, str)
        or status not in {"tracking", "triggered", "expired", "cancelled"}
    ):
        raise ValueError("Persisted Global Signal entry state is invalid")
    if state_signal_time != signal_time:
        return {}, None, True
    if state.get("algorithmVersion") != "minute-candle-v3":
        return {}, None, True
    if status != "tracking":
        return state, None, False
    if state.get("side") != side:
        return _cancel_global_signal_tracking(state, now, "signal_changed"), None, False
    if state.get("settingsKey") != settings_key:
        return _cancel_global_signal_tracking(state, now, "settings_changed"), None, False

    tracking_values = _parse_global_signal_tracking_state(state)
    if pip_size is not None:
        try:
            current_pip_size = Decimal(str(pip_size))
        except (InvalidOperation, TypeError, ValueError) as exc:
            raise ValueError(
                "Persisted Global Signal pip size changed during tracking"
            ) from exc
        if current_pip_size != tracking_values[1]:
            raise ValueError("Persisted Global Signal pip size changed during tracking")
    return state, tracking_values, False


def advance_global_signal_entry_tracking(
    tracking: Mapping[str, object] | None,
    *,
    side: str,
    signal_time: str,
    bid: object,
    ask: object,
    pip_size: object | None,
    minute_candles: Sequence[Mapping[str, object]],
    tracking_seconds: int | None = None,
    settings_key: str,
    now: datetime,
    quote_time: str,
    display_precision: int,
) -> tuple[dict[str, object], bool]:
    """Track entries until an aligned reversal or sharp-move trigger occurs."""
    _validate_global_signal_tracking_context(
        side=side,
        signal_time=signal_time,
        settings_key=settings_key,
        now=now,
        quote_time=quote_time,
        display_precision=display_precision,
    )
    bid_price, ask_price = _parse_global_signal_quote(bid, ask)

    current_price = ask_price if side == "LONG" else bid_price
    state = dict(tracking) if tracking is not None else {}
    should_start = not state
    tracking_values = None
    if state:
        state, tracking_values, should_start = _resume_global_signal_tracking(
            state,
            side=side,
            signal_time=signal_time,
            settings_key=settings_key,
            pip_size=pip_size,
            now=now,
        )
        if not should_start and tracking_values is None:
            return state, False

    if should_start:
        if pip_size is None:
            raise ValueError("Global Signal instrument pip size is unavailable")
        try:
            tracker_pip_size = Decimal(str(pip_size))
        except (InvalidOperation, TypeError, ValueError) as exc:
            raise ValueError("Global Signal instrument pip size is invalid") from exc
        if not tracker_pip_size.is_finite() or tracker_pip_size <= 0:
            raise ValueError("Global Signal instrument pip size is invalid")
        best_price = current_price
        best_price_time = datetime.fromisoformat(
            quote_time.replace("Z", "+00:00")
        ).astimezone(UTC)
        started_at = now.astimezone(UTC)
        samples: list[dict[str, str]] = []
    else:
        if tracking_values is None:
            raise ValueError("Persisted Global Signal entry state is invalid")
        (
            best_price,
            tracker_pip_size,
            started_at,
            best_price_time,
            samples,
        ) = tracking_values
        started_at = started_at.astimezone(UTC)

    quote_datetime = datetime.fromisoformat(
        quote_time.replace("Z", "+00:00")
    ).astimezone(UTC)

    state["minuteHistory"] = [
        {
            "time": str(candle.get("date", candle.get("time", ""))),
            "high": str(candle.get("high", "")),
            "low": str(candle.get("low", "")),
        }
        for candle in minute_candles[-20:]
    ]
    (
        best_price,
        best_price_time,
        distance,
        trigger_price,
        pullback_triggered,
    ) = _trailing_entry_levels(
        side=side,
        current_price=current_price,
        current_time=quote_datetime,
        best_price=best_price,
        best_price_time=best_price_time,
        minute_candles=minute_candles,
        started_at=started_at,
        spread=ask_price - bid_price,
        pip_size=tracker_pip_size,
    )
    sharp_triggered = _sharp_trend_entry_trigger(minute_candles, side)
    triggered = sharp_triggered or pullback_triggered
    trigger_reason = (
        "sharp_momentum"
        if sharp_triggered
        else "confirmed_pullback"
        if pullback_triggered
        else None
    )
    if sharp_triggered:
        trigger_price = current_price

    samples.append({
        "time": quote_time,
        "price": format(current_price, "f"),
        "bestPrice": format(best_price, "f"),
        "triggerPrice": format(trigger_price, "f"),
        "adaptiveDistance": format(distance, "f"),
    })
    state.update({
        "side": side,
        "signalTime": signal_time,
        "status": "triggered" if triggered else "tracking",
        "startedAt": started_at.isoformat(),
        "bestPriceTime": best_price_time.isoformat(),
        "quoteTime": quote_time,
        "currentPrice": format(current_price, "f"),
        "bestPrice": format(best_price, "f"),
        "bestPriceTime": best_price_time.isoformat(),
        "triggerPrice": format(trigger_price, "f"),
        "adaptiveDistance": format(distance, "f"),
        "pipSize": format(tracker_pip_size, "f"),
        "displayPrecision": display_precision,
        "algorithmVersion": "minute-candle-v3",
        "settingsKey": settings_key,
        "entryTrigger": trigger_reason,
        "samples": samples[-256:],
    })
    if triggered:
        state["completedAt"] = now.astimezone(UTC).isoformat()
    return state, triggered


def global_signal_transitions(
    points: Sequence[Mapping[str, object]],
    min_zone_candles: int,
) -> list[GlobalSignalTransition]:
    """Return causal transitions whose preceding non-neutral zone met its duration."""
    transitions: list[GlobalSignalTransition] = []
    previous_side: str | None = None
    previous_duration = 0

    for index, point in enumerate(points):
        side = point.get("side")
        if not isinstance(side, str) or side not in {"LONG", "SHORT"}:
            previous_side = None
            previous_duration = 0
            continue
        if side == previous_side:
            previous_duration += 1
            continue
        if previous_side is not None and previous_duration >= min_zone_candles:
            transitions.append({
                "index": index,
                "side": str(side),
                "previous_side": previous_side,
            })
        previous_side = str(side)
        previous_duration = 1

    return transitions


def global_signal_active_transition(
    points: Sequence[Mapping[str, object]],
    min_zone_candles: int,
) -> GlobalSignalTransition | None:
    if not points:
        return None
    current_side = points[-1].get("side")
    if not isinstance(current_side, str) or current_side not in {"LONG", "SHORT"}:
        return None
    transitions = global_signal_transitions(points, min_zone_candles)
    if not transitions or transitions[-1]["side"] != current_side:
        return None
    zone_start = len(points) - 1
    while zone_start > 0 and points[zone_start - 1].get("side") == current_side:
        zone_start -= 1
    return transitions[-1] if transitions[-1]["index"] == zone_start else None


def _advance_pending_entry(
    index: int,
    current_side: object,
    pending_side: str | None,
    pending_index: int | None,
    open_side: str | None,
    transition: GlobalSignalTransition | None,
) -> tuple[str | None, int | None, str | None]:
    if pending_side is None or pending_index is None:
        return pending_side, pending_index, None
    if not isinstance(current_side, str) or current_side not in {"LONG", "SHORT"}:
        return None, None, None
    if index >= pending_index:
        entry_side = pending_side if current_side == pending_side and open_side is None else None
        return None, None, entry_side
    if current_side != pending_side:
        if transition is None:
            return None, None, None
        return transition["side"], pending_index, None
    return pending_side, pending_index, None


def _profitable_return(open_side: str, entry_price: float, price: float) -> float:
    if open_side == "LONG":
        return (price - entry_price) / entry_price * 100
    return (entry_price - price) / entry_price * 100


def _signal_exit_return(
    open_side: str,
    entry_price: float,
    price: float,
    transition_side: str | None,
) -> float | None:
    if transition_side is None or transition_side == open_side:
        return None
    return _profitable_return(open_side, entry_price, price)


def _positive_finite_price(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        price = float(value)
    except (TypeError, ValueError):
        return None
    return price if math.isfinite(price) and price > 0 else None


def _history_price(close_prices: Sequence[float], index: int) -> float | None:
    if index >= len(close_prices):
        return None
    return _positive_finite_price(close_prices[index])


def _active_transition_side(
    current_side: object,
    transition: GlobalSignalTransition | None,
    active_side: str | None,
) -> str | None:
    if transition is not None:
        active_side = transition["side"]
    if not isinstance(current_side, str) or current_side not in {"LONG", "SHORT"}:
        return None
    return active_side if current_side == active_side else None


def _apply_reverse_profit_calculation(markers: list[dict[str, object]]) -> None:
    pending_exits: dict[str, dict[str, object]] = {}
    for marker in reversed(markers):
        signal_type = marker.get("signalType")
        if signal_type not in {"exit_long", "exit_short"}:
            if marker.get("blockedReason") == "open_position":
                continue
            if signal_type not in {"entry_long", "entry_short"}:
                continue
            entry_side = "LONG" if signal_type == "entry_long" else "SHORT"
            exit_marker = pending_exits.pop(entry_side, None)
            if exit_marker is None:
                continue
            entry_price = _positive_finite_price(marker.get("price"))
            exit_price = _positive_finite_price(exit_marker.get("price"))
            if entry_price is None or exit_price is None:
                continue
            exit_marker["profitPercent"] = _profitable_return(
                entry_side,
                entry_price,
                exit_price,
            )
            continue

        exit_side = "LONG" if signal_type == "exit_long" else "SHORT"
        pending_exits[exit_side] = marker


def global_signal_history(
    points: Sequence[Mapping[str, object]],
    close_prices: Sequence[float],
    min_zone_candles: int,
    regime_points: Sequence[Mapping[str, object]] | None = None,
) -> list[dict[str, object]]:
    """Simulate signal exits and calculate chart returns by matching trades backward."""
    transitions = global_signal_transitions(points, min_zone_candles)
    transition_by_index = {event["index"]: event for event in transitions}
    markers: list[dict[str, object]] = []
    open_side: str | None = None
    entry_price: float | None = None
    pending_side: str | None = None
    pending_index: int | None = None
    active_transition_side: str | None = None
    active_transition_allowed_by_regime = False

    def add_marker(index: int, side: str, signal_type: str, price: float, **extra: object) -> None:
        point = points[index]
        markers.append({
            "index": index,
            "side": "BUY" if side == "LONG" else "SELL",
            "signalType": signal_type,
            "price": price,
            "signalTime": point.get("endTime"),
            **extra,
        })

    for index, point in enumerate(points):
        price = _history_price(close_prices, index)
        if price is None:
            if index >= len(close_prices):
                break
            continue

        transition = transition_by_index.get(index)
        current_side = point.get("side")
        pending_side, pending_index, pending_entry = _advance_pending_entry(
            index,
            current_side,
            pending_side,
            pending_index,
            open_side,
            transition,
        )
        if pending_entry is not None and not global_signal_regime_allows_side(
            regime_points,
            pending_entry,
            index,
        ):
            pending_entry = None
        opened_this_candle = pending_entry is not None
        if pending_entry is not None:
            add_marker(index, pending_entry, f"entry_{pending_entry.lower()}", price)
            open_side = pending_entry
            entry_price = price

        active_transition_side = _active_transition_side(
            current_side,
            transition,
            active_transition_side,
        )
        if transition is not None:
            active_transition_allowed_by_regime = global_signal_transition_allowed_by_regime(
                transition,
                regime_points,
            )
        elif active_transition_side is None:
            active_transition_allowed_by_regime = False

        if transition is not None and open_side is None:
            if pending_side is not None:
                if global_signal_transition_allowed_by_regime(
                    transition,
                    regime_points,
                ):
                    pending_side = transition["side"]
                else:
                    pending_side = None
                    pending_index = None
                continue
            if not global_signal_transition_allowed_by_regime(
                transition,
                regime_points,
            ):
                continue
            pending_side = transition["side"]
            pending_index = index + 1
            continue

        if open_side is None or entry_price is None:
            continue

        profit_percent = _signal_exit_return(
            open_side,
            entry_price,
            price,
            active_transition_side,
        )
        if profit_percent is not None and profit_percent > 0:
            add_marker(
                index,
                open_side,
                f"exit_{open_side.lower()}",
                price,
            )
            open_side = None
            entry_price = None
            can_reenter = (
                active_transition_allowed_by_regime
                and active_transition_side is not None
                and global_signal_regime_allows_side(
                    regime_points,
                    active_transition_side,
                    index,
                )
            )
            pending_side = active_transition_side if can_reenter else None
            pending_index = index + 1 if can_reenter else None
            active_transition_side = None
            active_transition_allowed_by_regime = False
            continue
        if transition is not None and not opened_this_candle:
            add_marker(
                index,
                transition["side"],
                f"entry_{transition['side'].lower()}",
                price,
                blockedReason="open_position",
            )

    _apply_reverse_profit_calculation(markers)
    return markers
