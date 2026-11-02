import random
from datetime import UTC, datetime
from types import SimpleNamespace

import pandas as pd
import pytest

from freqtrade.forex.strategy_execution import load_strategy
from freqtrade.forex.strategy_hyperopt import _sample_strategy_parameters


def _candles() -> pd.DataFrame:
    dates = pd.date_range("2026-01-05", periods=96, freq="15min", tz="UTC")
    return pd.DataFrame(
        {
            "date": dates,
            "open": [1.0] * len(dates),
            "high": [1.005] * len(dates),
            "low": [0.995] * len(dates),
            "close": [1.0] * len(dates),
            "volume": [0.0] * len(dates),
        }
    )


def _strategy():
    strategy = load_strategy("ForexGoldBreakoutStrategy", "15m", "XAU/USD")
    strategy.broker_utc_offset_hours = 0
    return strategy


def test_gold_breakout_enters_only_on_first_unambiguous_daily_breakout() -> None:
    strategy = _strategy()
    candles = _candles()
    candles.loc[28, ["high", "low", "close"]] = [1.02, 1.00, 1.015]
    candles.loc[29, ["high", "low", "close"]] = [1.03, 1.00, 1.02]

    indicators = strategy.populate_indicators(candles, {"pair": "XAU/USD"})
    signals = strategy.populate_entry_trend(indicators, {"pair": "XAU/USD"})

    assert signals["range_high"].iloc[28] == 1.005
    assert signals["range_low"].iloc[28] == 0.995
    assert signals["enter_long"].iloc[28]
    assert not signals["enter_short"].iloc[28]
    assert not signals["enter_long"].iloc[29]


def test_gold_breakout_skips_ambiguous_first_candle_and_consumes_the_day() -> None:
    strategy = _strategy()
    candles = _candles()
    candles.loc[28, ["high", "low"]] = [1.02, 0.98]
    candles.loc[29, ["high", "low"]] = [1.02, 1.00]

    indicators = strategy.populate_indicators(candles, {"pair": "XAU/USD"})
    signals = strategy.populate_entry_trend(indicators, {"pair": "XAU/USD"})

    assert not signals["enter_long"].any()
    assert not signals["enter_short"].any()


def test_gold_breakout_forces_exit_at_session_close() -> None:
    strategy = _strategy()
    indicators = strategy.populate_indicators(_candles(), {"pair": "XAU/USD"})
    signals = strategy.populate_exit_trend(indicators, {"pair": "XAU/USD"})

    assert not signals["time_exit"].iloc[78]
    assert signals["time_exit"].iloc[79]
    assert signals["exit_long"].iloc[79]
    assert signals["exit_short"].iloc[79]


def test_gold_breakout_exposes_bounded_hyperopt_parameters_and_stop_modes() -> None:
    strategy = _strategy()

    assert strategy.range_end_hour.low == 5
    assert strategy.range_end_hour.high == 9
    assert strategy.range_end_hour.value == 7
    assert strategy.stoploss_pct.low == 0.25
    assert strategy.stoploss_pct.high == 2.0
    assert strategy.stoploss_pct.value == 1.0
    assert list(strategy.stop_mode.opt_range) == ["percent", "range"]
    assert strategy.hyperopt_search_bounds == {
        "range_end_hour": (5, 9),
        "stoploss_pct": (0.25, 2.0),
    }


def test_gold_breakout_hyperopt_samples_only_declared_ranges() -> None:
    strategy = _strategy()
    parameters = {
        "range_end_hour": strategy.range_end_hour,
        "stop_mode": strategy.stop_mode,
        "stoploss_pct": strategy.stoploss_pct,
    }

    for seed in range(20):
        candidate = _sample_strategy_parameters(
            parameters,
            random.Random(seed),
            strategy.hyperopt_search_bounds,
        )
        assert 5 <= candidate["range_end_hour"] <= 9
        assert candidate["stop_mode"] in {"percent", "range"}
        assert 0.25 <= candidate["stoploss_pct"] <= 2.0


def test_gold_breakout_calculates_both_stop_modes() -> None:
    strategy = _strategy()

    assert strategy._stop_price(1.02, 1.01, 0.99, "long") == 1.0098
    assert strategy._stop_price(0.98, 1.01, 0.99, "short") == 0.9898
    strategy.stop_mode.value = "range"
    assert strategy._stop_price(1.02, 1.01, 0.99, "long") == 0.99
    assert strategy._stop_price(0.98, 1.01, 0.99, "short") == 1.01


def test_gold_breakout_risk_sizes_and_places_stop_from_the_filled_entry() -> None:
    strategy = _strategy()
    analyzed = strategy.populate_indicators(_candles(), {"pair": "XAU/USD"})

    class DataProvider:
        def get_analyzed_dataframe(self, pair, timeframe):
            assert pair == "XAU/USD"
            assert timeframe == "15m"
            return analyzed, None

    class Wallets:
        def get_total_stake_amount(self):
            return 10_000.0

    strategy.dp = DataProvider()
    strategy.wallets = Wallets()
    current_time = datetime(2026, 1, 5, 7, 0, tzinfo=UTC)
    stake = strategy.custom_stake_amount(
        pair="XAU/USD",
        current_time=current_time,
        current_rate=1.02,
        proposed_stake=1_000.0,
        min_stake=10.0,
        max_stake=5_000.0,
        leverage=5.0,
        entry_tag="gold_range_breakout_long",
        side="long",
    )
    trade = SimpleNamespace(
        open_date_utc=current_time,
        open_rate=1.02,
        is_short=False,
        leverage=5.0,
    )
    stop_distance = strategy.custom_stoploss(
        pair="XAU/USD",
        trade=trade,
        current_time=current_time,
        current_rate=1.02,
        current_profit=0.0,
        after_fill=True,
    )

    assert stake == pytest.approx(2_000.0)
    assert stop_distance == pytest.approx(0.05)
