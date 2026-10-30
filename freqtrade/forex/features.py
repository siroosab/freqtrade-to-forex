"""Composable DataFrame feature contracts for forex strategies."""

from __future__ import annotations

from collections.abc import Iterable
from copy import deepcopy
from numbers import Integral
from typing import Any, Protocol

import numpy as np
import pandas as pd
import talib.abstract as ta

from freqtrade.strategy.parameters import BaseParameter
from freqtrade.timeframe import timeframe_to_seconds


class ForexFeature(Protocol):
    def __call__(self, dataframe: pd.DataFrame) -> pd.DataFrame: ...


def add_chained_ema_indicators(
    dataframe: pd.DataFrame,
    ema_count: int,
    timeperiod: int,
) -> pd.DataFrame:
    """Add chained EMA columns and per-candle counts above and below ``ema_x_2``."""
    if not isinstance(ema_count, Integral) or isinstance(ema_count, bool) or ema_count < 1:
        raise ValueError("ema_count must be a positive integer")
    if not isinstance(timeperiod, Integral) or isinstance(timeperiod, bool) or timeperiod < 1:
        raise ValueError("timeperiod must be a positive integer")

    ema_columns = ["ema_x_2"]
    dataframe[ema_columns[0]] = ta.EMA(dataframe["close"], timeperiod=2)

    for index in range(1, int(ema_count)):
        column = f"ema_x_{index + 2}"
        dataframe[column] = ta.EMA(
            dataframe[ema_columns[-1]],
            timeperiod=int(timeperiod),
        )
        ema_columns.append(column)

    baseline = dataframe["ema_x_2"]
    subsequent_emas = dataframe.loc[:, ema_columns[1:]]
    dataframe["count_hi"] = subsequent_emas.gt(baseline, axis=0).sum(axis=1).astype("int64")
    dataframe["count_low"] = subsequent_emas.lt(baseline, axis=0).sum(axis=1).astype("int64")
    return dataframe


def copy_strategy_parameters(strategy: Any) -> None:
    """Give the instance its own copy of every class-level hyperopt parameter."""
    for strategy_type in reversed(type(strategy).__mro__):
        for name, value in vars(strategy_type).items():
            if isinstance(value, BaseParameter):
                setattr(strategy, name, deepcopy(value))


def apply_entry_signals(
    dataframe: pd.DataFrame,
    long_signal: pd.Series,
    short_signal: pd.Series,
    timeframe: str,
) -> pd.DataFrame:
    """Set entry flags, requiring the two latest candles to be contiguous."""
    if "date" in dataframe:
        step = timeframe_to_seconds(timeframe)
        gap = dataframe["date"].diff().dt.total_seconds()
        contiguous = gap.eq(step) & gap.shift(1).eq(step)
    else:
        contiguous = pd.Series(True, index=dataframe.index)
    dataframe["enter_long"] = long_signal.fillna(False).astype(bool) & contiguous
    dataframe["enter_short"] = short_signal.fillna(False).astype(bool) & contiguous
    return dataframe


def clear_exit_signals(dataframe: pd.DataFrame) -> pd.DataFrame:
    dataframe["exit_long"] = False
    dataframe["exit_short"] = False
    return dataframe


def rising_edge(condition: pd.Series) -> pd.Series:
    """True on the candle where ``condition`` turns on."""
    condition = condition.fillna(False).astype(bool)
    return condition & ~condition.shift(1, fill_value=False)


def smma(values: pd.Series, length: int) -> pd.Series:
    """Wilder/smoothed moving average."""
    return values.ewm(alpha=1.0 / length, adjust=False, min_periods=length).mean()


def add_supertrend(dataframe: pd.DataFrame, atr_period: int, multiplier: float) -> pd.DataFrame:
    """Add ``supertrend`` line and ``st_dir`` (+1 up, -1 down)."""
    atr = ta.ATR(dataframe, timeperiod=atr_period).to_numpy(dtype=float)
    hl2 = ((dataframe["high"] + dataframe["low"]) / 2).to_numpy(dtype=float)
    close = dataframe["close"].to_numpy(dtype=float)
    upper_basic = hl2 + multiplier * atr
    lower_basic = hl2 - multiplier * atr
    size = len(dataframe)
    upper = np.full(size, np.nan)
    lower = np.full(size, np.nan)
    line = np.full(size, np.nan)
    direction = np.zeros(size, dtype=np.int64)
    for i in range(size):
        if np.isnan(atr[i]):
            continue
        if i == 0 or np.isnan(upper[i - 1]):
            upper[i], lower[i], direction[i] = upper_basic[i], lower_basic[i], 1
        else:
            upper[i] = (
                upper_basic[i]
                if upper_basic[i] < upper[i - 1] or close[i - 1] > upper[i - 1]
                else upper[i - 1]
            )
            lower[i] = (
                lower_basic[i]
                if lower_basic[i] > lower[i - 1] or close[i - 1] < lower[i - 1]
                else lower[i - 1]
            )
            if direction[i - 1] == 1:
                direction[i] = -1 if close[i] < lower[i] else 1
            else:
                direction[i] = 1 if close[i] > upper[i] else -1
        line[i] = lower[i] if direction[i] == 1 else upper[i]
    dataframe["supertrend"] = line
    dataframe["st_dir"] = direction
    return dataframe


def add_heikin_ashi(dataframe: pd.DataFrame) -> pd.DataFrame:
    """Add ``ha_open``, ``ha_high``, ``ha_low`` and ``ha_close`` columns."""
    ha_close = (dataframe[["open", "high", "low", "close"]].sum(axis=1, min_count=4) / 4).to_numpy(
        dtype=float
    )
    ha_open = np.full(len(dataframe), np.nan)
    if len(dataframe):
        ha_open[0] = (float(dataframe["open"].iloc[0]) + float(dataframe["close"].iloc[0])) / 2
    for i in range(1, len(dataframe)):
        ha_open[i] = (ha_open[i - 1] + ha_close[i - 1]) / 2
    dataframe["ha_close"] = ha_close
    dataframe["ha_open"] = ha_open
    dataframe["ha_high"] = np.maximum.reduce(
        [dataframe["high"].to_numpy(dtype=float), ha_open, ha_close]
    )
    dataframe["ha_low"] = np.minimum.reduce(
        [dataframe["low"].to_numpy(dtype=float), ha_open, ha_close]
    )
    return dataframe


def add_session_vwap(dataframe: pd.DataFrame) -> pd.DataFrame:
    """Add ``vwap`` reset each UTC day; zero volume candles get unit weight."""
    typical = (dataframe["high"] + dataframe["low"] + dataframe["close"]) / 3
    weight = dataframe["volume"].clip(lower=0).replace(0, 1) if "volume" in dataframe else 1.0
    weighted = typical * weight
    if "date" in dataframe:
        session = dataframe["date"].dt.floor("D")
        dataframe["vwap"] = weighted.groupby(session).cumsum() / (
            pd.Series(weight, index=dataframe.index).groupby(session).cumsum()
        )
    else:
        dataframe["vwap"] = weighted.cumsum() / pd.Series(weight, index=dataframe.index).cumsum()
    return dataframe


class ForexFeaturePipeline:
    """Apply deterministic DataFrame features without changing candle alignment."""

    def __init__(self, features: Iterable[ForexFeature], *, warmup_candles: int = 0) -> None:
        if warmup_candles < 0:
            raise ValueError("warmup_candles must be non-negative")
        self.features = tuple(features)
        self.warmup_candles = warmup_candles

    def apply(self, dataframe: pd.DataFrame) -> pd.DataFrame:
        result = dataframe.copy()
        original_index = result.index
        original_length = len(result)
        for feature in self.features:
            result = feature(result)
            if len(result) != original_length or not result.index.equals(original_index):
                raise ValueError("feature functions must preserve candle length and index")
        return result

    def ready_mask(self, dataframe: pd.DataFrame) -> pd.Series:
        mask = pd.Series(False, index=dataframe.index, dtype=bool)
        if self.warmup_candles < len(dataframe):
            mask.iloc[self.warmup_candles :] = True
        return mask
