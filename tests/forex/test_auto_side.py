import json
from decimal import Decimal

import pandas as pd
import pytest
from fastapi.testclient import TestClient

import freqtrade.forex.api as forex_api
from freqtrade.forex.api import create_app
from freqtrade.forex.auto_side import (
    analyze_volatility_side,
    validate_position_ranges,
    validate_timeframe_pair,
    validate_volatility_threshold,
)
from freqtrade.forex.models import OandaPrice


def _candles(
    start: str,
    frequency: str,
    count: int,
    high: float,
    low: float,
    close: float,
) -> pd.DataFrame:
    dates = pd.date_range(start, periods=count, freq=frequency, tz="UTC")
    return pd.DataFrame(
        {
            "date": dates,
            "high": [high] * count,
            "low": [low] * count,
            "close": [close] * count,
        }
    )


def test_paired_ema_positions_approve_long_in_complementary_upper_range() -> None:
    lower = _candles("2026-01-01", "15min", 10, high=2, low=1, close=1.5)
    higher = _candles("2026-01-01", "1h", 10, high=2, low=1, close=1.5)

    analysis = analyze_volatility_side(
        lower,
        higher,
        1.75,
        lower_min_percent=5,
        lower_max_percent=40,
        higher_min_percent=5,
        higher_max_percent=40,
    )

    assert analysis["lowerTimeframe"] == "M15"
    assert analysis["higherTimeframe"] == "H1"
    assert analysis["lowerPositionPercent"] == pytest.approx(75)
    assert analysis["higherPositionPercent"] == pytest.approx(75)
    assert analysis["approvedSide"] == "LONG"


def test_paired_position_filters_approve_short_inside_configured_range() -> None:
    lower = _candles("2026-01-01", "15min", 10, high=2, low=1, close=1.5)
    higher = _candles("2026-01-01", "1h", 10, high=2, low=1, close=1.5)

    analysis = analyze_volatility_side(
        lower,
        higher,
        1.25,
        "M15_H1",
        lower_min_percent=5,
        lower_max_percent=40,
        higher_min_percent=5,
        higher_max_percent=40,
    )

    assert analysis["lowerTimeframe"] == "M15"
    assert analysis["higherTimeframe"] == "H1"
    assert analysis["lowerPositionPercent"] == pytest.approx(25)
    assert analysis["higherPositionPercent"] == pytest.approx(25)
    assert analysis["approvedSide"] == "SHORT"


def test_each_timeframe_uses_its_own_position_range() -> None:
    lower = _candles("2026-01-01", "15min", 10, high=2, low=1, close=1.5)
    higher = _candles("2026-01-01", "1h", 10, high=2, low=1, close=1.5)

    analysis = analyze_volatility_side(
        lower,
        higher,
        1.75,
        "M15_H1",
        lower_min_percent=30,
        lower_max_percent=80,
        higher_min_percent=5,
        higher_max_percent=40,
    )

    assert analysis["lowerMinPercent"] == 30
    assert analysis["higherMinPercent"] == 5
    assert analysis["lowerIsNeutral"] is False
    assert analysis["higherIsNeutral"] is False
    assert analysis["approvedSide"] is None


def test_both_filters_mark_non_matching_positions_neutral() -> None:
    lower = _candles("2026-01-01", "15min", 10, high=2, low=1, close=1.5)
    higher = _candles("2026-01-01", "h", 10, high=2, low=1, close=1.5)

    analysis = analyze_volatility_side(lower, higher, 1.9, "M15_H1")

    assert analysis["lowerPositionPercent"] == pytest.approx(90)
    assert analysis["higherPositionPercent"] == pytest.approx(90)
    assert analysis["lowerIsNeutral"] is True
    assert analysis["higherIsNeutral"] is True
    assert analysis["approvedSide"] is None


def test_long_short_overlap_is_ambiguous_and_blocks_both_sides() -> None:
    lower = _candles("2026-01-01", "15min", 10, high=2, low=1, close=1.5)
    higher = _candles("2026-01-01", "1h", 10, high=2, low=1, close=1.5)

    analysis = analyze_volatility_side(
        lower,
        higher,
        1.5,
        "M15_H1",
        lower_min_percent=30,
        lower_max_percent=80,
        higher_min_percent=30,
        higher_max_percent=80,
    )

    assert analysis["lowerPositionPercent"] == pytest.approx(50)
    assert analysis["lowerIsNeutral"] is False
    assert analysis["higherIsNeutral"] is False
    assert analysis["lowerIsAmbiguous"] is True
    assert analysis["higherIsAmbiguous"] is True
    assert analysis["approvedSide"] is None
    assert analysis["approvedSides"] == []
    assert analysis["lowerPermissionZones"] == []
    assert analysis["higherPermissionZones"] == []
    assert analysis["permissionZones"] == []
    assert analysis["lowerNeutralZones"] == []
    assert analysis["higherNeutralZones"] == []


def test_timeframe_pairs_and_range_validation() -> None:
    assert validate_timeframe_pair("M15_H1") == ("M15", "H1")
    assert validate_timeframe_pair("M30_H4") == ("M30", "H4")
    assert validate_timeframe_pair("H1_H8") == ("H1", "H8")
    assert validate_timeframe_pair("H4_H12") == ("H4", "H12")
    assert validate_timeframe_pair("M5_M15") == ("M15", "H1")
    assert validate_timeframe_pair("M15_M30") == ("M15", "H1")
    assert validate_timeframe_pair("M30_H1") == ("M15", "H1")
    assert validate_timeframe_pair("M15_H4") == ("M30", "H4")
    assert validate_timeframe_pair("M15_H8") == ("H1", "H8")
    assert validate_timeframe_pair("M15_H12") == ("H4", "H12")
    with pytest.raises(ValueError, match="M15_H1, M30_H4, H1_H8, or H4_H12"):
        validate_timeframe_pair("M15_H2")
    assert (
        analyze_volatility_side(
            _candles("2026-01-01", "4h", 10, high=2, low=1, close=1.5),
            _candles("2026-01-01", "12h", 10, high=2, low=1, close=1.5),
            1.5,
            "H4_H12",
        )["higherTimeframe"]
        == "H12"
    )
    assert validate_position_ranges(30, 80, 40, 90) == {
        "lowerMinPercent": 30,
        "lowerMaxPercent": 80,
        "higherMinPercent": 40,
        "higherMaxPercent": 90,
    }
    with pytest.raises(ValueError, match="Lower timeframe minimum"):
        validate_position_ranges(80, 70, 10, 55)
    with pytest.raises(ValueError, match="Higher timeframe minimum"):
        validate_position_ranges(10, 90, 90, 80)


def test_unavailable_positions_do_not_approve_a_side() -> None:
    empty = pd.DataFrame(columns=["date", "high", "low", "close"])

    analysis = analyze_volatility_side(empty, empty, 1.1)

    assert analysis["lowerTimeframe"] == "M15"
    assert analysis["higherTimeframe"] == "H1"
    assert analysis["approvedSide"] is None
    assert analysis["lowerPositionPercent"] is None
    assert analysis["higherPositionPercent"] is None
    assert analysis["permissionZones"] == []


def test_chart_zones_include_generic_filter_and_neutral_regions() -> None:
    lower = _candles("2026-01-01", "15min", 16, high=1.1, low=1, close=1.09)
    higher = _candles("2025-12-31 22:00", "30min", 10, high=1.1, low=1, close=1.09)

    analysis = analyze_volatility_side(
        lower,
        higher,
        1.09,
        lower_min_percent=40,
        lower_max_percent=80,
        higher_min_percent=50,
        higher_max_percent=70,
    )

    assert analysis["lowerNeutralZones"]
    assert analysis["higherNeutralZones"]
    assert analysis["neutralZones"] == analysis["higherNeutralZones"]
    assert isinstance(analysis["lowerPermissionZones"], list)
    assert isinstance(analysis["higherPermissionZones"], list)
    assert analysis["permissionZones"] == []


def test_higher_timeframe_overlap_is_ambiguous_not_neutral_or_permission() -> None:
    lower = _candles("2026-01-01", "15min", 16, high=2, low=1, close=1.25)
    higher = _candles("2025-12-31 22:00", "1h", 10, high=1.5, low=1, close=1.25)

    analysis = analyze_volatility_side(
        lower,
        higher,
        1.25,
        "M15_H1",
        lower_min_percent=5,
        lower_max_percent=40,
        higher_min_percent=30,
        higher_max_percent=80,
    )

    assert analysis["lowerIsNeutral"] is False
    assert analysis["higherIsNeutral"] is False
    assert analysis["higherIsAmbiguous"] is True
    assert analysis["higherPermissionZones"] == []
    assert analysis["higherNeutralZones"] == []
    assert analysis["approvedSides"] == []
    assert analysis["permissionZones"] == []


@pytest.mark.parametrize("value", [-0.1, 100.1, float("nan"), "invalid", True])
def test_volatility_range_bound_rejects_out_of_range_values(value: object) -> None:
    with pytest.raises(ValueError, match="number from 0 to 100"):
        validate_volatility_threshold(value, "LONG lower range")


def test_auto_side_preview_uses_saved_generic_settings_and_live_quote(
    tmp_path,
    monkeypatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("OANDA_TOKEN", "test-token")
    monkeypatch.setenv("OANDA_ACCOUNT_ID", "test-account")
    monkeypatch.setenv("OANDA_ENVIRONMENT", "practice")
    monkeypatch.setenv("OANDA_EXECUTION_MODE", "practice")
    monkeypatch.setenv("OANDA_INSTRUMENTS", "NZD_CHF")
    monkeypatch.setenv("OANDA_CONFIG_PATH", str(tmp_path / "config.json"))
    risk_config_path = tmp_path / "risk-config.json"
    risk_config_path.write_text(
        json.dumps(
            {
                "NZD/CHF": {
                    "pair": "NZD/CHF",
                    "side": "AUTO",
                    "autoSideTimeframePair": "M30_H1",
                    "autoSideLongLowPercent": 6,
                    "autoSideLongHighPercent": 72,
                    "autoSideShortLowPercent": 12,
                    "autoSideShortHighPercent": 54,
                },
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("OANDA_RISK_CONFIG_PATH", str(risk_config_path))
    candle_requests: list[tuple[str, str, int]] = []

    class FakeOandaClient:
        def __init__(self, *_args, **_kwargs) -> None:
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def get_candles(self, instrument: str, granularity: str, *, count: int):
            candle_requests.append((instrument, granularity, count))
            return []

        async def get_prices(self, instruments: tuple[str, ...]):
            assert instruments == ("NZD_CHF",)
            return [
                OandaPrice(
                    instrument="NZD_CHF",
                    time="2026-01-01T00:00:00Z",
                    bid=Decimal("1.1"),
                    ask=Decimal("1.1002"),
                )
            ]

    monkeypatch.setattr(forex_api, "OandaClient", FakeOandaClient)

    with TestClient(create_app(tmp_path / "risk-api.sqlite")) as client:
        response = client.get("/api/v1/account/risk/auto-side?pair=NZD%2FCHF")
        preview = client.get(
            "/api/v1/account/risk/auto-side?pair=NZD%2FCHF"
            "&timeframe_pair=M15_H1&lower_min_percent=8"
        )
        invalid_preview = client.get(
            "/api/v1/account/risk/auto-side?pair=NZD%2FCHF&lower_min_percent=101"
        )

    assert response.status_code == 200, response.text
    result = response.json()
    assert result["lowerTimeframe"] == "M15"
    assert result["higherTimeframe"] == "H1"
    assert result["lowerMinPercent"] == 12
    assert result["lowerMaxPercent"] == 54
    assert result["higherMinPercent"] == 12
    assert result["higherMaxPercent"] == 54
    assert result["approvedSide"] is None
    assert result["approvedSides"] == []
    assert result["lowerIsAmbiguous"] is False
    assert isinstance(result["lowerPermissionZones"], list)
    assert isinstance(result["higherNeutralZones"], list)
    risk_config = client.get("/api/v1/account/risk/config?pair=NZD%2FCHF")
    assert risk_config.status_code == 200
    assert risk_config.json()["autoSideTimeframePair"] == "M15_H1"
    assert preview.status_code == 200, preview.text
    assert preview.json()["lowerTimeframe"] == "M15"
    assert preview.json()["higherTimeframe"] == "H1"
    assert preview.json()["lowerMinPercent"] == 8
    long_preview = client.get(
        "/api/v1/account/risk/auto-side?pair=NZD%2FCHF&timeframe_pair=H4_H12"
    )
    assert long_preview.status_code == 200, long_preview.text
    assert long_preview.json()["lowerTimeframe"] == "H4"
    assert long_preview.json()["higherTimeframe"] == "H12"
    assert invalid_preview.status_code == 422
    assert candle_requests == [
        ("NZD_CHF", "M15", 500),
        ("NZD_CHF", "H1", 500),
        ("NZD_CHF", "M15", 500),
        ("NZD_CHF", "H1", 500),
        ("NZD_CHF", "H4", 500),
        ("NZD_CHF", "H12", 500),
    ]
