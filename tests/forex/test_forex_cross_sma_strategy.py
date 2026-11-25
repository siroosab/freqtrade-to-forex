import random

import pandas as pd
from pandas import DataFrame

from freqtrade.forex.strategy_execution import load_strategy
from freqtrade.forex.strategy_hyperopt import _sample_strategy_parameters
from freqtrade.strategy import IStrategy
from freqtrade.strategy.parameters import BaseParameter


def test_cross_sma_calculates_rolling_averages_and_emits_only_cross_entries() -> None:
    strategy = load_strategy(
        "ForexCrossSMAStrategy",
        "15m",
        "EUR/USD",
        parameter_values={"sma_fast_period": 14, "sma_slow_period": 28},
    )
    close = (
        [100.0 - index for index in range(28)]
        + [72.0 + 2.0 * index for index in range(20)]
        + [110.0 - 3.0 * index for index in range(20)]
    )
    dataframe = DataFrame(
        {
            "date": pd.date_range("2026-01-01", periods=len(close), freq="15min", tz="UTC"),
            "high": [price + 0.5 for price in close],
            "low": [price - 0.5 for price in close],
            "close": close,
        }
    )

    result = strategy.populate_indicators(dataframe, {"pair": "EUR/USD"})
    result = strategy.populate_entry_trend(result, {"pair": "EUR/USD"})

    assert pd.isna(result["sma_fast"].iloc[12])
    assert pd.isna(result["sma_slow"].iloc[26])
    assert result["sma_fast"].iloc[13] == 94.0
    assert result["sma_slow"].iloc[27] == 86.0
    assert result["enter_long"].any()
    assert result["enter_short"].any()
    assert (result.loc[result["enter_long"], "enter_tag"] == "sma_cross_up").all()
    assert (result.loc[result["enter_short"], "enter_tag"] == "sma_cross_down").all()
    assert "exit_long" not in result
    assert "exit_short" not in result
    assert strategy.use_exit_signal is False
    assert type(strategy).populate_exit_trend is IStrategy.populate_exit_trend


def test_cross_sma_hyperopt_samples_ordered_periods_with_extended_bounds() -> None:
    strategy = load_strategy("ForexCrossSMAStrategy", "15m", "EUR/USD")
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

    assert all(
        candidate["sma_fast_period"] < candidate["sma_slow_period"]
        for candidate in candidates
    )
    assert all(14 <= candidate["sma_fast_period"] <= 30 for candidate in candidates)
    assert all(28 <= candidate["sma_slow_period"] <= 60 for candidate in candidates)
    candidate = candidates[0]
    reloaded = load_strategy(
        "ForexCrossSMAStrategy",
        "15m",
        "EUR/USD",
        parameter_values=candidate,
    )

    assert reloaded.sma_fast_period.value == candidate["sma_fast_period"]
    assert reloaded.sma_slow_period.value == candidate["sma_slow_period"]
