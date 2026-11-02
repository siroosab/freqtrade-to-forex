"""MACRO, MESO and MICRO layers of the multi-timeframe filter.

Every function here works on one timeframe's own candles and returns *unshifted* values (the
value computed from a candle includes that candle). :mod:`freqtrade.forex.mtf.strategy` shifts
the higher layers by one closed candle before aligning them to the entry timeframe, which is
what keeps the whole pipeline free of lookahead.
"""

from __future__ import annotations

from collections.abc import Callable

import numpy as np
import pandas as pd

from freqtrade.forex.mtf.config import MacroState, MtfConfig
from freqtrade.forex.mtf.timeframes import LADDER_MINUTES, normalize_timeframe


TriggerFn = Callable[[pd.DataFrame, MtfConfig], pd.Series]
_WEEK_ORIGIN = pd.Timestamp("1970-01-05", tz="UTC")


# --------------------------------------------------------------------------- indicators


def ema(series: pd.Series, span: int) -> pd.Series:
    """Causal EMA seeded from the first value; valid after half of its span."""
    return series.ewm(span=span, adjust=False, min_periods=max(2, span // 2)).mean()


def atr(candles: pd.DataFrame, period: int) -> pd.Series:
    """Wilder ATR."""
    previous_close = candles["close"].shift(1)
    true_range = pd.concat(
        [
            candles["high"] - candles["low"],
            (candles["high"] - previous_close).abs(),
            (candles["low"] - previous_close).abs(),
        ],
        axis=1,
    ).max(axis=1)
    return true_range.ewm(alpha=1 / period, adjust=False, min_periods=period).mean()


def adx(candles: pd.DataFrame, period: int) -> pd.Series:
    """Wilder ADX."""
    up_move = candles["high"].diff()
    down_move = -candles["low"].diff()
    plus_dm = up_move.where((up_move > down_move) & (up_move > 0), 0.0)
    minus_dm = down_move.where((down_move > up_move) & (down_move > 0), 0.0)
    true_range_average = atr(candles, period)
    plus_di = 100 * plus_dm.ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    minus_di = 100 * minus_dm.ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    plus_di /= true_range_average
    minus_di /= true_range_average
    total = (plus_di + minus_di).replace(0, np.nan)
    dx = 100 * (plus_di - minus_di).abs() / total
    return dx.ewm(alpha=1 / period, adjust=False, min_periods=period).mean()


def confirmed_swings(candles: pd.DataFrame, delay: int) -> pd.DataFrame:
    """Fractal swings confirmed ``delay`` candles after they form (never repainted).

    A swing high is the highest high of a ``2 * delay + 1`` window; it only becomes known
    once the ``delay`` candles after it have closed. Each row therefore carries what was
    known at that candle: the last two confirmed swing highs and lows.
    """
    window = 2 * delay + 1
    high_candidate = candles["high"].shift(delay)
    low_candidate = candles["low"].shift(delay)
    high_event = high_candidate.where(high_candidate == candles["high"].rolling(window).max())
    low_event = low_candidate.where(low_candidate == candles["low"].rolling(window).min())
    return pd.DataFrame(
        {
            "swing_high": high_event.ffill(),
            "swing_high_prev": _previous_event(high_event),
            "swing_low": low_event.ffill(),
            "swing_low_prev": _previous_event(low_event),
        },
        index=candles.index,
    )


def _previous_event(events: pd.Series) -> pd.Series:
    return events.dropna().shift(1).reindex(events.index).ffill()


# ----------------------------------------------------------------------------- resampling


def resample_ohlcv(candles: pd.DataFrame, timeframe: str) -> pd.DataFrame:
    """Build higher-timeframe candles from the entry data (label='left', closed='left').

    Buckets are aligned to 00:00 UTC (weeks to Monday 00:00 UTC); empty buckets such as
    weekends are dropped so the previous bucket is always the previous *traded* candle.
    """
    name = normalize_timeframe(timeframe)
    frame = candles.copy()
    frame.index = pd.DatetimeIndex(pd.to_datetime(frame["date"], utc=True)).as_unit("ns")
    aggregation = {"open": "first", "high": "max", "low": "min", "close": "last"}
    if "volume" in frame.columns:
        aggregation["volume"] = "sum"
    resampled = frame[list(aggregation)].resample(
        f"{LADDER_MINUTES[name]}min",
        label="left",
        closed="left",
        origin=_WEEK_ORIGIN if name == "W1" else "start_day",
    ).agg(aggregation)
    return resampled.dropna(subset=["close"])


# -------------------------------------------------------------------------------- MACRO


def _structure_score(swings: pd.DataFrame) -> pd.Series:
    higher_high = swings["swing_high"] > swings["swing_high_prev"]
    higher_low = swings["swing_low"] > swings["swing_low_prev"]
    lower_high = swings["swing_high"] < swings["swing_high_prev"]
    lower_low = swings["swing_low"] < swings["swing_low_prev"]
    return (higher_high & higher_low).astype(float) - (lower_high & lower_low).astype(float)


def macro_layer(macro_candles: pd.DataFrame, config: MtfConfig) -> pd.DataFrame:
    """Score and classify the trend on MACRO candles (values are not yet shifted).

    Score in [-4, +4]: price vs EMA(fast), EMA(fast) vs EMA(slow), EMA(slow) slope in ATR
    units and swing structure (HH/HL vs LH/LL). The state machine then applies hysteresis,
    a cooldown and the rule that a trend can never flip sign without passing TRANSITION.
    """
    close = macro_candles["close"]
    atr_value = atr(macro_candles, config.atr_period)
    ema_fast = ema(close, config.ema_fast)
    ema_slow = ema(close, config.ema_slow)
    slope = (ema_slow - ema_slow.shift(config.slope_lookback)) / atr_value
    swings = confirmed_swings(macro_candles, config.swing_delay)
    adx_value = adx(macro_candles, config.adx_period)

    threshold = config.slope_threshold_atr
    components = [
        np.sign(close - ema_fast),
        np.sign(ema_fast - ema_slow),
        pd.Series(np.select([slope > threshold, slope < -threshold], [1.0, -1.0], 0.0), index=close.index),
        _structure_score(swings),
    ]
    score = sum(component.fillna(0.0) for component in components)
    valid = ema_slow.notna() & slope.notna() & atr_value.notna()
    score = score.where(valid, 0.0)

    adx_peak = adx_value.rolling(config.adx_peak_lookback, min_periods=1).max()
    adx_falling = (adx_value < adx_peak * (1 - config.adx_peak_drop)) & (
        adx_peak >= config.adx_threshold
    )
    slope_shrinking = (slope.abs() < config.slope_shrink_ratio * slope.shift(config.slope_lookback).abs()) & (
        np.sign(slope) == np.sign(slope.shift(config.slope_lookback))
    )
    weakening_common = (adx_falling | slope_shrinking).fillna(False).to_numpy(dtype=bool)
    failed_up = (swings["swing_high"] <= swings["swing_high_prev"]).fillna(False).to_numpy(dtype=bool)
    failed_down = (swings["swing_low"] >= swings["swing_low_prev"]).fillna(False).to_numpy(dtype=bool)

    state, direction = _run_state_machine(
        score.to_numpy(dtype=float), weakening_common, failed_up, failed_down, config
    )
    regime_ok = (
        (adx_value >= config.adx_threshold).fillna(False).to_numpy(dtype=float)
        if config.adx_filter
        else np.ones(len(close))
    )
    risk = np.array([config.risk_multiplier(MacroState(int(item))) for item in state])
    return pd.DataFrame(
        {
            "macro_score": score.to_numpy(),
            "macro_state": state,
            "macro_direction": direction,
            "macro_risk": risk,
            "macro_regime_ok": regime_ok,
        },
        index=macro_candles.index,
    )


def _run_state_machine(
    score: np.ndarray,
    weakening_common: np.ndarray,
    failed_up: np.ndarray,
    failed_down: np.ndarray,
    config: MtfConfig,
) -> tuple[np.ndarray, np.ndarray]:
    count = len(score)
    states = np.zeros(count, dtype=int)
    directions = np.zeros(count, dtype=int)
    state = MacroState.TRANSITION
    direction = 0
    last_trend_direction = 0
    cooldown = 0
    bars_in_state = 0
    for i in range(count):
        if cooldown > 0:
            cooldown -= 1
            bars_in_state += 1
        else:
            new_state, new_direction = state, direction
            if state is MacroState.TRANSITION:
                if abs(score[i]) >= config.enter_threshold:
                    new_direction = 1 if score[i] > 0 else -1
                    reversing = last_trend_direction != 0 and new_direction != last_trend_direction
                    new_state = (
                        MacroState.CONFIRMED_REVERSAL if reversing else MacroState.STRONG_TREND
                    )
            else:
                aligned = direction * score[i]
                weakening = weakening_common[i] or (
                    failed_up[i] if direction > 0 else failed_down[i]
                )
                if aligned <= config.exit_threshold:
                    last_trend_direction = direction
                    new_state, new_direction = MacroState.TRANSITION, 0
                elif state is MacroState.STRONG_TREND and weakening:
                    new_state = MacroState.WEAKENING_TREND
                elif (
                    state is MacroState.WEAKENING_TREND
                    and not weakening
                    and aligned >= config.enter_threshold
                ):
                    new_state = MacroState.STRONG_TREND
                elif (
                    state is MacroState.CONFIRMED_REVERSAL
                    and bars_in_state >= config.reversal_confirm_bars
                ):
                    new_state = (
                        MacroState.WEAKENING_TREND if weakening else MacroState.STRONG_TREND
                    )
            if new_state is not state:
                state, direction = new_state, new_direction
                cooldown = config.cooldown_bars
                bars_in_state = 0
            else:
                bars_in_state += 1
        states[i] = int(state)
        directions[i] = direction
    return states, directions


# --------------------------------------------------------------------------------- MESO


def meso_layer(meso_candles: pd.DataFrame, config: MtfConfig) -> pd.DataFrame:
    """Zone levels and ATR on MESO candles (values are not yet shifted)."""
    swings = confirmed_swings(meso_candles, config.swing_delay)
    return pd.DataFrame(
        {
            "meso_ema": ema(meso_candles["close"], config.ema_fast),
            "meso_atr": atr(meso_candles, config.atr_period),
            "meso_swing_high": swings["swing_high"],
            "meso_swing_low": swings["swing_low"],
        },
        index=meso_candles.index,
    )


def zone_distance(close: pd.Series, levels: pd.DataFrame) -> pd.Series:
    """Distance from ``close`` to the nearest zone level (inf when no level is known)."""
    if levels.empty:
        return pd.Series(np.inf, index=close.index)
    distances = levels.sub(close, axis=0).abs()
    return distances.min(axis=1, skipna=True).fillna(np.inf)


# --------------------------------------------------------------------------------- MICRO


def strategy_signal_trigger(candles: pd.DataFrame, config: MtfConfig) -> pd.Series:
    """Default trigger: the strategy's own ``enter_long`` / ``enter_short`` signal."""
    long_signal = candles.get("enter_long", pd.Series(False, index=candles.index))
    short_signal = candles.get("enter_short", pd.Series(False, index=candles.index))
    long_signal = long_signal.fillna(False).astype(bool)
    short_signal = short_signal.fillna(False).astype(bool)
    return (long_signal & ~short_signal).astype(int) - (short_signal & ~long_signal).astype(int)


def structure_break_trigger(candles: pd.DataFrame, config: MtfConfig) -> pd.Series:
    """Close breaks the last confirmed entry-timeframe swing high (+1) or low (-1)."""
    swings = confirmed_swings(candles, config.swing_delay)
    close = candles["close"]
    broke_up = (close > swings["swing_high"]) & (close.shift(1) <= swings["swing_high"])
    broke_down = (close < swings["swing_low"]) & (close.shift(1) >= swings["swing_low"])
    return broke_up.astype(int) - broke_down.astype(int)


def candle_pattern_trigger(candles: pd.DataFrame, config: MtfConfig) -> pd.Series:
    """Engulfing candle or pin bar: +1 bullish, -1 bearish."""
    open_, high, low, close = (candles[column] for column in ("open", "high", "low", "close"))
    body = (close - open_).abs()
    previous_open, previous_close = open_.shift(1), close.shift(1)
    bullish_engulfing = (
        (previous_close < previous_open) & (close > open_)
        & (close >= previous_open) & (open_ <= previous_close)
    )
    bearish_engulfing = (
        (previous_close > previous_open) & (close < open_)
        & (close <= previous_open) & (open_ >= previous_close)
    )
    upper_wick = high - pd.concat([open_, close], axis=1).max(axis=1)
    lower_wick = pd.concat([open_, close], axis=1).min(axis=1) - low
    ratio = config.pin_bar_wick_ratio
    bullish_pin = (lower_wick >= ratio * body) & (lower_wick > 2 * upper_wick) & (body > 0)
    bearish_pin = (upper_wick >= ratio * body) & (upper_wick > 2 * lower_wick) & (body > 0)
    return (bullish_engulfing | bullish_pin).astype(int) - (bearish_engulfing | bearish_pin).astype(int)


TRIGGERS: dict[str, TriggerFn] = {
    "strategy": strategy_signal_trigger,
    "structure_break": structure_break_trigger,
    "candle_pattern": candle_pattern_trigger,
}
