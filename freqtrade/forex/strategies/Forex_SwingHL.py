"""Indicator-free strategy using confirmed lower highs and higher lows."""

import math
from datetime import datetime

import pandas as pd
from pandas import DataFrame, Series

from freqtrade.forex.features import copy_strategy_parameters
from freqtrade.persistence import Trade
from freqtrade.strategy import IntParameter, IStrategy, stoploss_from_absolute


class ForexSwingHLStrategy(IStrategy):
    """Trade confirmed lower-high and higher-low swing structures."""

    INTERFACE_VERSION = 3
    can_short = True
    timeframe = "15m"
    startup_candle_count = 100
    precompute_backtest_indicators = True
    process_only_new_candles = True
    use_exit_signal = False
    use_custom_stoploss = True
    minimal_roi: dict[str, float] = {}
    stoploss = -0.08

    swing_left_bars = IntParameter(2, 50, default=2, space="buy")
    swing_right_bars = IntParameter(1, 5, default=1, space="buy")

    hyperopt_search_bounds = {
        "swing_left_bars": (2, 50),
        "swing_right_bars": (1, 5),
    }

    risk_per_trade_pct = 0.5

    plot_config = {
        "main_plot": {
            "confirmed_swing_high": {
                "color": "red",
                "plotly": {"mode": "markers", "marker": {"size": 7}},
            },
            "confirmed_swing_low": {
                "color": "blue",
                "plotly": {"mode": "markers", "marker": {"size": 7}},
            },
        },
    }

    def __init__(self, config: dict | None = None) -> None:
        super().__init__(config or {})
        copy_strategy_parameters(self)

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        """Mark extrema only on the candle that completes their right-side confirmation."""
        high = pd.to_numeric(dataframe["high"], errors="coerce")
        low = pd.to_numeric(dataframe["low"], errors="coerce")
        left_bars = int(self.swing_left_bars.value)
        right_bars = int(self.swing_right_bars.value)

        left_high = high.shift(right_bars + 1).rolling(
            left_bars, min_periods=left_bars
        ).max()
        right_high = high.rolling(right_bars, min_periods=right_bars).max()
        high_candidate = high.shift(right_bars)
        confirmed_high = high_candidate.where(
            high_candidate.ge(left_high) & high_candidate.gt(right_high)
        )

        left_low = low.shift(right_bars + 1).rolling(
            left_bars, min_periods=left_bars
        ).min()
        right_low = low.rolling(right_bars, min_periods=right_bars).min()
        low_candidate = low.shift(right_bars)
        confirmed_low = low_candidate.where(
            low_candidate.le(left_low) & low_candidate.lt(right_low)
        )

        previous_high = confirmed_high.ffill().shift(1)
        previous_low = confirmed_low.ffill().shift(1)
        lower_high = confirmed_high.lt(previous_high)
        higher_low = confirmed_low.gt(previous_low)

        dataframe["confirmed_swing_high"] = confirmed_high
        dataframe["confirmed_swing_low"] = confirmed_low
        dataframe["previous_swing_high"] = previous_high
        dataframe["previous_swing_low"] = previous_low
        dataframe["lower_high_signal"] = lower_high.fillna(False)
        dataframe["higher_low_signal"] = higher_low.fillna(False)
        dataframe["long_entry_stop"] = confirmed_low.ffill()
        dataframe["short_entry_stop"] = confirmed_high.ffill()
        return dataframe

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        """Enter only on an unambiguous confirmed structure signal."""
        lower_high = dataframe["lower_high_signal"].fillna(False).astype(bool)
        higher_low = dataframe["higher_low_signal"].fillna(False).astype(bool)
        unambiguous = ~(lower_high & higher_low)
        close = pd.to_numeric(dataframe["close"], errors="coerce")
        long_stop = pd.to_numeric(dataframe["long_entry_stop"], errors="coerce")
        short_stop = pd.to_numeric(dataframe["short_entry_stop"], errors="coerce")

        dataframe["primary_long_signal"] = higher_low
        dataframe["primary_short_signal"] = lower_high
        primary_long_entry = (
            higher_low & unambiguous & long_stop.lt(close)
        ).fillna(False)
        primary_short_entry = (
            lower_high & unambiguous & short_stop.gt(close)
        ).fillna(False)
        dataframe["repeated_long_signal"] = primary_long_entry.shift(3).fillna(False)
        dataframe["repeated_short_signal"] = primary_short_entry.shift(3).fillna(False)

        long_candidate = primary_long_entry | dataframe["repeated_long_signal"]
        short_candidate = primary_short_entry | dataframe["repeated_short_signal"]
        no_conflicting_entries = ~(long_candidate & short_candidate)
        dataframe["enter_long"] = long_candidate & unambiguous & no_conflicting_entries
        dataframe["enter_short"] = short_candidate & unambiguous & no_conflicting_entries
        dataframe.loc[dataframe["enter_long"], "enter_tag"] = "higher_low_long"
        dataframe.loc[dataframe["enter_short"], "enter_tag"] = "lower_high_short"
        return dataframe

    def populate_exit_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        """Exit long trades on a lower high and short trades on a higher low."""
        #lower_high = dataframe["lower_high_signal"].fillna(False).astype(bool)
        #higher_low = dataframe["higher_low_signal"].fillna(False).astype(bool)
        #both_signals = lower_high & higher_low
        #dataframe["exit_long"] = lower_high & ~both_signals
        #dataframe["exit_short"] = higher_low & ~both_signals
        dataframe["exit_long"] = False
        dataframe["exit_short"] = False
        dataframe.loc[dataframe["exit_long"], "exit_tag"] = "lower_high_reversal"
        dataframe.loc[dataframe["exit_short"], "exit_tag"] = "higher_low_reversal"
        return dataframe

    def _candle_at_or_before(self, pair: str, timestamp: datetime) -> Series:
        if self.dp is None:
            raise RuntimeError("DataProvider is required for swing-structure risk management")
        dataframe, _ = self.dp.get_analyzed_dataframe(pair, self.timeframe)
        if dataframe.empty or "date" not in dataframe:
            raise RuntimeError(f"No analyzed candles are available for {pair}")

        dates = pd.to_datetime(dataframe["date"], utc=True)
        cutoff = pd.Timestamp(timestamp)
        cutoff = cutoff.tz_localize("UTC") if cutoff.tzinfo is None else cutoff.tz_convert("UTC")
        eligible = dataframe.loc[dates <= cutoff]
        if eligible.empty:
            raise RuntimeError(f"No analyzed candle at or before {cutoff} is available for {pair}")
        return eligible.iloc[-1]

    


    
