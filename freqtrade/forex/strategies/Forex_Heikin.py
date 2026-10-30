"""Forex strategy that enters on Heikin Ashi color flips."""

import numpy as np
import talib.abstract as ta
from pandas import DataFrame

from freqtrade.forex.features import (
    add_heikin_ashi,
    apply_entry_signals,
    clear_exit_signals,
    copy_strategy_parameters,
)
from freqtrade.strategy import CategoricalParameter, IntParameter, IStrategy


class ForexHeikin(IStrategy):
    """Enter after a color flip confirmed by consecutive candles and an EMA filter."""

    INTERFACE_VERSION = 3
    can_short = True
    timeframe = "15m"
    startup_candle_count = 900
    precompute_backtest_indicators = True
    minimal_roi = {
        "0": 0.0005,
        "60": 0.0004,
        "180": 0.0003,
        "360": 0.0002,
        "720": 0.0,
    }
    stoploss = -0.50
    process_only_new_candles = True
    use_exit_signal = False

    trend_ema = IntParameter(20, 200, default=50, space="buy")
    confirm_candles = IntParameter(1, 3, default=2, space="buy")
    flat_edge = CategoricalParameter([True, False], default=False, space="buy")
    hyperopt_search_bounds = {
        "trend_ema": (20, 200),
        "confirm_candles": (1, 3),
    }

    def __init__(self, config: dict | None = None) -> None:
        super().__init__(config or {})
        copy_strategy_parameters(self)

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        add_heikin_ashi(dataframe)
        dataframe["trend_ema"] = ta.EMA(dataframe["close"], timeperiod=int(self.trend_ema.value))
        return dataframe

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        count = int(self.confirm_candles.value)
        bull = dataframe["ha_close"] > dataframe["ha_open"]
        bear = dataframe["ha_close"] < dataframe["ha_open"]
        long_signal = (
            (bull.rolling(count).sum() == count)
            & bear.shift(count, fill_value=False)
            & (dataframe["close"] > dataframe["trend_ema"])
        )
        short_signal = (
            (bear.rolling(count).sum() == count)
            & bull.shift(count, fill_value=False)
            & (dataframe["close"] < dataframe["trend_ema"])
        )
        if self.flat_edge.value:
            long_signal &= np.isclose(dataframe["ha_low"], dataframe["ha_open"])
            short_signal &= np.isclose(dataframe["ha_high"], dataframe["ha_open"])
        return apply_entry_signals(dataframe, long_signal, short_signal, self.timeframe)

    def populate_exit_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        return clear_exit_signals(dataframe)
