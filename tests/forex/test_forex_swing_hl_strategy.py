import numpy as np
import pandas as pd

from freqtrade.forex.strategy_execution import load_strategy


def _candles(highs, lows):
    closes = [(high + low) / 2 for high, low in zip(highs, lows, strict=True)]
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


def test_pivots_are_confirmed_after_right_bars_and_create_structure_signals():
    strategy = load_strategy(
        "ForexSwingHLStrategy",
        "15m",
        "EUR/USD",
        parameter_values={"swing_left_bars": 2, "swing_right_bars": 2},
    )
    candles = _candles(
        [10, 11, 12, 13, 12, 11, 10, 11, 12, 11, 10, 11, 12],
        [8, 7, 6, 3, 5, 6, 7, 4, 6, 7, 8, 7, 6],
    )

    result = strategy.populate_indicators(candles, {"pair": "EUR/USD"})
    entries = strategy.populate_entry_trend(result, {"pair": "EUR/USD"})
    exits = strategy.populate_exit_trend(entries, {"pair": "EUR/USD"})

    assert pd.isna(result["confirmed_swing_high"].iloc[3])
    assert result["confirmed_swing_high"].iloc[5] == 13
    assert result["confirmed_swing_high"].iloc[10] == 12
    assert result["confirmed_swing_low"].iloc[5] == 3
    assert result["confirmed_swing_low"].iloc[9] == 4
    assert result["lower_high_signal"].iloc[10]
    assert result["higher_low_signal"].iloc[9]
    assert entries["enter_long"].iloc[9]
    assert entries["enter_short"].iloc[10]
    assert exits["exit_short"].iloc[9]
    assert exits["exit_long"].iloc[10]


def test_indicator_prefix_does_not_depend_on_future_candles():
    strategy = load_strategy(
        "ForexSwingHLStrategy",
        "15m",
        "EUR/USD",
        parameter_values={"swing_left_bars": 2, "swing_right_bars": 2},
    )
    candles = _candles(
        [10, 11, 12, 13, 12, 11, 10, 11, 12, 11, 10, 11, 12],
        [8, 7, 6, 3, 5, 6, 7, 4, 6, 7, 8, 7, 6],
    )

    full = strategy.populate_indicators(candles.copy(), {"pair": "EUR/USD"})
    prefix = strategy.populate_indicators(candles.iloc[:10].copy(), {"pair": "EUR/USD"})
    columns = [
        "confirmed_swing_high",
        "confirmed_swing_low",
        "lower_high_signal",
        "higher_low_signal",
        "long_entry_stop",
        "short_entry_stop",
    ]

    pd.testing.assert_frame_equal(
        full.loc[:9, columns].reset_index(drop=True),
        prefix[columns].reset_index(drop=True),
    )


def test_strategy_uses_only_price_action_and_exposes_hyperoptable_bar_counts():
    strategy = load_strategy("ForexSwingHLStrategy", "15m", "EUR/USD")
    candles = _candles(
        [10, 11, 12, 13, 12, 11, 10, 11, 12, 11, 10, 11, 12],
        [8, 7, 6, 3, 5, 6, 7, 4, 6, 7, 8, 7, 6],
    )

    result = strategy.populate_indicators(candles, {"pair": "EUR/USD"})
    entries = strategy.populate_entry_trend(result, {"pair": "EUR/USD"})

    assert strategy.swing_left_bars.value == 2
    assert strategy.swing_right_bars.value == 1
    assert strategy.hyperopt_search_bounds == {
        "swing_left_bars": (2, 50),
        "swing_right_bars": (1, 5),
    }
    assert 35 in range(*strategy.hyperopt_search_bounds["swing_left_bars"], 1)
    assert strategy.swing_left_bars.optimize
    assert strategy.swing_right_bars.optimize
    assert result["lower_high_signal"].any()
    assert result["higher_low_signal"].any()
    assert entries["enter_long"].any()
    assert entries["enter_short"].any()
    assert not {"atr", "rsi", "ema", "adx"}.intersection(result.columns)
    assert np.isfinite(result["confirmed_swing_high"].dropna()).all()
    assert np.isfinite(result["confirmed_swing_low"].dropna()).all()


def test_entry_signals_repeat_exactly_three_candles_after_valid_primary_signals():
    strategy = load_strategy("ForexSwingHLStrategy", "15m", "EUR/USD")
    dataframe = pd.DataFrame(
        {
            "close": [10.0] * 10,
            "lower_high_signal": [False, False, False, False, False, False, True, False, False, False],
            "higher_low_signal": [False, True, False, False, False, False, False, False, False, False],
            "long_entry_stop": [9.0] * 10,
            "short_entry_stop": [11.0] * 10,
        }
    )

    result = strategy.populate_entry_trend(dataframe, {"pair": "EUR/USD"})

    assert result["enter_long"].tolist() == [
        False, True, False, False, True, False, False, False, False, False
    ]
    assert result["enter_short"].tolist() == [
        False, False, False, False, False, False, True, False, False, True
    ]
    assert result["repeated_long_signal"].tolist() == [
        False, False, False, False, True, False, False, False, False, False
    ]
    assert result["repeated_short_signal"].tolist() == [
        False, False, False, False, False, False, False, False, False, True
    ]
