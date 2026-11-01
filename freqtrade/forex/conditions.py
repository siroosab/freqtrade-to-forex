"""Reusable strategy-wide entry conditions for forex strategies."""

from __future__ import annotations

from numbers import Integral

import numpy as np
import pandas as pd
import talib.abstract as ta


EMA_TREND_TIMEPERIODS = (3, 5, 7, 9, 11, 13, 17, 19)
EMA_TREND_TIMEFRAMES = {
    "M15": "15m",
    "15M": "15m",
    "15m": "15m",
    "M30": "30m",
    "30M": "30m",
    "30m": "30m",
    "H1": "1h",
    "1H": "1h",
    "1h": "1h",
    "H4": "4h",
    "4H": "4h",
    "4h": "4h",
    "D1": "1d",
    "1D": "1d",
    "1d": "1d",
}
TREND_CONDITION_MODES = ("ema", "swing")
SWING_ATR_PERIOD_RANGE = (2, 100)
SWING_ATR_MULTIPLIER_RANGE = (0.5, 5.0)
DEFAULT_EMA_TREND_CONDITION: dict[str, object] = {
    "enabled": True,
    "timeframe": "1h",
    "timeperiod": 7,
    "mode": "ema",
    "atrPeriod": 14,
    "atrMultiplier": 1.5,
}


def normalize_ema_trend_condition(settings: object | None) -> dict[str, object]:
    """Validate and normalize the optional EMA trend condition settings."""
    if settings is None:
        return dict(DEFAULT_EMA_TREND_CONDITION)
    if not isinstance(settings, dict):
        raise ValueError("emaTrendCondition must be an object")

    enabled = settings.get("enabled", DEFAULT_EMA_TREND_CONDITION["enabled"])
    if not isinstance(enabled, bool):
        raise ValueError("emaTrendCondition.enabled must be a boolean")

    timeframe_value = settings.get("timeframe", DEFAULT_EMA_TREND_CONDITION["timeframe"])
    if not isinstance(timeframe_value, str):
        raise ValueError("emaTrendCondition.timeframe must be M15, M30, H1, H4, or D1")
    timeframe = EMA_TREND_TIMEFRAMES.get(timeframe_value)
    if timeframe is None:
        raise ValueError("emaTrendCondition.timeframe must be M15, M30, H1, H4, or D1")

    timeperiod = settings.get("timeperiod", DEFAULT_EMA_TREND_CONDITION["timeperiod"])
    if (
        not isinstance(timeperiod, Integral)
        or isinstance(timeperiod, bool)
        or not 2 <= timeperiod <= 37
    ):
        raise ValueError("emaTrendCondition.timeperiod must be an integer from 2 to 37")

    mode = settings.get("mode", DEFAULT_EMA_TREND_CONDITION["mode"])
    if mode not in TREND_CONDITION_MODES:
        raise ValueError("emaTrendCondition.mode must be ema or swing")

    atr_period = settings.get("atrPeriod", DEFAULT_EMA_TREND_CONDITION["atrPeriod"])
    if (
        not isinstance(atr_period, Integral)
        or isinstance(atr_period, bool)
        or not SWING_ATR_PERIOD_RANGE[0] <= atr_period <= SWING_ATR_PERIOD_RANGE[1]
    ):
        raise ValueError(
            "emaTrendCondition.atrPeriod must be an integer from "
            f"{SWING_ATR_PERIOD_RANGE[0]} to {SWING_ATR_PERIOD_RANGE[1]}"
        )

    atr_multiplier = settings.get("atrMultiplier", DEFAULT_EMA_TREND_CONDITION["atrMultiplier"])
    if (
        not isinstance(atr_multiplier, (int, float))
        or isinstance(atr_multiplier, bool)
        or not SWING_ATR_MULTIPLIER_RANGE[0] <= atr_multiplier <= SWING_ATR_MULTIPLIER_RANGE[1]
    ):
        raise ValueError(
            "emaTrendCondition.atrMultiplier must be a number from "
            f"{SWING_ATR_MULTIPLIER_RANGE[0]} to {SWING_ATR_MULTIPLIER_RANGE[1]}"
        )

    return {
        "enabled": enabled,
        "timeframe": timeframe,
        "timeperiod": int(timeperiod),
        "mode": mode,
        "atrPeriod": int(atr_period),
        "atrMultiplier": float(atr_multiplier),
    }


def normalize_approved_ema_trend_condition(settings: object | None) -> dict[str, object]:
    """Keep pre-condition approvals behaviorally unchanged until they are re-approved."""
    if settings is None:
        return {**DEFAULT_EMA_TREND_CONDITION, "enabled": False}
    return normalize_ema_trend_condition(settings)


def trend_condition_warmup_candles(condition: dict[str, object]) -> int:
    """Return how many higher-timeframe candles the condition needs before it is stable."""
    if condition.get("mode", "ema") == "swing":
        return int(condition.get("atrPeriod", 14)) + 100
    return int(condition["timeperiod"]) + 5


def _swing_anchor(
    state_type: int,
    state_price: float,
    confirming: int,
    opposite_extreme: float,
    own_index: int,
    opposite_index: int,
) -> float:
    """Return the price a candidate swing must clear (NaN when it cannot be confirmed).

    ``confirming`` is 1 for a high and -1 for a low. A point of the same type as the last
    confirmed one cannot follow it; with no confirmed point yet, the opposite candidate
    extreme must precede this one.
    """
    if state_type == confirming:
        return np.nan
    if state_type == -confirming:
        return state_price
    return opposite_extreme if opposite_index < own_index else np.nan


def compute_swing_points(
    candles: pd.DataFrame,
    *,
    atr_period: int,
    atr_multiplier: float,
) -> pd.DataFrame:
    """Track confirmed ATR-ZigZag swing points using only closed candles.

    A candidate high is confirmed once the close falls at least ``atr_multiplier * ATR``
    below it and it stands at least that far above the last confirmed low (mirrored for
    lows). Confirmed points never change; the confirmation time is the candle that
    confirmed them. Returns one row per candle with the last confirmed point
    (``swing_last_type`` 1 = high, -1 = low, 0 = none), its price and the price of the
    confirmed point before it (always of the opposite type).
    """
    frame = candles.reset_index(drop=True)
    highs = frame["high"].to_numpy(dtype=float)
    lows = frame["low"].to_numpy(dtype=float)
    closes = frame["close"].to_numpy(dtype=float)
    atr = ta.ATR(frame[["high", "low", "close"]], timeperiod=int(atr_period)).to_numpy(
        dtype=float
    )

    count = len(frame)
    last_type = np.zeros(count)
    last_price = np.full(count, np.nan)
    prev_price = np.full(count, np.nan)

    state_type = 0
    state_price = np.nan
    state_prev = np.nan
    # Candidate extremes are tracked since the last confirmed point (or the start).
    high_index = low_index = 0
    for i in range(count):
        high_index = i if highs[i] >= highs[high_index] else high_index
        low_index = i if lows[i] <= lows[low_index] else low_index

        distance = atr_multiplier * atr[i]
        if np.isfinite(distance) and distance > 0:
            candidate_high = highs[high_index]
            candidate_low = lows[low_index]
            anchor = _swing_anchor(state_type, state_price, 1, candidate_low, high_index, low_index)
            if candidate_high - closes[i] >= distance and candidate_high - anchor >= distance:
                state_prev = state_price
                state_type, state_price = 1, candidate_high
                low_index = high_index + int(np.argmin(lows[high_index : i + 1]))
            else:
                anchor = _swing_anchor(
                    state_type, state_price, -1, candidate_high, low_index, high_index
                )
                if closes[i] - candidate_low >= distance and anchor - candidate_low >= distance:
                    state_prev = state_price
                    state_type, state_price = -1, candidate_low
                    high_index = low_index + int(np.argmax(highs[low_index : i + 1]))
        last_type[i] = state_type
        last_price[i] = state_price
        prev_price[i] = state_prev

    result = frame[["date"]].copy()
    result["swing_last_type"] = last_type
    result["swing_last_price"] = last_price
    result["swing_prev_price"] = prev_price
    return result


def apply_ema_trend_condition(
    dataframe: pd.DataFrame,
    informative_candles: pd.DataFrame,
    *,
    base_timeframe: str,
    condition_timeframe: str,
    timeperiod: int,
) -> pd.DataFrame:
    """Gate entries using completed higher-timeframe EMA bands."""
    from freqtrade.strategy.strategy_helper import merge_informative_pair

    required_base = {"date", "close"}
    missing_base = required_base - set(dataframe.columns)
    if missing_base:
        raise ValueError("EMA trend candles must include date and close columns")
    required_informative = {"date", "high", "low"}
    missing_informative = required_informative - set(informative_candles.columns)
    if missing_informative:
        raise ValueError(
            "EMA trend informative candles must include date, high, and low columns"
        )
    if (
        not isinstance(timeperiod, Integral)
        or isinstance(timeperiod, bool)
        or not 2 <= timeperiod <= 37
    ):
        raise ValueError("timeperiod must be an integer from 2 to 37")

    ema_frame = informative_candles.loc[:, ["date", "high", "low"]].copy()
    ema_frame["ema_high"] = ta.EMA(ema_frame["high"], timeperiod=int(timeperiod))
    ema_frame["ema_low"] = ta.EMA(ema_frame["low"], timeperiod=int(timeperiod))
    result = merge_informative_pair(
        dataframe.copy(),
        ema_frame.loc[:, ["date", "ema_high", "ema_low"]],
        base_timeframe,
        condition_timeframe,
        ffill=True,
    )
    suffix = condition_timeframe.lower()
    higher_timeframe_ema_high = result[f"ema_high_{suffix}"]
    higher_timeframe_ema_low = result[f"ema_low_{suffix}"]
    if "enter_long" in result:
        result["enter_long"] = result["enter_long"].fillna(False).astype(bool) & (
            result["close"] > higher_timeframe_ema_high
        )
    if "enter_short" in result:
        result["enter_short"] = result["enter_short"].fillna(False).astype(bool) & (
            result["close"] < higher_timeframe_ema_low
        )
    return result


def apply_swing_trend_condition(
    dataframe: pd.DataFrame,
    informative_candles: pd.DataFrame,
    *,
    base_timeframe: str,
    condition_timeframe: str,
    atr_period: int = 14,
    atr_multiplier: float = 1.5,
) -> pd.DataFrame:
    """Gate entries by the last confirmed higher-timeframe swing high or low.

    After a confirmed high, only shorts are allowed while the base close stays below it;
    after a confirmed low, only longs while the base close stays above it. A broken point
    is invalidated and the decision falls back to the confirmed point before it. Without
    a usable confirmed point no entry is allowed.
    """
    from freqtrade.strategy.strategy_helper import merge_informative_pair

    if "close" not in dataframe.columns or "date" not in dataframe.columns:
        raise ValueError("Swing trend candles must include date and close columns")
    required_informative = {"date", "high", "low", "close"}
    missing_informative = required_informative - set(informative_candles.columns)
    if missing_informative:
        raise ValueError(
            "Swing trend informative candles must include date, high, low, and close columns"
        )

    swing_frame = compute_swing_points(
        informative_candles.loc[:, ["date", "high", "low", "close"]],
        atr_period=int(atr_period),
        atr_multiplier=float(atr_multiplier),
    )
    result = merge_informative_pair(
        dataframe.copy(), swing_frame, base_timeframe, condition_timeframe, ffill=True
    )
    suffix = condition_timeframe.lower()
    last_type = result[f"swing_last_type_{suffix}"].fillna(0)
    last_price = result[f"swing_last_price_{suffix}"]
    prev_price = result[f"swing_prev_price_{suffix}"]
    close = result["close"]

    last_high = last_type == 1
    last_low = last_type == -1
    short_allowed = (last_high & (close < last_price)) | (
        last_low & (close <= last_price) & (close < prev_price)
    )
    long_allowed = (last_low & (close > last_price)) | (
        last_high & (close >= last_price) & (close > prev_price)
    )
    if "enter_long" in result:
        result["enter_long"] = result["enter_long"].fillna(False).astype(bool) & long_allowed
    if "enter_short" in result:
        result["enter_short"] = result["enter_short"].fillna(False).astype(bool) & short_allowed
    return result


def apply_trend_condition(
    dataframe: pd.DataFrame,
    informative_candles: pd.DataFrame,
    *,
    base_timeframe: str,
    condition: dict[str, object],
) -> pd.DataFrame:
    """Apply the configured higher-timeframe trend condition (EMA bands or swing points)."""
    common = {
        "base_timeframe": base_timeframe,
        "condition_timeframe": str(condition["timeframe"]),
    }
    if condition.get("mode", "ema") == "swing":
        return apply_swing_trend_condition(
            dataframe,
            informative_candles,
            atr_period=int(condition.get("atrPeriod", 14)),
            atr_multiplier=float(condition.get("atrMultiplier", 1.5)),
            **common,
        )
    return apply_ema_trend_condition(
        dataframe,
        informative_candles,
        timeperiod=int(condition["timeperiod"]),
        **common,
    )
