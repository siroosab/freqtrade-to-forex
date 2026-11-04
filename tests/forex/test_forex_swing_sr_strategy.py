import numpy as np
import pandas as pd

from freqtrade.forex.strategies.Forex_SwingSR import _swing_trend_direction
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
    assert strategy.swing_left_bars.value == 8
    assert strategy.swing_right_bars.value == 5
    assert strategy.stop_buffer_atr.value == 1.0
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

    entries = strategy.populate_entry_trend(dataframe.copy(), {"pair": "EUR/USD"})
    exits = strategy.populate_exit_trend(entries, {"pair": "EUR/USD"})

    assert entries["enter_long"].tolist() == [False, False, True, False]
    assert entries["enter_short"].tolist() == [False, False, False, True]
    assert exits["exit_long"].tolist() == [False, False, False, True]
    assert exits["exit_short"].tolist() == [False, False, True, False]


def test_bounce_and_role_retest_signals_are_opt_in():
    strategy = load_strategy(
        "ForexSwingSRStrategy",
        "15m",
        "EUR/USD",
        parameter_values={
            "enable_bounce_entries": True,
            "enable_role_retest_entries": True,
            "enable_bounce_exits": True,
            "enable_role_retest_exits": True,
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
    assert exits["exit_long"].tolist() == [False, True, False, True]
    assert exits["exit_short"].tolist() == [True, False, True, False]


def test_countertrend_entries_are_limited_to_one_per_trend_regime():
    strategy = load_strategy("ForexSwingSRStrategy", "15m", "EUR/USD")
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
            "swing_trend": [-1, -1, -1, 0, 1, 1, 1, 1],
        }
    )

    result = strategy.populate_entry_trend(dataframe, {"pair": "EUR/USD"})

    assert result["enter_long"].tolist() == [True, False, False, True, True, True, True, True]
    assert result["enter_short"].tolist() == [True, True, True, True, True, False, False, False]
