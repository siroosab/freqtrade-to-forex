import json
from decimal import Decimal
from threading import Event
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from freqtrade.forex.api import create_app
from freqtrade.forex.email_notifications import EMAIL_EVENT_TYPES
from freqtrade.forex.models import (
    OandaHomeConversion,
    OandaInstrument,
    OandaPrice,
)
from freqtrade.forex.portfolio_risk_filter import (
    CandidateStopRisk,
    RiskFilterUnavailable,
    assess_aggregate_stop_risk,
    calculate_live_aggregate_stop_risk,
)


def _instrument(name: str, quote_currency: str) -> OandaInstrument:
    return OandaInstrument(
        name=name,
        display_name=name.replace("_", "/"),
        pip_location=-2 if quote_currency == "JPY" else -4,
        display_precision=3 if quote_currency == "JPY" else 5,
        trade_units_precision=0,
        minimum_trade_size=Decimal(1),
        quote_currency=quote_currency,
    )


def _price(name: str, bid: str, ask: str) -> OandaPrice:
    return OandaPrice(
        instrument=name,
        time="2026-02-12T16:00:00Z",
        bid=Decimal(bid),
        ask=Decimal(ask),
    )


def _candidate(risk_amount: str) -> CandidateStopRisk:
    return CandidateStopRisk(
        instrument="EUR_USD",
        side="BUY",
        units=1,
        entry_price=Decimal("100"),
        stop_price=Decimal("100") - Decimal(risk_amount),
    )


def _assess(candidate: CandidateStopRisk):
    return assess_aggregate_stop_risk(
        open_trades=(),
        pending_orders=(),
        instruments={"EUR_USD": _instrument("EUR_USD", "USD")},
        prices={},
        home_conversions={},
        account_nav=Decimal(1000),
        account_currency="USD",
        max_risk_percent=Decimal(5),
        candidate=candidate,
    )


@pytest.mark.parametrize(
    ("risk_amount", "level", "blocked"),
    [
        ("35", "yellow", False),
        ("50", "orange", False),
        ("50.5", "red", True),
    ],
)
def test_aggregate_stop_risk_uses_selected_yellow_orange_red_thresholds(
    risk_amount,
    level,
    blocked,
):
    result = _assess(_candidate(risk_amount))

    assert result.risk_amount == Decimal(risk_amount)
    assert result.limit_amount == Decimal(50)
    assert result.level == level
    assert result.blocked is blocked


def test_aggregate_stop_risk_adds_open_trade_and_pending_order_risk():
    instrument = _instrument("EUR_USD", "USD")
    result = assess_aggregate_stop_risk(
        open_trades=[
            {
                "instrument": "EUR_USD",
                "currentUnits": "1000",
                "stopLossOrder": {"price": "1.09"},
            }
        ],
        pending_orders=[
            {
                "id": "limit-1",
                "type": "LIMIT",
                "instrument": "EUR_USD",
                "units": "1000",
                "price": "1.10",
                "stopLossOnFill": {"price": "1.08"},
            }
        ],
        instruments={"EUR_USD": instrument},
        prices={"EUR_USD": _price("EUR_USD", "1.10", "1.1002")},
        home_conversions={},
        account_nav=Decimal(10000),
        account_currency="USD",
        max_risk_percent=Decimal(5),
    )

    assert result.risk_amount == Decimal("30")
    assert result.unprotected_positions == 0
    assert result.level == "yellow"
    assert result.blocked is False


def test_aggregate_stop_risk_uses_account_loss_conversion_for_yen_pair():
    result = assess_aggregate_stop_risk(
        open_trades=[
            {
                "instrument": "HKD_JPY",
                "currentUnits": "1000",
                "stopLossOrder": {"price": "20.49"},
            }
        ],
        pending_orders=(),
        instruments={"HKD_JPY": _instrument("HKD_JPY", "JPY")},
        prices={"HKD_JPY": _price("HKD_JPY", "20.50", "20.51")},
        home_conversions={
            "JPY": OandaHomeConversion(
                currency="JPY",
                account_gain=Decimal("0.0061"),
                account_loss=Decimal("0.006"),
                position_value=Decimal("0.006"),
            )
        },
        account_nav=Decimal(1000),
        account_currency="USD",
        max_risk_percent=Decimal(5),
    )

    assert result.risk_amount == Decimal("0.06000")


def test_aggregate_stop_risk_fails_closed_for_unprotected_positions():
    result = assess_aggregate_stop_risk(
        open_trades=[{"instrument": "EUR_USD", "currentUnits": "1000"}],
        pending_orders=(),
        instruments={"EUR_USD": _instrument("EUR_USD", "USD")},
        prices={"EUR_USD": _price("EUR_USD", "1.10", "1.1002")},
        home_conversions={},
        account_nav=Decimal(10000),
        account_currency="USD",
        max_risk_percent=Decimal(5),
    )

    assert result.level == "red"
    assert result.blocked is True
    assert result.risk_amount is None
    assert result.unprotected_positions == 1


def test_aggregate_stop_risk_rejects_missing_conversion_data():
    with pytest.raises(RiskFilterUnavailable, match="conversion is unavailable"):
        assess_aggregate_stop_risk(
            open_trades=[
                {
                    "instrument": "HKD_JPY",
                    "currentUnits": "1000",
                    "stopLossOrder": {"price": "20.49"},
                }
            ],
            pending_orders=(),
            instruments={"HKD_JPY": _instrument("HKD_JPY", "JPY")},
            prices={"HKD_JPY": _price("HKD_JPY", "20.50", "20.51")},
            home_conversions={},
            account_nav=Decimal(1000),
            account_currency="USD",
            max_risk_percent=Decimal(5),
        )


@pytest.mark.asyncio
async def test_live_risk_filter_rejects_malformed_order_when_excluding_pending_order():
    class FakeClient:
        async def get_open_trades(self):
            return []

        async def get_pending_orders(self):
            return [None]

    with pytest.raises(RiskFilterUnavailable, match="invalid pending order"):
        await calculate_live_aggregate_stop_risk(
            FakeClient(),
            account_nav=Decimal(1000),
            account_currency="USD",
            max_risk_percent=Decimal(5),
            candidate=CandidateStopRisk(
                instrument="EUR_USD",
                side="BUY",
                units=1,
                entry_price=Decimal("1.1"),
                stop_price=Decimal("1.0"),
                exclude_pending_order_id="current-order",
            ),
        )


def test_manual_order_over_aggregate_limit_is_rejected_and_emailed(
    tmp_path,
    monkeypatch,
):
    sent_email = Event()
    captured_subjects: list[str] = []
    instrument_name = "EUR_USD"
    quote = _price(instrument_name, "1.0998", "1.1000")

    class FakeOandaClient:
        def __init__(self, *_args, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def get_account_summary(self):
            return SimpleNamespace(nav=Decimal(1000), currency="USD")

        async def get_open_trades(self):
            return []

        async def get_pending_orders(self):
            return []

        async def get_instruments(self, instruments):
            return [_instrument(instrument_name, "USD")]

        async def get_prices(self, instruments):
            return [quote]

        async def get_pricing(self, instruments, *, include_home_conversions=False):
            assert include_home_conversions is True
            return SimpleNamespace(prices=(quote,), home_conversions={})

        async def create_market_order(self, *_args, **_kwargs):
            pytest.fail("A rejected order must not reach OANDA")

    monkeypatch.setattr("freqtrade.forex.api.OandaClient", FakeOandaClient)
    monkeypatch.setattr(
        "freqtrade.forex.api.OandaSettings.from_environment",
        lambda: SimpleNamespace(
            token="token",
            account_id="account",
            environment=SimpleNamespace(value="practice"),
            execution_mode="practice",
        ),
    )
    monkeypatch.setattr(
        "freqtrade.forex.api.send_gmail_email",
        lambda _username, _password, _recipient, subject, _body: (
            captured_subjects.append(subject),
            sent_email.set(),
        ),
    )
    monkeypatch.setenv(
        "FOREX_API_USERS_JSON",
        json.dumps({"operator": {"password": "test-operator-password", "role": "operator"}}),
    )
    monkeypatch.setenv("OANDA_TOKEN", "token")
    monkeypatch.setenv("OANDA_ACCOUNT_ID", "account")
    monkeypatch.setenv("OANDA_ENVIRONMENT", "practice")
    email_path = tmp_path / "email-notifications.json"
    email_path.write_text(
        json.dumps(
            {
                "enabled": True,
                "recipientEmail": "trader@example.com",
                "smtpUsername": "bot@gmail.com",
                "smtpAppPassword": "abcdefghijklmnop",
                "events": {
                    event_type: event_type == "risk_filter_rejected"
                    for event_type in EMAIL_EVENT_TYPES
                },
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("EMAIL_NOTIFICATION_SETTINGS_PATH", str(email_path))
    monkeypatch.setenv(
        "OANDA_PORTFOLIO_RISK_CONFIG_PATH",
        str(tmp_path / "portfolio-risk.json"),
    )

    with TestClient(create_app(tmp_path / "risk-filter.sqlite")) as client:
        login = client.post(
            "/api/v1/auth/login",
            json={
                "username": "operator",
                "password": "test-operator-password",
            },
        )
        assert login.status_code == 200, login.text
        headers = {
            "X-User-Role": "operator",
            "X-CSRF-Token": login.json()["csrfToken"],
            "X-Session-Token": login.json()["sessionToken"],
        }
        invalid_config_response = client.post(
            "/api/v1/account/risk/portfolio/config",
            json={"globalStopLossMode": []},
            headers=headers,
        )
        assert invalid_config_response.status_code == 400
        response = client.post(
            "/api/v1/account/risk/portfolio/config",
            json={
                "globalStopLossMode": "fixed_percent",
                "globalStopLossPercent": "2",
                "maxAggregateStopRiskPercent": "5",
                "highRiskFilterEnabled": True,
            },
            headers=headers,
        )
        assert response.status_code == 200, response.text
        order_response = client.post(
            "/api/v1/orders/market",
            json={
                "symbol": "EUR/USD",
                "side": "BUY",
                "units": 50000,
                "clientOrderId": "manual-ui-risk-filter-test",
            },
            headers=headers,
        )
        assert sent_email.wait(timeout=5)

    assert order_response.status_code == 403
    assert "exceeds" in order_response.json()["detail"]
    assert captured_subjects == ["FX Control · High-risk order rejected"]


def test_aggregate_stop_risk_status_requires_authenticated_session(
    tmp_path,
    monkeypatch,
):
    class FakeOandaClient:
        def __init__(self, *_args, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def get_account_summary(self):
            return SimpleNamespace(nav=Decimal(1000), currency="USD")

        async def get_open_trades(self):
            return []

        async def get_pending_orders(self):
            return []

    monkeypatch.setattr("freqtrade.forex.api.OandaClient", FakeOandaClient)
    monkeypatch.setattr(
        "freqtrade.forex.api.OandaSettings.from_environment",
        lambda: SimpleNamespace(
            token="token",
            account_id="account",
            environment=SimpleNamespace(value="practice"),
        ),
    )
    monkeypatch.setenv(
        "FOREX_API_USERS_JSON",
        json.dumps({"operator": {"password": "test-operator-password", "role": "operator"}}),
    )
    monkeypatch.setenv(
        "OANDA_PORTFOLIO_RISK_CONFIG_PATH",
        str(tmp_path / "portfolio-risk.json"),
    )

    with TestClient(create_app(tmp_path / "risk-status.sqlite")) as client:
        unauthorized = client.get("/api/v1/account/risk/aggregate-stop-risk")
        login = client.post(
            "/api/v1/auth/login",
            json={
                "username": "operator",
                "password": "test-operator-password",
            },
        )
        assert login.status_code == 200, login.text
        response = client.get(
            "/api/v1/account/risk/aggregate-stop-risk",
            headers={
                "X-Session-Token": login.json()["sessionToken"],
                "X-User-Role": "operator",
            },
        )

    assert unauthorized.status_code == 401
    assert response.status_code == 200, response.text
    assert response.json()["riskAmount"] == "0"
    assert response.json()["level"] == "yellow"
