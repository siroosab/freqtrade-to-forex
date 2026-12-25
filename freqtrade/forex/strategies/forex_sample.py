from copy import deepcopy

import pandas as pd
import talib.abstract as ta
from pandas import DataFrame

from freqtrade.forex.features import add_heikin_ashi
from freqtrade.strategy import IStrategy, IntParameter, informative


class ForexSampleStrategy(IStrategy):
    INTERFACE_VERSION = 3
    can_short = True
    timeframe = "15m"
    startup_candle_count = 100
    process_only_new_candles = True
    use_exit_signal = False
    minimal_roi = {
        "0": 0.0005,
        "60": 0.0004,
        "180": 0.0003,
        "360": 0.0002,
        "720": 0.0,
    }
    stoploss = -0.05

    buy_rsi = IntParameter(20, 60, default=45, space="buy")
    sell_rsi = IntParameter(40, 80, default=55, space="sell")
    max_streak = IntParameter(2, 10, default=3, space="buy")
    min_streak = IntParameter(2, 10, default=3, space="sell")

    hyperopt_search_bounds = {
        "buy_rsi": (20, 60),
        "sell_rsi": (40, 80),
        "max_streak": (2, 10),
        "min_streak": (2, 10),
    }

    def __init__(self, config: dict | None = None) -> None:
        super().__init__(config or {})
        for name in ("buy_rsi", "sell_rsi", "max_streak", "min_streak"):
            setattr(self, name, deepcopy(getattr(type(self), name)))

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        add_heikin_ashi(dataframe)
        dataframe["rsi_ha"] = ta.RSI(dataframe["ha_close"], timeperiod=14)
        dataframe["rsi_sma_ha"] = dataframe["rsi_ha"].rolling(3, min_periods=3).mean()
        dataframe["rsi_ha_sma_rounded"] = dataframe["rsi_sma_ha"].round(0)
        dataframe["ema50"] = ta.EMA(dataframe["close"], timeperiod=50)
        return dataframe

    @informative("4h")
    def populate_indicators_4h(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        rolling_max = dataframe["close"].rolling(20, min_periods=20).max()
        rolling_min = dataframe["close"].rolling(20, min_periods=20).min()
        dataframe["max"] = (dataframe["close"] >= rolling_max).fillna(False).astype(bool)
        dataframe["min"] = (dataframe["close"] <= rolling_min).fillna(False).astype(bool)
        return dataframe

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        rsi = dataframe["rsi_ha_sma_rounded"]
        max_4h = dataframe["max_4h"].fillna(False) if "max_4h" in dataframe else False
        min_4h = dataframe["min_4h"].fillna(False) if "min_4h" in dataframe else False
        dataframe["max_or_min"] = (
            pd.Series(max_4h, index=dataframe.index).fillna(False)
            | pd.Series(min_4h, index=dataframe.index).fillna(False)
        ).astype(bool)
        dataframe["enter_long"] = (
            (
                (rsi <= int(self.buy_rsi.value))
                | (rsi.shift(1).fillna(rsi) <= int(self.buy_rsi.value))
            )
            & pd.Series(max_4h, index=dataframe.index).fillna(False)
        ).fillna(False)
        dataframe["enter_short"] = (
            (
                (rsi >= int(self.sell_rsi.value))
                | (rsi.shift(1).fillna(rsi) >= int(self.sell_rsi.value))
            )
            & pd.Series(min_4h, index=dataframe.index).fillna(False)
        ).fillna(False)
        return dataframe

    def populate_exit_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe["exit_long"] = False
        dataframe["exit_short"] = False
        return dataframe
