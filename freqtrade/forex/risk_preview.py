"""Read-only daily volatility stop and position-size previews."""

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import ROUND_DOWN, ROUND_UP, Decimal
from itertools import pairwise

from freqtrade.forex.models import OandaCandle, OandaInstrument
from freqtrade.forex.risk import units_for_fixed_risk


@dataclass(frozen=True)
class DailyVolatilityStop:
    stop_price: Decimal
    pip_size: Decimal
    pip_distance: Decimal
    atr_14: Decimal
    ema_high_7: Decimal
    ema_low_7: Decimal
    buffer: Decimal
    completed_daily_candles: int


@dataclass(frozen=True)
class RiskStopPreview:
    side: str
    entry_price: Decimal
    stop_price: Decimal
    pip_size: Decimal
    pip_distance: Decimal
    atr_14: Decimal
    ema_high_7: Decimal
    ema_low_7: Decimal
    buffer: Decimal
    risk_fraction: Decimal
    risk_budget: Decimal
    estimated_risk: Decimal
    quote_to_account_rate: Decimal
    units: int
    completed_daily_candles: int


def _completed_daily_candles(candles: Sequence[OandaCandle]) -> list[OandaCandle]:
    completed = sorted(
        (candle for candle in candles if candle.complete),
        key=lambda candle: candle.time,
    )[-30:]
    if len(completed) < 15:
        raise ValueError("at least 15 completed daily candles are required")
    for candle in completed:
        values = (candle.open, candle.high, candle.low, candle.close)
        if (
            any(not value.is_finite() or value <= 0 for value in values)
            or candle.high < candle.low
            or candle.high < candle.open
            or candle.high < candle.close
            or candle.low > candle.open
            or candle.low > candle.close
        ):
            raise ValueError(f"daily candle data is invalid at {candle.time}")
    return completed


def _daily_atr_14(candles: Sequence[OandaCandle]) -> Decimal:
    true_ranges = [
        max(
            candle.high - candle.low,
            abs(candle.high - previous.close),
            abs(candle.low - previous.close),
        )
        for previous, candle in pairwise(candles)
    ]
    atr = sum(true_ranges[:14], Decimal(0)) / Decimal(14)
    for true_range in true_ranges[14:]:
        atr = (atr * Decimal(13) + true_range) / Decimal(14)
    if not atr.is_finite() or atr <= 0:
        raise ValueError("daily ATR could not be calculated")
    return atr


def _daily_ema_high_low_7(candles: Sequence[OandaCandle]) -> tuple[Decimal, Decimal]:
    alpha = Decimal(2) / Decimal(8)
    ema_high = candles[0].high
    ema_low = candles[0].low
    for candle in candles[1:]:
        ema_high = alpha * candle.high + (Decimal(1) - alpha) * ema_high
        ema_low = alpha * candle.low + (Decimal(1) - alpha) * ema_low
    return ema_high, ema_low


def calculate_daily_volatility_stop(
    *,
    candles: Sequence[OandaCandle],
    instrument: OandaInstrument,
    side: str,
    entry_price: Decimal,
    spread: Decimal,
) -> DailyVolatilityStop:
    """Calculate the stop used by both the live account policy and its preview."""
    normalized_side = side.upper()
    if normalized_side not in {"BUY", "SELL"}:
        raise ValueError("side must be BUY or SELL")
    if (
        not entry_price.is_finite()
        or entry_price <= 0
        or not instrument.pip_size.is_finite()
        or instrument.pip_size <= 0
        or not spread.is_finite()
        or spread < 0
    ):
        raise ValueError("entry price, pip size, and spread must be valid")

    completed = _completed_daily_candles(candles)
    atr = _daily_atr_14(completed)
    ema_high, ema_low = _daily_ema_high_low_7(completed)
    buffer = max(spread, instrument.pip_size)
    if normalized_side == "BUY":
        raw_stop = min(entry_price - atr, ema_low) - buffer
        rounding = ROUND_DOWN
    else:
        raw_stop = max(entry_price + atr, ema_high) + buffer
        rounding = ROUND_UP
    stop_price = raw_stop.quantize(
        Decimal(1).scaleb(-instrument.display_precision),
        rounding=rounding,
    )
    if not stop_price.is_finite() or stop_price <= 0:
        raise ValueError("calculated stop price is not positive")

    return DailyVolatilityStop(
        stop_price=stop_price,
        pip_size=instrument.pip_size,
        pip_distance=abs(entry_price - stop_price) / instrument.pip_size,
        atr_14=atr,
        ema_high_7=ema_high,
        ema_low_7=ema_low,
        buffer=buffer,
        completed_daily_candles=len(completed),
    )


def calculate_risk_stop_preview(
    *,
    candles: Sequence[OandaCandle],
    instrument: OandaInstrument,
    side: str,
    bid: Decimal,
    ask: Decimal,
    spread: Decimal,
    account_nav: Decimal,
    risk_fraction: Decimal,
    quote_to_account_rate: Decimal,
) -> RiskStopPreview:
    """Suggest a stop beyond both the daily ATR and the 7-day EMA structure."""
    normalized_side = side.upper()
    if normalized_side not in {"BUY", "SELL"}:
        raise ValueError("side must be BUY or SELL")

    if any(
        not value.is_finite() or value <= 0
        for value in (bid, ask, account_nav, quote_to_account_rate, instrument.pip_size)
    ):
        raise ValueError("prices, account NAV, pip size, and conversion rate must be positive")
    if ask < bid or not spread.is_finite() or spread < 0:
        raise ValueError("broker quote or spread is invalid")
    if not Decimal(0) < risk_fraction < Decimal(1):
        raise ValueError("risk fraction must be greater than 0 and less than 1")

    entry_price = ask if normalized_side == "BUY" else bid
    stop = calculate_daily_volatility_stop(
        candles=candles,
        instrument=instrument,
        side=normalized_side,
        entry_price=entry_price,
        spread=spread,
    )

    risk_budget = account_nav * risk_fraction
    units = units_for_fixed_risk(
        account_equity=account_nav,
        risk_fraction=risk_fraction,
        entry_price=entry_price,
        stop_price=stop.stop_price,
        instrument=instrument,
        quote_to_account_rate=quote_to_account_rate,
    )
    if instrument.maximum_order_units is not None:
        units = min(
            units,
            int(instrument.round_units(instrument.maximum_order_units)),
        )
    estimated_risk = (
        Decimal(units) * abs(entry_price - stop.stop_price) * quote_to_account_rate
    )

    return RiskStopPreview(
        side=normalized_side,
        entry_price=entry_price,
        stop_price=stop.stop_price,
        pip_size=instrument.pip_size,
        pip_distance=stop.pip_distance,
        atr_14=stop.atr_14,
        ema_high_7=stop.ema_high_7,
        ema_low_7=stop.ema_low_7,
        buffer=stop.buffer,
        risk_fraction=risk_fraction,
        risk_budget=risk_budget,
        estimated_risk=estimated_risk,
        quote_to_account_rate=quote_to_account_rate,
        units=units,
        completed_daily_candles=stop.completed_daily_candles,
    )
