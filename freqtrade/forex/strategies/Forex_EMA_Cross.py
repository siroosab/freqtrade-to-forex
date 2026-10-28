"""Forex strategy based on chained EMA crossovers."""

from copy import deepcopy

from pandas import DataFrame
from technical import qtpylib
import talib.abstract as ta
from freqtrade.forex.features import add_chained_ema_indicators
from freqtrade.strategy import CategoricalParameter, IStrategy, IntParameter


class ForexEmaCrossStrategy(IStrategy):
    """Enter on fast/slow chained EMA crosses and exit on the reverse cross."""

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
    use_exit_signal = True
    #Entry
    #entry_fast_ema_index = CategoricalParameter(
    #    list(range(5, 7)),
    #    default=6,
    #    space="buy",
    #)
    #entry_slow_ema_index = CategoricalParameter(
    #    list(range(19, 21)),
    #    default=20,
    #    space="buy",
    #)
    entry_ema_timeperiod = CategoricalParameter(  #ema_timeperiod
        list(range(2, 17)),
        default=4,
        space="buy",
    )
    count_reset_threshold = IntParameter(13, 18, default=16, space="buy")
    count_mx_threshold = IntParameter(15, 25, default=18, space="buy")
   # rolling_mean = CategoricalParameter(
   #     list(range(0, 7)),
   #     default=0,
   #     space="buy",
   # )

    #Exit
    exit_fast_ema_index = CategoricalParameter(
        list(range(3, 5)),
        default=5,
        space="sell",
        optimize=False,
    )
    exit_slow_ema_index = CategoricalParameter(
        list(range(7, 10)),
        default=10,
        space="sell",
        optimize=False,
    )
    exit_ema_timeperiod = CategoricalParameter(  #ema_timeperiod
        list(range(2, 5)),
        default=3,
        space="sell",
        optimize=False,
    )

    def __init__(self, config: dict | None = None) -> None:
        super().__init__(config or {})
        for parameter_name in (
            #"entry_fast_ema_index",
            #"entry_slow_ema_index",
            "entry_ema_timeperiod",
            "count_reset_threshold",
            "exit_fast_ema_index",
            "exit_slow_ema_index",
            "exit_ema_timeperiod",
        ):
            setattr(self, parameter_name, deepcopy(getattr(type(self), parameter_name)))

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        add_chained_ema_indicators(
            dataframe,
            ema_count=30,
            timeperiod=int(self.entry_ema_timeperiod.value),
        )
        exit_indicators = add_chained_ema_indicators(
            dataframe[["close"]].copy(),
            ema_count=20,
            timeperiod=int(self.exit_ema_timeperiod.value),
        )
        for index in range(2, 22):
            dataframe[f"exit_ema_x_{index}"] = exit_indicators[f"ema_x_{index}"]

        dataframe["ema_count_low"] = ta.EMA(dataframe["count_low"],timeperiod=7)
        dataframe["ema_count_hi"] = ta.EMA(dataframe["count_hi"],timeperiod=7)
        count_reset_mask_low = dataframe["count_low"].between(
            1, self.count_reset_threshold.value
        )
        count_reset_mask_hi = dataframe["count_hi"].between(
            1, self.count_reset_threshold.value
        )
        dataframe.loc[count_reset_mask_low, "count_low"] = 0
        dataframe.loc[count_reset_mask_hi, "count_hi"] = 0
        dataframe["EM_AV"]=(dataframe["ema_x_31"]+dataframe["ema_x_2"])/2
        return dataframe

    

    
    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        from freqtrade.timeframe import timeframe_to_seconds
        gap_seconds = dataframe["date"].diff().dt.total_seconds()
        timeframe_seconds = timeframe_to_seconds(self.timeframe)
        
        two_recent_gaps_ok = (
            gap_seconds.eq(timeframe_seconds)
            & gap_seconds.shift(1).eq(timeframe_seconds)
        )
        dataframe["enter_long"] = (
        (dataframe["count_hi"] < self.count_mx_threshold.value)
        & (dataframe["count_hi"].shift(1)>=self.count_mx_threshold.value)
        &(dataframe["close"]>dataframe["EM_AV"])
        &(two_recent_gaps_ok)
        )

        dataframe["enter_short"] = (
        (dataframe["count_low"] < self.count_mx_threshold.value)
        & (dataframe["count_low"].shift(1)>=self.count_mx_threshold.value)
        &(dataframe["close"]<dataframe["EM_AV"])
        &(two_recent_gaps_ok)
        )

        return dataframe

    def populate_exit_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        #fast_ema = dataframe[f"exit_ema_x_{self.exit_fast_ema_index.value}"]
        #slow_ema = dataframe[f"exit_ema_x_{self.exit_slow_ema_index.value}"]
        #dataframe["exit_long"] = (qtpylib.crossed_below(fast_ema, slow_ema).fillna(False)&(False))
        #dataframe["exit_short"] = (qtpylib.crossed_above(fast_ema, slow_ema).fillna(False)&(False))
        dataframe["exit_long"] = (
        (dataframe["count_low"].shift(1)==29)
        & (dataframe["count_low"]==28)
        )
        dataframe["exit_short"] = (
        (dataframe["count_hi"].shift(1)==29)
        & (dataframe["count_hi"]==28)
        )
        return dataframe
