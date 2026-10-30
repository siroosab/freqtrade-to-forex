"""Forex strategy that enters on SuperTrend direction flips."""

import talib.abstract as ta
from pandas import DataFrame

from freqtrade.forex.features import (
    add_supertrend,
    apply_entry_signals,
    clear_exit_signals,
    copy_strategy_parameters,
    rising_edge,
)
from freqtrade.strategy import DecimalParameter, IntParameter, IStrategy


class ForexSuperTrend(IStrategy):
    """Enter when the SuperTrend flips side, filtered by a minimum ADX."""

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

    atr_period = IntParameter(7, 30, default=10, space="buy")
    multiplier = DecimalParameter(1.5, 5.0, default=3.0, decimals=1, space="buy")
    adx_min = IntParameter(0, 30, default=15, space="buy")
    hyperopt_search_bounds = {
        "atr_period": (7, 30),
        "multiplier": (1.5, 5.0),
        "adx_min": (0, 30),
    }

    def __init__(self, config: dict | None = None) -> None:
        super().__init__(config or {})
        copy_strategy_parameters(self)

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        add_supertrend(dataframe, int(self.atr_period.value), float(self.multiplier.value))
        dataframe["adx"] = ta.ADX(dataframe, timeperiod=14)
        return dataframe

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        trending = dataframe["adx"] >= self.adx_min.value
        long_signal = rising_edge(dataframe["st_dir"].eq(1)) & trending
        short_signal = rising_edge(dataframe["st_dir"].eq(-1)) & trending
        # The first valid candle is not a flip; direction 0 means warm-up.
        long_signal &= dataframe["st_dir"].shift(1).eq(-1)
        short_signal &= dataframe["st_dir"].shift(1).eq(1)
        return apply_entry_signals(dataframe, long_signal, short_signal, self.timeframe)

    def populate_exit_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        return clear_exit_signals(dataframe)
