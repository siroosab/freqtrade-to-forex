"""Forex strategy that enters on RSI rolling-band crossovers."""

from pandas import DataFrame

from freqtrade.forex.features import apply_entry_signals, copy_strategy_parameters
from freqtrade.strategy import DecimalParameter, IntParameter, IStrategy


class ForexRsiBandCrossStrategy(IStrategy):
    """Enter long or short when rounded RSI crosses its rolling deviation bands."""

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

    plot_config = {
        "subplots": {
            "RSI SMA": {
                "rsi_sma_14": {"color": "orange"},
                "rsi_sma_36": {"color": "blue"},
            },
        },
    }

    rsi_period = IntParameter(7, 16, default=14, space="buy")
    rsi_upper_multiplier = DecimalParameter(0.5, 2.0, default=1.5, decimals=1, space="buy")
    rsi_lower_multiplier = DecimalParameter(-2.0, -0.5, default=-1.5, decimals=1, space="buy")
    hyperopt_search_bounds = {
        "rsi_period": (7, 16),
        "rsi_upper_multiplier": (0.5, 2.0),
        "rsi_lower_multiplier": (-2.0, -0.5),
    }

    def __init__(self, config: dict | None = None) -> None:
        super().__init__(config or {})
        copy_strategy_parameters(self)

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        import talib.abstract as ta
        from technical import qtpylib

        dataframe["rsi"] = ta.RSI(dataframe["close"], timeperiod=int(self.rsi_period.value))
        dataframe["rsi_ronded"] = dataframe["rsi"].round(0)
        dataframe["rsi_sma_14"] = ta.SMA(dataframe["rsi_ronded"], timeperiod=14)
        dataframe["rsi_sma_36"] = ta.SMA(dataframe["rsi_ronded"], timeperiod=36)

        period = 200
        dataframe["rsi_mean"] = dataframe["rsi_ronded"].rolling(period).mean()
        dataframe["rsi_std"] = dataframe["rsi_ronded"].rolling(period).std()
        dataframe["rsi_upper"] = dataframe["rsi_mean"] + float(
            self.rsi_upper_multiplier.value
        ) * dataframe["rsi_std"]
        dataframe["rsi_lower"] = dataframe["rsi_mean"] + float(
            self.rsi_lower_multiplier.value
        ) * dataframe["rsi_std"]

        dataframe["cross_upper"] = qtpylib.crossed_below(
            dataframe["rsi_ronded"], 50
        )
        dataframe["cross_lower"] = qtpylib.crossed_above(
            dataframe["rsi_ronded"], 50
        )
        return dataframe

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe = apply_entry_signals(
            dataframe,
            dataframe["cross_lower"] ,#& (dataframe["rsi_lower"] >40),#Long
            dataframe["cross_upper"] ,#& (dataframe["rsi_upper"] < 60),#Short
            self.timeframe,
        )
        dataframe.loc[dataframe["enter_long"], "enter_tag"] = "rsi_lower_cross"
        dataframe.loc[dataframe["enter_short"], "enter_tag"] = "rsi_upper_cross"
        return dataframe
