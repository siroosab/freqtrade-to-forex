import numpy as np
import pandas as pd

from freqtrade.forex.strategies.Forex_SwingSR import (
    _confirmed_level_touch_count,
    _confirmed_trendline,
    _cooldown_entries,
    _limit_countertrend_repeats,
    _swing_trend_direction,
)
from freqtrade.forex.strategy_execution import load_strategy
from freqtrade.plot.plotting import generate_candlestick_graph


def _candles(highs, lows, closes=None):
    closes = closes or [
        (high + low) / 2 for high, low in zip(highs, lows, strict=True)
    ]
    return pd.DataFrame(
        {
            "date": pd.date_range("2026-01-01", periods=len(closes), freq="15min", tz="UTC"),
            "open": closes,
            "high": highs,
            "low": lows,
            "close": closes,
            "volume": [0.0] * len(closes),
        }
    )


def test_swing_pivot_is_available_only_after_right_bar_confirmation():
    strategy = load_strategy(
        "ForexSwingSRStrategy",
        "15m",
        "EUR/USD",
        parameter_values={
            "swing_left_bars": 3,
            "swing_right_bars": 2,
            "atr_period": 7,
        },
    )
    candles = _candles(
        [1.0, 2.0, 3.0, 7.0, 3.0, 2.0, 1.0, 2.0],
        [3.0, 2.0, 1.0, 0.5, 1.0, 2.0, 3.0, 2.0],
    )

    result = strategy.populate_indicators(candles, {"pair": "EUR/USD"})

    assert pd.isna(result["confirmed_swing_high"].iloc[3])
    assert result["confirmed_swing_high"].iloc[5] == 7.0
    assert pd.isna(result["confirmed_swing_low"].iloc[3])
    assert result["confirmed_swing_low"].iloc[5] == 0.5


def test_indicator_prefix_does_not_depend_on_future_candles():
    closes = [1.1 + np.sin(index / 4) * 0.01 for index in range(120)]
    candles = _candles(
        [close + 0.003 for close in closes],
        [close - 0.003 for close in closes],
        closes,
    )
    parameters = {
        "swing_left_bars": 3,
        "swing_right_bars": 2,
        "atr_period": 7,
    }
    full_strategy = load_strategy("ForexSwingSRStrategy", "15m", "EUR/USD", parameters)
    prefix_strategy = load_strategy("ForexSwingSRStrategy", "15m", "EUR/USD", parameters)

    full = full_strategy.populate_indicators(candles.copy(), {"pair": "EUR/USD"})
    prefix = prefix_strategy.populate_indicators(candles.iloc[:80].copy(), {"pair": "EUR/USD"})

    columns = [
        "confirmed_swing_high",
        "confirmed_swing_low",
        "swing_trend",
        "support_touch_count",
        "resistance_touch_count",
        "swing_support",
        "swing_resistance",
        "support_trendline",
        "resistance_trendline",
        "breakout_long",
        "breakout_short",
        "role_retest_long",
        "role_retest_short",
    ]
    pd.testing.assert_frame_equal(
        full.loc[:79, columns].reset_index(drop=True),
        prefix[columns].reset_index(drop=True),
    )


def test_swing_trend_direction_uses_only_confirmed_pivot_structure():
    index = pd.RangeIndex(5)
    high_events = pd.Series([np.nan, 10.0, np.nan, 9.0, np.nan], index=index)
    low_events = pd.Series([np.nan, 5.0, np.nan, 4.0, np.nan], index=index)

    trend = _swing_trend_direction(high_events, low_events)

    assert trend.tolist() == [0, 0, 0, -1, -1]


def test_levels_need_repeated_nearby_confirmed_pivots():
    index = pd.RangeIndex(4)
    pivots = pd.Series([10.0, 10.1, 12.0, 12.1], index=index)
    atr = pd.Series([0.5] * 4, index=index)

    touch_count = _confirmed_level_touch_count(
        pivots,
        atr,
        tolerance_atr=0.3,
        lookback_bars=3,
    )

    assert touch_count.tolist() == [1, 2, 1, 2]


def test_trendline_expires_after_its_short_active_segment():
    events = pd.Series(
        [np.nan, np.nan, np.nan, np.nan, np.nan, 10.0, np.nan, np.nan, 11.0,
         np.nan, np.nan, 12.0]
        + [np.nan] * 18
    )
    atr = pd.Series([1.0] * len(events))

    line, plot_line = _confirmed_trendline(
        events,
        right_bars=2,
        plot_segment_bars=18,
        rising=True,
        atr=atr,
        touch_tolerance_atr=0.1,
        minimum_touches=3,
        lookback_bars=40,
    )

    assert np.isfinite(line.iloc[11])
    assert np.isfinite(line.iloc[28])
    assert pd.isna(line.iloc[29])
    pd.testing.assert_series_equal(line, plot_line)

    two_point_line, _ = _confirmed_trendline(
        events.iloc[:9],
        right_bars=2,
        plot_segment_bars=18,
        rising=True,
        atr=atr.iloc[:9],
        touch_tolerance_atr=0.1,
        minimum_touches=3,
        lookback_bars=40,
    )
    assert two_point_line.isna().all()


def test_same_side_entries_wait_for_cooldown_after_exit_signal():
    index = pd.RangeIndex(7)
    signals = pd.Series([True] * 7, index=index)
    exits = pd.Series([False, False, True, False, False, False, False], index=index)

    result = _cooldown_entries(signals, exits, cooldown_bars=3)

    assert result.tolist() == [True, True, False, False, False, False, True]


def test_countertrend_entries_can_recur_after_configured_spacing():
    index = pd.RangeIndex(8)
    signals = pd.Series([True] * 8, index=index)
    trend = pd.Series([1] * 7 + [0], index=index)

    result = _limit_countertrend_repeats(
        signals,
        trend,
        direction=1,
        cooldown_bars=3,
    )

    assert result.tolist() == [True, False, False, True, False, False, True, True]


def test_entry_logic_applies_same_direction_cooldown_after_failed_breakout():
    strategy = load_strategy("ForexSwingSRStrategy", "15m", "EUR/USD")
    length = 11
    dataframe = pd.DataFrame(
        {
            "close": [10.0] * length,
            "long_entry_stop": [9.0] * length,
            "short_entry_stop": [11.0] * length,
            "breakout_long": [True] * length,
            "breakout_short": [False] * length,
            "failed_long_breakout": [False, True] + [False] * (length - 2),
            "failed_short_breakout": [False] * length,
            "role_retest_long": [False] * length,
            "role_retest_short": [False] * length,
            "bounce_long": [False] * length,
            "bounce_short": [False] * length,
            "swing_trend": [0] * length,
        }
    )

    result = strategy.populate_entry_trend(dataframe, {"pair": "EUR/USD"})

    assert result["enter_long"].tolist() == [True] + [False] * 4 + [True] * 6


def test_chart_levels_are_short_segments_not_full_width_lines():
    strategy = load_strategy(
        "ForexSwingSRStrategy",
        "15m",
        "EUR/USD",
        parameter_values={
            "swing_left_bars": 3,
            "swing_right_bars": 2,
            "atr_period": 7,
        },
    )
    highs = [4.0 + np.sin(index / 2) for index in range(60)]
    lows = [3.0 + np.sin(index / 2) for index in range(60)]
    candles = _candles(highs, lows)

    result = strategy.populate_indicators(candles, {"pair": "EUR/USD"})
    figure = generate_candlestick_graph(
        "EUR/USD",
        result,
        plot_config=strategy.plot_config,
    )

    for column in (
        "plot_support",
        "plot_resistance",
        "plot_uptrend_support",
        "plot_downtrend_resistance",
    ):
        assert result[column].notna().any()
        assert result[column].notna().sum() < len(result)
    assert {"plot_support", "plot_resistance", "plot_uptrend_support"}.issubset(
        strategy.plot_config["main_plot"]
    )
    support_trace = next(trace for trace in figure.data if trace.name == "plot_support")
    assert np.isfinite(np.asarray(support_trace.y, dtype=float)).sum() < len(result)


def test_strategy_exposes_tunable_parameters_and_risk_defaults():
    strategy = load_strategy("ForexSwingSRStrategy", "15m", "EUR/USD")

    assert strategy.enable_breakout_entries.value
    assert not strategy.enable_bounce_entries.value
    assert not strategy.enable_role_retest_entries.value
    assert strategy.enable_breakout_exits.value
    assert not strategy.enable_bounce_exits.value
    assert not strategy.enable_role_retest_exits.value
    for name in (
        "enable_breakout_entries",
        "enable_bounce_entries",
        "enable_role_retest_entries",
        "enable_breakout_exits",
        "enable_bounce_exits",
        "enable_role_retest_exits",
    ):
        assert not getattr(strategy, name).optimize
    assert strategy.swing_right_bars.value == 3
    assert strategy.swing_left_bars.value == 5
    assert strategy.entry_zone_atr.value == 0.75
    assert strategy.breakout_buffer_atr.value == 0.12
    assert strategy.stop_buffer_atr.value == 1.0
    assert strategy.level_touch_tolerance_atr.value == 0.5
    assert strategy.minimum_level_touches.value == 2
    assert strategy.minimum_trendline_touches.value == 3
    assert strategy.level_lookback_bars.value == 300
    assert strategy.reentry_cooldown_bars.value == 3
    assert strategy.countertrend_cooldown_bars.value == 12
    assert strategy.use_custom_stoploss
    assert strategy.hyperopt_search_bounds["swing_right_bars"] == (2, 20)
    assert strategy.hyperopt_search_bounds["stop_buffer_atr"] == (0.25, 2.5)
    assert all(
        getattr(strategy, name).optimize
        for name in (
            "swing_left_bars",
            "swing_right_bars",
            "atr_period",
            "entry_zone_atr",
            "breakout_buffer_atr",
            "reclaim_buffer_atr",
            "stop_buffer_atr",
            "level_touch_tolerance_atr",
            "minimum_level_touches",
            "minimum_trendline_touches",
            "level_lookback_bars",
            "reentry_cooldown_bars",
            "countertrend_cooldown_bars",
        )
    )


def test_default_entries_and_exits_use_only_support_resistance_breaks():
    strategy = load_strategy("ForexSwingSRStrategy", "15m", "EUR/USD")
    dataframe = pd.DataFrame(
        {
            "close": [10.0, 10.0, 10.0, 10.0],
            "long_entry_stop": [9.0, 9.0, 9.0, 9.0],
            "short_entry_stop": [11.0, 11.0, 11.0, 11.0],
            "bounce_long": [True, False, False, False],
            "bounce_short": [False, True, False, False],
            "breakout_long": [False, False, True, False],
            "breakout_short": [False, False, False, True],
            "role_retest_long": [False] * 4,
            "role_retest_short": [False] * 4,
            "failed_long_breakout": [False, False, False, True],
            "failed_short_breakout": [False] * 4,
            "swing_trend": [0] * 4,
        }
    )

    strategy.enable_breakout_exits.value = False
    entries = strategy.populate_entry_trend(dataframe.copy(), {"pair": "EUR/USD"})
    exits = strategy.populate_exit_trend(entries, {"pair": "EUR/USD"})

    assert entries["enter_long"].tolist() == [False, False, True, False]
    assert entries["enter_short"].tolist() == [False, False, False, True]
    assert not exits["exit_long"].any()
    assert not exits["exit_short"].any()


def test_bounce_and_role_retest_signals_are_opt_in():
    strategy = load_strategy(
        "ForexSwingSRStrategy",
        "15m",
        "EUR/USD",
        parameter_values={
            "enable_bounce_entries": True,
            "enable_role_retest_entries": True,
            "enable_breakout_exits": False,
        },
    )
    dataframe = pd.DataFrame(
        {
            "close": [10.0, 10.0, 10.0, 10.0],
            "long_entry_stop": [9.0, 9.0, 9.0, 9.0],
            "short_entry_stop": [11.0, 11.0, 11.0, 11.0],
            "bounce_long": [True, False, False, False],
            "bounce_short": [False, True, False, False],
            "breakout_long": [False, False, True, False],
            "breakout_short": [False, False, False, True],
            "role_retest_long": [False] * 4,
            "role_retest_short": [False] * 4,
            "failed_long_breakout": [False, False, False, True],
            "failed_short_breakout": [False] * 4,
            "swing_trend": [0] * 4,
        }
    )

    entries = strategy.populate_entry_trend(dataframe.copy(), {"pair": "EUR/USD"})
    exits = strategy.populate_exit_trend(entries, {"pair": "EUR/USD"})

    assert entries["enter_long"].tolist() == [True, False, True, False]
    assert entries["enter_short"].tolist() == [False, True, False, True]
    assert not exits["exit_long"].any()
    assert not exits["exit_short"].any()


def test_default_exit_signals_use_opposite_breakout_and_failed_breakout_only():
    strategy = load_strategy("ForexSwingSRStrategy", "15m", "EUR/USD")
    dataframe = pd.DataFrame(
        {
            "breakout_long": [False, True, False],
            "breakout_short": [False, False, True],
            "failed_long_breakout": [False, False, True],
            "failed_short_breakout": [False, True, False],
            "role_retest_long": [True, False, False],
            "role_retest_short": [False, True, False],
            "bounce_long": [True, False, False],
            "bounce_short": [False, True, False],
        }
    )

    exits = strategy.populate_exit_trend(dataframe, {"pair": "EUR/USD"})

    assert exits["exit_long"].tolist() == [False, False, True]
    assert exits["exit_short"].tolist() == [False, True, False]


def test_countertrend_entries_are_spaced_within_trend_regimes():
    strategy = load_strategy("ForexSwingSRStrategy", "15m", "EUR/USD")
    strategy.enable_breakout_exits.value = False
    dataframe = pd.DataFrame(
        {
            "close": [10.0] * 8,
            "long_entry_stop": [9.0] * 8,
            "short_entry_stop": [11.0] * 8,
            "breakout_long": [True] * 8,
            "breakout_short": [True] * 8,
            "role_retest_long": [False] * 8,
            "role_retest_short": [False] * 8,
            "bounce_long": [False] * 8,
            "bounce_short": [False] * 8,
            "failed_long_breakout": [False] * 8,
            "failed_short_breakout": [False] * 8,
            "swing_trend": [-1, -1, -1, 0, 1, 1, 1, 1],
        }
    )

    result = strategy.populate_entry_trend(dataframe, {"pair": "EUR/USD"})

    assert result["enter_long"].tolist() == [True, False, False, True, True, True, True, True]
    assert result["enter_short"].tolist() == [True, True, True, True, True, False, False, False]
