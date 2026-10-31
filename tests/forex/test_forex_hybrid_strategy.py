import pandas as pd

from freqtrade.forex.strategy_execution import load_strategy


def test_hybrid_strategy_is_discoverable_and_uses_protective_exit_defaults() -> None:
    strategy = load_strategy("ForexHybridStrategy", "15m", "EUR/USD")

    assert strategy.use_exit_signal
    assert strategy.minimal_roi == {}
    assert strategy.stoploss == -0.02
    assert strategy.ema_chain_timeperiod.value == 7
    assert strategy.ema_alignment_threshold.value == 18
    parameter_names = {
        name
        for strategy_type in type(strategy).__mro__
        for name, parameter in vars(strategy_type).items()
        if hasattr(parameter, "optimize") and parameter.optimize
    }
    assert set(strategy.hyperopt_search_bounds) <= parameter_names


def test_hybrid_entry_requires_master_reversal_and_ema_alignment() -> None:
    strategy = load_strategy("ForexHybridStrategy", "15m", "EUR/USD")
    dataframe = pd.DataFrame(
        {
            "close": [9.0, 11.0, 11.0, 9.0],
            "lower": [10.0] * 4,
            "upper": [10.0] * 4,
            "adx_fast": [1.0] * 4,
            "adx_slow": [2.0] * 4,
            "ema_bullish": [False, True, False, False],
            "ema_bearish": [False, False, False, True],
        }
    )

    result = strategy.populate_entry_trend(dataframe, {"pair": "EUR/USD"})

    assert result["enter_long"].tolist() == [False, True, False, False]
    assert result["enter_short"].tolist() == [False, False, False, True]


def test_hybrid_ema_reversal_closes_open_positions() -> None:
    strategy = load_strategy("ForexHybridStrategy", "15m", "EUR/USD")
    dataframe = pd.DataFrame(
        {
            "close": [1.0, 1.0, 1.0],
            "upper": [10.0, 10.0, 10.0],
            "lower": [0.0, 0.0, 0.0],
            "std_dev": [1.0, 1.0, 1.0],
            "adx_fast": [0.0, 0.0, 0.0],
            "adx_slow": [1.0, 1.0, 1.0],
            "ema_bullish": [False, False, True],
            "ema_bearish": [False, True, False],
        }
    )

    result = strategy.populate_exit_trend(dataframe, {"pair": "EUR/USD"})

    assert result["exit_long"].tolist() == [False, True, False]
    assert result["exit_short"].tolist() == [False, False, True]


def test_hybrid_indicators_use_unmodified_chained_ema_counts() -> None:
    strategy = load_strategy(
        "ForexHybridStrategy",
        "15m",
        "EUR/USD",
        parameter_values={
            "band_length": 2,
            "adx_length": 2,
            "adx_fast_ema_length": 2,
            "adx_slow_ema_length": 3,
            "ema_chain_timeperiod": 3,
        },
    )
    close = [float(index) for index in range(100)]
    dataframe = pd.DataFrame(
        {
            "open": close,
            "high": [value + 1.0 for value in close],
            "low": [value - 1.0 for value in close],
            "close": close,
            "volume": [0.0] * len(close),
        }
    )

    result = strategy.populate_indicators(dataframe, {"pair": "EUR/USD"})

    assert {"ema_x_2", "ema_x_31", "count_hi", "count_low", "ema_midpoint"} <= set(
        result.columns
    )
    assert result["count_low"].iloc[-1] > result["count_hi"].iloc[-1]
    assert bool(result["ema_bullish"].iloc[-1])
