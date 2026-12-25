"""Account-wide trailing-stop calculations for open OANDA trades."""

from __future__ import annotations

import math
from dataclasses import dataclass
from decimal import (
    ROUND_CEILING,
    ROUND_DOWN,
    ROUND_FLOOR,
    ROUND_HALF_UP,
    Decimal,
    InvalidOperation,
)
from typing import Any, Sequence

import pandas as pd

from freqtrade.forex.models import OandaCandle, OandaInstrument, OandaPrice

VIRTUAL_STOP_COMMENT_MARKER = "|vsl1:"
EMERGENCY_STOP_MULTIPLIER = Decimal(3)


@dataclass(frozen=True)
class TrailingProfile:
    activation_offset_pips: Decimal
    gap_pips: Decimal
    time_multiplier: Decimal


@dataclass(frozen=True)
class AutomaticTrailingParameters:
    activation_offset_pips: Decimal
    initial_gap_pips: Decimal
    cycle_minutes: int
    atr_m5: Decimal
    atr_h1: Decimal
    atr_d1: Decimal
    sma_high_h4: Decimal
    sma_low_h4: Decimal
    channel_position_percent: Decimal
    directional_multiplier: Decimal
    reference_price: Decimal
    completed_m5_candles: int
    completed_h1_candles: int
    completed_d1_candles: int
    completed_h4_candles: int


@dataclass(frozen=True)
class ProtectionUpdate:
    kind: str
    value: str


@dataclass(frozen=True)
class PeakProtectionDecision:
    action: str
    distance_to_peak_pips: Decimal
    minimum_distance: Decimal
    stop_price: Decimal | None = None


@dataclass(frozen=True)
class SwingStructureAnalysis:
    daily_direction: str | None
    hourly_direction: str | None
    approved_side: str | None


@dataclass(frozen=True)
class BrokerStopReconciliation:
    status: str
    fixed_price: Decimal | None = None
    trailing_distance: Decimal | None = None
    reason: str | None = None


def reconcile_broker_stop(
    trade: dict[str, Any],
    *,
    fixed_price: Decimal | None = None,
    trailing_distance: Decimal | None = None,
) -> BrokerStopReconciliation:
    """Compare a requested stop update with the broker Trade snapshot.

    This is informational for take-profit-only updates: no fixed or trailing
    stop is expected unless the caller supplies one.
    """
    if fixed_price is not None and trailing_distance is not None:
        raise ValueError("A fixed stop and trailing stop cannot be reconciled together")

    if fixed_price is not None:
        stop = trade.get("stopLossOrder")
        if not isinstance(stop, dict) or stop.get("price") is None:
            return BrokerStopReconciliation(
                status="missing",
                fixed_price=fixed_price,
                reason="Broker trade has no fixed stop-loss order",
            )
        try:
            broker_price = Decimal(str(stop["price"]))
        except (InvalidOperation, TypeError, ValueError) as exc:
            return BrokerStopReconciliation(
                status="invalid",
                fixed_price=fixed_price,
                reason=f"Broker fixed stop price is invalid: {exc}",
            )
        if broker_price != fixed_price:
            return BrokerStopReconciliation(
                status="mismatch",
                fixed_price=fixed_price,
                reason=(
                    f"Broker fixed stop is {broker_price}, expected {fixed_price}"
                ),
            )
        return BrokerStopReconciliation(status="confirmed", fixed_price=fixed_price)

    if trailing_distance is not None:
        trailing = trade.get("trailingStopLossOrder")
        if not isinstance(trailing, dict) or trailing.get("distance") is None:
            return BrokerStopReconciliation(
                status="missing",
                trailing_distance=trailing_distance,
                reason="Broker trade has no trailing-stop-loss order",
            )
        try:
            broker_distance = Decimal(str(trailing["distance"]))
        except (InvalidOperation, TypeError, ValueError) as exc:
            return BrokerStopReconciliation(
                status="invalid",
                trailing_distance=trailing_distance,
                reason=f"Broker trailing stop distance is invalid: {exc}",
            )
        if broker_distance != trailing_distance:
            return BrokerStopReconciliation(
                status="mismatch",
                trailing_distance=trailing_distance,
                reason=(
                    f"Broker trailing distance is {broker_distance}, "
                    f"expected {trailing_distance}"
                ),
            )
        return BrokerStopReconciliation(
            status="confirmed",
            trailing_distance=trailing_distance,
        )

    return BrokerStopReconciliation(status="confirmed")


def emergency_stop_price(
    entry_price: Decimal,
    trigger_price: Decimal,
    side: str,
    display_precision: int,
) -> Decimal:
    if (
        not entry_price.is_finite()
        or entry_price <= 0
        or not trigger_price.is_finite()
        or trigger_price <= 0
        or isinstance(display_precision, bool)
        or not isinstance(display_precision, int)
        or display_precision < 0
        or side not in {"BUY", "SELL"}
    ):
        raise ValueError("Virtual stop prices or instrument precision are invalid")
    if (side == "BUY" and trigger_price >= entry_price) or (
        side == "SELL" and trigger_price <= entry_price
    ):
        raise ValueError("Virtual stop trigger must be beyond entry in the adverse direction")
    distance = abs(entry_price - trigger_price) * EMERGENCY_STOP_MULTIPLIER
    emergency = entry_price - distance if side == "BUY" else entry_price + distance
    if emergency <= 0:
        raise ValueError("Emergency stop price must be positive")
    precision_step = Decimal(1).scaleb(-display_precision)
    emergency = emergency.quantize(
        precision_step,
        rounding=ROUND_FLOOR if side == "BUY" else ROUND_CEILING,
    )
    if (side == "BUY" and emergency >= trigger_price) or (
        side == "SELL" and emergency <= trigger_price
    ):
        raise ValueError("Emergency stop must remain beyond the virtual stop trigger")
    return emergency


def virtual_stop_order_comment(
    comment: str,
    trigger_price: Decimal,
    *,
    refresh_daily_volatility: bool,
) -> str:
    suffix = (
        f"{VIRTUAL_STOP_COMMENT_MARKER}{format(trigger_price, 'f')}:"
        f"{'d' if refresh_daily_volatility else 's'}"
    )
    return f"{comment[: max(0, 100 - len(suffix))]}{suffix}"


def virtual_stop_from_trade_comment(
    trade: dict[str, Any],
) -> tuple[Decimal, bool] | None:
    extensions = trade.get("tradeClientExtensions") or trade.get("clientExtensions") or {}
    if not isinstance(extensions, dict):
        return None
    comment = extensions.get("comment")
    if not isinstance(comment, str) or VIRTUAL_STOP_COMMENT_MARKER not in comment:
        return None
    marker = comment.rsplit(VIRTUAL_STOP_COMMENT_MARKER, 1)[1].split("|", 1)[0]
    parts = marker.split(":")
    if len(parts) != 2 or parts[1] not in {"d", "s"}:
        raise ValueError("Broker virtual-stop marker is invalid")
    try:
        trigger_price = Decimal(parts[0])
    except (InvalidOperation, ValueError) as exc:
        raise ValueError("Broker virtual-stop marker is invalid") from exc
    if not trigger_price.is_finite() or trigger_price <= 0:
        raise ValueError("Broker virtual-stop marker is invalid")
    return trigger_price, parts[1] == "d"


def virtual_stop_triggered(
    side: str,
    bid: Decimal,
    ask: Decimal,
    stop_price: Decimal,
) -> bool:
    if (
        side not in {"BUY", "SELL"}
        or not bid.is_finite()
        or not ask.is_finite()
        or not stop_price.is_finite()
        or bid <= 0
        or ask < bid
        or stop_price <= 0
    ):
        raise ValueError("Virtual stop trigger received invalid side or prices")
    return bid <= stop_price if side == "BUY" else ask >= stop_price


def global_stop_loss_extension_price(
    trade: dict[str, Any],
    quote: OandaPrice,
    instrument: OandaInstrument,
    *,
    configured_distance_pips: Decimal,
    filter_direction: str | None,
    daily_is_neutral: bool,
    already_extended: bool,
) -> str | None:
    if already_extended or trade.get("trailingStopLossOrder"):
        return None
    side_units = Decimal(str(trade.get("currentUnits", "0")))
    if not side_units:
        return None
    trade_side = "LONG" if side_units > 0 else "SHORT"
    if filter_direction != trade_side and not daily_is_neutral:
        return None
    stop_order = trade.get("stopLossOrder")
    if not isinstance(stop_order, dict) or stop_order.get("price") is None:
        return None

    entry_price = Decimal(str(trade.get("price", "")))
    stop_price = Decimal(str(stop_order["price"]))
    if (
        not entry_price.is_finite()
        or entry_price <= 0
        or not stop_price.is_finite()
        or stop_price <= 0
        or not configured_distance_pips.is_finite()
        or configured_distance_pips <= 0
    ):
        raise ValueError("Global stop-loss extension received invalid trade prices")

    precision_step = Decimal(1).scaleb(-instrument.display_precision)
    is_long = trade_side == "LONG"
    stop_rounding = ROUND_FLOOR if is_long else ROUND_CEILING
    original_distance = configured_distance_pips * instrument.pip_size
    original_stop = entry_price + (original_distance if not is_long else -original_distance)
    original_stop = original_stop.quantize(precision_step, rounding=stop_rounding)
    if stop_price != original_stop:
        return None

    executable_price = quote.bid if is_long else quote.ask
    distance_to_stop_pips = (
        (executable_price - stop_price) if is_long else (stop_price - executable_price)
    ) / instrument.pip_size
    if not Decimal(0) < distance_to_stop_pips <= Decimal(10):
        return None

    extended_distance = (configured_distance_pips + Decimal(15)) * instrument.pip_size
    extended_stop = entry_price + (extended_distance if not is_long else -extended_distance)
    extended_stop = extended_stop.quantize(precision_step, rounding=stop_rounding)
    if extended_stop <= 0:
        raise ValueError("Global stop-loss extension produced an invalid stop price")
    return format(extended_stop, f".{instrument.display_precision}f")


def _confirmed_swing_direction(candles: pd.DataFrame) -> str | None:
    if candles.empty:
        return None
    if not {"high", "low"}.issubset(candles.columns):
        raise ValueError("Swing analysis requires candle high and low prices")

    ordered = candles.sort_values("date") if "date" in candles.columns else candles
    highs = pd.to_numeric(ordered["high"], errors="coerce").tolist()
    lows = pd.to_numeric(ordered["low"], errors="coerce").tolist()
    if any(
        not math.isfinite(float(high))
        or not math.isfinite(float(low))
        or float(low) <= 0
        or float(high) < float(low)
        for high, low in zip(highs, lows, strict=True)
    ):
        raise ValueError("Swing analysis received invalid candle prices")

    confirmed_highs: list[float] = []
    confirmed_lows: list[float] = []
    confirmation_bars = 2
    for index in range(confirmation_bars, len(ordered) - confirmation_bars):
        left = index - confirmation_bars
        right = index + confirmation_bars + 1
        neighbor_highs = highs[left:index] + highs[index + 1:right]
        neighbor_lows = lows[left:index] + lows[index + 1:right]
        high = float(highs[index])
        low = float(lows[index])
        if high > max(float(value) for value in neighbor_highs):
            confirmed_highs.append(high)
        if low < min(float(value) for value in neighbor_lows):
            confirmed_lows.append(low)

    if len(confirmed_highs) < 2 or len(confirmed_lows) < 2:
        return None
    higher_highs = confirmed_highs[-1] > confirmed_highs[-2]
    higher_lows = confirmed_lows[-1] > confirmed_lows[-2]
    lower_highs = confirmed_highs[-1] < confirmed_highs[-2]
    lower_lows = confirmed_lows[-1] < confirmed_lows[-2]
    if higher_highs and higher_lows:
        return "LONG"
    if lower_highs and lower_lows:
        return "SHORT"
    return None


def analyze_swing_structure(
    daily_candles: pd.DataFrame,
    hourly_candles: pd.DataFrame,
) -> SwingStructureAnalysis:
    daily_direction = _confirmed_swing_direction(daily_candles)
    hourly_direction = _confirmed_swing_direction(hourly_candles)
    approved_side = (
        daily_direction
        if daily_direction is not None and daily_direction == hourly_direction
        else None
    )
    return SwingStructureAnalysis(
        daily_direction=daily_direction,
        hourly_direction=hourly_direction,
        approved_side=approved_side,
    )


def trailing_time_multiplier(elapsed_seconds: float, cycle_minutes: int) -> Decimal:
    if cycle_minutes <= 0:
        raise ValueError("Trailing time cycle must be positive")
    cycle_seconds = Decimal(cycle_minutes * 60)
    elapsed = max(Decimal(0), Decimal(str(elapsed_seconds)))
    return max(Decimal(0), Decimal(1) - elapsed / cycle_seconds)


def trailing_profile(
    elapsed_seconds: float,
    cycle_minutes: int,
    activation_offset_pips: Decimal,
    gap_pips: Decimal,
) -> TrailingProfile:
    multiplier = trailing_time_multiplier(elapsed_seconds, cycle_minutes)
    return TrailingProfile(
        activation_offset_pips=activation_offset_pips * multiplier,
        gap_pips=gap_pips * multiplier,
        time_multiplier=multiplier,
    )


def _completed_atr(
    candles: Sequence[OandaCandle],
    period: int = 14,
) -> tuple[Decimal, int]:
    completed = sorted(
        (candle for candle in candles if bool(candle.complete)),
        key=lambda candle: candle.time,
    )
    if len(completed) < period + 1:
        raise ValueError(
            f"Automatic trailing needs at least {period + 1} completed candles"
        )

    true_ranges: list[Decimal] = []
    previous_close: Decimal | None = None
    for candle in completed:
        high = Decimal(str(candle.high))
        low = Decimal(str(candle.low))
        close = Decimal(str(candle.close))
        if (
            not high.is_finite()
            or not low.is_finite()
            or not close.is_finite()
            or low <= 0
            or high < low
            or not low <= close <= high
            or close <= 0
        ):
            raise ValueError("Automatic trailing received invalid candle prices")
        if previous_close is not None:
            true_ranges.append(
                max(high - low, abs(high - previous_close), abs(low - previous_close))
            )
        previous_close = close

    if len(true_ranges) < period:
        raise ValueError("Automatic trailing has insufficient ATR history")
    atr = sum(true_ranges[:period], Decimal(0)) / Decimal(period)
    for true_range in true_ranges[period:]:
        atr = (atr * Decimal(period - 1) + true_range) / Decimal(period)
    if not atr.is_finite() or atr <= 0:
        raise ValueError("Automatic trailing ATR must be finite and positive")
    return atr, len(completed)


def _completed_sma_channel(
    candles: Sequence[OandaCandle],
    period: int = 6,
) -> tuple[Decimal, Decimal, int]:
    completed = sorted(
        (candle for candle in candles if bool(candle.complete)),
        key=lambda candle: candle.time,
    )
    if len(completed) < period:
        raise ValueError(
            f"Automatic trailing needs at least {period} completed H4 candles"
        )

    recent = completed[-period:]
    for candle in recent:
        high = Decimal(str(candle.high))
        low = Decimal(str(candle.low))
        close = Decimal(str(candle.close))
        if (
            not high.is_finite()
            or not low.is_finite()
            or not close.is_finite()
            or low <= 0
            or high < low
            or not low <= close <= high
            or close <= 0
        ):
            raise ValueError("Automatic trailing received invalid H4 candle prices")

    sma_high = sum(
        (Decimal(str(candle.high)) for candle in recent),
        Decimal(0),
    ) / Decimal(period)
    sma_low = sum(
        (Decimal(str(candle.low)) for candle in recent),
        Decimal(0),
    ) / Decimal(period)
    if not sma_high.is_finite() or not sma_low.is_finite() or sma_high <= sma_low:
        raise ValueError("Automatic trailing SMA channel must have a positive width")
    return sma_high, sma_low, len(completed)


def automatic_trailing_parameters(
    m5_candles: Sequence[OandaCandle],
    h1_candles: Sequence[OandaCandle],
    d1_candles: Sequence[OandaCandle],
    h4_candles: Sequence[OandaCandle],
    instrument: OandaInstrument,
    *,
    side: str,
    reference_price: Decimal,
) -> AutomaticTrailingParameters:
    if not instrument.pip_size.is_finite() or instrument.pip_size <= 0:
        raise ValueError("Automatic trailing requires valid instrument pip metadata")
    if side not in {"BUY", "SELL"}:
        raise ValueError("Automatic trailing side must be BUY or SELL")
    if not reference_price.is_finite() or reference_price <= 0:
        raise ValueError("Automatic trailing requires a valid reference price")

    atr_m5, completed_m5 = _completed_atr(m5_candles)
    atr_h1, completed_h1 = _completed_atr(h1_candles)
    atr_d1, completed_d1 = _completed_atr(d1_candles)
    sma_high_h4, sma_low_h4, completed_h4 = _completed_sma_channel(h4_candles)
    channel_position = min(
        Decimal(1),
        max(
            Decimal(0),
            (reference_price - sma_low_h4) / (sma_high_h4 - sma_low_h4),
        ),
    )
    directional_multiplier = (
        Decimal("1.5") - channel_position
        if side == "BUY"
        else Decimal("0.5") + channel_position
    )
    channel_position_percent = (channel_position * Decimal(100)).quantize(
        Decimal("0.1"),
        rounding=ROUND_HALF_UP,
    )
    pip_size = instrument.pip_size
    one_tenth_pip = Decimal("0.1")
    activation_offset = (
        atr_h1 / pip_size * directional_multiplier
    ).quantize(
        one_tenth_pip,
        rounding=ROUND_CEILING,
    )
    minimum_gap = minimum_trailing_stop_distance(instrument)
    maximum_pips = Decimal(10000)
    minimum_gap_pips = minimum_gap / pip_size
    if minimum_gap_pips > maximum_pips:
        raise ValueError("OANDA minimum trailing distance exceeds the supported pip range")
    initial_gap = max(
        atr_m5 * Decimal(2) * directional_multiplier,
        minimum_gap,
    ) / pip_size
    initial_gap = initial_gap.quantize(one_tenth_pip, rounding=ROUND_CEILING)
    if instrument.maximum_trailing_stop_distance is not None:
        precision_step = Decimal(1).scaleb(-instrument.display_precision)
        maximum_distance = instrument.maximum_trailing_stop_distance.quantize(
            precision_step,
            rounding=ROUND_DOWN,
        )
        maximum_gap = maximum_distance / pip_size
        if maximum_gap < minimum_gap_pips:
            raise ValueError("OANDA trailing-distance limits are inconsistent")
        initial_gap = min(initial_gap, maximum_gap)
    activation_offset = min(activation_offset, maximum_pips)
    initial_gap = min(initial_gap, maximum_pips)

    raw_cycle = atr_d1 / atr_h1 * Decimal(60)
    rounded_cycle = (
        (raw_cycle / Decimal(15)).quantize(Decimal(1), rounding=ROUND_HALF_UP)
        * Decimal(15)
    )
    cycle_minutes = int(min(max(rounded_cycle, Decimal(15)), Decimal(4320)))
    return AutomaticTrailingParameters(
        activation_offset_pips=activation_offset,
        initial_gap_pips=initial_gap,
        cycle_minutes=cycle_minutes,
        atr_m5=atr_m5,
        atr_h1=atr_h1,
        atr_d1=atr_d1,
        sma_high_h4=sma_high_h4,
        sma_low_h4=sma_low_h4,
        channel_position_percent=channel_position_percent,
        directional_multiplier=directional_multiplier,
        reference_price=reference_price,
        completed_m5_candles=completed_m5,
        completed_h1_candles=completed_h1,
        completed_d1_candles=completed_d1,
        completed_h4_candles=completed_h4,
    )


def favorable_profit_pips(
    trade: dict[str, Any],
    quote: OandaPrice,
    instrument: OandaInstrument,
) -> Decimal:
    units = Decimal(str(trade.get("currentUnits", "0")))
    entry = Decimal(str(trade.get("price", "")))
    if not units or not entry.is_finite() or entry <= 0:
        raise ValueError("OANDA returned invalid trade units or entry price")
    executable_price = quote.bid if units > 0 else quote.ask
    signed_move = executable_price - entry if units > 0 else entry - executable_price
    return signed_move / instrument.pip_size


def best_favorable_price(
    trade_side: str,
    current_price: Decimal,
    candle_extremes: list[Decimal],
    previous_peak: Decimal | None = None,
) -> Decimal:
    normalized_side = trade_side.upper()
    if normalized_side not in {"LONG", "SHORT"}:
        raise ValueError("Trade side must be LONG or SHORT")
    prices = [current_price, *candle_extremes]
    if previous_peak is not None:
        prices.append(previous_peak)
    if any(not price.is_finite() or price <= 0 for price in prices):
        raise ValueError("Favorable peak prices must be finite and positive")
    return max(prices) if normalized_side == "LONG" else min(prices)


def minimum_trailing_stop_distance(instrument: OandaInstrument) -> Decimal:
    precision_step = Decimal(1).scaleb(-instrument.display_precision)
    return instrument.round_trailing_stop_distance(
        max(
            precision_step,
            instrument.minimum_trailing_stop_distance or Decimal(0),
        )
    )


def near_peak_profit_protection(
    trade: dict[str, Any],
    quote: OandaPrice,
    instrument: OandaInstrument,
    best_price: Decimal,
    unrealized_pl: Decimal | None,
    *,
    cycle_complete: bool,
) -> PeakProtectionDecision | None:
    units = Decimal(str(trade.get("currentUnits", "0")))
    if not units or unrealized_pl is None or not unrealized_pl.is_finite() or unrealized_pl <= 0:
        return None

    entry_price = Decimal(str(trade.get("price", "")))
    if not entry_price.is_finite() or entry_price <= 0:
        raise ValueError("OANDA returned an invalid trade entry price")
    if not best_price.is_finite() or best_price <= 0:
        raise ValueError("OANDA returned an invalid favorable peak price")
    is_long = units > 0
    executable_price = quote.bid if is_long else quote.ask
    precision_step = Decimal(1).scaleb(-instrument.display_precision)
    requested_minimum = max(
        precision_step,
        instrument.minimum_trailing_stop_distance or Decimal(0),
    )
    maximum_distance = instrument.maximum_trailing_stop_distance
    can_place_trailing_stop = (
        maximum_distance is None or requested_minimum <= maximum_distance
    )
    minimum_distance = (
        minimum_trailing_stop_distance(instrument)
        if can_place_trailing_stop
        else requested_minimum.quantize(precision_step, rounding=ROUND_CEILING)
    )
    pullback = max(
        Decimal(0),
        best_price - executable_price if is_long else executable_price - best_price,
    )
    distance_to_peak_pips = pullback / instrument.pip_size
    if pullback > minimum_distance:
        return None

    stop_price = (
        executable_price - minimum_distance
        if is_long
        else executable_price + minimum_distance
    )
    stop_price = stop_price.quantize(
        precision_step,
        rounding=ROUND_FLOOR if is_long else ROUND_CEILING,
    )
    stop_locks_profit = stop_price > entry_price if is_long else stop_price < entry_price
    existing_order = trade.get("trailingStopLossOrder") or trade.get("stopLossOrder") or {}
    existing_stop = None
    if isinstance(existing_order, dict):
        raw_stop = existing_order.get(
            "trailingStopValue" if trade.get("trailingStopLossOrder") else "price"
        )
        if raw_stop is not None:
            existing_stop = Decimal(str(raw_stop))
            if not existing_stop.is_finite() or existing_stop <= 0:
                raise ValueError("OANDA returned an invalid existing stop price")
    existing_locks_profit = (
        existing_stop is not None
        and (existing_stop > entry_price if is_long else existing_stop < entry_price)
    )
    if existing_locks_profit and (
        not stop_locks_profit
        or (existing_stop >= stop_price if is_long else existing_stop <= stop_price)
    ):
        return PeakProtectionDecision(
            "already_protected",
            distance_to_peak_pips,
            minimum_distance,
            existing_stop,
        )
    if not stop_locks_profit or not can_place_trailing_stop:
        if not cycle_complete:
            return PeakProtectionDecision(
                "wait",
                distance_to_peak_pips,
                minimum_distance,
                stop_price,
            )
        return PeakProtectionDecision(
            "close",
            distance_to_peak_pips,
            minimum_distance,
            stop_price,
        )
    return PeakProtectionDecision(
        "trail",
        distance_to_peak_pips,
        minimum_distance,
        stop_price,
    )


def adaptive_trailing_distance(
    candles: pd.DataFrame,
    instrument: OandaInstrument,
    *,
    gap_pips: Decimal,
    profit_pips: Decimal,
    activation_offset_pips: Decimal,
    require_profit_lock: bool = True,
) -> Decimal:
    if len(candles) < 2:
        raise ValueError("At least two completed candles are required for trailing-stop ATR")
    high = candles["high"].astype(float)
    low = candles["low"].astype(float)
    close = candles["close"].astype(float)
    true_range = pd.concat(
        (
            high - low,
            (high - close.shift()).abs(),
            (low - close.shift()).abs(),
        ),
        axis=1,
    ).max(axis=1)
    atr = true_range.ewm(alpha=1 / 14, adjust=False, min_periods=2).mean().iloc[-1]
    if not math.isfinite(atr) or atr <= 0:
        raise ValueError("A valid ATR could not be calculated for the trailing stop")

    precision_step = Decimal(1).scaleb(-instrument.display_precision)
    minimum_distance = minimum_trailing_stop_distance(instrument)
    configured_distance = gap_pips * instrument.pip_size
    volatility_distance = min(configured_distance, Decimal(str(atr)) * 2)
    profit_progress = (
        min(max(Decimal(0), profit_pips) / (gap_pips * 4), Decimal(1))
        if gap_pips > 0
        else Decimal(1)
    )
    profit_factor = (
        Decimal("0.5") + Decimal("0.5") * profit_progress
        if require_profit_lock
        else Decimal(1)
    )
    profit_cap = (
        (
            max(Decimal(0), profit_pips - activation_offset_pips)
            * instrument.pip_size
            / precision_step
        ).to_integral_value(rounding=ROUND_DOWN)
        * precision_step
        if require_profit_lock
        else volatility_distance
    )
    adjusted_distance = max(
        minimum_distance,
        min(volatility_distance * profit_factor, profit_cap),
    )
    return instrument.round_trailing_stop_distance(adjusted_distance)


def position_protection_update(
    trade: dict[str, Any],
    quote: OandaPrice,
    instrument: OandaInstrument,
    candles: pd.DataFrame | None,
    *,
    profile: TrailingProfile,
    trailing_active: bool = False,
    trailing_distance_override: Decimal | None = None,
) -> ProtectionUpdate | None:
    units = Decimal(str(trade.get("currentUnits", "0")))
    if not units:
        return None
    profit_pips = favorable_profit_pips(trade, quote, instrument)
    activation_offset = profile.activation_offset_pips
    trailing_order = trade.get("trailingStopLossOrder")
    if trailing_order:
        if not trailing_active:
            return None
        if not isinstance(trailing_order, dict):
            raise ValueError("OANDA returned invalid trailing-stop data")
        previous_distance = Decimal(str(trailing_order.get("distance", "")))
        if not previous_distance.is_finite() or previous_distance <= 0:
            raise ValueError("OANDA returned an invalid trailing-stop distance")
        try:
            previous_stop = Decimal(str(trailing_order["trailingStopValue"]))
        except (KeyError, InvalidOperation, TypeError, ValueError) as exc:
            raise ValueError("OANDA returned an invalid trailing-stop price") from exc
        if not previous_stop.is_finite() or previous_stop <= 0:
            raise ValueError("OANDA returned an invalid trailing-stop price")
        if candles is None:
            raise ValueError("Candles are required to update an active trailing stop")
        distance = _position_trailing_distance(
            candles,
            instrument,
            profile,
            profit_pips,
            activation_offset,
            trailing_distance_override,
        )
        if distance == previous_distance:
            return None
        precision_step = Decimal(1).scaleb(-instrument.display_precision)
        executable_price = quote.bid if units > 0 else quote.ask
        candidate_stop = executable_price - distance if units > 0 else executable_price + distance
        candidate_stop = candidate_stop.quantize(
            precision_step,
            rounding=ROUND_FLOOR if units > 0 else ROUND_CEILING,
        )
        if (units > 0 and candidate_stop <= previous_stop) or (
            units < 0 and candidate_stop >= previous_stop
        ):
            return None
        return ProtectionUpdate("trailing", instrument.format_trailing_stop_distance(distance))

    if trailing_active:
        if candles is None:
            raise ValueError("Candles are required to activate an adverse-direction trailing stop")
        distance = _position_trailing_distance(
            candles,
            instrument,
            profile,
            profit_pips,
            activation_offset,
            trailing_distance_override,
        )
        precision_step = Decimal(1).scaleb(-instrument.display_precision)
        executable_price = quote.bid if units > 0 else quote.ask
        candidate_stop = executable_price - distance if units > 0 else executable_price + distance
        candidate_stop = candidate_stop.quantize(
            precision_step,
            rounding=ROUND_FLOOR if units > 0 else ROUND_CEILING,
        )
        fixed_order = trade.get("stopLossOrder")
        if isinstance(fixed_order, dict) and fixed_order.get("price") is not None:
            fixed_price = Decimal(str(fixed_order["price"]))
            if not fixed_price.is_finite() or fixed_price <= 0:
                raise ValueError("OANDA returned an invalid fixed stop-loss price")
            if (units > 0 and candidate_stop <= fixed_price) or (
                units < 0 and candidate_stop >= fixed_price
            ):
                return None
        return ProtectionUpdate("trailing", instrument.format_trailing_stop_distance(distance))

    if trade.get("stopLossOrder"):
        return None

    precision_step = Decimal(1).scaleb(-instrument.display_precision)
    emergency_distance = max(
        profile.gap_pips * instrument.pip_size,
        instrument.pip_size,
        instrument.minimum_trailing_stop_distance or Decimal(0),
        quote.spread * Decimal(3),
    )
    emergency_distance = emergency_distance.quantize(
        precision_step,
        rounding=ROUND_CEILING,
    )
    executable_price = quote.bid if units > 0 else quote.ask
    stop_price = (
        executable_price - emergency_distance
        if units > 0
        else executable_price + emergency_distance
    )
    stop_rounding = ROUND_FLOOR if units > 0 else ROUND_CEILING
    stop_price = stop_price.quantize(precision_step, rounding=stop_rounding)
    return ProtectionUpdate("fixed", format(stop_price, f".{instrument.display_precision}f"))


def _position_trailing_distance(
    candles: pd.DataFrame | None,
    instrument: OandaInstrument,
    profile: TrailingProfile,
    profit_pips: Decimal,
    activation_offset: Decimal,
    override: Decimal | None,
) -> Decimal:
    if override is None:
        if candles is None:
            raise ValueError("Candles are required to calculate trailing-stop distance")
        return adaptive_trailing_distance(
            candles,
            instrument,
            gap_pips=profile.gap_pips,
            profit_pips=profit_pips,
            activation_offset_pips=activation_offset,
            require_profit_lock=profit_pips > 0,
        )
    if not override.is_finite() or override <= 0:
        raise ValueError("EMA loss-trailing distance must be positive")
    return instrument.round_trailing_stop_distance(
        max(override, minimum_trailing_stop_distance(instrument))
    )


def trailing_direction_action(
    trade_side: str,
    previous_direction: str | None,
    current_direction: str | None,
    phase: str,
    profit_pips: Decimal,
    *,
    maximum_loss_pips: Decimal = Decimal(50),
) -> str | None:
    normalized_side = trade_side.upper()
    normalized_previous = previous_direction.upper() if previous_direction else None
    normalized_current = current_direction.upper() if current_direction else None
    if normalized_side not in {"LONG", "SHORT"}:
        raise ValueError("Trade side must be LONG or SHORT")
    if normalized_current not in {"LONG", "SHORT"}:
        return None
    adverse_direction = "SHORT" if normalized_side == "LONG" else "LONG"
    if phase == "waiting" and (
        normalized_previous == normalized_side
        and normalized_current == adverse_direction
    ):
        return "activate" if profit_pips > -maximum_loss_pips else None
    if phase == "pending" and normalized_current == adverse_direction:
        return "activate" if profit_pips > -maximum_loss_pips else None
    if (
        phase == "trailing"
        and normalized_previous == adverse_direction
        and normalized_current == normalized_side
    ):
        return "pause"
    if (
        phase == "paused"
        and normalized_previous == normalized_side
        and normalized_current == adverse_direction
    ):
        return "resume" if profit_pips > -maximum_loss_pips else None
    return None
