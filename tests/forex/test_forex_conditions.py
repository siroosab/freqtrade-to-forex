from datetime import UTC, datetime, timedelta

import pandas as pd
import pytest

from freqtrade.forex.cli import build_parser
from freqtrade.forex.conditions import (
    EMA_TREND_TIMEPERIODS,
    apply_swing_structure_condition,
    confirmed_swings,
    normalize_ema_trend_condition,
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
    """Hourly triangle wave between 100 and 110; the drift shifts the whole wave."""
    start = datetime(2026, 1, 1, tzinfo=UTC)
    offset = {"flat": 0.0, "up": 100.0, "down": -100.0}[direction]
    closes = [
        offset + 100 + (index % 20 if index % 20 <= 10 else 20 - index % 20)
        for index in range(100)
    ]
    return pd.DataFrame(
        {
            "date": [start + timedelta(hours=index) for index in range(100)],
            "close": closes,
            "high": [value + 0.5 for value in closes],
            "low": [value - 0.5 for value in closes],
        }
    )


def _base_candles(close: float) -> pd.DataFrame:
    start = datetime(2026, 1, 1, tzinfo=UTC)
    return pd.DataFrame(
        {
            "date": [start + timedelta(minutes=15 * index) for index in range(4 * 80)],
            "close": [close] * (4 * 80),
            "high": [close + 0.1] * (4 * 80),
            "low": [close - 0.1] * (4 * 80),
            "enter_long": True,
            "enter_short": True,
        }
    )


def _apply(base: pd.DataFrame, informative: pd.DataFrame, timeperiod: int = 4) -> pd.DataFrame:
    return apply_swing_structure_condition(
        base,
        informative,
        base_timeframe="15m",
        condition_timeframe="1h",
        timeperiod=timeperiod,
    )


def test_swing_condition_allows_both_sides_between_confirmed_swings() -> None:
    result = _apply(_base_candles(105.0), _informative_candles("flat"))

    assert not result.loc[0, "enter_long"]
    assert not result.loc[0, "enter_short"]
    assert result.loc[4 * 79, "enter_long"]
    assert result.loc[4 * 79, "enter_short"]
    assert "swing_high_1h" in result
    assert "swing_low_1h" in result


def test_swing_condition_blocks_shorts_above_the_last_confirmed_swing_high() -> None:
    result = _apply(_base_candles(120.0), _informative_candles("flat"))

    assert result.loc[4 * 79, "enter_long"]
    assert not result.loc[4 * 79, "enter_short"]


def test_swing_condition_blocks_longs_below_the_last_confirmed_swing_low() -> None:
    result = _apply(_base_candles(90.0), _informative_candles("flat"))

    assert not result.loc[4 * 79, "enter_long"]
    assert result.loc[4 * 79, "enter_short"]


def test_confirmed_swings_need_a_sufficient_distance_from_the_previous_swing() -> None:
    high = [10.0, 10.2, 10.0, 10.2, 10.0, 10.2]
    low = [value - 0.2 for value in high]

    swing_high, swing_low = confirmed_swings(
        pd.Series(high).to_numpy(), pd.Series(low).to_numpy(), pd.Series([5.0] * 6).to_numpy()
    )

    assert pd.isna(swing_high).all()
    assert pd.isna(swing_low).all()


def test_confirmed_swings_never_change_when_later_candles_arrive() -> None:
    informative = _informative_candles("flat")
    high = informative["high"].to_numpy()
    low = informative["low"].to_numpy()
    distance = pd.Series([2.0] * len(informative)).to_numpy()

    full_high, full_low = confirmed_swings(high, low, distance)
    for cut in (25, 47, 63):
        prefix_high, prefix_low = confirmed_swings(high[:cut], low[:cut], distance[:cut])
        assert pd.Series(full_high[:cut]).equals(pd.Series(prefix_high))
        assert pd.Series(full_low[:cut]).equals(pd.Series(prefix_low))
    assert full_high[-1] == pytest.approx(110.5)
    assert full_low[-1] == pytest.approx(99.5)


def test_swing_condition_does_not_use_an_incomplete_or_future_higher_timeframe_candle() -> None:
    result = _apply(_base_candles(105.0), _informative_candles("flat"))
    shorter = _apply(_base_candles(105.0), _informative_candles("flat").iloc[:50])

    visible = result["swing_high_1h"].iloc[: 4 * 50 - 4]
    assert visible.fillna(-1).equals(shorter["swing_high_1h"].iloc[: 4 * 50 - 4].fillna(-1))


def test_strategy_adapter_applies_the_shared_condition_without_strategy_changes() -> None:
    settings = {"enabled": True, "timeframe": "1h", "timeperiod": 4}

    long_adapter = FreqtradeStrategyAdapter(
        AlwaysSignalStrategy(),
        "EUR/USD",
        {"1h": _informative_candles("flat")},
        ema_trend_condition=settings,
    )
    short_adapter = FreqtradeStrategyAdapter(
        AlwaysSignalStrategy(),
        "EUR/USD",
        {"1h": _informative_candles("flat")},
        ema_trend_condition=settings,
    )

    assert long_adapter.signal(_base_candles(120.0)) is Signal.LONG
    assert short_adapter.signal(_base_candles(90.0)) is Signal.SHORT


def test_ema_trend_condition_settings_are_normalized_and_validated() -> None:
    assert EMA_TREND_TIMEPERIODS == (3, 5, 7, 9, 11, 13, 17, 19)
    assert normalize_ema_trend_condition(
        {"enabled": True, "timeframe": "D1", "timeperiod": 37}
    ) == {"enabled": True, "timeframe": "1d", "timeperiod": 37}
    assert normalize_ema_trend_condition(
        {"enabled": True, "timeframe": "M15", "timeperiod": 3}
    ) == {"enabled": True, "timeframe": "15m", "timeperiod": 3}
    assert normalize_ema_trend_condition(
        {"enabled": True, "timeframe": "M30", "timeperiod": 19}
    ) == {"enabled": True, "timeframe": "30m", "timeperiod": 19}
    assert normalize_ema_trend_condition(None) == {
        "enabled": True,
        "timeframe": "1h",
        "timeperiod": 7,
    }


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
