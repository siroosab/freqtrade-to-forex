import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from freqtrade.forex.api import create_app
from freqtrade.forex.models import OandaCandle, OandaInstrument
from freqtrade.forex.risk_preview import (
    calculate_daily_ema_band,
    calculate_risk_stop_preview,
)


def _candles(count: int = 30, base: str = "100") -> list[OandaCandle]:
    price = Decimal(base)
    start = datetime(2026, 1, 1, tzinfo=UTC)
    return [
        OandaCandle(
            time=(start + timedelta(days=index)).isoformat(),
            complete=True,
            open=price,
            high=price + Decimal("0.5"),
            low=price - Decimal("0.5"),
            close=price,
            volume=100,
        )
        for index in range(count)
    ]


def _instrument(
    name: str,
    pip_location: int,
    precision: int,
    maximum_order_units: Decimal | None = None,
) -> OandaInstrument:
    return OandaInstrument(
        name=name,
        display_name=name.replace("_", "/"),
        pip_location=pip_location,
        display_precision=precision,
        trade_units_precision=0,
        minimum_trade_size=Decimal(1),
        quote_currency=name.split("_")[1],
        maximum_order_units=maximum_order_units,
    )


@pytest.mark.parametrize(
    ("side", "entry", "expected_stop", "expected_emergency"),
    [
        ("BUY", Decimal("100.1"), Decimal("98.098"), Decimal("94.094")),
        ("SELL", Decimal("99.9"), Decimal("101.898"), Decimal("105.894")),
    ],
)
def test_percent_stop_preview_uses_entry_percentage_and_three_x_emergency_stop(
    side,
    entry,
    expected_stop,
    expected_emergency,
):
    preview = calculate_risk_stop_preview(
        candles=_candles(),
        instrument=_instrument("EUR_USD", -4, 3),
        side=side,
        bid=Decimal("99.9"),
        ask=Decimal("100.1"),
        account_nav=Decimal(10000),
        risk_fraction=Decimal("0.01"),
        quote_to_account_rate=Decimal(1),
        stop_percent=Decimal(2),
    )

    assert preview.pip_size == Decimal("0.0001")
    assert preview.stop_percent == Decimal(2)
    assert preview.emergency_stop_price == expected_emergency
    assert preview.stop_price == expected_stop
    assert (
        preview.pip_distance
        == abs(entry - expected_stop) / Decimal("0.0001")
    )
    assert preview.emergency_pip_distance == (
        abs(entry - expected_emergency) / Decimal("0.0001")
    )
    assert preview.units > 0
    assert preview.estimated_risk <= preview.risk_budget


def test_daily_stop_preview_ignores_incomplete_candles_and_requires_warmup():
    candles = _candles(14)
    candles.append(
        OandaCandle(
            time="2026-01-15T00:00:00+00:00",
            complete=False,
            open=Decimal(100),
            high=Decimal("100.5"),
            low=Decimal("99.5"),
            close=Decimal(100),
            volume=100,
        )
    )

    with pytest.raises(ValueError, match="15 completed daily candles"):
        calculate_risk_stop_preview(
            candles=candles,
            instrument=_instrument("HKD_JPY", -2, 3),
            side="BUY",
            bid=Decimal("99.9"),
            ask=Decimal("100.1"),
            account_nav=Decimal(10000),
            risk_fraction=Decimal("0.01"),
            quote_to_account_rate=Decimal(1),
            stop_percent=Decimal(2),
        )


def test_risk_stop_preview_endpoint_uses_oanda_loss_conversion_and_is_read_only(
    tmp_path,
    monkeypatch,
):
    class FakeClient:
        def __init__(self, *_args, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def get_instruments(self, instruments):
            assert instruments == ("HKD_JPY",)
            return [_instrument("HKD_JPY", -2, 3, Decimal(10000))]

        async def get_pricing(self, instruments, *, include_home_conversions=False):
            assert instruments == ("HKD_JPY",)
            assert include_home_conversions is True
            return SimpleNamespace(
                prices=(
                    SimpleNamespace(
                        bid=Decimal("20.53894"),
                        ask=Decimal("20.53904"),
                        spread=Decimal("0.00010"),
                    ),
                ),
                home_conversions={"JPY": SimpleNamespace(account_loss=Decimal("0.005"))},
            )

        async def get_account_summary(self):
            return SimpleNamespace(nav=Decimal(10000), currency="GBP")

        async def get_candles(self, instrument, granularity, *, count):
            assert instrument == "HKD_JPY"
            assert granularity == "D"
            assert count == 31
            return _candles(base="20.5")

    settings = SimpleNamespace(
        token="token",
        account_id="account",
        environment=SimpleNamespace(value="practice"),
        risk_fraction="0.01",
    )
    monkeypatch.setattr("freqtrade.forex.api.OandaClient", FakeClient)
    monkeypatch.setattr(
        "freqtrade.forex.api.OandaSettings.from_environment",
        lambda: settings,
    )

    with TestClient(create_app(tmp_path / "risk-preview.sqlite")) as client:
        response = client.get(
            "/api/v1/account/risk/stop-preview",
            params={"pair": "HKD/JPY", "side": "SELL"},
        )

    assert response.status_code == 200, response.text
    result = response.json()
    assert result["pair"] == "HKD/JPY"
    assert result["side"] == "SELL"
    assert result["pipSize"] == "0.01"
    assert result["pipLocation"] == -2
    assert result["stopPercent"] == "2"
    assert Decimal(result["emaRangePercent"]) > 0
    assert Decimal(result["emaHigh5Daily"]) > Decimal(result["emaLow5Daily"])
    assert Decimal(result["emergencyStopPrice"]) > Decimal(result["stopPrice"])
    assert result["accountCurrency"] == "GBP"
    assert result["quoteToAccountLossRate"] == "0.005"
    assert result["riskBudget"] == "100.00"
    assert result["completedDailyCandles"] == 30
    assert Decimal(result["stopPrice"]) > Decimal(result["entryPrice"])
    assert Decimal(result["emergencyStopDistancePips"]) >= (
        Decimal(result["stopDistancePips"]) * Decimal("2.99")
    )
    assert 0 < int(result["units"]) <= 10000
    assert Decimal(result["estimatedRisk"]) <= Decimal(result["riskBudget"])


def test_global_signal_ema_band_endpoint_uses_completed_execution_candles(
    tmp_path,
    monkeypatch,
):
    class FakeClient:
        def __init__(self, *_args, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def get_open_trades(self):
            return []

        async def get_candles(self, instrument, granularity, *, count):
            assert instrument == "EUR_USD"
            assert granularity == "D"
            if count == 30:
                return _candles(8)
            assert count == 67
            return _candles(8)

    settings = SimpleNamespace(
        token="token",
        account_id="account",
        environment=SimpleNamespace(value="practice"),
    )
    monkeypatch.setattr("freqtrade.forex.api.OandaClient", FakeClient)
    monkeypatch.setattr(
        "freqtrade.forex.api.OandaSettings.from_environment",
        lambda: settings,
    )

    with TestClient(create_app(tmp_path / "global-signal-band.sqlite")) as client:
        response = client.get(
            "/api/v1/markets/global-signal-ema-band",
            params={"pair": "EUR/USD", "timeframe": "D", "count": 30},
        )

    assert response.status_code == 200, response.text
    result = response.json()
    assert result["pair"] == "EUR/USD"
    assert result["timeframe"] == "D"
    assert len(result["points"]) == 8
    assert result["points"][0]["emaHigh"] is None
    assert Decimal(result["points"][-1]["emaHigh"]) == Decimal("100.5")
    assert Decimal(result["points"][-1]["emaLow"]) == Decimal("99.5")
    assert Decimal(result["points"][-1]["emaClose"]) == Decimal("100")


def test_automatic_ema_mode_overrides_manual_stop_for_new_market_order(
    tmp_path,
    monkeypatch,
):
    submitted_orders = []
    portfolio_config_path = tmp_path / "portfolio-risk.json"
    portfolio_config_path.write_text(
        json.dumps(
            {
                "globalStopLossMode": "automatic_ema",
                "globalStopLossEnabled": True,
                "highRiskFilterEnabled": False,
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("OANDA_PORTFOLIO_RISK_CONFIG_PATH", str(portfolio_config_path))
    monkeypatch.setenv("OANDA_TOKEN", "test-token")
    monkeypatch.setenv("OANDA_ACCOUNT_ID", "test-account")
    monkeypatch.setenv("OANDA_ENVIRONMENT", "practice")
    monkeypatch.setenv("OANDA_EXECUTION_MODE", "practice")
    monkeypatch.setenv("OANDA_INSTRUMENTS", "HKD_JPY")

    class FakeClient:
        def __init__(self, *_args, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def get_instruments(self, instruments):
            assert instruments == ("HKD_JPY",)
            return [_instrument("HKD_JPY", -2, 3)]

        async def get_prices(self, instruments):
            assert instruments == ("HKD_JPY",)
            return [
                SimpleNamespace(
                    bid=Decimal("20.53894"),
                    ask=Decimal("20.53904"),
                    spread=Decimal("0.00010"),
                    tradeable=True,
                )
            ]

        async def get_candles(self, instrument, granularity, *, count):
            assert instrument == "HKD_JPY"
            assert granularity == "D"
            assert count == 31
            return _candles(base="20.5")

        async def get_open_trades(self):
            return []

        async def create_market_order(self, *_args, **kwargs):
            submitted_orders.append(kwargs)
            return SimpleNamespace(
                order_id="order-1",
                transaction_id="transaction-1",
                fill_price=None,
                units=Decimal("1000"),
                cancel_reason=None,
                trade_id=None,
            )

    monkeypatch.setattr("freqtrade.forex.api.OandaClient", FakeClient)
    with TestClient(create_app(tmp_path / "daily-mode.sqlite")) as client:
        login = client.post(
            "/api/v1/auth/login",
            json={
                "username": "operator",
                "password": "test-operator-password",
            },
        )
        assert login.status_code == 200, login.text
        response = client.post(
            "/api/v1/orders/market",
            json={
                "symbol": "HKD/JPY",
                "side": "BUY",
                "units": 1000,
                "stopLoss": "19.000",
                "clientOrderId": "manual-ui-daily-stop",
            },
            headers={
                "X-Session-Token": login.json()["sessionToken"],
                "X-User-Role": "operator",
                "X-CSRF-Token": login.json()["csrfToken"],
            },
        )

    assert response.status_code == 200, response.text
    assert submitted_orders[0]["stop_loss_price"] == "17.457"
