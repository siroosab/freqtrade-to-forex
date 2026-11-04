"""Causal swing support/resistance, trendline, bounce, and breakout strategy."""

import math
from datetime import datetime

import numpy as np
import pandas as pd
from pandas import DataFrame, Series

from freqtrade.forex.features import copy_strategy_parameters, rising_edge
from freqtrade.persistence import Trade
from freqtrade.strategy import (
    BooleanParameter,
    DecimalParameter,
    IntParameter,
    IStrategy,
    stoploss_from_absolute,
)


def _confirmed_trendline(
    swing_events: Series,
    right_bars: int,
    plot_segment_bars: int,
    rising: bool,
    atr: Series,
    touch_tolerance_atr: float,
    minimum_touches: int,
    lookback_bars: int,
) -> tuple[Series, Series]:
    """Build a short trendline only when a third confirmed swing validates both anchors."""
    values = swing_events.to_numpy(dtype=float)
    atr_values = atr.to_numpy(dtype=float)
    line_values = np.full(len(values), np.nan, dtype=float)
    plot_values = np.full(len(values), np.nan, dtype=float)
    points: list[tuple[int, int, float]] = []

    for index, value in enumerate(values):
        if np.isfinite(value):
            points.append((index, index - right_bars, float(value)))
        points = [
            point for point in points if index - point[0] < lookback_bars
        ]

        if len(points) < 2:
            continue

        (_, first_index, first_price), (_, second_index, second_price) = points[-2:]
        slope = (second_price - first_price) / (second_index - first_index)
        if (rising and slope <= 0.0) or (not rising and slope >= 0.0):
            continue

        touches = 0
        for confirmation_index, pivot_index, price in points:
            point_atr = atr_values[confirmation_index]
            if not np.isfinite(point_atr):
                continue
            projected_price = second_price + slope * (pivot_index - second_index)
            if abs(price - projected_price) <= point_atr * touch_tolerance_atr:
                touches += 1
        if touches < minimum_touches:
            continue

        line_value = second_price + slope * (index - second_index)
        if line_value <= 0.0:
            continue
        line_age = index - (second_index + right_bars)
        if line_age < plot_segment_bars:
            line_values[index] = line_value
            plot_values[index] = line_value

    return (
        Series(line_values, index=swing_events.index),
        Series(plot_values, index=swing_events.index),
    )


def _swing_trend_direction(high_events: Series, low_events: Series) -> Series:
    """Classify confirmed higher-high/higher-low and lower-high/lower-low structure."""
    high_values = high_events.to_numpy(dtype=float)
    low_values = low_events.to_numpy(dtype=float)
    directions = np.zeros(len(high_values), dtype=np.int8)
    highs: list[float] = []
    lows: list[float] = []

    for index, (high_value, low_value) in enumerate(zip(high_values, low_values, strict=True)):
        if np.isfinite(high_value):
            highs.append(float(high_value))
        if np.isfinite(low_value):
            lows.append(float(low_value))
        if len(highs) < 2 or len(lows) < 2:
            continue

        high_change = highs[-1] - highs[-2]
        low_change = lows[-1] - lows[-2]
        if high_change > 0.0 and low_change > 0.0:
            directions[index] = 1
        elif high_change < 0.0 and low_change < 0.0:
            directions[index] = -1

    return Series(directions, index=high_events.index)


def _limit_countertrend_repeats(
    signals: Series,
    trend: Series,
    direction: int,
    cooldown_bars: int,
) -> Series:
    """Space countertrend signals while allowing later entries in the same regime."""
    signal_values = signals.fillna(False).to_numpy(dtype=bool)
    trend_values = trend.to_numpy(dtype=np.int8)
    allowed = np.zeros(len(signal_values), dtype=bool)
    previous_trend = 0
    last_countertrend_signal = -cooldown_bars

    for index, (signal, current_trend) in enumerate(zip(signal_values, trend_values, strict=True)):
        if current_trend != previous_trend:
            last_countertrend_signal = index - cooldown_bars
        if current_trend == direction and signal:
            if index - last_countertrend_signal >= cooldown_bars:
                allowed[index] = True
                last_countertrend_signal = index
        else:
            allowed[index] = signal and current_trend != direction
            if current_trend != direction:
                last_countertrend_signal = index - cooldown_bars
        previous_trend = int(current_trend)

    return Series(allowed, index=signals.index)


def _confirmed_level_touch_count(
    swing_events: Series,
    atr: Series,
    tolerance_atr: float,
    lookback_bars: int,
) -> Series:
    """Count recent confirmed pivots clustered around the latest pivot price."""
    events = swing_events.to_numpy(dtype=float)
    atr_values = atr.to_numpy(dtype=float)
    counts = np.zeros(len(events), dtype=np.int16)
    points: list[tuple[int, float]] = []

    for index, value in enumerate(events):
        if np.isfinite(value):
            points.append((index, float(value)))
        points = [
            (point_index, price)
            for point_index, price in points
            if index - point_index < lookback_bars
        ]
        if not points or not np.isfinite(atr_values[index]):
            continue

        reference = points[-1][1]
        tolerance = atr_values[index] * tolerance_atr
        counts[index] = sum(abs(price - reference) <= tolerance for _, price in points)

    return Series(counts, index=swing_events.index)


def _cooldown_entries(signals: Series, exit_signals: Series, cooldown_bars: int) -> Series:
    """Block same-direction entries on and shortly after a corresponding exit."""
    signal_values = signals.fillna(False).to_numpy(dtype=bool)
    exit_values = exit_signals.fillna(False).to_numpy(dtype=bool)
    allowed = np.zeros(len(signal_values), dtype=bool)
    cooldown_remaining = 0

    for index, (signal, exit_signal) in enumerate(zip(signal_values, exit_values, strict=True)):
        if exit_signal:
            cooldown_remaining = cooldown_bars + 1
        if signal and cooldown_remaining == 0:
            allowed[index] = True
        if cooldown_remaining > 0:
            cooldown_remaining -= 1

    return Series(allowed, index=signals.index)


def _exit_signals(dataframe: DataFrame, strategy: "ForexSwingSRStrategy") -> tuple[Series, Series]:
    long_exit = pd.Series(False, index=dataframe.index)
    short_exit = pd.Series(False, index=dataframe.index)
    if strategy.enable_breakout_exits.value:
        long_exit |= (
            dataframe["breakout_short"].fillna(False)
            | dataframe["failed_long_breakout"].fillna(False)
        )
        short_exit |= (
            dataframe["breakout_long"].fillna(False)
            | dataframe["failed_short_breakout"].fillna(False)
        )
    if strategy.enable_role_retest_exits.value:
        long_exit |= dataframe["role_retest_short"].fillna(False)
        short_exit |= dataframe["role_retest_long"].fillna(False)
    if strategy.enable_bounce_exits.value:
        long_exit |= dataframe["bounce_short"].fillna(False)
        short_exit |= dataframe["bounce_long"].fillna(False)
    return long_exit, short_exit


class ForexSwingSRStrategy(IStrategy):
    """Trade confirmed swing levels and short trendline segments in both directions."""

    INTERFACE_VERSION = 3
    can_short = True
    timeframe = "15m"
    startup_candle_count = 200
    precompute_backtest_indicators = True
    process_only_new_candles = True
    use_exit_signal = True
    use_custom_stoploss = True
    minimal_roi: dict[str, float] = {}
    stoploss = -0.08

    enable_breakout_entries = BooleanParameter(default=True, space="buy", optimize=False)
    enable_bounce_entries = BooleanParameter(default=False, space="buy", optimize=False)
    enable_role_retest_entries = BooleanParameter(default=False, space="buy", optimize=False)
    enable_breakout_exits = BooleanParameter(default=True, space="sell", optimize=False)
    enable_bounce_exits = BooleanParameter(default=False, space="sell", optimize=False)
    enable_role_retest_exits = BooleanParameter(default=False, space="sell", optimize=False)
    swing_left_bars = IntParameter(3, 30, default=5, space="buy")
    swing_right_bars = IntParameter(2, 20, default=3, space="buy")
    atr_period = IntParameter(7, 40, default=14, space="buy")
    entry_zone_atr = DecimalParameter(0.1, 1.5, default=0.75, decimals=2, space="buy")
    breakout_buffer_atr = DecimalParameter(0.05, 0.8, default=0.12, decimals=2, space="buy")
    reclaim_buffer_atr = DecimalParameter(0.0, 0.5, default=0.1, decimals=2, space="buy")
    stop_buffer_atr = DecimalParameter(0.25, 2.5, default=1.0, decimals=2, space="sell")
    level_touch_tolerance_atr = DecimalParameter(
        0.1, 0.75, default=0.5, decimals=2, space="buy"
    )
    minimum_level_touches = IntParameter(2, 4, default=2, space="buy")
    minimum_trendline_touches = IntParameter(3, 5, default=3, space="buy")
    level_lookback_bars = IntParameter(40, 400, default=300, space="buy")
    reentry_cooldown_bars = IntParameter(2, 48, default=3, space="buy")
    countertrend_cooldown_bars = IntParameter(2, 48, default=12, space="buy")

    hyperopt_search_bounds = {
        "swing_left_bars": (3, 30),
        "swing_right_bars": (2, 20),
        "atr_period": (7, 40),
        "entry_zone_atr": (0.1, 1.5),
        "breakout_buffer_atr": (0.05, 0.8),
        "reclaim_buffer_atr": (0.0, 0.5),
        "stop_buffer_atr": (0.25, 2.5),
        "level_touch_tolerance_atr": (0.1, 0.75),
        "minimum_level_touches": (2, 4),
        "minimum_trendline_touches": (3, 5),
        "level_lookback_bars": (40, 400),
        "reentry_cooldown_bars": (2, 48),
        "countertrend_cooldown_bars": (2, 48),
    }

    plot_segment_bars = 18
    risk_per_trade_pct = 0.5
    max_leverage = 3.0

    plot_config = {
        "main_plot": {
            "plot_support": {"color": "blue", "plotly": {"line": {"width": 2}}},
            "plot_resistance": {"color": "red", "plotly": {"line": {"width": 2}}},
            "plot_uptrend_support": {"color": "cyan", "plotly": {"line": {"width": 2}}},
            "plot_downtrend_resistance": {"color": "orange", "plotly": {"line": {"width": 2}}},
        },
    }

    def __init__(self, config: dict | None = None) -> None:
        super().__init__(config or {})
        copy_strategy_parameters(self)

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        high = pd.to_numeric(dataframe["high"], errors="coerce")
        low = pd.to_numeric(dataframe["low"], errors="coerce")
        close = pd.to_numeric(dataframe["close"], errors="coerce")
        left_bars = int(self.swing_left_bars.value)
        right_bars = int(self.swing_right_bars.value)
        atr_period = int(self.atr_period.value)

        previous_close = close.shift(1)
        true_range = pd.concat(
            (
                high - low,
                (high - previous_close).abs(),
                (low - previous_close).abs(),
            ),
            axis=1,
        ).max(axis=1)
        atr = true_range.ewm(
            alpha=1.0 / atr_period,
            adjust=False,
            min_periods=atr_period,
        ).mean()
        dataframe["sr_atr"] = atr

        left_high = high.shift(right_bars + 1).rolling(left_bars, min_periods=left_bars).max()
        right_high = high.rolling(right_bars, min_periods=right_bars).max()
        high_candidate = high.shift(right_bars)
        confirmed_high = high_candidate.where(
            high_candidate.ge(left_high) & high_candidate.gt(right_high)
        )

        left_low = low.shift(right_bars + 1).rolling(left_bars, min_periods=left_bars).min()
        right_low = low.rolling(right_bars, min_periods=right_bars).min()
        low_candidate = low.shift(right_bars)
        confirmed_low = low_candidate.where(
            low_candidate.le(left_low) & low_candidate.lt(right_low)
        )
        dataframe["confirmed_swing_high"] = confirmed_high
        dataframe["confirmed_swing_low"] = confirmed_low
        dataframe["swing_trend"] = _swing_trend_direction(confirmed_high, confirmed_low)

        touch_tolerance = float(self.level_touch_tolerance_atr.value)
        touch_lookback = int(self.level_lookback_bars.value)
        minimum_touches = int(self.minimum_level_touches.value)
        support_touches = _confirmed_level_touch_count(
            confirmed_low,
            atr,
            touch_tolerance,
            touch_lookback,
        )
        resistance_touches = _confirmed_level_touch_count(
            confirmed_high,
            atr,
            touch_tolerance,
            touch_lookback,
        )
        dataframe["support_touch_count"] = support_touches
        dataframe["resistance_touch_count"] = resistance_touches

        swing_resistance = confirmed_high.where(resistance_touches >= minimum_touches).ffill()
        swing_support = confirmed_low.where(support_touches >= minimum_touches).ffill()
        support_trendline, plot_uptrend = _confirmed_trendline(
            confirmed_low,
            right_bars,
            self.plot_segment_bars,
            rising=True,
            atr=atr,
            touch_tolerance_atr=touch_tolerance,
            minimum_touches=int(self.minimum_trendline_touches.value),
            lookback_bars=touch_lookback,
        )
        resistance_trendline, plot_downtrend = _confirmed_trendline(
            confirmed_high,
            right_bars,
            self.plot_segment_bars,
            rising=False,
            atr=atr,
            touch_tolerance_atr=touch_tolerance,
            minimum_touches=int(self.minimum_trendline_touches.value),
            lookback_bars=touch_lookback,
        )
        dataframe["support_trendline"] = support_trendline
        dataframe["resistance_trendline"] = resistance_trendline

        bar_index = np.arange(len(dataframe), dtype=float)
        support_confirmed_at = Series(
            np.where(
                confirmed_low.notna() & (support_touches >= minimum_touches),
                bar_index,
                np.nan,
            ),
            index=dataframe.index,
        ).ffill()
        resistance_confirmed_at = Series(
            np.where(
                (confirmed_high.notna()) & (resistance_touches >= minimum_touches),
                bar_index,
                np.nan,
            ),
            index=dataframe.index,
        ).ffill()
        swing_support = swing_support.where(
            (bar_index - support_confirmed_at) < touch_lookback
        )
        swing_resistance = swing_resistance.where(
            (bar_index - resistance_confirmed_at) < touch_lookback
        )
        dataframe["swing_support"] = swing_support
        dataframe["swing_resistance"] = swing_resistance
        recent_support = (bar_index - support_confirmed_at) < self.plot_segment_bars
        recent_resistance = (bar_index - resistance_confirmed_at) < self.plot_segment_bars
        dataframe["plot_support"] = swing_support.where(recent_support)
        dataframe["plot_resistance"] = swing_resistance.where(recent_resistance)
        dataframe["plot_uptrend_support"] = plot_uptrend
        dataframe["plot_downtrend_resistance"] = plot_downtrend

        level_candidates = pd.concat(
            (swing_support.rename("swing"), support_trendline.rename("trendline")),
            axis=1,
        )
        resistance_candidates = pd.concat(
            (swing_resistance.rename("swing"), resistance_trendline.rename("trendline")),
            axis=1,
        )
        zone = atr * float(self.entry_zone_atr.value)
        support_touch_level = level_candidates.where(
            level_candidates.le(close + zone, axis=0)
        ).max(axis=1)
        resistance_touch_level = resistance_candidates.where(
            resistance_candidates.ge(close - zone, axis=0)
        ).min(axis=1)

        breakout_buffer = float(self.breakout_buffer_atr.value)
        previous_zone = zone.shift(1)
        previous_supports = level_candidates.shift(1)
        previous_resistances = resistance_candidates.shift(1)
        previous_support_level = previous_supports.where(
            previous_supports.le(previous_close + previous_zone, axis=0)
        ).max(axis=1)
        previous_resistance_level = previous_resistances.where(
            previous_resistances.ge(previous_close - previous_zone, axis=0)
        ).min(axis=1)
        previous_buffer = atr.shift(1) * breakout_buffer
        cross_up = (
            previous_close.le(previous_resistance_level + previous_buffer)
            & close.gt(previous_resistance_level + previous_buffer)
        ).fillna(False)
        cross_down = (
            previous_close.ge(previous_support_level - previous_buffer)
            & close.lt(previous_support_level - previous_buffer)
        ).fillna(False)

        open_price = pd.to_numeric(dataframe["open"], errors="coerce")
        reclaim_buffer = atr * float(self.reclaim_buffer_atr.value)
        bounce_long = rising_edge(
            (low <= support_touch_level + zone)
            & (close > support_touch_level + reclaim_buffer)
            & (close > open_price)
        )
        bounce_short = rising_edge(
            (high >= resistance_touch_level - zone)
            & (close < resistance_touch_level - reclaim_buffer)
            & (close < open_price)
        )

        broken_resistance = np.full(len(dataframe), np.nan, dtype=float)
        broken_support = np.full(len(dataframe), np.nan, dtype=float)
        role_retest_long = np.zeros(len(dataframe), dtype=bool)
        role_retest_short = np.zeros(len(dataframe), dtype=bool)
        failed_long_breakout = np.zeros(len(dataframe), dtype=bool)
        failed_short_breakout = np.zeros(len(dataframe), dtype=bool)
        active_resistance: float | None = None
        active_support: float | None = None
        resistance_break_index = -1
        support_break_index = -1
        resistance_retest_armed = False
        support_retest_armed = False
        close_values = close.to_numpy(dtype=float)
        open_values = open_price.to_numpy(dtype=float)
        high_values = high.to_numpy(dtype=float)
        low_values = low.to_numpy(dtype=float)
        atr_values = atr.to_numpy(dtype=float)
        up_values = cross_up.to_numpy(dtype=bool)
        down_values = cross_down.to_numpy(dtype=bool)
        prior_resistance_values = previous_resistance_level.to_numpy(dtype=float)
        prior_support_values = previous_support_level.to_numpy(dtype=float)
        zone_values = zone.to_numpy(dtype=float)
        reclaim_values = reclaim_buffer.to_numpy(dtype=float)

        for index in range(len(dataframe)):
            if up_values[index] and np.isfinite(prior_resistance_values[index]):
                active_resistance = float(prior_resistance_values[index])
                active_support = None
                resistance_break_index = index
                resistance_retest_armed = True
                support_retest_armed = False
            elif down_values[index] and np.isfinite(prior_support_values[index]):
                active_support = float(prior_support_values[index])
                active_resistance = None
                support_break_index = index
                support_retest_armed = True
                resistance_retest_armed = False

            if active_resistance is not None:
                broken_resistance[index] = active_resistance
                if index > resistance_break_index and np.isfinite(atr_values[index]):
                    if close_values[index] < (
                        active_resistance - atr_values[index] * breakout_buffer
                    ):
                        failed_long_breakout[index] = True
                        active_resistance = None
                    elif (
                        resistance_retest_armed
                        and low_values[index] <= active_resistance + zone_values[index]
                        and close_values[index] > active_resistance + reclaim_values[index]
                        and close_values[index] > open_values[index]
                    ):
                        role_retest_long[index] = True
                        resistance_retest_armed = False

            if active_support is not None:
                broken_support[index] = active_support
                if index > support_break_index and np.isfinite(atr_values[index]):
                    if close_values[index] > active_support + atr_values[index] * breakout_buffer:
                        failed_short_breakout[index] = True
                        active_support = None
                    elif (
                        support_retest_armed
                        and high_values[index] >= active_support - zone_values[index]
                        and close_values[index] < active_support - reclaim_values[index]
                        and close_values[index] < open_values[index]
                    ):
                        role_retest_short[index] = True
                        support_retest_armed = False

        dataframe["broken_resistance"] = broken_resistance
        dataframe["broken_support"] = broken_support
        dataframe["role_retest_long"] = role_retest_long
        dataframe["role_retest_short"] = role_retest_short
        dataframe["failed_long_breakout"] = failed_long_breakout
        dataframe["failed_short_breakout"] = failed_short_breakout
        dataframe["bounce_long"] = bounce_long
        dataframe["bounce_short"] = bounce_short
        dataframe["breakout_long"] = cross_up
        dataframe["breakout_short"] = cross_down

        stop_buffer = atr * float(self.stop_buffer_atr.value)
        long_bounce_stop = support_touch_level - stop_buffer
        short_bounce_stop = resistance_touch_level + stop_buffer
        long_breakout_level = pd.Series(broken_resistance, index=dataframe.index).where(
            pd.Series(broken_resistance, index=dataframe.index).notna(),
            previous_resistance_level,
        )
        short_breakout_level = pd.Series(broken_support, index=dataframe.index).where(
            pd.Series(broken_support, index=dataframe.index).notna(),
            previous_support_level,
        )
        long_breakout_stop = long_breakout_level - stop_buffer
        short_breakout_stop = short_breakout_level + stop_buffer
        use_long_breakout_stop = pd.Series(role_retest_long, index=dataframe.index) | cross_up
        use_short_breakout_stop = pd.Series(role_retest_short, index=dataframe.index) | cross_down
        dataframe["long_entry_stop"] = long_bounce_stop.where(
            ~use_long_breakout_stop, long_breakout_stop
        )
        dataframe["short_entry_stop"] = short_bounce_stop.where(
            ~use_short_breakout_stop, short_breakout_stop
        )
        dataframe["previous_support_level"] = previous_support_level
        dataframe["previous_resistance_level"] = previous_resistance_level
        return dataframe

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        breakout_long = (
            dataframe["breakout_long"].fillna(False)
            if self.enable_breakout_entries.value
            else pd.Series(False, index=dataframe.index)
        )
        breakout_short = (
            dataframe["breakout_short"].fillna(False)
            if self.enable_breakout_entries.value
            else pd.Series(False, index=dataframe.index)
        )
        if self.enable_role_retest_entries.value:
            breakout_long |= dataframe["role_retest_long"].fillna(False)
            breakout_short |= dataframe["role_retest_short"].fillna(False)

        bounce_long = (
            dataframe["bounce_long"].fillna(False)
            if self.enable_bounce_entries.value
            else pd.Series(False, index=dataframe.index)
        )
        bounce_short = (
            dataframe["bounce_short"].fillna(False)
            if self.enable_bounce_entries.value
            else pd.Series(False, index=dataframe.index)
        )
        long_signal = (
            (breakout_long | bounce_long)
            & pd.to_numeric(dataframe["long_entry_stop"], errors="coerce").lt(dataframe["close"])
        )
        short_signal = (
            (breakout_short | bounce_short)
            & pd.to_numeric(dataframe["short_entry_stop"], errors="coerce").gt(dataframe["close"])
        )
        trend = pd.to_numeric(dataframe["swing_trend"], errors="coerce").fillna(0).astype("int8")
        countertrend_cooldown = int(self.countertrend_cooldown_bars.value)
        long_signal = _limit_countertrend_repeats(
            long_signal, trend, direction=-1, cooldown_bars=countertrend_cooldown
        )
        short_signal = _limit_countertrend_repeats(
            short_signal, trend, direction=1, cooldown_bars=countertrend_cooldown
        )
        long_exit, short_exit = _exit_signals(dataframe, self)
        cooldown_bars = int(self.reentry_cooldown_bars.value)
        long_signal = _cooldown_entries(long_signal, long_exit, cooldown_bars)
        short_signal = _cooldown_entries(short_signal, short_exit, cooldown_bars)

        dataframe["enter_long"] = long_signal.fillna(False).astype(bool)
        dataframe["enter_short"] = short_signal.fillna(False).astype(bool)
        dataframe.loc[dataframe["enter_long"], "enter_tag"] = "swing_sr_long"
        dataframe.loc[dataframe["enter_short"], "enter_tag"] = "swing_sr_short"
        return dataframe

    def populate_exit_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        long_exit, short_exit = _exit_signals(dataframe, self)
        dataframe["exit_long"] = long_exit.fillna(False).astype(bool)
        dataframe["exit_short"] = short_exit.fillna(False).astype(bool)
        dataframe.loc[dataframe["exit_long"], "exit_tag"] = "sr_reversal_or_failed_breakout"
        dataframe.loc[dataframe["exit_short"], "exit_tag"] = "sr_reversal_or_failed_breakout"
        return dataframe

    def _candle_at_or_before(self, pair: str, timestamp: datetime) -> Series:
        if self.dp is None:
            raise RuntimeError("DataProvider is required for swing S/R risk management")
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

    def custom_stake_amount(
        self,
        pair: str,
        current_time: datetime,
        current_rate: float,
        proposed_stake: float,
        min_stake: float | None,
        max_stake: float,
        leverage: float,
        entry_tag: str | None,
        side: str,
        **kwargs,
    ) -> float:
        """Size each trade so its structural stop risks at most 0.5% of account equity."""
        if self.wallets is None:
            raise RuntimeError("Wallets are required for swing S/R risk sizing")
        if not math.isfinite(current_rate) or current_rate <= 0 or leverage <= 0:
            return 0.0

        candle = self._candle_at_or_before(pair, current_time)
        stop_column = "short_entry_stop" if side == "short" else "long_entry_stop"
        stop_rate = float(candle[stop_column])
        if not math.isfinite(stop_rate) or stop_rate <= 0:
            return 0.0
        if (side == "long" and stop_rate >= current_rate) or (
            side == "short" and stop_rate <= current_rate
        ):
            return 0.0

        equity = float(self.wallets.get_total_stake_amount())
        stop_distance = abs(current_rate - stop_rate)
        risk_amount = equity * self.risk_per_trade_pct / 100.0
        risk_sized_stake = risk_amount * current_rate / (stop_distance * leverage)
        stake = min(risk_sized_stake, max_stake)
        if not math.isfinite(stake) or stake <= 0 or (min_stake is not None and stake < min_stake):
            return 0.0
        return stake

    def custom_stoploss(
        self,
        pair: str,
        trade: Trade,
        current_time: datetime,
        current_rate: float,
        current_profit: float,
        after_fill: bool,
        **kwargs,
    ) -> float:
        """Keep the original ATR-buffered structural stop from the entry candle."""
        candle = self._candle_at_or_before(pair, trade.open_date_utc)
        stop_column = "short_entry_stop" if trade.is_short else "long_entry_stop"
        stop_rate = float(candle[stop_column])
        if not math.isfinite(stop_rate) or stop_rate <= 0:
            raise ValueError(f"Unable to calculate a valid structural stop for {pair}")
        return stoploss_from_absolute(
            stop_rate,
            current_rate,
            is_short=trade.is_short,
            leverage=trade.leverage,
        )

    def leverage(
        self,
        pair: str,
        current_time: datetime,
        current_rate: float,
        proposed_leverage: float,
        max_leverage: float,
        entry_tag: str | None,
        side: str,
        **kwargs,
    ) -> float:
        return min(self.max_leverage, max_leverage)
