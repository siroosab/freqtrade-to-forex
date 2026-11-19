"""Account-wide trailing-stop calculations for open OANDA trades."""

from __future__ import annotations

import math
from dataclasses import dataclass
from decimal import ROUND_CEILING, ROUND_DOWN, ROUND_FLOOR, Decimal, InvalidOperation
from typing import Any

import pandas as pd

from freqtrade.forex.models import OandaInstrument, OandaPrice


@dataclass(frozen=True)
class TrailingProfile:
    activation_offset_pips: Decimal
    gap_pips: Decimal
    time_multiplier: Decimal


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


def global_stop_loss_extension_price(
    trade: dict[str, Any],
    quote: OandaPrice,
    instrument: OandaInstrument,
    *,
    configured_distance_pips: Decimal,
    filter_direction: str | None,
    filter_is_neutral: bool,
    already_extended: bool,
) -> str | None:
    if already_extended or trade.get("trailingStopLossOrder"):
        return None
    side_units = Decimal(str(trade.get("currentUnits", "0")))
    if not side_units:
        return None
    trade_side = "LONG" if side_units > 0 else "SHORT"
    if filter_direction != trade_side and not filter_is_neutral:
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
        distance = adaptive_trailing_distance(
            candles,
            instrument,
            gap_pips=profile.gap_pips,
            profit_pips=profit_pips,
            activation_offset_pips=activation_offset,
            require_profit_lock=profit_pips > 0,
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
        distance = adaptive_trailing_distance(
            candles,
            instrument,
            gap_pips=profile.gap_pips,
            profit_pips=profit_pips,
            activation_offset_pips=activation_offset,
            require_profit_lock=profit_pips > 0,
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
