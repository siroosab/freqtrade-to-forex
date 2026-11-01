from datetime import UTC, datetime, timedelta

import pandas as pd
import pytest

from freqtrade.forex.cli import build_parser
from freqtrade.forex.conditions import (
    EMA_TREND_TIMEPERIODS,
    apply_ema_trend_condition,
    apply_swing_trend_condition,
    compute_swing_points,
    normalize_ema_trend_condition,
    trend_condition_warmup_candles,
)
from freqtrade.forex.strategy_execution import (
    FreqtradeStrategyAdapter,
    load_strategy,
    strategy_informative_candle_count,
    strategy_required_informative_timeframes,
)
from freqtrade.forex.strategy_loop import Signal


class AlwaysSignalStrategy:
    timeframe = "15m"
    _ft_informative: tuple = ()
    minimal_roi: dict[str, float] = {}
    use_exit_signal = True

    def populate_indicators(self, dataframe: pd.DataFrame, metadata: dict) -> pd.DataFrame:
        return dataframe

    def populate_entry_trend(self, dataframe: pd.DataFrame, metadata: dict) -> pd.DataFrame:
        dataframe["enter_long"] = True
        dataframe["enter_short"] = True
        return dataframe

    def populate_exit_trend(self, dataframe: pd.DataFrame, metadata: dict) -> pd.DataFrame:
        dataframe["exit_long"] = False
        dataframe["exit_short"] = False
        return dataframe


def _informative_candles(direction: str) -> pd.DataFrame:
    start = datetime(2026, 1, 1, tzinfo=UTC)
    closes = range(1, 101) if direction == "up" else range(101, 1, -1)
    return pd.DataFrame(
        {
            "date": [start + timedelta(hours=index) for index in range(100)],
            "close": list(closes),
            "high": [value + 0.5 for value in closes],
            "low": [value - 0.5 for value in closes],
        }
    )


def test_ema_condition_gates_entries_using_only_completed_higher_timeframe_candles() -> None:
    start = datetime(2026, 1, 1, tzinfo=UTC)
    base = pd.DataFrame(
        {
            "date": [start + timedelta(minutes=15 * index) for index in range(4 * 80)],
            "close": [100.0] * (4 * 80),
            "high": [101.0] * (4 * 80),
            "low": [99.0] * (4 * 80),
            "enter_long": True,
            "enter_short": True,
        }
    )
    informative = _informative_candles("up")

    result = apply_ema_trend_condition(
        base,
        informative,
        base_timeframe="15m",
        condition_timeframe="1h",
        timeperiod=4,
    )

    assert not result.loc[0, "enter_long"]
    assert not result.loc[0, "enter_short"]
    assert result.loc[4 * 40, "enter_long"]
    assert not result.loc[4 * 40, "enter_short"]
    assert "ema_high_1h" in result
    assert "ema_low_1h" in result
    assert "ema_x_9_1h" not in result


def test_ema_condition_allows_shorts_during_a_higher_timeframe_downtrend() -> None:
    start = datetime(2026, 1, 1, tzinfo=UTC)
    base = pd.DataFrame(
        {
            "date": [start + timedelta(minutes=15 * index) for index in range(4 * 80)],
            "close": [1.0] * (4 * 80),
            "high": [1.1] * (4 * 80),
            "low": [0.9] * (4 * 80),
            "enter_long": True,
            "enter_short": True,
        }
    )

    result = apply_ema_trend_condition(
        base,
        _informative_candles("down"),
        base_timeframe="15m",
        condition_timeframe="1h",
        timeperiod=4,
    )

    assert not result.loc[4 * 40, "enter_long"]
    assert result.loc[4 * 40, "enter_short"]


def test_ema_condition_long_requires_base_close_above_higher_timeframe_ema_of_high() -> None:
    start = datetime(2026, 1, 1, tzinfo=UTC)
    base = pd.DataFrame(
        {
            "date": [start + timedelta(minutes=15 * index) for index in range(4 * 80)],
            "close": [100.0] * (4 * 80),
            "high": [101.0] * (4 * 80),
            "low": [50.0] * (4 * 80),
            "enter_long": True,
            "enter_short": True,
        }
    )

    result = apply_ema_trend_condition(
        base,
        _informative_candles("down"),
        base_timeframe="15m",
        condition_timeframe="1h",
        timeperiod=4,
    )

    assert result.loc[4 * 40, "low"] < result.loc[4 * 40, "ema_high_1h"]
    assert result.loc[4 * 40, "close"] > result.loc[4 * 40, "ema_high_1h"]
    assert result.loc[4 * 40, "enter_long"]
    assert not result.loc[4 * 40, "enter_short"]


def test_ema_condition_short_requires_base_close_below_higher_timeframe_ema_of_low() -> None:
    start = datetime(2026, 1, 1, tzinfo=UTC)
    base = pd.DataFrame(
        {
            "date": [start + timedelta(minutes=15 * index) for index in range(4 * 80)],
            "close": [1.0] * (4 * 80),
            "high": [50.0] * (4 * 80),
            "low": [0.9] * (4 * 80),
            "enter_long": True,
            "enter_short": True,
        }
    )

    result = apply_ema_trend_condition(
        base,
        _informative_candles("up"),
        base_timeframe="15m",
        condition_timeframe="1h",
        timeperiod=4,
    )

    assert result.loc[4 * 40, "high"] > result.loc[4 * 40, "ema_low_1h"]
    assert result.loc[4 * 40, "close"] < result.loc[4 * 40, "ema_low_1h"]
    assert not result.loc[4 * 40, "enter_long"]
    assert result.loc[4 * 40, "enter_short"]


def test_ema_condition_does_not_use_an_incomplete_or_future_higher_timeframe_candle() -> None:
    start = datetime(2026, 1, 1, tzinfo=UTC)
    base = pd.DataFrame(
        {
            "date": [start + timedelta(minutes=15 * index) for index in range(8)],
            "close": [200.0] * 8,
            "high": [200.0] * 8,
            "low": [100.0] * 8,
            "enter_long": True,
            "enter_short": True,
        }
    )
    informative = pd.DataFrame(
        {
            "date": [start, start + timedelta(hours=1)],
            "high": [10.0, 1000.0],
            "low": [5.0, 900.0],
        }
    )

    result = apply_ema_trend_condition(
        base,
        informative,
        base_timeframe="15m",
        condition_timeframe="1h",
        timeperiod=2,
    )

    assert pd.isna(result.loc[2, "ema_high_1h"])
    assert not bool(result.loc[2, "enter_long"])
    assert pd.isna(result.loc[3, "ema_high_1h"])
    assert pd.isna(result.loc[4, "ema_high_1h"])
    assert result.loc[7, "ema_high_1h"] > 10.0


def test_strategy_adapter_applies_the_shared_condition_without_strategy_changes() -> None:
    start = datetime(2026, 1, 1, tzinfo=UTC)
    dates = [start + timedelta(minutes=15 * index) for index in range(4 * 80)]
    long_base = pd.DataFrame(
        {
            "date": dates,
            "close": [100.0] * (4 * 80),
            "high": [101.0] * (4 * 80),
            "low": [100.0] * (4 * 80),
        }
    )
    short_base = pd.DataFrame(
        {
            "date": dates,
            "close": [1.0] * (4 * 80),
            "high": [1.0] * (4 * 80),
            "low": [0.9] * (4 * 80),
        }
    )
    settings = {"enabled": True, "timeframe": "1h", "timeperiod": 4}

    long_adapter = FreqtradeStrategyAdapter(
        AlwaysSignalStrategy(),
        "EUR/USD",
        {"1h": _informative_candles("up")},
        ema_trend_condition=settings,
    )
    short_adapter = FreqtradeStrategyAdapter(
        AlwaysSignalStrategy(),
        "EUR/USD",
        {"1h": _informative_candles("down")},
        ema_trend_condition=settings,
    )

    assert long_adapter.signal(long_base) is Signal.LONG
    assert short_adapter.signal(short_base) is Signal.SHORT


def test_ema_trend_condition_settings_are_normalized_and_validated() -> None:
    swing_defaults = {"mode": "ema", "atrPeriod": 14, "atrMultiplier": 1.5}
    assert EMA_TREND_TIMEPERIODS == (3, 5, 7, 9, 11, 13, 17, 19)
    assert normalize_ema_trend_condition(
        {"enabled": True, "timeframe": "D1", "timeperiod": 37}
    ) == {"enabled": True, "timeframe": "1d", "timeperiod": 37, **swing_defaults}
    assert normalize_ema_trend_condition(
        {"enabled": True, "timeframe": "M15", "timeperiod": 3}
    ) == {"enabled": True, "timeframe": "15m", "timeperiod": 3, **swing_defaults}
    assert normalize_ema_trend_condition(
        {"enabled": True, "timeframe": "M30", "timeperiod": 19}
    ) == {"enabled": True, "timeframe": "30m", "timeperiod": 19, **swing_defaults}
    assert normalize_ema_trend_condition(None) == {
        "enabled": True,
        "timeframe": "1h",
        "timeperiod": 7,
        **swing_defaults,
    }
    assert normalize_ema_trend_condition(
        {"mode": "swing", "atrPeriod": 20, "atrMultiplier": 2}
    )["atrMultiplier"] == 2.0
    for invalid in (
        {"mode": "zigzag"},
        {"atrPeriod": 1},
        {"atrMultiplier": 0},
        {"atrMultiplier": True},
    ):
        with pytest.raises(ValueError):
            normalize_ema_trend_condition(invalid)


def _swing_candles(closes: list[float]) -> pd.DataFrame:
    start = datetime(2026, 1, 1, tzinfo=UTC)
    return pd.DataFrame(
        {
            "date": [start + timedelta(hours=index) for index in range(len(closes))],
            "close": closes,
            "high": [value + 0.5 for value in closes],
            "low": [value - 0.5 for value in closes],
        }
    )


# Zigzag of 1h closes: 100 -> 120 (high) -> 100 (low) -> 118 (high) -> 105
_ZIGZAG = (
    [100.0 + i * 2 for i in range(11)]
    + [120.0 - i * 2 for i in range(1, 11)]
    + [100.0 + i * 2 for i in range(1, 10)]
    + [118.0 - i * 2 for i in range(1, 7)]
)


def test_swing_points_are_confirmed_late_alternate_and_never_repaint() -> None:
    candles = _swing_candles(_ZIGZAG)
    full = compute_swing_points(candles, atr_period=3, atr_multiplier=1.5)

    types = [int(value) for value in full["swing_last_type"]]
    changes = [
        value for index, value in enumerate(types) if index == 0 or value != types[index - 1]
    ]
    assert changes[0] == 0
    assert changes[1:] == [1, -1, 1][: len(changes) - 1]
    assert 1 in types and -1 in types

    first_high = types.index(1)
    # Confirmed after the peak (index 10), not at it, with the peak's own price.
    assert first_high > 10
    assert full.loc[first_high, "swing_last_price"] == pytest.approx(120.5)

    for cut in range(5, len(candles)):
        prefix = compute_swing_points(candles.iloc[:cut], atr_period=3, atr_multiplier=1.5)
        pd.testing.assert_frame_equal(prefix, full.iloc[:cut].reset_index(drop=True))


def test_swing_condition_allows_shorts_below_confirmed_high_and_longs_above_confirmed_low() -> None:
    informative = _swing_candles(_ZIGZAG)
    start = informative.loc[0, "date"]
    count = len(informative) * 4
    base = pd.DataFrame(
        {
            "date": [start + timedelta(minutes=15 * index) for index in range(count)],
            "close": [110.0] * count,
            "high": [111.0] * count,
            "low": [109.0] * count,
            "enter_long": True,
            "enter_short": True,
        }
    )
    base["close"] = 110.0
    result = apply_swing_trend_condition(
        base,
        informative,
        base_timeframe="15m",
        condition_timeframe="1h",
        atr_period=3,
        atr_multiplier=1.5,
    )

    # No confirmed point yet: nothing allowed.
    assert not result.loc[0, ["enter_long", "enter_short"]].any()
    swing_types = result["swing_last_type_1h"]
    after_high = result[swing_types == 1].index[0]
    after_low = result[swing_types == -1].index[0]
    # Last confirmed point is the high at 120.5 and close 110 is below it: short only.
    assert result.loc[after_high, "enter_short"]
    assert not result.loc[after_high, "enter_long"]
    # Last confirmed point is the low (~99.5) and close 110 is above it: long only.
    assert result.loc[after_low, "enter_long"]
    assert not result.loc[after_low, "enter_short"]


def test_swing_condition_falls_back_to_previous_point_when_last_is_broken() -> None:
    informative = _swing_candles(_ZIGZAG)
    start = informative.loc[0, "date"]
    count = len(informative) * 4
    base = pd.DataFrame(
        {
            "date": [start + timedelta(minutes=15 * index) for index in range(count)],
            "close": [125.0] * count,
            "enter_long": True,
            "enter_short": True,
        }
    )
    result = apply_swing_trend_condition(
        base,
        informative,
        base_timeframe="15m",
        condition_timeframe="1h",
        atr_period=3,
        atr_multiplier=1.5,
    )
    # The second confirmed high (118.5) is broken by close 125: fall back to the low before it.
    after_high = result[result["swing_last_type_1h"] == 1].index[-1]
    assert result.loc[after_high, "swing_prev_price_1h"] < 110
    assert result.loc[after_high, "enter_long"]
    assert not result.loc[after_high, "enter_short"]


def test_adapter_applies_swing_mode_and_requires_longer_warmup() -> None:
    condition = normalize_ema_trend_condition(
        {"enabled": True, "timeframe": "1h", "mode": "swing"}
    )
    assert trend_condition_warmup_candles(condition) == 114
    strategy = load_strategy("ForexMasterStrategy", "15m", "EUR/USD")
    assert strategy_informative_candle_count(strategy, "1h", 40, condition) >= 114


@pytest.mark.parametrize("timeframe", ["M15", "M30", "D1"])
def test_hyperopt_cli_accepts_ema_trend_timeframes(timeframe: str) -> None:
    args = build_parser().parse_args(
        ["hyperopt", "--ema-trend-timeperiod", "7", "--ema-trend-timeframe", timeframe]
    )

    assert args.ema_trend_timeperiod == 7
    assert args.ema_trend_timeframe == timeframe


def test_condition_timeframe_and_warmup_are_included_in_required_history() -> None:
    strategy = load_strategy("ForexMasterStrategy", "15m", "EUR/USD")
    condition = {"enabled": True, "timeframe": "1h", "timeperiod": 37}

    assert "30m" in strategy_required_informative_timeframes(
        strategy,
        "EUR/USD",
        {"enabled": True, "timeframe": "30m", "timeperiod": 7},
    )
    assert "1h" in strategy_required_informative_timeframes(strategy, "EUR/USD", condition)
    assert strategy_informative_candle_count(strategy, "1h", 40, condition) >= 42
    assert "1d" in strategy_required_informative_timeframes(
        strategy,
        "EUR/USD",
        {"enabled": True, "timeframe": "1d", "timeperiod": 7},
    )


@pytest.mark.parametrize("condition_timeframe", ["1h", "4h"])
def test_condition_rejects_a_timeframe_not_higher_than_strategy_timeframe(
    condition_timeframe: str,
) -> None:
    strategy = load_strategy("ForexMasterStrategy", "4h", "EUR/USD")

    with pytest.raises(ValueError, match="higher than the strategy timeframe"):
        strategy_required_informative_timeframes(
            strategy,
            "EUR/USD",
            {"enabled": True, "timeframe": condition_timeframe, "timeperiod": 4},
        )
