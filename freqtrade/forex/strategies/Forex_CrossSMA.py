"""Forex strategy that enters on high/low simple moving-average crossovers."""

import pandas as pd
from pandas import DataFrame

from freqtrade.forex.features import apply_entry_signals, copy_strategy_parameters
from freqtrade.strategy import IntParameter, IStrategy


class ForexCrossSMAStrategy(IStrategy):
    """Enter long or short when the fast SMA crosses the slow SMA."""

    INTERFACE_VERSION = 3
    can_short = True
    timeframe = "15m"
    startup_candle_count = 305
    precompute_backtest_indicators = True
    process_only_new_candles = True
    use_exit_signal = False
    minimal_roi: dict[str, float] = {
        "0": 0.0005,
        "60": 0.0004,
        "180": 0.0003,
        "360": 0.0002,
        "720": 0.0,
    }
    stoploss = -0.50

    sma_fast_period = IntParameter(14, 30, default=10, space="buy")
    sma_slow_period = IntParameter(28, 60, default=20, space="buy")
    hyperopt_search_bounds = {
        "sma_fast_period": (14, 30),
        "sma_slow_period": (28, 60),
    }

    plot_config = {
        "main_plot": {
            "sma_fast": {"color": "blue"},
            "sma_slow": {"color": "orange"},
        },
    }

    def __init__(self, config: dict | None = None) -> None:
        super().__init__(config or {})
        copy_strategy_parameters(self)

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        import talib.abstract as ta
        from technical import qtpylib

        dataframe['rsi'] = ta.RSI(dataframe['close'], timeperiod=14)
        dataframe['rsi_ronded'] = dataframe['rsi'].round(0)

        

        period = 100

        dataframe['rsi_mean'] = dataframe['rsi_ronded'].rolling(period).mean()
        dataframe['rsi_std'] = dataframe['rsi_ronded'].rolling(period).std()

        dataframe['rsi_upper'] = dataframe['rsi_mean'] + 1.5 * dataframe['rsi_std']
        dataframe['rsi_lower'] = dataframe['rsi_mean'] - 1.5 * dataframe['rsi_std']

        dataframe['rsi_cross_upper'] = qtpylib.crossed_below(
            dataframe["rsi_ronded"], dataframe['rsi_upper']
        )

        dataframe['rsi_cross_lower'] = qtpylib.crossed_above(
            dataframe["rsi_ronded"], dataframe['rsi_lower']
        )


        high = pd.to_numeric(dataframe["high"], errors="coerce")
        low = pd.to_numeric(dataframe["low"], errors="coerce")
        fast_period = int(self.sma_fast_period.value)
        slow_period = int(self.sma_slow_period.value)
        if fast_period >= slow_period:
            raise ValueError("sma_fast_period must be less than sma_slow_period")

        dataframe["sma_fast"] = high.rolling(
            fast_period, min_periods=fast_period
        ).mean()
        dataframe["sma_slow"] = low.rolling(
            slow_period, min_periods=slow_period
        ).mean()
        return dataframe

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        fast = pd.to_numeric(dataframe["sma_fast"], errors="coerce")
        slow = pd.to_numeric(dataframe["sma_slow"], errors="coerce")
        long_signal = fast.gt(slow) & fast.shift(1).le(slow.shift(1))
        short_signal = fast.lt(slow) & fast.shift(1).ge(slow.shift(1))

        dataframe = apply_entry_signals(
            dataframe,
            long_signal,
            short_signal,
            self.timeframe,
        )
        dataframe.loc[dataframe["enter_long"], "enter_tag"] = "sma_cross_up"
        dataframe.loc[dataframe["enter_short"], "enter_tag"] = "sma_cross_down"
        return dataframe
