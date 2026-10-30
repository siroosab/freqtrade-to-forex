"""Forex strategy that enters on Donchian channel breakouts."""

import talib.abstract as ta
from pandas import DataFrame

from freqtrade.forex.features import (
    apply_entry_signals,
    clear_exit_signals,
    copy_strategy_parameters,
    rising_edge,
)
from freqtrade.strategy import IntParameter, IStrategy


class ForexDonchian(IStrategy):
    """Enter when close breaks the prior n-bar high/low in the EMA trend direction."""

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

    channel_period = IntParameter(10, 60, default=20, space="buy")
    trend_ema = IntParameter(50, 300, default=200, space="buy")
    hyperopt_search_bounds = {
        "channel_period": (10, 60),
        "trend_ema": (50, 300),
    }

    def __init__(self, config: dict | None = None) -> None:
        super().__init__(config or {})
        copy_strategy_parameters(self)

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        period = int(self.channel_period.value)
        # Shifted so the breakout candle is compared with the prior channel.
        dataframe["dc_upper"] = dataframe["high"].rolling(period).max().shift(1)
        dataframe["dc_lower"] = dataframe["low"].rolling(period).min().shift(1)
        dataframe["dc_mid"] = (dataframe["dc_upper"] + dataframe["dc_lower"]) / 2
        dataframe["trend_ema"] = ta.EMA(dataframe["close"], timeperiod=int(self.trend_ema.value))
        return dataframe

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        long_signal = rising_edge(
            (dataframe["close"] > dataframe["dc_upper"])
            & (dataframe["close"] > dataframe["trend_ema"])
        )
        short_signal = rising_edge(
            (dataframe["close"] < dataframe["dc_lower"])
            & (dataframe["close"] < dataframe["trend_ema"])
        )
        return apply_entry_signals(dataframe, long_signal, short_signal, self.timeframe)

    def populate_exit_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        return clear_exit_signals(dataframe)
