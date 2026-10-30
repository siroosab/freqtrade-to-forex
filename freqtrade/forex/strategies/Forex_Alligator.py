"""Forex strategy based on the Williams Alligator."""

import talib.abstract as ta
from pandas import DataFrame

from freqtrade.forex.features import (
    apply_entry_signals,
    clear_exit_signals,
    copy_strategy_parameters,
    rising_edge,
    smma,
)
from freqtrade.strategy import DecimalParameter, IntParameter, IStrategy


class ForexAlligator(IStrategy):
    """Enter when the Alligator lines fan out in order with price outside the mouth."""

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

    # Ranges do not overlap, so lips < teeth < jaw always holds.
    jaw_period = IntParameter(13, 34, default=13, space="buy")
    teeth_period = IntParameter(8, 12, default=8, space="buy")
    lips_period = IntParameter(3, 7, default=5, space="buy")
    min_spread = DecimalParameter(0.0, 1.0, default=0.2, decimals=2, space="buy")
    hyperopt_search_bounds = {
        "jaw_period": (13, 34),
        "teeth_period": (8, 12),
        "lips_period": (3, 7),
        "min_spread": (0.0, 1.0),
    }

    def __init__(self, config: dict | None = None) -> None:
        super().__init__(config or {})
        copy_strategy_parameters(self)

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        median = (dataframe["high"] + dataframe["low"]) / 2
        # Forward display shifts of 8/5/3 candles use past values, so no lookahead.
        dataframe["jaw"] = smma(median, int(self.jaw_period.value)).shift(8)
        dataframe["teeth"] = smma(median, int(self.teeth_period.value)).shift(5)
        dataframe["lips"] = smma(median, int(self.lips_period.value)).shift(3)
        dataframe["gator_atr"] = ta.ATR(dataframe, timeperiod=14)
        return dataframe

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        margin = float(self.min_spread.value) * dataframe["gator_atr"]
        jaw, teeth, lips = dataframe["jaw"], dataframe["teeth"], dataframe["lips"]
        bullish = (
            (lips > teeth) & (teeth > jaw) & ((lips - jaw) >= margin) & (dataframe["close"] > lips)
        )
        bearish = (
            (lips < teeth) & (teeth < jaw) & ((jaw - lips) >= margin) & (dataframe["close"] < lips)
        )
        return apply_entry_signals(
            dataframe, rising_edge(bullish), rising_edge(bearish), self.timeframe
        )

    def populate_exit_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        return clear_exit_signals(dataframe)
