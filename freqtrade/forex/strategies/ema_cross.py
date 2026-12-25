from copy import deepcopy

import pandas as pd
import talib.abstract as ta
from pandas import DataFrame

from freqtrade.forex.features import add_chained_ema_indicators
from freqtrade.strategy import IStrategy, IntParameter


class ForexEmaCrossStrategy(IStrategy):
    INTERFACE_VERSION = 3
    can_short = True
    timeframe = "15m"
    startup_candle_count = 100
    process_only_new_candles = True
    use_exit_signal = True
    minimal_roi = {"0": 0.002, "60": 0.001, "180": 0.0}
    stoploss = -0.08

    entry_fast_ema_index = IntParameter(2, 7, default=4, space="buy")
    entry_slow_ema_index = IntParameter(8, 21, default=15, space="buy")
    entry_ema_timeperiod = IntParameter(7, 21, default=14, space="buy")
    exit_fast_ema_index = IntParameter(2, 4, default=3, space="sell")
    exit_slow_ema_index = IntParameter(5, 7, default=6, space="sell")
    exit_ema_timeperiod = IntParameter(2, 6, default=4, space="sell")
    count_reset_threshold = IntParameter(1, 10, default=2, space="buy")

    hyperopt_search_bounds = {
        "entry_fast_ema_index": (2, 7),
        "entry_slow_ema_index": (8, 21),
        "entry_ema_timeperiod": (7, 21),
        "exit_fast_ema_index": (2, 4),
        "exit_slow_ema_index": (5, 7),
        "exit_ema_timeperiod": (2, 6),
        "count_reset_threshold": (1, 10),
    }

    def __init__(self, config: dict | None = None) -> None:
        super().__init__(config or {})
        for name in (
            "entry_fast_ema_index",
            "entry_slow_ema_index",
            "entry_ema_timeperiod",
            "exit_fast_ema_index",
            "exit_slow_ema_index",
            "exit_ema_timeperiod",
            "count_reset_threshold",
        ):
            setattr(self, name, deepcopy(getattr(type(self), name)))
        self.entry_fast_ema_index.opt_range = list(range(2, 8))
        self.entry_slow_ema_index.opt_range = list(range(8, 22))
        self.entry_ema_timeperiod.opt_range = list(range(7, 22))
        self.exit_fast_ema_index.opt_range = list(range(2, 5))
        self.exit_slow_ema_index.opt_range = list(range(5, 8))
        self.exit_ema_timeperiod.opt_range = list(range(2, 7))
        self.count_reset_threshold.opt_range = list(range(1, 11))

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        entry_period = int(self.entry_ema_timeperiod.value)
        exit_period = int(self.exit_ema_timeperiod.value)
        reset_threshold = int(self.count_reset_threshold.value)

        add_chained_ema_indicators(dataframe, ema_count=31, timeperiod=entry_period)
        threshold_mask_low = dataframe["count_low"].le(reset_threshold)
        threshold_mask_hi = dataframe["count_hi"].le(reset_threshold)
        dataframe["count_low"] = dataframe["count_low"].mask(threshold_mask_low, 0)
        dataframe["count_hi"] = dataframe["count_hi"].mask(threshold_mask_hi, 0)

        for index in range(2, 8):
            dataframe[f"ema_x_{index}"] = ta.EMA(
                dataframe["close"],
                timeperiod=entry_period,
            )

        dataframe["exit_ema_x_2"] = ta.EMA(dataframe["close"], timeperiod=2)
        for index in range(3, 8):
            dataframe[f"exit_ema_x_{index}"] = ta.EMA(
                dataframe[f"exit_ema_x_{index - 1}"],
                timeperiod=exit_period,
            )
        return dataframe

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        fast = int(self.entry_fast_ema_index.value)
        slow = int(self.entry_slow_ema_index.value)
        fast_values = dataframe[f"ema_x_{fast}"]
        slow_values = dataframe[f"ema_x_{slow}"]
        dataframe["enter_long"] = (
            (fast_values > slow_values)
            & (fast_values.shift(1).fillna(fast_values) <= slow_values.shift(1).fillna(slow_values))
        )
        dataframe["enter_short"] = (
            (fast_values < slow_values)
            & (fast_values.shift(1).fillna(fast_values) >= slow_values.shift(1).fillna(slow_values))
        )
        return dataframe

    def populate_exit_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        fast = int(self.exit_fast_ema_index.value)
        slow = int(self.exit_slow_ema_index.value)
        fast_values = dataframe[f"exit_ema_x_{fast}"]
        slow_values = dataframe[f"exit_ema_x_{slow}"]
        dataframe["exit_long"] = (
            (fast_values < slow_values)
            & (fast_values.shift(1).fillna(fast_values) > slow_values.shift(1).fillna(slow_values))
        )
        dataframe["exit_short"] = (
            (fast_values > slow_values)
            & (fast_values.shift(1).fillna(fast_values) <= slow_values.shift(1).fillna(slow_values))
        )
        return dataframe


class ForexEmaStrategy(ForexEmaCrossStrategy):
    """Backward-compatible EMA strategy name used by existing forex configuration."""
    timeframe = "5m"
    startup_candle_count = 100

    def __init__(self, config: dict | None = None) -> None:
        super().__init__(config)
        config = config or {}
        self.fast_period = int(config.get("forex_fast_period", 2))
        self.slow_period = int(config.get("forex_slow_period", 3))
        if self.fast_period <= 0 or self.slow_period <= 0:
            raise ValueError("Forex EMA periods must be positive")

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe["fast_ema"] = ta.EMA(
            dataframe["close"],
            timeperiod=self.fast_period,
        )
        dataframe["slow_ema"] = ta.EMA(
            dataframe["close"],
            timeperiod=self.slow_period,
        )
        return dataframe

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        if "fast_ema" not in dataframe or "slow_ema" not in dataframe:
            fast = dataframe["ema_x_4"]
            slow = dataframe["ema_x_15"]
            dataframe["enter_long"] = (
                (fast > slow)
                & (fast.shift(1).fillna(fast) <= slow.shift(1).fillna(slow))
            )
            dataframe["enter_short"] = (
                (fast < slow)
                & (fast.shift(1).fillna(fast) >= slow.shift(1).fillna(slow))
            )
            return dataframe
        fast = dataframe["fast_ema"]
        slow = dataframe["slow_ema"]
        long_cross = (fast > slow) & (fast.shift(1).fillna(fast) <= slow.shift(1).fillna(slow))
        short_cross = (fast < slow) & (fast.shift(1).fillna(fast) >= slow.shift(1).fillna(slow))
        dataframe["enter_long"] = long_cross.fillna(False)
        dataframe["enter_short"] = short_cross.fillna(False)
        if len(dataframe) > self.startup_candle_count:
            warmup = range(min(len(dataframe), self.startup_candle_count))
            dataframe.loc[dataframe.index[warmup], "enter_long"] = False
            dataframe.loc[dataframe.index[warmup], "enter_short"] = False
        elif len(dataframe) <= self.startup_candle_count:
            dataframe["enter_long"] = False
            dataframe["enter_short"] = False
        return dataframe

    def populate_exit_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        if "fast_ema" not in dataframe or "slow_ema" not in dataframe:
            return super().populate_exit_trend(dataframe, metadata)
        fast = dataframe["fast_ema"]
        slow = dataframe["slow_ema"]
        dataframe["exit_long"] = (
            (fast < slow)
            & (fast.shift(1).fillna(fast) >= slow.shift(1).fillna(slow))
        ).fillna(False)
        dataframe["exit_short"] = (
            (fast > slow)
            & (fast.shift(1).fillna(fast) <= slow.shift(1).fillna(slow))
        ).fillna(False)
        return dataframe
