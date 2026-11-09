import json

import pandas as pd
import pytest
from fastapi.testclient import TestClient

import freqtrade.forex.api as forex_api
from freqtrade.forex.api import create_app
from freqtrade.forex.auto_side import (
    analyze_auto_side,
    analyze_ema_pivots,
    validate_pivot_length,
    validate_pivot_timeframe,
)


def _candles(closes: list[float]) -> pd.DataFrame:
    return pd.DataFrame({
        "date": pd.date_range("2026-01-01", periods=len(closes), freq="h", tz="UTC"),
        "close": closes,
    })


def test_ema_pivot_is_reported_only_after_right_confirmation_bars() -> None:
    candles = _candles([1, 2, 3, 4, 5, 4, 3, 2, 1])

    analysis = analyze_ema_pivots(candles, "H1", length=2)
    reversed_analysis = analyze_ema_pivots(candles.iloc[::-1], "H1", length=2)

    assert analysis["latest"] is not None
    assert analysis["latest"]["side"] == "SHORT"
    assert analysis["latest"]["time"] == candles.iloc[5]["date"].isoformat()
    assert analysis["latest"]["confirmedAt"] == candles.iloc[7]["date"].isoformat()
    assert reversed_analysis["latest"] == analysis["latest"]


def test_latest_pivots_must_agree_across_timeframes() -> None:
    h1_candles = _candles([1, 2, 3, 4, 5, 4, 3, 2, 1])
    h4_candles = _candles([5, 4, 3, 2, 1, 2, 3, 4, 5])

    analysis = analyze_auto_side(h1_candles, h4_candles, h1_length=2, h4_length=2)

    assert analysis["timeframes"]["H1"]["latest"]["side"] == "SHORT"
    assert analysis["timeframes"]["H4"]["latest"]["side"] == "LONG"
    assert analysis["approvedSide"] is None


def test_selected_timeframe_approves_without_other_timeframe_confirmation() -> None:
    h1_candles = _candles([1, 2, 3, 4, 5, 4, 3, 2, 1])
    h4_candles = _candles([5, 4, 3, 2, 1, 2, 3, 4, 5])

    analysis = analyze_auto_side(
        h1_candles,
        h4_candles,
        h1_length=2,
        h4_length=2,
        selected_timeframe="H4",
    )

    assert analysis["selectedTimeframe"] == "H4"
    assert analysis["approvedSide"] == "LONG"
    assert analysis["pivots"]
    assert {pivot["timeframe"] for pivot in analysis["pivots"]} == {"H4"}
    assert analysis["permissionZones"][0]["side"] == "LONG"


def test_permission_zone_starts_when_both_timeframes_confirm() -> None:
    candles = _candles([1, 2, 3, 4, 5, 4, 3, 2, 1])

    analysis = analyze_auto_side(candles, candles, h1_length=2, h4_length=2)

    assert analysis["approvedSide"] == "SHORT"
    assert analysis["permissionZones"][0]["startTime"] == candles.iloc[7]["date"].isoformat()
    latest = analysis["timeframes"]["H1"]["latest"]
    assert latest is not None
    assert analysis["permissionZones"][0]["startTime"] != latest["time"]


def test_insufficient_completed_bars_cannot_approve_a_side() -> None:
    analysis = analyze_ema_pivots(_candles([1, 2, 3, 4, 5]), "H1", length=3)

    assert analysis["latest"] is None
    assert analysis["pivots"] == []


@pytest.mark.parametrize("value", [0, -1, 251, 2.5, "invalid", True])
def test_pivot_length_rejects_values_outside_supported_range(value: object) -> None:
    with pytest.raises(ValueError, match="integer from 1 to 250"):
        validate_pivot_length(value)


@pytest.mark.parametrize("value", ["M15", "", None])
def test_pivot_timeframe_rejects_values_outside_supported_options(value: object) -> None:
    with pytest.raises(ValueError, match="must be H1 or H4"):
        validate_pivot_timeframe(value)


def test_auto_side_refresh_reads_saved_per_timeframe_lengths(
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
                "autoSideTimeframe": "H4",
                "autoSideH1Length": 1,
                "autoSideH4Length": 250,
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

    monkeypatch.setattr(forex_api, "OandaClient", FakeOandaClient)

    with TestClient(create_app(tmp_path / "risk-api.sqlite")) as client:
        response = client.get("/api/v1/account/risk/auto-side?pair=NZD%2FCHF")
        preview = client.get(
            "/api/v1/account/risk/auto-side?pair=NZD%2FCHF&timeframe=H1&h1_length=3&h4_length=57"
        )
        invalid_preview = client.get(
            "/api/v1/account/risk/auto-side?pair=NZD%2FCHF&timeframe=H4&h1_length=2&h4_length=57"
        )
        over_limit_preview = client.get(
            "/api/v1/account/risk/auto-side?pair=NZD%2FCHF&timeframe=H4&h1_length=3&h4_length=58"
        )
        invalid_timeframe = client.get(
            "/api/v1/account/risk/auto-side?pair=NZD%2FCHF&timeframe=M15"
        )

    assert response.status_code == 200, response.text
    result = response.json()
    assert result["timeframes"]["H1"]["length"] == 1
    assert result["timeframes"]["H4"]["length"] == 250
    assert result["selectedTimeframe"] == "H4"
    assert result["approvedSide"] is None
    assert preview.status_code == 200, preview.text
    preview_result = preview.json()
    assert preview_result["timeframes"]["H1"]["length"] == 3
    assert preview_result["timeframes"]["H4"]["length"] == 57
    assert preview_result["selectedTimeframe"] == "H1"
    assert invalid_preview.status_code == 422
    assert over_limit_preview.status_code == 422
    assert invalid_timeframe.status_code == 422
    assert candle_requests == [
        ("NZD_CHF", "H4", 510),
        ("NZD_CHF", "H1", 500),
    ]
