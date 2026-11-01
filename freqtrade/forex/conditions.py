"""Reusable strategy-wide entry conditions for forex strategies."""

from __future__ import annotations

from numbers import Integral

import numpy as np
import pandas as pd
import talib.abstract as ta

# The legacy "EMA_TREND"/emaTrendCondition names are kept so saved approvals and API
# payloads stay valid; the condition is now a higher-timeframe swing structure filter.
SWING_ATR_PERIOD = 14
SWING_DISTANCE_ATR_STEP = 0.25
SWING_MIN_HISTORY_CANDLES = 120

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
DEFAULT_EMA_TREND_CONDITION: dict[str, object] = {
    "enabled": True,
    "timeframe": "1h",
    "timeperiod": 7,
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

    return {
        "enabled": enabled,
        "timeframe": timeframe,
        "timeperiod": int(timeperiod),
    }


def normalize_approved_ema_trend_condition(settings: object | None) -> dict[str, object]:
    """Keep pre-condition approvals behaviorally unchanged until they are re-approved."""
    if settings is None:
        return {"enabled": False, "timeframe": "1h", "timeperiod": 7}
    return normalize_ema_trend_condition(settings)


def confirmed_swings(
    high: np.ndarray, low: np.ndarray, distance: np.ndarray
) -> tuple[np.ndarray, np.ndarray]:
    """Return the last confirmed swing high/low known after each candle closes.

    A swing high is confirmed only once price has fallen ``distance`` below it and it
    stands ``distance`` above the last confirmed swing low; a swing low is confirmed
    symmetrically. Confirmed swings never change afterwards, so the output is causal.
    """
    size = len(high)
    swing_high = np.full(size, np.nan)
    swing_low = np.full(size, np.nan)
    last_high = last_low = np.nan
    cand_high = cand_low = np.nan
    seeking = None  # None until the first swing is confirmed, then "high" or "low"
    for i in range(size):
        d = distance[i]
        if np.isnan(d) or np.isnan(high[i]) or np.isnan(low[i]):
            swing_high[i], swing_low[i] = last_high, last_low
            continue
        if np.isnan(cand_high) or high[i] > cand_high and seeking != "low":
            cand_high = high[i]
        if np.isnan(cand_low) or low[i] < cand_low and seeking != "high":
            cand_low = low[i]
        if seeking in (None, "high") and cand_high - low[i] >= d and (
            np.isnan(last_low) or cand_high - last_low >= d
        ):
            last_high, seeking, cand_low = cand_high, "low", low[i]
        elif seeking in (None, "low") and high[i] - cand_low >= d and (
            np.isnan(last_high) or last_high - cand_low >= d
        ):
            last_low, seeking, cand_high = cand_low, "high", high[i]
        swing_high[i], swing_low[i] = last_high, last_low
    return swing_high, swing_low


def apply_swing_structure_condition(
    dataframe: pd.DataFrame,
    informative_candles: pd.DataFrame,
    *,
    base_timeframe: str,
    condition_timeframe: str,
    timeperiod: int,
) -> pd.DataFrame:
    """Gate entries using confirmed swing highs/lows of completed higher-timeframe candles.

    Longs need the main-timeframe close above the last confirmed swing low and shorts
    need it below the last confirmed swing high. ``timeperiod`` sets the minimum swing
    distance as ``timeperiod * SWING_DISTANCE_ATR_STEP`` higher-timeframe ATRs.
    """
    from freqtrade.strategy.strategy_helper import merge_informative_pair

    if "date" not in dataframe.columns or "close" not in dataframe.columns:
        raise ValueError("Swing condition candles must include date and close columns")
    required_informative = {"date", "high", "low", "close"}
    if not required_informative <= set(informative_candles.columns):
        raise ValueError(
            "Swing condition informative candles must include date, high, low, and close columns"
        )
    if (
        not isinstance(timeperiod, Integral)
        or isinstance(timeperiod, bool)
        or not 2 <= timeperiod <= 37
    ):
        raise ValueError("timeperiod must be an integer from 2 to 37")

    swing_frame = informative_candles.loc[:, ["date", "high", "low", "close"]].copy()
    atr = ta.ATR(swing_frame, timeperiod=SWING_ATR_PERIOD).to_numpy(dtype=float)
    swing_high, swing_low = confirmed_swings(
        swing_frame["high"].to_numpy(dtype=float),
        swing_frame["low"].to_numpy(dtype=float),
        atr * (int(timeperiod) * SWING_DISTANCE_ATR_STEP),
    )
    swing_frame["swing_high"] = swing_high
    swing_frame["swing_low"] = swing_low
    result = merge_informative_pair(
        dataframe.copy(),
        swing_frame.loc[:, ["date", "swing_high", "swing_low"]],
        base_timeframe,
        condition_timeframe,
        ffill=True,
    )
    suffix = condition_timeframe.lower()
    if "enter_long" in result:
        result["enter_long"] = result["enter_long"].fillna(False).astype(bool) & (
            result["close"] > result[f"swing_low_{suffix}"]
        )
    if "enter_short" in result:
        result["enter_short"] = result["enter_short"].fillna(False).astype(bool) & (
            result["close"] < result[f"swing_high_{suffix}"]
        )
    return result
