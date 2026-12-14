"""EMA-band stop calculations and read-only risk previews."""

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import ROUND_DOWN, ROUND_UP, Decimal

from freqtrade.forex.models import OandaCandle, OandaInstrument
from freqtrade.forex.risk import units_for_fixed_risk
from freqtrade.forex.trailing_manager import emergency_stop_price


@dataclass(frozen=True)
class DailyEmaBand:
    ema_high_5: Decimal
    ema_low_5: Decimal
    range_percent: Decimal
    completed_daily_candles: int


@dataclass(frozen=True)
class RiskStopPreview:
    side: str
    entry_price: Decimal
    stop_price: Decimal
    emergency_stop_price: Decimal
    pip_size: Decimal
    pip_distance: Decimal
    emergency_pip_distance: Decimal
    stop_percent: Decimal
    ema_range_percent: Decimal
    ema_high_5: Decimal
    ema_low_5: Decimal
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


def calculate_daily_ema_band(
    candles: Sequence[OandaCandle],
) -> DailyEmaBand:
    """Calculate the completed-candle EMA(5) high/low band and its low-based range."""
    completed = _completed_daily_candles(candles)
    alpha = Decimal(2) / Decimal(6)
    ema_high = completed[0].high
    ema_low = completed[0].low
    for candle in completed[1:]:
        ema_high = alpha * candle.high + (Decimal(1) - alpha) * ema_high
        ema_low = alpha * candle.low + (Decimal(1) - alpha) * ema_low
    if not ema_high.is_finite() or not ema_low.is_finite() or ema_low <= 0:
        raise ValueError("daily EMA(5) high/low could not be calculated")
    range_percent = (ema_high - ema_low) / ema_low * Decimal(100)
    if not range_percent.is_finite() or range_percent <= 0:
        raise ValueError("daily EMA(5) range percentage must be positive")
    return DailyEmaBand(
        ema_high_5=ema_high,
        ema_low_5=ema_low,
        range_percent=range_percent,
        completed_daily_candles=len(completed),
    )


def calculate_percent_stop_price(
    *,
    instrument: OandaInstrument,
    side: str,
    entry_price: Decimal,
    stop_percent: Decimal,
) -> Decimal:
    normalized_side = side.upper()
    if normalized_side not in {"BUY", "SELL"}:
        raise ValueError("side must be BUY or SELL")
    if (
        not entry_price.is_finite()
        or entry_price <= 0
        or not instrument.pip_size.is_finite()
        or instrument.pip_size <= 0
        or not stop_percent.is_finite()
        or stop_percent <= 0
    ):
        raise ValueError("entry price, pip size, and stop percentage must be positive")
    distance = entry_price * stop_percent / Decimal(100)
    stop_price = entry_price - distance if normalized_side == "BUY" else entry_price + distance
    if stop_price <= 0:
        raise ValueError("calculated virtual stop price is not positive")
    return stop_price.quantize(
        Decimal(1).scaleb(-instrument.display_precision),
        rounding=ROUND_DOWN if normalized_side == "BUY" else ROUND_UP,
    )


def calculate_risk_stop_preview(
    *,
    candles: Sequence[OandaCandle],
    instrument: OandaInstrument,
    side: str,
    bid: Decimal,
    ask: Decimal,
    account_nav: Decimal,
    risk_fraction: Decimal,
    quote_to_account_rate: Decimal,
    stop_percent: Decimal,
) -> RiskStopPreview:
    """Preview an EMA-policy virtual trigger, its 3x emergency stop, and safe sizing."""
    normalized_side = side.upper()
    if normalized_side not in {"BUY", "SELL"}:
        raise ValueError("side must be BUY or SELL")
    if any(
        not value.is_finite() or value <= 0
        for value in (bid, ask, account_nav, quote_to_account_rate, instrument.pip_size)
    ):
        raise ValueError("prices, account NAV, pip size, and conversion rate must be positive")
    if ask < bid:
        raise ValueError("broker quote is invalid")
    if not Decimal(0) < risk_fraction < Decimal(1):
        raise ValueError("risk fraction must be greater than 0 and less than 1")
    if not stop_percent.is_finite() or stop_percent <= 0:
        raise ValueError("stop percentage must be positive")

    entry_price = ask if normalized_side == "BUY" else bid
    band = calculate_daily_ema_band(candles)
    stop_price = calculate_percent_stop_price(
        instrument=instrument,
        side=normalized_side,
        entry_price=entry_price,
        stop_percent=stop_percent,
    )
    emergency_price = emergency_stop_price(
        entry_price,
        stop_price,
        normalized_side,
        instrument.display_precision,
    )
    risk_budget = account_nav * risk_fraction
    units = units_for_fixed_risk(
        account_equity=account_nav,
        risk_fraction=risk_fraction,
        entry_price=entry_price,
        stop_price=emergency_price,
        instrument=instrument,
        quote_to_account_rate=quote_to_account_rate,
    )
    if instrument.maximum_order_units is not None:
        units = min(
            units,
            int(instrument.round_units(instrument.maximum_order_units)),
        )
    estimated_risk = (
        Decimal(units) * abs(entry_price - emergency_price) * quote_to_account_rate
    )

    return RiskStopPreview(
        side=normalized_side,
        entry_price=entry_price,
        stop_price=stop_price,
        emergency_stop_price=emergency_price,
        pip_size=instrument.pip_size,
        pip_distance=abs(entry_price - stop_price) / instrument.pip_size,
        emergency_pip_distance=abs(entry_price - emergency_price) / instrument.pip_size,
        stop_percent=stop_percent,
        ema_range_percent=band.range_percent,
        ema_high_5=band.ema_high_5,
        ema_low_5=band.ema_low_5,
        risk_fraction=risk_fraction,
        risk_budget=risk_budget,
        estimated_risk=estimated_risk,
        quote_to_account_rate=quote_to_account_rate,
        units=units,
        completed_daily_candles=band.completed_daily_candles,
    )
