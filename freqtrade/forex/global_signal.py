"""Global, strategy-independent signal rules."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from itertools import pairwise
from typing import TypedDict

import pandas as pd

from freqtrade.forex.features import add_supertrend
from freqtrade.forex.supertrend_filter import (
    candle_end_time,
    validate_supertrend_timeframe,
)


GLOBAL_SIGNAL_DEFAULT_EXTREMA_ORDER = 15
GLOBAL_SIGNAL_DEFAULTS = {
    "globalSignalEnabled": False,
    "globalSignalEma7FilterEnabled": True,
    "globalSignalEntryMomentumFilterEnabled": False,
    "globalSignalLossTrailingEnabled": False,
    "globalSignalPrimaryTimeframe": "M15",
    "globalSignalExtremaOrder": GLOBAL_SIGNAL_DEFAULT_EXTREMA_ORDER,
    "globalSignalExitMode": "normal",
    "globalSignalEntryMode": "trailing",
    "globalSignalEntryTrackingSeconds": 900,
}
GLOBAL_SIGNAL_MIN_EXTREMA_ORDER = 1
GLOBAL_SIGNAL_MAX_EXTREMA_ORDER = 100
GLOBAL_SIGNAL_HISTORY_CANDLES = 500
GLOBAL_SIGNAL_MIN_ENTRY_TRACKING_SECONDS = 15
GLOBAL_SIGNAL_MAX_ENTRY_TRACKING_SECONDS = 3600
INVERSE_ENTRY_SUPERTREND_ATR_PERIOD = 10
INVERSE_ENTRY_SUPERTREND_MULTIPLIER = 3.2
INVERSE_ENTRY_SUPERTREND_REQUIRED_CANDLES = 10
INVERSE_ENTRY_SUPERTREND_MINIMUM_HISTORY_CANDLES = 200
INVERSE_ENTRY_SUPERTREND_HISTORY_SIZE = 20
INVERSE_ENTRY_TRACKING_ALGORITHM = "minute-supertrend-v2"


class GlobalSignalSettings(TypedDict):
    enabled: bool
    ema7_filter_enabled: bool
    entry_momentum_filter_enabled: bool
    loss_trailing_enabled: bool
    primary_timeframe: str
    extrema_order: int
    exit_mode: str
    entry_mode: str
    entry_tracking_seconds: int


class GlobalSignalPoint(TypedDict):
    time: str
    endTime: str
    side: str
    close: str
    pivotTime: str | None
    pivotPrice: str | None
    confirmedAt: str | None
    extremumSide: str | None


class GlobalSignalAnalysis(TypedDict):
    currentSide: str
    points: list[GlobalSignalPoint]


class GlobalSignalTransition(TypedDict):
    index: int
    side: str
    previous_side: str


def _validate_global_signal_extrema_order(value: object) -> int:
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or not GLOBAL_SIGNAL_MIN_EXTREMA_ORDER
        <= value
        <= GLOBAL_SIGNAL_MAX_EXTREMA_ORDER
    ):
        raise ValueError(
            "globalSignalExtremaOrder must be an integer between 1 and 100"
        )
    return value


def validate_global_signal_settings(
    config: Mapping[str, object],
) -> GlobalSignalSettings:
    enabled = config.get("globalSignalEnabled", GLOBAL_SIGNAL_DEFAULTS["globalSignalEnabled"])
    if not isinstance(enabled, bool):
        raise ValueError("globalSignalEnabled must be a boolean")
    ema7_filter_enabled = config.get(
        "globalSignalEma7FilterEnabled",
        GLOBAL_SIGNAL_DEFAULTS["globalSignalEma7FilterEnabled"],
    )
    if not isinstance(ema7_filter_enabled, bool):
        raise ValueError("globalSignalEma7FilterEnabled must be a boolean")
    entry_momentum_filter_enabled = config.get(
        "globalSignalEntryMomentumFilterEnabled",
        GLOBAL_SIGNAL_DEFAULTS["globalSignalEntryMomentumFilterEnabled"],
    )
    if not isinstance(entry_momentum_filter_enabled, bool):
        raise ValueError("globalSignalEntryMomentumFilterEnabled must be a boolean")
    loss_trailing_enabled = config.get(
        "globalSignalLossTrailingEnabled",
        GLOBAL_SIGNAL_DEFAULTS["globalSignalLossTrailingEnabled"],
    )
    if not isinstance(loss_trailing_enabled, bool):
        raise ValueError("globalSignalLossTrailingEnabled must be a boolean")

    try:
        primary_timeframe = validate_supertrend_timeframe(
            config.get(
                "globalSignalPrimaryTimeframe",
                GLOBAL_SIGNAL_DEFAULTS["globalSignalPrimaryTimeframe"],
            )
        )
    except ValueError as exc:
        raise ValueError(f"Global Signal {exc}") from exc
    extrema_order = _validate_global_signal_extrema_order(
        config.get(
            "globalSignalExtremaOrder",
            GLOBAL_SIGNAL_DEFAULTS["globalSignalExtremaOrder"],
        )
    )
    exit_mode = config.get(
        "globalSignalExitMode", GLOBAL_SIGNAL_DEFAULTS["globalSignalExitMode"]
    )
    if not isinstance(exit_mode, str) or exit_mode not in {
        "normal",
        "signal",
        "signal_trailing",
    }:
        raise ValueError(
            "globalSignalExitMode must be normal, signal, or signal_trailing"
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
        "ema7_filter_enabled": ema7_filter_enabled,
        "entry_momentum_filter_enabled": entry_momentum_filter_enabled,
        "loss_trailing_enabled": loss_trailing_enabled,
        "primary_timeframe": primary_timeframe,
        "extrema_order": extrema_order,
        "exit_mode": exit_mode,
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


def global_signal_ema_close_series(
    primary_candle_times: Sequence[object],
    primary_timeframe: object,
    daily_candles: Sequence[Mapping[str, object]],
) -> list[Decimal | None]:
    """Return display-only D1 EMA(7) close values available at each candle close."""
    daily_values: list[tuple[datetime, Decimal]] = []
    for candle in daily_candles:
        if candle.get("complete") is False:
            continue
        raw_time = candle.get("date", candle.get("time"))
        try:
            candle_time = _parse_utc_datetime(raw_time)
            close = Decimal(str(candle["close"]))
        except (KeyError, InvalidOperation, TypeError, ValueError) as exc:
            raise ValueError("Global Signal daily candle data is invalid") from exc
        if not close.is_finite() or close <= 0:
            raise ValueError("Global Signal daily candle data is invalid")
        daily_values.append((candle_time, close))
    daily_values.sort(key=lambda candle: candle[0])
    if len(daily_values) < 7:
        raise ValueError("At least seven completed daily candles are required")

    alpha = Decimal(2) / Decimal(8)
    ema_close = daily_values[0][1]
    ema_values: list[tuple[datetime, Decimal]] = []
    for index, (candle_time, close) in enumerate(daily_values):
        if index:
            ema_close = alpha * close + (Decimal(1) - alpha) * ema_close
        ema_values.append((candle_time + timedelta(days=1), ema_close))

    values: list[Decimal | None] = []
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
        values.append(ema_values[daily_index][1] if daily_index >= 6 else None)
    return values


def global_signal_ema7_position(close_price: object, ema7_close: object | None) -> str:
    if ema7_close is None:
        raise ValueError("Completed daily EMA(7) is unavailable for the signal candle")
    try:
        close = Decimal(str(close_price))
        ema = Decimal(str(ema7_close))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError("Global Signal EMA(7) filter data is invalid") from exc
    if (
        not close.is_finite()
        or close <= 0
        or not ema.is_finite()
        or ema <= 0
    ):
        raise ValueError("Global Signal EMA(7) filter data is invalid")
    if close > ema:
        return "LONG"
    if close < ema:
        return "SHORT"
    return "NEUTRAL"


def global_signal_ema7_allows_side(
    close_price: object,
    ema7_close: object | None,
    side: str,
) -> bool:
    if side not in {"LONG", "SHORT"}:
        raise ValueError("Global Signal EMA(7) filter side must be LONG or SHORT")
    return global_signal_ema7_position(close_price, ema7_close) == side


def global_signal_entry_momentum_allows_side(
    primary_closes: Sequence[object],
    side: str,
) -> bool:
    """Require three consecutive completed primary closes advancing in ``side``."""
    if side not in {"LONG", "SHORT"}:
        raise ValueError("Global Signal entry momentum side must be LONG or SHORT")
    if len(primary_closes) < 4:
        return False
    try:
        closes = [Decimal(str(value)) for value in primary_closes[-4:]]
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError("Global Signal primary close data is invalid") from exc
    if any(not close.is_finite() or close <= 0 for close in closes):
        raise ValueError("Global Signal primary close data is invalid")
    return all(
        previous < current if side == "LONG" else previous > current
        for previous, current in pairwise(closes)
    )


def global_signal_extrema_analysis(
    primary_closes: Sequence[object],
    primary_candle_times: Sequence[object],
    primary_timeframe: object,
    order: int = GLOBAL_SIGNAL_DEFAULT_EXTREMA_ORDER,
) -> GlobalSignalAnalysis:
    if len(primary_closes) != len(primary_candle_times):
        raise ValueError(
            "Global Signal primary closes and times must have equal lengths"
        )
    order = _validate_global_signal_extrema_order(order)
    confirmation_candles = (order + 3) // 4

    closes: list[Decimal] = []
    for raw_close in primary_closes:
        try:
            close = Decimal(str(raw_close))
        except (InvalidOperation, TypeError, ValueError) as exc:
            raise ValueError("Global Signal primary candle data is invalid") from exc
        if not close.is_finite() or close <= 0:
            raise ValueError("Global Signal primary candle data is invalid")
        closes.append(close)

    confirmed_extrema: dict[int, tuple[int, str]] = {}
    for pivot_index in range(order, len(closes) - confirmation_candles):
        pivot_price = closes[pivot_index]
        neighbors = (
            *closes[pivot_index - order:pivot_index],
            *closes[
                pivot_index + 1:pivot_index + confirmation_candles + 1
            ],
        )
        if all(pivot_price < value for value in neighbors):
            confirmed_extrema[pivot_index + confirmation_candles] = (
                pivot_index,
                "LONG",
            )
        elif all(pivot_price > value for value in neighbors):
            confirmed_extrema[pivot_index + confirmation_candles] = (
                pivot_index,
                "SHORT",
            )

    points: list[GlobalSignalPoint] = []
    current_side = "NEUTRAL"
    for index, (close, raw_time) in enumerate(zip(
        closes,
        primary_candle_times,
        strict=True,
    )):
        try:
            candle_time = _parse_utc_datetime(raw_time)
            end_time = candle_end_time(raw_time, primary_timeframe)
        except (TypeError, ValueError) as exc:
            raise ValueError("Global Signal primary candle time is invalid") from exc

        pivot_time = None
        pivot_price = None
        confirmed_at = None
        extremum_side = None
        pivot = confirmed_extrema.get(index)
        if pivot is not None:
            pivot_index, extremum_side = pivot
            current_side = extremum_side
            pivot_time = _parse_utc_datetime(
                primary_candle_times[pivot_index]
            ).isoformat()
            pivot_price = format(closes[pivot_index], "f")
            confirmed_at = end_time.isoformat()

        points.append({
            "time": candle_time.isoformat(),
            "endTime": end_time.isoformat(),
            "side": current_side,
            "close": format(close, "f"),
            "pivotTime": pivot_time,
            "pivotPrice": pivot_price,
            "confirmedAt": confirmed_at,
            "extremumSide": extremum_side,
        })

    return {
        "currentSide": current_side,
        "points": points,
    }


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
    algorithm_version: str,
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
    if state.get("algorithmVersion") != algorithm_version:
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
    pivot_time: str | None = None,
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
    """Track a Global Signal entry until one-minute Supertrend confirms or time runs out."""
    _validate_global_signal_tracking_context(
        side=side,
        signal_time=signal_time,
        settings_key=settings_key,
        now=now,
        quote_time=quote_time,
        display_precision=display_precision,
    )
    bid_price, ask_price = _parse_global_signal_quote(bid, ask)
    if (
        isinstance(tracking_seconds, bool)
        or not isinstance(tracking_seconds, int)
        or tracking_seconds < 60
        or tracking_seconds > 3600
        or tracking_seconds % 60 != 0
    ):
        raise ValueError("Global Signal entry wait must be an integer from 1 to 60 minutes")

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
            algorithm_version=INVERSE_ENTRY_TRACKING_ALGORITHM,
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

    candles = pd.DataFrame(minute_candles)
    required_columns = {"date", "high", "low", "close"}
    if not required_columns.issubset(candles.columns):
        raise ValueError("Completed one-minute Supertrend candles are invalid")
    if "complete" in candles:
        candles = candles[candles["complete"] != False]  # noqa: E712
    candles = candles.sort_values("date").reset_index(drop=True)
    if len(candles) >= INVERSE_ENTRY_SUPERTREND_MINIMUM_HISTORY_CANDLES:
        add_supertrend(
            candles,
            INVERSE_ENTRY_SUPERTREND_ATR_PERIOD,
            INVERSE_ENTRY_SUPERTREND_MULTIPLIER,
        )
    else:
        candles["supertrend"] = float("nan")
        candles["st_dir"] = 0

    minute_history: list[dict[str, str]] = []
    candle_samples: list[dict[str, str]] = []
    for candle in candles.tail(INVERSE_ENTRY_SUPERTREND_HISTORY_SIZE).itertuples(
        index=False
    ):
        try:
            close = Decimal(str(candle.close))
            line = Decimal(str(candle.supertrend))
            direction = int(candle.st_dir)
            high = Decimal(str(candle.high))
            low = Decimal(str(candle.low))
        except (AttributeError, InvalidOperation, TypeError, ValueError):
            continue
        if not close.is_finite() or close <= 0 or not high.is_finite() or not low.is_finite():
            continue
        line_value = line if line.is_finite() else None
        candle_side = "LONG" if direction > 0 else "SHORT" if direction < 0 else "NEUTRAL"
        candle_timestamp = pd.Timestamp(candle.date)
        if candle_timestamp.tzinfo is None:
            candle_timestamp = candle_timestamp.tz_localize("UTC")
        else:
            candle_timestamp = candle_timestamp.tz_convert("UTC")
        time_value = candle_timestamp.isoformat().replace("+00:00", "Z")
        minute_history.append({
            "time": time_value,
            "high": format(high, "f"),
            "low": format(low, "f"),
            "close": format(close, "f"),
            "supertrend": format(line_value, "f") if line_value is not None else "",
            "side": candle_side,
        })
        candle_samples.append({
            "time": time_value,
            "price": format(close, "f"),
            "bestPrice": format(close, "f"),
            "triggerPrice": format(line_value if line_value is not None else close, "f"),
            "supertrend": format(line_value, "f") if line_value is not None else "",
            "supertrendSide": candle_side,
        })

    current_supertrend = (
        minute_history[-1]["supertrend"]
        if minute_history and minute_history[-1]["supertrend"]
        else None
    )
    supertrend_side = minute_history[-1]["side"] if minute_history else "NEUTRAL"
    confirmed_candles = 0
    expected_direction = 1 if side == "LONG" else -1
    for candle in reversed(list(candles.itertuples(index=False))):
        try:
            close = Decimal(str(candle.close))
            high = Decimal(str(candle.high))
            low = Decimal(str(candle.low))
            supertrend = Decimal(str(candle.supertrend))
            direction = int(candle.st_dir)
        except (AttributeError, InvalidOperation, TypeError, ValueError):
            break
        if (
            not all(value.is_finite() and value > 0 for value in (close, high, low, supertrend))
            or high < low
            or not low <= close <= high
            or direction != expected_direction
        ):
            break
        confirmed_candles += 1
        if confirmed_candles >= INVERSE_ENTRY_SUPERTREND_REQUIRED_CANDLES:
            confirmed_candles = INVERSE_ENTRY_SUPERTREND_REQUIRED_CANDLES
            break
    remaining_candles = (
        INVERSE_ENTRY_SUPERTREND_REQUIRED_CANDLES - confirmed_candles
    )
    expires_at = started_at + timedelta(seconds=tracking_seconds)
    triggered = (
        remaining_candles == 0
        and now.astimezone(UTC) <= expires_at
    )
    expired = not triggered and now.astimezone(UTC) >= expires_at
    if candle_samples:
        existing_sample_times = {sample["time"] for sample in samples}
        samples.extend(
            sample for sample in candle_samples
            if sample["time"] not in existing_sample_times
        )
    latest_line = (
        Decimal(current_supertrend)
        if current_supertrend is not None
        else current_price
    )
    if minute_history:
        latest_time = minute_history[-1]["time"]
        best_price_time = datetime.fromisoformat(
            latest_time.replace("Z", "+00:00")
        ).astimezone(UTC)
    state.update({
        "side": side,
        "signalTime": signal_time,
        "pivotTime": pivot_time,
        "status": "triggered" if triggered else "expired" if expired else "tracking",
        "startedAt": started_at.isoformat(),
        "expiresAt": expires_at.isoformat(),
        "trackingSeconds": tracking_seconds,
        "bestPriceTime": best_price_time.isoformat(),
        "quoteTime": quote_time,
        "currentPrice": format(current_price, "f"),
        "entrySpread": format(ask_price - bid_price, "f"),
        "bestPrice": format(current_price, "f"),
        "bestPriceTime": best_price_time.isoformat(),
        "triggerPrice": format(latest_line, "f"),
        "currentSupertrend": current_supertrend,
        "supertrendSide": supertrend_side,
        "supertrendAtrPeriod": INVERSE_ENTRY_SUPERTREND_ATR_PERIOD,
        "supertrendMultiplier": INVERSE_ENTRY_SUPERTREND_MULTIPLIER,
        "supertrendCandlesRequired": INVERSE_ENTRY_SUPERTREND_REQUIRED_CANDLES,
        "supertrendCandlesConfirmed": confirmed_candles,
        "supertrendCandlesRemaining": remaining_candles,
        "pipSize": format(tracker_pip_size, "f"),
        "displayPrecision": display_precision,
        "algorithmVersion": INVERSE_ENTRY_TRACKING_ALGORITHM,
        "settingsKey": settings_key,
        "entryTrigger": "supertrend_1m" if triggered else None,
        "minuteHistory": minute_history,
        "samples": samples[-256:],
    })
    if triggered or expired:
        state["completedAt"] = now.astimezone(UTC).isoformat()
    return state, triggered


def estimate_global_signal_entry_breakeven(
    tracking: Mapping[str, object],
    minute_candles: Sequence[Mapping[str, object]],
    *,
    observation_seconds: int = 86_400,
    extra_cost_pips: Decimal = Decimal("1"),
) -> dict[str, object]:
    """Estimate time to cover the entry/exit spread and additional trading costs."""
    side = tracking.get("side")
    if side not in {"LONG", "SHORT"}:
        raise ValueError("Global Signal breakeven side is invalid")
    try:
        raw_entry_time = datetime.fromisoformat(
            str(tracking["completedAt"]).replace("Z", "+00:00")
        )
        entry_price = Decimal(str(tracking["currentPrice"]))
        entry_spread = Decimal(str(tracking["entrySpread"]))
        pip_size = Decimal(str(tracking["pipSize"]))
    except (KeyError, InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError("Global Signal breakeven inputs are invalid") from exc
    if (
        not entry_price.is_finite()
        or entry_price <= 0
        or not entry_spread.is_finite()
        or entry_spread < 0
        or not pip_size.is_finite()
        or pip_size <= 0
        or not extra_cost_pips.is_finite()
        or extra_cost_pips < 0
        or isinstance(observation_seconds, bool)
        or not isinstance(observation_seconds, int)
        or observation_seconds <= 0
    ):
        raise ValueError("Global Signal breakeven cost or observation settings are invalid")
    if raw_entry_time.tzinfo is None:
        raise ValueError("Global Signal breakeven entry time must include a timezone")
    entry_time = raw_entry_time.astimezone(UTC)

    observation_ends_at = entry_time + timedelta(seconds=observation_seconds)
    target_move = entry_spread / Decimal("2") + pip_size * extra_cost_pips
    target_price = (
        entry_price + target_move if side == "LONG" else entry_price - target_move
    )
    first_candle_time = entry_time.replace(second=0, microsecond=0)
    if first_candle_time < entry_time:
        first_candle_time += timedelta(minutes=1)

    ordered_candles: list[tuple[datetime, Decimal, Decimal]] = []
    for candle in minute_candles:
        if candle.get("complete") is False:
            continue
        try:
            candle_time = datetime.fromisoformat(
                str(candle["time"]).replace("Z", "+00:00")
            ).astimezone(UTC)
            high = Decimal(str(candle["high"]))
            low = Decimal(str(candle["low"]))
        except (KeyError, InvalidOperation, TypeError, ValueError):
            continue
        if (
            candle_time < first_candle_time
            or candle_time >= observation_ends_at
            or not high.is_finite()
            or not low.is_finite()
            or low <= 0
            or high < low
        ):
            continue
        ordered_candles.append((candle_time, high, low))

    for candle_time, high, low in sorted(ordered_candles):
        reached = high >= target_price if side == "LONG" else low <= target_price
        if not reached:
            continue
        reached_at = min(candle_time + timedelta(minutes=1), observation_ends_at)
        return {
            "status": "reached",
            "reachedAt": reached_at.isoformat(),
            "elapsedSeconds": max(0, int((reached_at - entry_time).total_seconds())),
            "targetPrice": format(target_price, "f"),
            "checkedAt": observation_ends_at.isoformat(),
        }

    return {
        "status": "not_reached",
        "reachedAt": None,
        "elapsedSeconds": None,
        "targetPrice": format(target_price, "f"),
        "checkedAt": observation_ends_at.isoformat(),
    }


def global_signal_transitions(
    points: Sequence[Mapping[str, object]],
    min_zone_candles: int,
) -> list[GlobalSignalTransition]:
    """Return causal transitions whose preceding non-neutral zone met its duration."""
    transitions: list[GlobalSignalTransition] = []
    previous_side: str | None = None
    previous_duration = 0

    for index, point in enumerate(points):
        if "extremumSide" in point:
            extremum_side = point.get("extremumSide")
            if isinstance(extremum_side, str) and extremum_side in {"LONG", "SHORT"}:
                transitions.append({
                    "index": index,
                    "side": extremum_side,
                    "previous_side": "SHORT" if extremum_side == "LONG" else "LONG",
                })
            side = point.get("side")
            previous_side = (
                side if isinstance(side, str) and side in {"LONG", "SHORT"} else None
            )
            previous_duration = 1 if previous_side is not None else 0
            continue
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
    if any("extremumSide" in point for point in points):
        if not transitions or transitions[-1]["side"] != current_side:
            return None
        return transitions[-1]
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
    exit_mode: str = "signal",
    entry_filter_points: Sequence[Mapping[str, object]] | None = None,
) -> list[dict[str, object]]:
    """Simulate Global Signal entries and exits for chart history."""
    if exit_mode not in {"signal", "signal_trailing"}:
        raise ValueError("Global Signal history requires a signal-based exit mode")
    transitions = global_signal_transitions(points, min_zone_candles)
    transition_by_index = {event["index"]: event for event in transitions}
    markers: list[dict[str, object]] = []
    open_side: str | None = None
    entry_price: float | None = None
    pending_side: str | None = None
    pending_index: int | None = None
    pending_pivot_index: int | None = None
    active_transition_side: str | None = None
    active_transition_allowed_by_regime = False
    trailing_exit_started = False

    def add_marker(
        index: int,
        side: str,
        signal_type: str,
        price: float,
        *,
        pivot_index: int | None = None,
        **extra: object,
    ) -> None:
        point = points[index]
        pivot_point = points[pivot_index] if pivot_index is not None else point
        marker = {
            "index": index,
            "side": "BUY" if side == "LONG" else "SELL",
            "signalType": signal_type,
            "price": price,
            "signalTime": point.get("endTime"),
            **extra,
        }
        pivot_time = pivot_point.get("pivotTime")
        pivot_price = pivot_point.get("pivotPrice")
        if isinstance(pivot_time, str) and isinstance(pivot_price, str):
            marker["pivotTime"] = pivot_time
            marker["pivotPrice"] = pivot_price
            confirmation_time = pivot_point.get("endTime")
            confirmation_price = pivot_point.get("close")
            if isinstance(confirmation_time, str):
                marker["confirmationTime"] = confirmation_time
            if isinstance(confirmation_price, str):
                marker["confirmationPrice"] = confirmation_price
        markers.append(marker)

    for index, point in enumerate(points):
        price = _history_price(close_prices, index)
        if price is None:
            if index >= len(close_prices):
                break
            continue

        transition = transition_by_index.get(index)
        current_side = point.get("side")
        pending_signal_pivot_index = pending_pivot_index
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
            add_marker(
                index,
                pending_entry,
                f"entry_{pending_entry.lower()}",
                price,
                pivot_index=pending_signal_pivot_index,
            )
            open_side = pending_entry
            entry_price = price
            pending_pivot_index = None
        elif pending_side is None:
            pending_pivot_index = None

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
                if not global_signal_regime_allows_side(
                    entry_filter_points,
                    transition["side"],
                    transition["index"],
                ):
                    add_marker(
                        index,
                        transition["side"],
                        f"entry_{transition['side'].lower()}",
                        price,
                        blockedReason="ema7_position",
                    )
                    pending_side = None
                    pending_index = None
                    pending_pivot_index = None
                    continue
                if global_signal_transition_allowed_by_regime(
                    transition,
                    regime_points,
                ):
                    pending_side = transition["side"]
                    pending_pivot_index = index
                else:
                    pending_side = None
                    pending_index = None
                    pending_pivot_index = None
                continue
            if not global_signal_regime_allows_side(
                entry_filter_points,
                transition["side"],
                transition["index"],
            ):
                add_marker(
                    index,
                    transition["side"],
                    f"entry_{transition['side'].lower()}",
                    price,
                    blockedReason="ema7_position",
                )
                continue
            if not global_signal_transition_allowed_by_regime(
                transition,
                regime_points,
            ):
                continue
            pending_side = transition["side"]
            pending_index = index + 1
            pending_pivot_index = index
            continue

        if open_side is None or entry_price is None:
            continue

        reversal_allowed_by_regime = (
            active_transition_allowed_by_regime
            and active_transition_side is not None
            and global_signal_regime_allows_side(
                regime_points,
                active_transition_side,
                index,
            )
        )
        if (
            exit_mode == "signal_trailing"
            and not trailing_exit_started
            and reversal_allowed_by_regime
            and active_transition_side != open_side
        ):
            add_marker(
                index,
                open_side,
                f"trailing_exit_{open_side.lower()}",
                price,
            )
            trailing_exit_started = True
            continue

        profit_percent = _signal_exit_return(
            open_side,
            entry_price,
            price,
            active_transition_side,
        )
        if (
            exit_mode == "signal"
            and profit_percent is not None
            and profit_percent > 0
            and reversal_allowed_by_regime
        ):
            add_marker(
                index,
                open_side,
                f"exit_{open_side.lower()}",
                price,
            )
            open_side = None
            entry_price = None
            can_reenter = reversal_allowed_by_regime
            pending_side = active_transition_side if can_reenter else None
            pending_index = index + 1 if can_reenter else None
            pending_pivot_index = index if can_reenter else None
            active_transition_side = None
            active_transition_allowed_by_regime = False
            continue
        if (
            transition is not None
            and not opened_this_candle
            and global_signal_transition_allowed_by_regime(
                transition,
                regime_points,
            )
        ):
            add_marker(
                index,
                transition["side"],
                f"entry_{transition['side'].lower()}",
                price,
                blockedReason="open_position",
            )

    _apply_reverse_profit_calculation(markers)
    return markers
