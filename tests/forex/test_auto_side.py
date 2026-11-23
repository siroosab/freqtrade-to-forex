import json
from decimal import Decimal

import pandas as pd
import pytest
from fastapi.testclient import TestClient

import freqtrade.forex.api as forex_api
from freqtrade.forex.api import create_app
from freqtrade.forex.auto_side import (
    _calculator_trade_approved,
    analyze_volatility_side,
    optimize_auto_side_thresholds,
    resolve_auto_side_threshold_search_bounds,
    resolve_auto_side_thresholds,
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
    return pd.DataFrame({
        "date": dates,
        "high": [high] * count,
        "low": [low] * count,
        "close": [close] * count,
    })


def _trend_history(direction: int) -> tuple[pd.DataFrame, pd.DataFrame, float]:
    daily = []
    daily_price = 1.1
    for timestamp in pd.date_range("2026-01-01", periods=60, freq="D", tz="UTC"):
        next_price = daily_price + direction * 0.001
        daily.append({
            "date": timestamp,
            "open": daily_price,
            "high": max(daily_price, next_price) + 0.0005,
            "low": min(daily_price, next_price) - 0.0005,
            "close": next_price,
        })
        daily_price = next_price

    hourly = []
    hourly_price = daily_price - direction * 0.014
    for timestamp in pd.date_range(
        pd.Timestamp("2026-01-01", tz="UTC") + pd.Timedelta(days=60),
        periods=60,
        freq="h",
    ):
        next_price = hourly_price + direction * 0.0002
        hourly.append({
            "date": timestamp,
            "open": hourly_price,
            "high": max(hourly_price, next_price) + 0.0005,
            "low": min(hourly_price, next_price) - 0.0005,
            "close": next_price,
        })
        hourly_price = next_price
    return pd.DataFrame(daily), pd.DataFrame(hourly), hourly_price - direction * 0.0003


def test_insufficient_trend_history_blocks_high_positions() -> None:
    daily = _candles("2026-01-01", "D", 10, high=2, low=1, close=1.5)
    hourly = _candles("2026-01-11", "h", 8, high=2, low=1, close=1.5)

    analysis = analyze_volatility_side(daily, hourly, 1.98, 97, 56)

    assert analysis["dailyPositionPercent"] == pytest.approx(98)
    assert analysis["hourlyPositionPercent"] == pytest.approx(98)
    assert analysis["dailyTrendState"] == "NEUTRAL"
    assert analysis["hourlyTrendState"] == "NEUTRAL"
    assert analysis["approvedSide"] is None


def test_insufficient_trend_history_blocks_low_positions() -> None:
    daily = _candles("2026-01-01", "D", 10, high=22.5, low=1, close=10)
    hourly = _candles("2026-01-11", "h", 8, high=2, low=1, close=1.5)

    analysis = analyze_volatility_side(daily, hourly, 1.43, 97, 56)

    assert analysis["dailyPositionPercent"] == pytest.approx(2)
    assert analysis["hourlyPositionPercent"] == pytest.approx(43)
    assert analysis["approvedSide"] is None


@pytest.mark.parametrize(
    ("direction", "expected_state", "expected_side"),
    [(1, "UP", "LONG"), (-1, "DOWN", "SHORT")],
)
def test_matching_daily_and_hourly_trends_approve_only_their_direction(
    direction: int,
    expected_state: str,
    expected_side: str,
) -> None:
    daily, hourly, latest_price = _trend_history(direction)
    if expected_side == "LONG":
        side_thresholds = {
            "daily_long_min": 0,
            "daily_long_max": 100,
            "daily_short_min": 0,
            "daily_short_max": 0,
            "hourly_long_min": 0,
            "hourly_long_max": 100,
            "hourly_short_min": 0,
            "hourly_short_max": 0,
        }
    else:
        side_thresholds = {
            "daily_long_min": 100,
            "daily_long_max": 100,
            "daily_short_min": 0,
            "daily_short_max": 100,
            "hourly_long_min": 100,
            "hourly_long_max": 100,
            "hourly_short_min": 0,
            "hourly_short_max": 100,
        }

    analysis = analyze_volatility_side(daily, hourly, latest_price, **side_thresholds)

    assert analysis["dailyTrendState"] == expected_state
    assert analysis["hourlyTrendState"] == expected_state
    assert analysis["approvedSide"] == expected_side


def test_daily_and_hourly_trend_disagreement_blocks_entry() -> None:
    daily, hourly, latest_price = _trend_history(1)
    hourly.loc[:, "close"] = hourly["close"].iloc[::-1].to_numpy()
    hourly.loc[:, "open"] = hourly["open"].iloc[::-1].to_numpy()

    analysis = analyze_volatility_side(
        daily,
        hourly,
        latest_price,
        daily_long_min=0,
        daily_long_max=100,
        daily_short_min=0,
        daily_short_max=0,
        hourly_long_min=0,
        hourly_long_max=100,
        hourly_short_min=0,
        hourly_short_max=0,
    )

    assert analysis["dailyTrendState"] == "UP"
    assert analysis["hourlyTrendState"] != "UP"
    assert analysis["approvedSide"] is None


def test_position_cutoffs_do_not_override_missing_hourly_trend_history() -> None:
    daily = _candles("2026-01-01", "D", 10, high=2, low=1, close=1.5)
    hourly = _candles("2026-01-11", "h", 8, high=2, low=1, close=1.5)

    analysis = analyze_volatility_side(
        daily,
        hourly,
        1.8,
        daily_long_min=95,
        daily_short_max=85,
        hourly_long_min=90,
        hourly_short_max=10,
    )

    assert analysis["dailyPositionPercent"] == pytest.approx(80)
    assert analysis["hourlyPositionPercent"] == pytest.approx(80)
    assert analysis["approvedSide"] is None

    hourly.loc[:, "high"] = 20
    hourly.loc[:, "low"] = 1
    analysis = analyze_volatility_side(
        daily,
        hourly,
        1.8,
        daily_long_min=95,
        daily_short_max=85,
        hourly_long_min=90,
        hourly_short_max=10,
    )
    assert analysis["hourlyPositionPercent"] == pytest.approx(4.2, abs=0.1)
    assert analysis["hourlyTrendState"] == "NEUTRAL"
    assert analysis["approvedSide"] is None


def test_saved_legacy_cutoffs_migrate_to_complementary_independent_cutoffs() -> None:
    thresholds = resolve_auto_side_thresholds({
        "autoSideDailyThresholdPercent": 20,
        "autoSideHourlyThresholdPercent": 70,
    })

    assert thresholds == {
        "dailyLongMinPercent": 20,
        "dailyLongMaxPercent": 100,
        "dailyShortMinPercent": 0,
        "dailyShortMaxPercent": 80,
        "hourlyLongMinPercent": 70,
        "hourlyLongMaxPercent": 100,
        "hourlyShortMinPercent": 0,
        "hourlyShortMaxPercent": 30,
    }


def test_search_bounds_default_to_full_daily_and_hourly_search() -> None:
    bounds = resolve_auto_side_threshold_search_bounds({})

    assert bounds == {
        "dailyLongMin": {"minPercent": 0, "maxPercent": 100},
        "dailyLongMax": {"minPercent": 0, "maxPercent": 100},
        "dailyShortMin": {"minPercent": 0, "maxPercent": 100},
        "dailyShortMax": {"minPercent": 0, "maxPercent": 100},
        "hourlyLongMin": {"minPercent": 0, "maxPercent": 100},
        "hourlyLongMax": {"minPercent": 0, "maxPercent": 100},
        "hourlyShortMin": {"minPercent": 0, "maxPercent": 100},
        "hourlyShortMax": {"minPercent": 0, "maxPercent": 100},
    }


def test_each_side_requires_position_inside_its_minimum_and_maximum() -> None:
    daily = _candles("2026-01-01", "D", 10, high=2, low=1, close=1.5)
    hourly = _candles("2026-01-11", "h", 8, high=2, low=1, close=1.5)

    analysis = analyze_volatility_side(
        daily,
        hourly,
        1.8,
        daily_long_min=60,
        daily_long_max=90,
        daily_short_min=10,
        daily_short_max=30,
        hourly_long_min=50,
        hourly_long_max=95,
        hourly_short_min=5,
        hourly_short_max=40,
    )

    assert analysis["dailyPositionPercent"] == pytest.approx(80)
    assert analysis["hourlyPositionPercent"] == pytest.approx(80)
    assert analysis["dailyTrendState"] == "NEUTRAL"
    assert analysis["hourlyTrendState"] == "NEUTRAL"
    assert analysis["approvedSide"] is None
    assert analysis["dailyLongMinPercent"] == 60
    assert analysis["dailyLongMaxPercent"] == 90
    assert analysis["dailyShortMinPercent"] == 10
    assert analysis["dailyShortMaxPercent"] == 30


def test_same_side_ranges_allow_an_empty_interval_to_disable_a_direction() -> None:
    thresholds = resolve_auto_side_thresholds({
        "autoSideDailyLongMinPercent": 100,
        "autoSideDailyLongMaxPercent": 100,
        "autoSideHourlyLongMinPercent": 100,
        "autoSideHourlyLongMaxPercent": 100,
    })

    assert thresholds["dailyLongMinPercent"] == thresholds["dailyLongMaxPercent"] == 100
    assert thresholds["hourlyLongMinPercent"] == thresholds["hourlyLongMaxPercent"] == 100


def test_same_side_minimum_above_maximum_is_rejected() -> None:
    with pytest.raises(ValueError, match="Daily LONG minimum must not exceed its maximum"):
        resolve_auto_side_thresholds({
            "autoSideDailyLongMinPercent": 61,
            "autoSideDailyLongMaxPercent": 60,
        })


def test_search_bounds_reject_reversed_minimum_and_maximum() -> None:
    with pytest.raises(ValueError, match="search minimum must not exceed its maximum"):
        resolve_auto_side_threshold_search_bounds({
            "autoSideDailyLongMinRangeMinPercent": 91,
            "autoSideDailyLongMinRangeMaxPercent": 90,
        })


def test_daily_short_position_must_be_below_the_complementary_threshold() -> None:
    daily = _candles("2026-01-01", "D", 10, high=2, low=1, close=1.5)
    hourly = _candles("2026-01-11", "h", 8, high=20, low=1, close=10)

    analysis = analyze_volatility_side(daily, hourly, 1.95, 10, 90)

    assert analysis["dailyPositionPercent"] == pytest.approx(95)
    assert analysis["hourlyPositionPercent"] == pytest.approx(5)
    assert analysis["approvedSide"] is None


def test_daily_short_complement_boundary_is_exclusive() -> None:
    daily = _candles("2026-01-01", "D", 10, high=26, low=1, close=10)
    hourly = _candles("2026-01-11", "h", 8, high=2.875, low=1, close=1.5)

    analysis = analyze_volatility_side(daily, hourly, 1.75, 97, 56)

    assert analysis["dailyPositionPercent"] == pytest.approx(3)
    assert analysis["hourlyPositionPercent"] == pytest.approx(40)
    assert analysis["approvedSide"] is None


def test_overlapping_long_and_short_conditions_do_not_approve_two_sides() -> None:
    daily = _candles("2026-01-01", "D", 10, high=2, low=1, close=1.5)
    hourly = _candles("2026-01-11", "h", 8, high=2, low=1, close=1.5)

    analysis = analyze_volatility_side(daily, hourly, 1.5, 30, 30)

    assert analysis["dailyPositionPercent"] == pytest.approx(50)
    assert analysis["hourlyPositionPercent"] == pytest.approx(50)
    assert analysis["dailyIsNeutral"] is True
    assert analysis["hourlyIsNeutral"] is True
    assert analysis["approvedSide"] is None


def test_daily_overlap_blocks_calculator_even_when_hourly_only_allows_long() -> None:
    assert not _calculator_trade_approved("LONG", 50, 90, 30, 70)
    assert _calculator_trade_approved("LONG", 80, 90, 30, 70)
    assert _calculator_trade_approved("SHORT", 20, 10, 30, 70)


def test_missing_trend_history_marks_daily_and_hourly_neutral() -> None:
    daily = _candles("2026-01-01", "D", 10, high=2, low=1, close=1.5)
    hourly = _candles("2026-01-11", "h", 8, high=1.51, low=1.4, close=1.5)

    analysis = analyze_volatility_side(daily, hourly, 1.5, 30, 70)

    assert analysis["dailyPositionPercent"] == pytest.approx(50)
    assert analysis["dailyIsNeutral"] is True
    assert analysis["hourlyPositionPercent"] == pytest.approx(90.9, abs=0.1)
    assert analysis["approvedSide"] is None
    assert analysis["dailyPermissionZones"] == []
    assert [zone["side"] for zone in analysis["dailyNeutralZones"]] == ["NEUTRAL"]
    assert analysis["hourlyIsNeutral"] is True
    assert analysis["hourlyPermissionZones"] == []


def test_missing_history_does_not_allow_position_only_chart_zones() -> None:
    daily = _candles("2026-01-01", "D", 10, high=2, low=1, close=1.5)
    hourly = _candles("2026-01-11", "h", 8, high=2, low=1, close=1.5)

    analysis = analyze_volatility_side(daily, hourly, 1.5, 80, 30)

    assert analysis["dailyPermissionZones"] == []
    assert [zone["side"] for zone in analysis["dailyNeutralZones"]] == ["NEUTRAL"]
    assert analysis["dailyIsNeutral"] is True
    assert analysis["hourlyIsNeutral"] is True
    assert analysis["hourlyPermissionZones"] == []


def test_threshold_boundaries_do_not_approve_either_direction() -> None:
    daily = _candles("2026-01-01", "D", 10, high=3, low=1, close=2)
    hourly = _candles("2026-01-11", "h", 8, high=3, low=1, close=2)

    analysis = analyze_volatility_side(daily, hourly, 2, 50, 50)

    assert analysis["dailyPositionPercent"] == pytest.approx(50)
    assert analysis["hourlyPositionPercent"] == pytest.approx(50)
    assert analysis["approvedSide"] is None


def test_unavailable_ranges_do_not_approve_a_side() -> None:
    analysis = analyze_volatility_side(
        pd.DataFrame(columns=["date", "high", "low", "close"]),
        pd.DataFrame(columns=["date", "high", "low", "close"]),
        1.1,
    )

    assert analysis["approvedSide"] is None
    assert analysis["dailyPositionPercent"] is None
    assert analysis["hourlyPositionPercent"] is None
    assert analysis["permissionZones"] == []


def test_default_thresholds_are_daily_zero_and_hourly_one_hundred() -> None:
    daily = _candles("2026-01-01", "D", 10, high=2, low=1, close=1.5)
    hourly = _candles("2026-01-11", "h", 8, high=2, low=1, close=1.5)

    analysis = analyze_volatility_side(daily, hourly, 1.5)

    assert analysis["dailyThresholdPercent"] == 0
    assert analysis["hourlyThresholdPercent"] == 100
    assert analysis["approvedSide"] is None


def test_fallback_threshold_calculator_uses_historical_winning_and_losing_signals() -> None:
    daily = _candles("2026-01-01", "D", 10, high=2, low=1, close=1.5)
    hourly = _candles("2026-01-01", "h", 300, high=2, low=1, close=1.5)
    signals = []
    start = pd.Timestamp("2026-01-08T00:00:00Z")
    for index in range(8):
        winning = index % 2 == 0
        entry = 1.8 if winning else 1.2
        exit_price = 1.9 if winning else 1.1
        entry_time = (start + pd.Timedelta(hours=index * 2)).isoformat()
        exit_time = (start + pd.Timedelta(hours=index * 2 + 1)).isoformat()
        signals.extend(
            [
                {
                    "signalTime": entry_time,
                    "signalType": "entry_long",
                    "price": entry,
                },
                {
                    "signalTime": (
                        start + pd.Timedelta(hours=index * 2 + 0.5)
                    ).isoformat(),
                    "signalType": "entry_long",
                    "price": entry,
                    "repeat": True,
                },
                {
                    "signalTime": exit_time,
                    "signalType": "exit_long",
                    "price": exit_price,
                },
            ]
        )

    thresholds = optimize_auto_side_thresholds(signals, daily, hourly)

    assert thresholds in {(0, 20), (20, 0)}


def test_chart_permission_zones_follow_volatility_approval_times() -> None:
    daily, hourly, latest_price = _trend_history(1)
    analysis = analyze_volatility_side(
        daily,
        hourly,
        latest_price,
        daily_long_min=0,
        daily_long_max=100,
        daily_short_min=0,
        daily_short_max=0,
        hourly_long_min=0,
        hourly_long_max=100,
        hourly_short_min=0,
        hourly_short_max=0,
    )

    assert analysis["permissionZones"][-1]["side"] == "LONG"
    first_approved = next(
        position for position in analysis["positionHistory"]
        if position["dailyTrendState"] == "UP"
        and position["hourlyTrendState"] == "UP"
        and 0 < position["dailyPositionPercent"] < 100
        and 0 < position["hourlyPositionPercent"] < 100
    )
    assert analysis["permissionZones"][-1]["startTime"] == first_approved["time"]
    assert pd.Timestamp(analysis["permissionZones"][-1]["endTime"]) > pd.Timestamp(
        analysis["permissionZones"][-1]["startTime"]
    )


def test_daily_and_hourly_conditions_have_independent_chart_zones() -> None:
    daily, hourly, latest_price = _trend_history(1)
    daily_only = analyze_volatility_side(
        daily,
        hourly,
        latest_price,
        daily_long_min=0,
        daily_long_max=100,
        daily_short_min=0,
        daily_short_max=0,
        hourly_long_min=100,
        hourly_long_max=100,
        hourly_short_min=0,
        hourly_short_max=0,
    )
    hourly_only = analyze_volatility_side(
        daily,
        hourly,
        latest_price,
        daily_long_min=100,
        daily_long_max=100,
        daily_short_min=0,
        daily_short_max=0,
        hourly_long_min=0,
        hourly_long_max=100,
        hourly_short_min=0,
        hourly_short_max=0,
    )

    assert [zone["side"] for zone in daily_only["dailyPermissionZones"]] == ["LONG"]
    assert daily_only["hourlyPermissionZones"] == []
    assert daily_only["permissionZones"] == []
    assert hourly_only["dailyPermissionZones"] == []
    assert [zone["side"] for zone in hourly_only["hourlyPermissionZones"]] == ["LONG"]
    assert hourly_only["permissionZones"] == []


def test_position_history_contains_values_for_each_hourly_candle() -> None:
    daily = _candles("2026-01-01", "D", 14, high=2, low=1, close=1.5)
    hourly = _candles("2026-01-15", "h", 8, high=2, low=1, close=1.5)
    hourly["close"] = [1.2, 1.8, 1.2, 1.8, 1.2, 1.8, 1.2, 1.8]

    analysis = analyze_volatility_side(daily, hourly, 1.5, 10, 90)
    history = analysis["positionHistory"]

    assert len(history) == len(hourly)
    assert history[0] == {
        "time": (hourly.iloc[0]["date"] + pd.Timedelta(hours=1)).isoformat(),
        "dailyPositionPercent": pytest.approx(20),
        "hourlyPositionPercent": None,
        "dailyTrendState": "NEUTRAL",
        "dailyTrendScore": None,
        "hourlyTrendState": "NEUTRAL",
        "hourlyTrendScore": None,
    }
    assert history[3]["dailyPositionPercent"] == pytest.approx(80)
    assert history[3]["hourlyPositionPercent"] == pytest.approx(80)
    assert history[4]["dailyPositionPercent"] == pytest.approx(20)
    assert history[4]["hourlyPositionPercent"] == pytest.approx(20)
    assert history[-1]["dailyPositionPercent"] == pytest.approx(50)
    assert history[-1]["hourlyPositionPercent"] == pytest.approx(50)


@pytest.mark.parametrize("value", [-0.1, 100.1, float("nan"), "invalid", True])
def test_volatility_threshold_rejects_out_of_range_values(value: object) -> None:
    with pytest.raises(ValueError, match="number from 0 to 100"):
        validate_volatility_threshold(value, "Daily threshold")


def test_auto_side_preview_uses_saved_thresholds_and_live_quote(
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
        json.dumps({
            "NZD/CHF": {
                "pair": "NZD/CHF",
                "side": "AUTO",
                "autoSideDailyThresholdPercent": 12,
                "autoSideHourlyThresholdPercent": 88,
                "autoSideTimeframe": "H4",
                "autoSideH1Length": 21,
                "autoSideH4Length": 34,
            },
        }),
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

        async def get_open_trades(self):
            return []

        async def get_pending_orders(self):
            return []

        async def get_prices(self, instruments: tuple[str, ...]):
            assert instruments == ("NZD_CHF",)
            return [OandaPrice(
                instrument="NZD_CHF",
                time="2026-01-01T00:00:00Z",
                bid=Decimal("1.1"),
                ask=Decimal("1.1002"),
            )]

    monkeypatch.setattr(forex_api, "OandaClient", FakeOandaClient)

    with TestClient(create_app(tmp_path / "risk-api.sqlite")) as client:
        response = client.get("/api/v1/account/risk/auto-side?pair=NZD%2FCHF")
        preview = client.get(
            "/api/v1/account/risk/auto-side?pair=NZD%2FCHF"
            "&daily_threshold_percent=15&hourly_threshold_percent=85"
        )
        independent_preview = client.get(
            "/api/v1/account/risk/auto-side?pair=NZD%2FCHF"
            "&daily_long_min_percent=60&daily_long_max_percent=90"
            "&daily_short_min_percent=10&daily_short_max_percent=30"
            "&hourly_long_min_percent=50&hourly_long_max_percent=95"
            "&hourly_short_min_percent=5&hourly_short_max_percent=40"
        )
        invalid_interval_preview = client.get(
            "/api/v1/account/risk/auto-side?pair=NZD%2FCHF"
            "&daily_long_min_percent=91&daily_long_max_percent=90"
        )
        invalid_preview = client.get(
            "/api/v1/account/risk/auto-side?pair=NZD%2FCHF&daily_threshold_percent=101"
        )

    assert response.status_code == 200, response.text
    result = response.json()
    assert result["dailyThresholdPercent"] == 12
    assert result["hourlyThresholdPercent"] == 88
    assert result["approvedSide"] is None
    assert result["dailyTrendState"] == "NEUTRAL"
    assert result["hourlyTrendState"] == "NEUTRAL"
    assert result["dailyIsNeutral"] is True
    assert result["hourlyIsNeutral"] is True
    assert isinstance(result["dailyPermissionZones"], list)
    assert isinstance(result["dailyNeutralZones"], list)
    assert isinstance(result["hourlyPermissionZones"], list)
    assert "autoSideTimeframe" not in result
    assert "autoSideH1Length" not in result
    assert preview.status_code == 200, preview.text
    assert preview.json()["dailyThresholdPercent"] == 15
    assert preview.json()["hourlyThresholdPercent"] == 85
    assert independent_preview.status_code == 200, independent_preview.text
    assert independent_preview.json()["dailyLongMinPercent"] == 60
    assert independent_preview.json()["dailyLongMaxPercent"] == 90
    assert independent_preview.json()["dailyShortMinPercent"] == 10
    assert independent_preview.json()["dailyShortMaxPercent"] == 30
    assert independent_preview.json()["hourlyLongMinPercent"] == 50
    assert independent_preview.json()["hourlyLongMaxPercent"] == 95
    assert independent_preview.json()["hourlyShortMinPercent"] == 5
    assert independent_preview.json()["hourlyShortMaxPercent"] == 40
    assert invalid_preview.status_code == 422
    assert invalid_interval_preview.status_code == 422
    assert candle_requests == [
        ("NZD_CHF", "D", 30),
        ("NZD_CHF", "H1", 500),
        ("NZD_CHF", "D", 30),
        ("NZD_CHF", "H1", 500),
        ("NZD_CHF", "D", 30),
        ("NZD_CHF", "H1", 500),
    ]
