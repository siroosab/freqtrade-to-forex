"""Forex strategy that enters when Parabolic SAR flips side of price."""

import talib.abstract as ta
from pandas import DataFrame

from freqtrade.forex.features import (
    apply_entry_signals,
    clear_exit_signals,
    copy_strategy_parameters,
    rising_edge,
)
from freqtrade.strategy import DecimalParameter, IntParameter, IStrategy


class ForexPsar(IStrategy):
    """Enter on a SAR flip while ADX shows the market is trending."""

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

    sar_step = DecimalParameter(0.01, 0.05, default=0.02, decimals=3, space="buy")
    sar_max = DecimalParameter(0.10, 0.30, default=0.20, decimals=2, space="buy")
    adx_min = IntParameter(10, 30, default=18, space="buy")
    hyperopt_search_bounds = {
        "sar_step": (0.01, 0.05),
        "sar_max": (0.10, 0.30),
        "adx_min": (10, 30),
    }

    def __init__(self, config: dict | None = None) -> None:
        super().__init__(config or {})
        copy_strategy_parameters(self)

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe["sar"] = ta.SAR(
            dataframe,
            acceleration=float(self.sar_step.value),
            maximum=float(self.sar_max.value),
        )
        dataframe["adx"] = ta.ADX(dataframe, timeperiod=14)
        return dataframe

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        trending = dataframe["adx"] >= self.adx_min.value
        long_signal = rising_edge(dataframe["sar"] < dataframe["close"]) & trending
        short_signal = rising_edge(dataframe["sar"] > dataframe["close"]) & trending
        # Skip the first valid SAR candle, which is not a flip.
        long_signal &= dataframe["sar"].shift(1).notna()
        short_signal &= dataframe["sar"].shift(1).notna()
        return apply_entry_signals(dataframe, long_signal, short_signal, self.timeframe)

    def populate_exit_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        return clear_exit_signals(dataframe)
