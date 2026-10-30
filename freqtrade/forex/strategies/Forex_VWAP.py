"""Forex strategy that trades crosses of the daily session VWAP."""

import talib.abstract as ta
from pandas import DataFrame

from freqtrade.forex.features import (
    add_session_vwap,
    apply_entry_signals,
    clear_exit_signals,
    copy_strategy_parameters,
    rising_edge,
)
from freqtrade.strategy import DecimalParameter, IntParameter, IStrategy


class ForexVwap(IStrategy):
    """Enter when close moves beyond VWAP by an ATR margin in the EMA trend direction."""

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

    atr_period = IntParameter(7, 30, default=14, space="buy")
    deviation = DecimalParameter(0.0, 1.5, default=0.3, decimals=2, space="buy")
    trend_ema = IntParameter(20, 200, default=50, space="buy")
    hyperopt_search_bounds = {
        "atr_period": (7, 30),
        "deviation": (0.0, 1.5),
        "trend_ema": (20, 200),
    }

    def __init__(self, config: dict | None = None) -> None:
        super().__init__(config or {})
        copy_strategy_parameters(self)

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        add_session_vwap(dataframe)
        dataframe["vwap_atr"] = ta.ATR(dataframe, timeperiod=int(self.atr_period.value))
        dataframe["trend_ema"] = ta.EMA(dataframe["close"], timeperiod=int(self.trend_ema.value))
        return dataframe

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        margin = float(self.deviation.value) * dataframe["vwap_atr"]
        long_signal = rising_edge(
            (dataframe["close"] > dataframe["vwap"] + margin)
            & (dataframe["close"] > dataframe["trend_ema"])
        )
        short_signal = rising_edge(
            (dataframe["close"] < dataframe["vwap"] - margin)
            & (dataframe["close"] < dataframe["trend_ema"])
        )
        return apply_entry_signals(dataframe, long_signal, short_signal, self.timeframe)

    def populate_exit_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        return clear_exit_signals(dataframe)
