"""Forex strategy that enters on Keltner channel breakouts."""

import talib.abstract as ta
from pandas import DataFrame

from freqtrade.forex.features import (
    apply_entry_signals,
    clear_exit_signals,
    copy_strategy_parameters,
    rising_edge,
)
from freqtrade.strategy import DecimalParameter, IntParameter, IStrategy


class ForexKeltner(IStrategy):
    """Enter when close leaves an ATR channel while the channel EMA slopes the same way."""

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

    ema_period = IntParameter(10, 50, default=20, space="buy")
    atr_period = IntParameter(7, 30, default=10, space="buy")
    multiplier = DecimalParameter(1.0, 3.5, default=2.0, decimals=1, space="buy")
    hyperopt_search_bounds = {
        "ema_period": (10, 50),
        "atr_period": (7, 30),
        "multiplier": (1.0, 3.5),
    }

    def __init__(self, config: dict | None = None) -> None:
        super().__init__(config or {})
        copy_strategy_parameters(self)

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        middle = ta.EMA(dataframe["close"], timeperiod=int(self.ema_period.value))
        atr = ta.ATR(dataframe, timeperiod=int(self.atr_period.value))
        width = float(self.multiplier.value) * atr
        dataframe["kc_mid"] = middle
        dataframe["kc_upper"] = middle + width
        dataframe["kc_lower"] = middle - width
        return dataframe

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        slope = dataframe["kc_mid"].diff()
        long_signal = rising_edge((dataframe["close"] > dataframe["kc_upper"]) & (slope > 0))
        short_signal = rising_edge((dataframe["close"] < dataframe["kc_lower"]) & (slope < 0))
        return apply_entry_signals(dataframe, long_signal, short_signal, self.timeframe)

    def populate_exit_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        return clear_exit_signals(dataframe)
