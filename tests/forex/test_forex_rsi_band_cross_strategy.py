import random

import pandas as pd
from pandas import DataFrame

from freqtrade.forex.strategy_execution import load_strategy
from freqtrade.forex.strategy_hyperopt import _sample_strategy_parameters
from freqtrade.strategy import IStrategy
from freqtrade.strategy.parameters import BaseParameter


def test_rsi_band_cross_calculates_indicators_with_selected_parameters() -> None:
    strategy = load_strategy(
        "ForexRsiBandCrossStrategy",
        "15m",
        "EUR/USD",
        parameter_values={
            "rsi_period": 9,
            "rsi_upper_multiplier": 2.0,
            "rsi_lower_multiplier": -1.0,
        },
    )
    close = [100.0 + 5.0 * (index % 13) - index * 0.1 for index in range(250)]
    dataframe = DataFrame(
        {
            "date": pd.date_range("2026-01-01", periods=len(close), freq="15min", tz="UTC"),
            "close": close,
        }
    )

    result = strategy.populate_indicators(dataframe, {"pair": "EUR/USD"})

    assert strategy.rsi_period.value == 9
    assert strategy.rsi_upper_multiplier.value == 2.0
    assert strategy.rsi_lower_multiplier.value == -1.0
    assert result["rsi"].notna().any()
    expected_mean = result["rsi_ronded"].rolling(100).mean()
    expected_std = result["rsi_ronded"].rolling(100).std()
    pd.testing.assert_series_equal(
        result["rsi_upper"], (expected_mean + 2.0 * expected_std).rename("rsi_upper")
    )
    pd.testing.assert_series_equal(
        result["rsi_lower"], (expected_mean - expected_std).rename("rsi_lower")
    )
    assert "sma_fast" not in result
    assert "sma_slow" not in result


def test_rsi_band_cross_entries_map_lower_and_upper_crosses_to_long_and_short() -> None:
    strategy = load_strategy("ForexRsiBandCrossStrategy", "15m", "EUR/USD")
    dataframe = DataFrame(
        {
            "date": pd.date_range("2026-01-01", periods=6, freq="15min", tz="UTC"),
            "cross_lower": [False, False, True, False, True, False],
            "cross_upper": [False, False, False, True, False, True],
            "rsi_ronded": [50, 50, 30, 70, 31, 69],
        }
    )

    result = strategy.populate_entry_trend(dataframe, {"pair": "EUR/USD"})

    assert result["enter_long"].tolist() == [False, False, True, False, False, False]
    assert result["enter_short"].tolist() == [False, False, False, True, False, False]
    assert result.loc[result["enter_long"], "enter_tag"].tolist() == ["rsi_lower_cross"]
    assert result.loc[result["enter_short"], "enter_tag"].tolist() == ["rsi_upper_cross"]
    assert "exit_long" not in result
    assert "exit_short" not in result
    assert strategy.use_exit_signal is False
    assert type(strategy).populate_exit_trend is IStrategy.populate_exit_trend


def test_rsi_band_hyperopt_samples_all_new_parameters_within_bounds() -> None:
    strategy = load_strategy("ForexRsiBandCrossStrategy", "15m", "EUR/USD")
    parameters = {
        name: getattr(type(strategy), name)
        for name in vars(type(strategy))
        if isinstance(getattr(type(strategy), name), BaseParameter)
    }

    candidates = [
        _sample_strategy_parameters(
            parameters,
            random.Random(seed),
            strategy.hyperopt_search_bounds,
        )
        for seed in range(100)
    ]

    assert all(5 <= candidate["rsi_period"] <= 50 for candidate in candidates)
    assert all(0.5 <= candidate["rsi_upper_multiplier"] <= 3.0 for candidate in candidates)
    assert all(-3.0 <= candidate["rsi_lower_multiplier"] <= -0.5 for candidate in candidates)
    candidate = candidates[0]
    reloaded = load_strategy(
        "ForexRsiBandCrossStrategy",
        "15m",
        "EUR/USD",
        parameter_values=candidate,
    )

    assert reloaded.rsi_period.value == candidate["rsi_period"]
    assert reloaded.rsi_upper_multiplier.value == candidate["rsi_upper_multiplier"]
    assert reloaded.rsi_lower_multiplier.value == candidate["rsi_lower_multiplier"]
    assert not {"sma_fast_period", "sma_slow_period"} & set(parameters)
