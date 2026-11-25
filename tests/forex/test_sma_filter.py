import pandas as pd
import pytest

from freqtrade.forex.sma_filter import (
    analyze_sma_filter,
    required_filter_candle_count,
    sma_filter_settings,
    validate_filter_timeframe,
    validate_sma_period,
)


def _candles(rows: list[tuple[str, float, float, float]]) -> pd.DataFrame:
    return pd.DataFrame(
        [
            {"date": pd.Timestamp(time, tz="UTC"), "high": high, "low": low, "close": close}
            for time, high, low, close in rows
        ]
    )


def test_sma_filter_classifies_primary_ranges_and_excludes_unclosed_higher_candles() -> None:
    primary = _candles([
        ("2026-01-01 10:00", 11, 10.5, 10.8),
        ("2026-01-01 11:00", 100, 99, 99.5),
        ("2026-01-01 12:00", 11, 9, 10),
    ])
    higher = pd.DataFrame([
        {"date": pd.Timestamp("2026-01-01 08:00", tz="UTC"), "close": 7, "complete": True},
        {"date": pd.Timestamp("2026-01-01 09:00", tz="UTC"), "close": 10, "complete": True},
        {"date": pd.Timestamp("2026-01-01 10:00", tz="UTC"), "close": 99, "complete": True},
        {"date": pd.Timestamp("2026-01-01 11:00", tz="UTC"), "close": 12, "complete": True},
    ])

    analysis = analyze_sma_filter(primary, higher, "15m", "H1", 1)

    assert [point["side"] for point in analysis["points"]] == [
        "LONG",
        "NEUTRAL",
        "SHORT",
    ]
    assert analysis["points"][0]["sma"] == 10
    assert analysis["points"][1]["sma"] == 99
    assert analysis["currentSide"] == "SHORT"
    assert [zone["side"] for zone in analysis["zones"]] == [
        "LONG",
        "NEUTRAL",
        "SHORT",
    ]


def test_missing_sma_history_is_neutral_until_the_period_is_available() -> None:
    primary = _candles([("2026-01-01 10:00", 12, 8, 10)])
    higher = pd.DataFrame([
        {"date": pd.Timestamp("2026-01-01 09:00", tz="UTC"), "close": 10}
    ])

    analysis = analyze_sma_filter(primary, higher, "1h", "H4", 2)

    assert analysis["currentSide"] == "NEUTRAL"
    assert analysis["currentSma"] is None


def test_filter_compares_higher_close_sma_with_same_period_primary_low_and_high_smas() -> None:
    primary = _candles([
        ("2026-01-01 10:00", 12, 10, 11),
        ("2026-01-01 10:15", 14, 12, 13),
        ("2026-01-01 10:30", 32, 30, 31),
        ("2026-01-01 10:45", 42, 40, 41),
    ])
    higher = pd.DataFrame([
        {"date": pd.Timestamp("2026-01-01 08:00", tz="UTC"), "close": 20},
        {"date": pd.Timestamp("2026-01-01 09:00", tz="UTC"), "close": 22},
        {"date": pd.Timestamp("2026-01-01 10:00", tz="UTC"), "close": 28},
    ])

    analysis = analyze_sma_filter(primary, higher, "15m", "H1", 2)

    assert [point["side"] for point in analysis["points"]] == [
        "NEUTRAL",
        "SHORT",
        "NEUTRAL",
        "LONG",
    ]
    assert analysis["points"][1] == {
        "time": "2026-01-01T10:15:00Z",
        "endTime": "2026-01-01T10:30:00Z",
        "sma": 21,
        "primarySmaLow": 11,
        "primarySmaHigh": 13,
        "side": "SHORT",
    }
    assert analysis["points"][2]["sma"] == analysis["points"][2]["primarySmaLow"]
    assert analysis["currentSma"] == 25
    assert analysis["currentPrimarySmaLow"] == 35
    assert analysis["currentPrimarySmaHigh"] == 37


def test_filter_settings_validate_timeframes_periods_and_history_size() -> None:
    assert validate_filter_timeframe("4h") == "H4"
    assert validate_sma_period("9") == 9
    assert sma_filter_settings({}) == ("H1", 9)
    assert required_filter_candle_count("1h", "H4", 9, 100) == 36

    with pytest.raises(ValueError, match="H1, H4, or D"):
        validate_filter_timeframe("M15")
    with pytest.raises(ValueError, match="integer from 1 to 500"):
        validate_sma_period(1.5)
