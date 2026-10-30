import numpy as np
import pandas as pd
import pytest

from freqtrade.forex.strategy_execution import load_strategy
from freqtrade.strategy.parameters import BaseParameter


STRATEGIES = [
    "ForexSuperTrend",
    "ForexPsar",
    "ForexDonchian",
    "ForexKeltner",
    "ForexRibbon",
    "ForexVwap",
    "ForexHeikin",
    "ForexAlligator",
    "ForexAdxDi",
]


def _candles(rows: int = 1500) -> pd.DataFrame:
    rng = np.random.default_rng(7)
    wave = 0.01 * np.sin(np.arange(rows) / 60.0)
    close = 1.1 + wave + np.cumsum(rng.normal(0, 0.0004, rows))
    open_ = np.concatenate(([close[0]], close[:-1]))
    spread = np.abs(rng.normal(0, 0.0003, rows))
    return pd.DataFrame(
        {
            "date": pd.date_range("2026-01-01", periods=rows, freq="15min", tz="UTC"),
            "open": open_,
            "high": np.maximum(open_, close) + spread,
            "low": np.minimum(open_, close) - spread,
            "close": close,
            "volume": rng.integers(50, 500, rows).astype(float),
        }
    )


@pytest.mark.parametrize("name", STRATEGIES)
def test_strategy_settings_and_hyperopt_bounds(name: str) -> None:
    strategy = load_strategy(name, "15m", "EUR/USD")

    assert strategy.use_exit_signal is False
    assert strategy.can_short is True
    assert strategy.stoploss == -0.50
    assert strategy.startup_candle_count == 900
    parameters = {
        key: value
        for key in dir(type(strategy))
        if isinstance(value := getattr(type(strategy), key), BaseParameter) and value.optimize
    }
    assert set(strategy.hyperopt_search_bounds) <= set(parameters)
    for key, (low, high) in strategy.hyperopt_search_bounds.items():
        assert (parameters[key].low, parameters[key].high) == (low, high)
        assert low <= parameters[key].value <= high


@pytest.mark.parametrize("name", STRATEGIES)
def test_strategy_generates_both_entry_sides_and_no_exits(name: str) -> None:
    strategy = load_strategy(name, "15m", "EUR/USD")
    dataframe = _candles()

    dataframe = strategy.populate_indicators(dataframe, {"pair": "EUR/USD"})
    dataframe = strategy.populate_entry_trend(dataframe, {"pair": "EUR/USD"})
    dataframe = strategy.populate_exit_trend(dataframe, {"pair": "EUR/USD"})

    assert dataframe["enter_long"].dtype == bool
    assert dataframe["enter_long"].sum() > 0
    assert dataframe["enter_short"].sum() > 0
    assert not dataframe["exit_long"].any()
    assert not dataframe["exit_short"].any()


@pytest.mark.parametrize("name", STRATEGIES)
def test_strategy_blocks_entries_after_candle_gaps(name: str) -> None:
    strategy = load_strategy(name, "15m", "EUR/USD")
    dataframe = _candles()
    dataframe = strategy.populate_indicators(dataframe, {"pair": "EUR/USD"})
    entries = strategy.populate_entry_trend(dataframe.copy(), {"pair": "EUR/USD"})
    first_entry = int(entries.index[entries["enter_long"] | entries["enter_short"]][0])

    gapped = dataframe.copy()
    gapped.loc[first_entry:, "date"] += pd.Timedelta(hours=1)
    result = strategy.populate_entry_trend(gapped, {"pair": "EUR/USD"})

    assert not result.loc[first_entry, ["enter_long", "enter_short"]].any()
