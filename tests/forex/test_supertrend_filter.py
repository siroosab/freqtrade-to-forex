from datetime import UTC, datetime, timedelta

import pandas as pd
import pytest

from freqtrade.forex.supertrend_filter import (
    DEFAULT_SUPERTREND_TIMEFRAME,
    SUPERTREND_ATR_PERIOD,
    SUPERTREND_MULTIPLIER,
    analyze_supertrend_filter,
    required_supertrend_candle_count,
    supertrend_filter_settings,
    supertrend_granularity,
    validate_supertrend_timeframe,
)


def _candles(rows: list[tuple[datetime, float, float, float]]) -> pd.DataFrame:
    return pd.DataFrame([
        {
            "date": timestamp,
            "high": high,
            "low": low,
            "close": close,
            "complete": True,
        }
        for timestamp, high, low, close in rows
    ])


def test_supertrend_direction_is_aligned_to_completed_filter_candles() -> None:
    start = datetime(2025, 12, 31, 14, tzinfo=UTC)
    higher_rows = []
    history_start = start - timedelta(hours=200)
    for index in range(200):
        higher_rows.append((
            history_start + timedelta(hours=index),
            11.0,
            9.0,
            10.0,
        ))
    for index in range(25):
        timestamp = start + timedelta(hours=index)
        high, low, close = 11.0, 9.0, 10.0
        if index >= 20:
            high, low, close = 10.1, 2.5, 3.0
        higher_rows.append((timestamp, high, low, close))
    higher = _candles(higher_rows)
    higher.loc[len(higher)] = {
        "date": datetime(2026, 1, 1, 15, tzinfo=UTC),
        "high": 100.0,
        "low": 1.0,
        "close": 50.0,
        "complete": False,
    }
    primary = _candles([
        (datetime(2026, 1, 1, 9, tzinfo=UTC), 11.0, 9.0, 10.0),
        (datetime(2026, 1, 1, 10, tzinfo=UTC), 11.0, 9.0, 10.0),
        (datetime(2026, 1, 1, 11, tzinfo=UTC), 11.0, 9.0, 10.0),
    ])

    analysis = analyze_supertrend_filter(primary, higher, "1h", "H1")

    assert [point["side"] for point in analysis["points"]] == [
        "LONG",
        "SHORT",
        "SHORT",
    ]
    assert analysis["points"][0]["supertrend"] is not None
    assert analysis["points"][0]["supertrend"] < 10
    assert analysis["points"][1]["supertrend"] > 3.0
    assert analysis["currentSide"] == "SHORT"
    assert [zone["side"] for zone in analysis["zones"]] == ["LONG", "SHORT"]
    assert analysis["atrPeriod"] == 10
    assert analysis["multiplier"] == 3.0


def test_filter_history_preserves_direction_before_a_recent_flat_period() -> None:
    start = datetime(2026, 1, 1, tzinfo=UTC)
    rows = []
    for index in range(300):
        if index < 250:
            close = 1.1
        elif index < 260:
            close = 1.1 - (index - 249) * 0.01
        else:
            close = 1.0
        rows.append((
            start + timedelta(hours=index),
            close + 0.001,
            close - 0.001,
            close,
        ))
    higher = _candles(rows)
    primary = _candles([
        (start + timedelta(hours=299), 1.001, 0.999, 1.0),
    ])
    filter_count = required_supertrend_candle_count("1h", "H1", 1)

    analysis = analyze_supertrend_filter(
        primary,
        higher.tail(filter_count),
        "1h",
        "H1",
    )

    assert filter_count >= 200
    assert analysis["currentSide"] == "SHORT"


def test_supertrend_is_neutral_during_atr_warmup() -> None:
    start = datetime(2026, 1, 1, 0, tzinfo=UTC)
    higher = _candles([
        (start + timedelta(hours=index), 11.0, 9.0, 10.0)
        for index in range(SUPERTREND_ATR_PERIOD)
    ])
    primary = _candles([(start + timedelta(hours=9), 11.0, 9.0, 10.0)])

    analysis = analyze_supertrend_filter(primary, higher, "1h", "H1")

    assert analysis["currentSide"] == "NEUTRAL"
    assert analysis["currentSupertrend"] is None


def test_supertrend_is_neutral_when_direction_history_is_too_short() -> None:
    start = datetime(2026, 1, 1, tzinfo=UTC)
    higher = _candles([
        (start + timedelta(hours=index), 11.0, 9.0, 10.0)
        for index in range(100)
    ])
    primary = _candles([(start + timedelta(hours=99), 11.0, 9.0, 10.0)])

    analysis = analyze_supertrend_filter(primary, higher, "1h", "H1")

    assert analysis["currentSide"] == "NEUTRAL"
    assert analysis["currentSupertrend"] is None


def test_supertrend_timeframes_include_all_requested_oanda_granularities() -> None:
    expected = {
        "5m": ("M5", "M5"),
        "15m": ("M15", "M15"),
        "30m": ("M30", "M30"),
        "1h": ("H1", "H1"),
        "4h": ("H4", "H4"),
        "12h": ("H12", "H12"),
        "1d": ("D", "D"),
        "1w": ("W", "W"),
        "1M": ("M", "M"),
    }

    for timeframe, (normalized, granularity) in expected.items():
        assert validate_supertrend_timeframe(timeframe) == normalized
        assert supertrend_granularity(normalized) == granularity

    assert DEFAULT_SUPERTREND_TIMEFRAME == "H1"
    assert supertrend_filter_settings({}) == "H1"
    assert SUPERTREND_MULTIPLIER == 3.0
    assert required_supertrend_candle_count("15m", "1h", 100) == 201
    assert required_supertrend_candle_count("15m", "1h", 500) == 201
    assert required_supertrend_candle_count("15m", "1h", 850) == 225
    assert required_supertrend_candle_count("15m", "1h", 900) == 237
    assert required_supertrend_candle_count("15m", "1h", 1000) == 262
    with pytest.raises(ValueError, match="5m, 15m"):
        validate_supertrend_timeframe("M2")


def test_monthly_supertrend_uses_calendar_month_boundaries() -> None:
    month_starts = pd.date_range("2008-01-01", periods=218, freq="MS", tz="UTC")
    higher = pd.DataFrame([
        {
            "date": timestamp,
            "high": 11.0,
            "low": 9.0,
            "close": 10.0,
            "complete": timestamp < pd.Timestamp("2026-02-01", tz="UTC"),
        }
        for timestamp in month_starts
    ])
    primary = _candles([
        (datetime(2026, 2, 1, tzinfo=UTC), 11.0, 9.0, 10.0),
    ])

    analysis = analyze_supertrend_filter(primary, higher, "1d", "M")

    assert analysis["supertrendTimeframe"] == "M"
    assert analysis["currentSide"] == "LONG"
