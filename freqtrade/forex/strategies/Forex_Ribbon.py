"""Forex strategy based on a Guppy-style EMA ribbon."""

import talib.abstract as ta
from pandas import DataFrame

from freqtrade.forex.features import (
    apply_entry_signals,
    clear_exit_signals,
    copy_strategy_parameters,
    rising_edge,
)
from freqtrade.strategy import DecimalParameter, IntParameter, IStrategy


GROUP_SIZE = 6


class ForexRibbon(IStrategy):
    """Enter when the fast EMA group fully separates from the slow group."""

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

    # Fast group tops out at 10 + 5 * 3 = 25, below the slow group's minimum of 25.
    fast_start = IntParameter(3, 10, default=5, space="buy")
    fast_step = IntParameter(1, 3, default=2, space="buy")
    slow_start = IntParameter(25, 60, default=30, space="buy")
    slow_step = IntParameter(3, 10, default=5, space="buy")
    separation = DecimalParameter(0.0, 1.0, default=0.1, decimals=2, space="buy")
    hyperopt_search_bounds = {
        "fast_start": (3, 10),
        "fast_step": (1, 3),
        "slow_start": (25, 60),
        "slow_step": (3, 10),
        "separation": (0.0, 1.0),
    }

    def __init__(self, config: dict | None = None) -> None:
        super().__init__(config or {})
        copy_strategy_parameters(self)

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        fast_start, fast_step = int(self.fast_start.value), int(self.fast_step.value)
        slow_start, slow_step = int(self.slow_start.value), int(self.slow_step.value)
        close = dataframe["close"]
        fast = [ta.EMA(close, timeperiod=fast_start + i * fast_step) for i in range(GROUP_SIZE)]
        slow = [ta.EMA(close, timeperiod=slow_start + i * slow_step) for i in range(GROUP_SIZE)]
        fast_frame = DataFrame(fast).T
        slow_frame = DataFrame(slow).T
        dataframe["fast_min"] = fast_frame.min(axis=1, skipna=False)
        dataframe["fast_max"] = fast_frame.max(axis=1, skipna=False)
        dataframe["slow_min"] = slow_frame.min(axis=1, skipna=False)
        dataframe["slow_max"] = slow_frame.max(axis=1, skipna=False)
        dataframe["ribbon_atr"] = ta.ATR(dataframe, timeperiod=14)
        return dataframe

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        margin = float(self.separation.value) * dataframe["ribbon_atr"]
        bullish = (dataframe["fast_min"] - dataframe["slow_max"]) > margin
        bearish = (dataframe["slow_min"] - dataframe["fast_max"]) > margin
        return apply_entry_signals(
            dataframe, rising_edge(bullish), rising_edge(bearish), self.timeframe
        )

    def populate_exit_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        return clear_exit_signals(dataframe)
