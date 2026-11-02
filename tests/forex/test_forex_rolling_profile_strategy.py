import random
from datetime import UTC, datetime
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from freqtrade.forex.strategy_execution import load_strategy
from freqtrade.forex.strategy_hyperopt import _sample_strategy_parameters


def _candles(count: int = 180) -> pd.DataFrame:
    index = np.arange(count, dtype=float)
    close = 1.1 + index * 0.0001 + np.sin(index / 4.0) * 0.0008
    return pd.DataFrame(
        {
            "date": pd.date_range("2026-01-05", periods=count, freq="15min", tz="UTC"),
            "open": close - np.sin(index / 2.0) * 0.0002,
            "high": close + 0.0005,
            "low": close - 0.0005,
            "close": close,
            "volume": 100.0 + index,
        }
    )


def _strategy():
    return load_strategy("ForexRollingProfileStrategy", "15m", "EUR/USD")


def test_rolling_profile_defaults_and_hyperopt_bounds_are_bounded() -> None:
    strategy = _strategy()

    assert strategy.anchor_type.value == "EMA"
    assert strategy.anchor_length.value == 21
    assert strategy.pressure_mode.value == "Price Pressure"
    assert strategy.minimum_bands.value == 7
    assert strategy.signal_gap.value == 6
    assert strategy.stoploss_pct.value == 2.0
    assert strategy.hyperopt_search_bounds == {
        "anchor_length": (10, 60),
        "price_width": (0.01, 0.50),
        "wick_weight": (0.0, 1.5),
        "dominance_threshold": (0.10, 0.55),
        "minimum_bands": (4, 10),
        "signal_gap": (2, 15),
        "stoploss_pct": (0.5, 4.0),
    }


def test_rolling_profile_hyperopt_samples_declared_ranges() -> None:
    strategy = _strategy()
    parameters = {
        name: getattr(strategy, name)
        for name in (
            "anchor_type",
            "anchor_length",
            "pressure_mode",
            "price_width",
            "wick_weight",
            "dominance_threshold",
            "minimum_bands",
            "signal_gap",
            "stoploss_pct",
        )
    }

    for seed in range(20):
        candidate = _sample_strategy_parameters(
            parameters,
            random.Random(seed),
            strategy.hyperopt_search_bounds,
        )
        assert candidate["anchor_type"] in {
            "EMA",
            "SMA",
            "VWMA",
            "VWAP",
            "Donchian Mid",
        }
        assert candidate["pressure_mode"] in {
            "Price Pressure",
            "Volume Delta",
            "Hybrid",
        }
        assert 10 <= candidate["anchor_length"] <= 60
        assert 0.01 <= candidate["price_width"] <= 0.50
        assert 0.0 <= candidate["wick_weight"] <= 1.5
        assert 0.10 <= candidate["dominance_threshold"] <= 0.55
        assert 4 <= candidate["minimum_bands"] <= 10
        assert 2 <= candidate["signal_gap"] <= 15
        assert 0.5 <= candidate["stoploss_pct"] <= 4.0


@pytest.mark.parametrize(
    "anchor_type",
    ["EMA", "SMA", "VWMA", "VWAP", "Donchian Mid"],
)
def test_rolling_profile_anchor_methods_produce_finite_values(anchor_type: str) -> None:
    strategy = _strategy()
    strategy.anchor_type.value = anchor_type
    result = strategy.populate_indicators(_candles(), {"pair": "EUR/USD"})

    assert result["anchor"].notna().any()
    assert np.isfinite(result["anchor"].dropna()).all()


@pytest.mark.parametrize("pressure_mode", ["Price Pressure", "Volume Delta", "Hybrid"])
def test_rolling_profile_pressure_modes_produce_causal_profile(pressure_mode: str) -> None:
    strategy = _strategy()
    strategy.pressure_mode.value = pressure_mode
    candles = _candles()
    full = strategy.populate_indicators(candles.copy(), {"pair": "EUR/USD"})
    prefix = strategy.populate_indicators(candles.iloc[:120].copy(), {"pair": "EUR/USD"})

    assert full["visible_bands"].iloc[:62].eq(0).all()
    assert full["visible_bands"].between(0, 12).all()
    assert np.isfinite(full["profile_bias"]).all()
    pd.testing.assert_series_equal(
        full["profile_bias"].iloc[:120].reset_index(drop=True),
        prefix["profile_bias"].reset_index(drop=True),
        check_names=False,
    )


def test_rolling_profile_entry_signals_use_rising_edges_and_independent_spacing() -> None:
    strategy = _strategy()
    strategy.signal_gap.value = 3
    dataframe = pd.DataFrame(
        {
            "buy_aligned": [False, True, True, False, True, False, False, False, False],
            "sell_aligned": [False, False, False, True, False, False, True, True, False],
        }
    )

    entries = strategy.populate_entry_trend(dataframe, {"pair": "EUR/USD"})
    exits = strategy.populate_exit_trend(entries, {"pair": "EUR/USD"})

    assert entries["enter_long"].tolist() == [
        False,
        True,
        False,
        False,
        True,
        False,
        False,
        False,
        False,
    ]
    assert entries["enter_short"].tolist() == [
        False,
        False,
        False,
        True,
        False,
        False,
        True,
        False,
        False,
    ]
    assert exits["exit_long"].tolist() == entries["enter_short"].tolist()
    assert exits["exit_short"].tolist() == entries["enter_long"].tolist()


def test_rolling_profile_risk_sizing_and_fixed_stop_match() -> None:
    strategy = _strategy()

    class Wallets:
        def get_total_stake_amount(self) -> float:
            return 10_000.0

    strategy.wallets = Wallets()
    stake = strategy.custom_stake_amount(
        pair="EUR/USD",
        current_time=datetime(2026, 1, 5, tzinfo=UTC),
        current_rate=1.1,
        proposed_stake=1_000.0,
        min_stake=10.0,
        max_stake=5_000.0,
        leverage=2.0,
        entry_tag="rolling_profile_buy",
        side="long",
    )
    trade = SimpleNamespace(
        open_rate=1.1,
        is_short=False,
        leverage=2.0,
    )
    stop_distance = strategy.custom_stoploss(
        pair="EUR/USD",
        trade=trade,
        current_time=datetime(2026, 1, 5, tzinfo=UTC),
        current_rate=1.1,
        current_profit=0.0,
        after_fill=True,
    )

    assert stake == pytest.approx(1_250.0)
    assert stop_distance == pytest.approx(0.04)
