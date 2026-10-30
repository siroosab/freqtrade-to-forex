"""Forex strategy that trades DI crosses filtered by ADX strength."""

import talib.abstract as ta
from pandas import DataFrame

from freqtrade.forex.features import (
    apply_entry_signals,
    clear_exit_signals,
    copy_strategy_parameters,
    rising_edge,
)
from freqtrade.strategy import IntParameter, IStrategy


class ForexAdxDi(IStrategy):
    """Enter when DI+/DI- separate by a margin while ADX is strong and rising."""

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

    adx_period = IntParameter(7, 30, default=14, space="buy")
    adx_min = IntParameter(15, 35, default=20, space="buy")
    di_margin = IntParameter(0, 10, default=2, space="buy")
    hyperopt_search_bounds = {
        "adx_period": (7, 30),
        "adx_min": (15, 35),
        "di_margin": (0, 10),
    }

    def __init__(self, config: dict | None = None) -> None:
        super().__init__(config or {})
        copy_strategy_parameters(self)

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        period = int(self.adx_period.value)
        dataframe["adx"] = ta.ADX(dataframe, timeperiod=period)
        dataframe["plus_di"] = ta.PLUS_DI(dataframe, timeperiod=period)
        dataframe["minus_di"] = ta.MINUS_DI(dataframe, timeperiod=period)
        return dataframe

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        strong = (dataframe["adx"] >= self.adx_min.value) & (
            dataframe["adx"] > dataframe["adx"].shift(1)
        )
        spread = dataframe["plus_di"] - dataframe["minus_di"]
        margin = self.di_margin.value
        long_signal = rising_edge((spread > margin) & strong)
        short_signal = rising_edge((spread < -margin) & strong)
        return apply_entry_signals(dataframe, long_signal, short_signal, self.timeframe)

    def populate_exit_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        return clear_exit_signals(dataframe)
