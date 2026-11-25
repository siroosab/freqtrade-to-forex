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
        parameter_values={"sma_fast_period": 2, "sma_slow_period": 5},
    )
    close = [10.0, 9.0, 8.0, 7.0, 6.0, 5.0, 6.0, 7.0, 8.0, 9.0, 10.0, 9.0, 8.0, 7.0, 6.0, 5.0]
    dataframe = DataFrame(
        {
            "date": pd.date_range("2026-01-01", periods=len(close), freq="15min", tz="UTC"),
            "close": close,
        }
    )

    result = strategy.populate_indicators(dataframe, {"pair": "EUR/USD"})
    result = strategy.populate_entry_trend(result, {"pair": "EUR/USD"})

    assert pd.isna(result["sma_fast"].iloc[0])
    assert pd.isna(result["sma_slow"].iloc[3])
    assert result["sma_fast"].iloc[1] == 9.5
    assert result["sma_slow"].iloc[4] == 8.0
    assert result.index[result["enter_long"]].tolist() == [7]
    assert result.index[result["enter_short"]].tolist() == [12]
    assert result.loc[7, "enter_tag"] == "sma_cross_up"
    assert result.loc[12, "enter_tag"] == "sma_cross_down"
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
    assert any(candidate["sma_fast_period"] > 50 for candidate in candidates)
    assert any(candidate["sma_slow_period"] > 200 for candidate in candidates)
    extended_candidate = next(
        candidate for candidate in candidates if candidate["sma_fast_period"] > 50
    )
    reloaded = load_strategy(
        "ForexCrossSMAStrategy",
        "15m",
        "EUR/USD",
        parameter_values=extended_candidate,
    )

    assert reloaded.sma_fast_period.value == extended_candidate["sma_fast_period"]
    assert reloaded.sma_slow_period.value == extended_candidate["sma_slow_period"]
