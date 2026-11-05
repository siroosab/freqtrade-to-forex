import numpy as np
import pandas as pd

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

    full = full_strategy.populate_entry_trend(
        full_strategy.populate_indicators(candles.copy(), {"pair": "EUR/USD"}),
        {"pair": "EUR/USD"},
    )
    prefix = prefix_strategy.populate_entry_trend(
        prefix_strategy.populate_indicators(candles.iloc[:80].copy(), {"pair": "EUR/USD"}),
        {"pair": "EUR/USD"},
    )

    columns = [
        "confirmed_swing_high",
        "confirmed_swing_low",
        "support_trendline",
        "resistance_trendline",
        "breakout_long",
        "breakout_short",
        "role_retest_long",
        "role_retest_short",
        "primary_long_signal",
        "primary_short_signal",
        "trade_long_signal",
        "trade_short_signal",
        "enter_long",
        "enter_short",
    ]
    pd.testing.assert_frame_equal(
        full.loc[:79, columns].reset_index(drop=True),
        prefix[columns].reset_index(drop=True),
    )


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

    assert strategy.signal_mode.value == "both"
    assert strategy.swing_left_bars.value == 8
    assert strategy.swing_right_bars.value == 5
    assert strategy.stop_buffer_atr.value == 1.0
    assert strategy.use_custom_stoploss
    assert strategy.hyperopt_search_bounds["swing_right_bars"] == (2, 20)
    assert strategy.hyperopt_search_bounds["stop_buffer_atr"] == (0.25, 2.5)
    assert all(
        getattr(strategy, name).optimize
        for name in (
            "signal_mode",
            "swing_left_bars",
            "swing_right_bars",
            "atr_period",
            "entry_zone_atr",
            "breakout_buffer_atr",
            "reclaim_buffer_atr",
            "stop_buffer_atr",
        )
    )


def test_entries_and_exits_use_bounce_breakout_and_failure_signals():
    strategy = load_strategy("ForexSwingSRStrategy", "15m", "EUR/USD")
    dataframe = pd.DataFrame(
        {
            "open": [10.0, 9.8, 10.6, 9.1, 10.4, 9.0],
            "high": [10.4, 10.0, 11.0, 9.4, 10.8, 9.3],
            "low": [9.8, 9.5, 10.5, 9.2, 10.2, 8.9],
            "close": [10.0, 9.8, 10.6, 9.1, 10.4, 9.0],
            "long_entry_stop": [9.0] * 6,
            "short_entry_stop": [12.0] * 6,
            "bounce_long": [True, False, False, False, True, False],
            "bounce_short": [False, True, False, False, False, False],
            "breakout_long": [False, False, True, False, False, False],
            "breakout_short": [False, False, False, True, False, True],
            "role_retest_long": [False] * 6,
            "role_retest_short": [False] * 6,
            "failed_long_breakout": [False, False, False, True, False, False],
            "failed_short_breakout": [False] * 6,
        }
    )

    entries = strategy.populate_entry_trend(dataframe.copy(), {"pair": "EUR/USD"})
    exits = strategy.populate_exit_trend(entries, {"pair": "EUR/USD"})

    assert entries["primary_long_signal"].tolist() == [True, False, True, False, True, False]
    assert entries["primary_short_signal"].tolist() == [False, True, False, True, False, True]
    assert entries["trade_long_signal"].tolist() == [False, False, True, False, False, False]
    assert entries["trade_short_signal"].tolist() == [False, False, False, True, False, False]
    assert entries["enter_long"].tolist() == entries["trade_long_signal"].tolist()
    assert entries["enter_short"].tolist() == entries["trade_short_signal"].tolist()
    assert exits["exit_long"].tolist() == [False, True, False, True, False, True]
    assert exits["exit_short"].tolist() == [True, False, True, False, True, False]
