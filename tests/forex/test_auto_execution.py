import json
import logging
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

import freqtrade.forex.api as forex_api
from freqtrade.forex.api import create_app
from freqtrade.forex.auto_execution import (
    AutoExecutionError,
    OandaAutoStrategyExecutor,
    _candle_frame,
    _configured_entry_price,
    _order_book_limit_price,
    prepare_for_market_close,
    apply_fast_trade,
)
from freqtrade.forex.config import OandaSettings
from freqtrade.forex.models import (
    OandaCandle,
    OandaEnvironment,
    OandaHomeConversion,
    OandaInstrument,
    OandaOrderResult,
    OandaPrice,
    OandaPricing,
)
from freqtrade.forex.oanda import OandaAPIError, OandaClient
from freqtrade.forex.portfolio_risk_filter import RiskFilterRejected
from freqtrade.forex.state import OandaAccountState, OandaPosition
from freqtrade.forex.strategy_loop import Signal
from freqtrade.forex.trailing_manager import adaptive_trailing_distance, trailing_profile


@pytest.fixture(autouse=True)
def _discoverable_test_strategy(monkeypatch):
    original = forex_api.discover_strategy_files

    def discover_with_test_strategy():
        return [*original(), SimpleNamespace(name="TestStrategy")]

    class StableMarketDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            del cls
            current = datetime(2026, 10, 13, 12, 0, tzinfo=UTC)
            return current.astimezone(tz) if tz is not None else current.replace(tzinfo=None)

    monkeypatch.setattr(forex_api, "discover_strategy_files", discover_with_test_strategy)
    monkeypatch.setattr("freqtrade.forex.auto_execution.datetime", StableMarketDateTime)


def _auth_headers(client, role: str = "operator") -> dict[str, str]:
    passwords = {
        "viewer": "test-viewer-password",
        "operator": "test-operator-password",
        "admin": "test-admin-password",
    }
    response = client.post(
        "/api/v1/auth/login",
        json={"username": role, "password": passwords[role]},
    )
    assert response.status_code == 200, response.text
    session = response.json()
    return {
        "X-Session-Token": session["sessionToken"],
        "X-User-Role": session["user"]["role"],
        "X-CSRF-Token": session["csrfToken"],
    }


def test_configured_entry_price_uses_market_quote_or_account_wide_book_row(caplog) -> None:
    price = OandaPrice(
        instrument="EUR_USD",
        time="2026-01-01T00:00:00Z",
        bid=Decimal("1.1000"),
        ask=Decimal("1.1002"),
        bids=((Decimal("1.1000"), Decimal(100)), (Decimal("1.0998"), Decimal(200))),
        asks=((Decimal("1.1002"), Decimal(100)), (Decimal("1.1004"), Decimal(200))),
    )

    pip_size = Decimal("0.0001")
    assert _configured_entry_price(
        price, "long", "market", 2, pip_size=pip_size
    ) == Decimal("1.1002")
    assert _configured_entry_price(
        price, "short", "market", 2, pip_size=pip_size
    ) == Decimal("1.1000")
    assert _configured_entry_price(
        price, "long", "order_book_level", 2, pip_size=pip_size
    ) == Decimal("1.0998")
    assert _configured_entry_price(
        price, "short", "order_book_level", 2, pip_size=pip_size
    ) == Decimal("1.1004")
    with pytest.raises(AutoExecutionError, match="Selected order-book row 3 is unavailable"):
        _configured_entry_price(price, "long", "order_book_level", 3, pip_size=pip_size)

    partial_depth = replace(price, bids=price.bids[:1], asks=price.asks[:1])
    with pytest.raises(AutoExecutionError, match="Selected order-book row 2 is unavailable"):
        _configured_entry_price(
            partial_depth, "long", "order_book_level", 2, pip_size=pip_size
        )

    missing_depth = replace(price, bids=(), asks=())
    with caplog.at_level(logging.WARNING, logger="freqtrade.forex.auto_execution"):
        assert _order_book_limit_price(missing_depth, "long", 3, pip_size) == (
            Decimal("1.1001"),
            True,
        )
    assert "one-pip-better long limit price" in caplog.text
    invalid_quote = replace(missing_depth, ask=Decimal("NaN"))
    with pytest.raises(AutoExecutionError, match="valid OANDA quote"):
        _order_book_limit_price(invalid_quote, "long", 2, pip_size)


def test_portfolio_pricing_settings_are_global_persisted_and_validated(
    tmp_path,
    monkeypatch,
) -> None:
    monkeypatch.setenv(
        "OANDA_PORTFOLIO_RISK_CONFIG_PATH",
        str(tmp_path / "portfolio-risk.json"),
    )
    monkeypatch.setenv(
        "FOREX_API_USERS_JSON",
        json.dumps({"operator": {"password": "test-operator-password", "role": "operator"}}),
    )

    with TestClient(create_app(tmp_path / "api.sqlite")) as client:
        initial = client.get("/api/v1/account/risk/portfolio/config")
        assert initial.status_code == 200
        assert initial.json()["entryPriceSource"] == "order_book"
        assert initial.json()["orderBookLevel"] == 1
        assert initial.json()["trailingProfitBufferPips"] == "2"
        assert initial.json()["globalStopLossEnabled"] is True
        assert initial.json()["globalStopLossMode"] == "fixed_percent"
        assert initial.json()["globalStopLossPercent"] == "2"
        assert initial.json()["globalStopLossScale"] == "1.00"
        assert initial.json()["highRiskFilterEnabled"] is True
        assert initial.json()["maxAggregateStopRiskPercent"] == "5"
        assert initial.json()["cancelCorrelatedOrdersOnFill"] is False

        headers = _auth_headers(client)
        correlated_setting_saved = client.post(
            "/api/v1/account/risk/portfolio/config",
            json={"cancelCorrelatedOrdersOnFill": True},
            headers=headers,
        )
        assert correlated_setting_saved.status_code == 200, correlated_setting_saved.text
        assert correlated_setting_saved.json()["cancelCorrelatedOrdersOnFill"] is True
        assert correlated_setting_saved.json()["maxOpenTrades"] == initial.json()["maxOpenTrades"]

        saved = client.post(
            "/api/v1/account/risk/portfolio/config",
            json={
                "entryPriceSource": "order_book_level",
                "orderBookLevel": 3,
                "trailingProfitBufferPips": "2.5",
                "globalStopLossEnabled": True,
                "globalStopLossPercent": "3.5",
                "maxAggregateStopRiskPercent": "3.5",
                "cancelCorrelatedOrdersOnFill": True,
            },
            headers=headers,
        )
        assert saved.status_code == 200, saved.text
        assert saved.json()["entryPriceSource"] == "order_book_level"
        assert saved.json()["orderBookLevel"] == 3
        assert saved.json()["trailingProfitBufferPips"] == "2.5"
        assert saved.json()["globalStopLossEnabled"] is True
        assert saved.json()["globalStopLossMode"] == "fixed_percent"
        assert saved.json()["globalStopLossPercent"] == "3.5"
        assert saved.json()["maxAggregateStopRiskPercent"] == "3.5"
        assert saved.json()["cancelCorrelatedOrdersOnFill"] is True

        reloaded = client.get("/api/v1/account/risk/portfolio/config")
        assert reloaded.json()["entryPriceSource"] == "order_book_level"
        assert reloaded.json()["orderBookLevel"] == 3
        assert reloaded.json()["trailingProfitBufferPips"] == "2.5"
        assert reloaded.json()["globalStopLossEnabled"] is True
        assert reloaded.json()["globalStopLossMode"] == "fixed_percent"
        assert reloaded.json()["globalStopLossPercent"] == "3.5"
        assert reloaded.json()["maxAggregateStopRiskPercent"] == "3.5"
        assert reloaded.json()["cancelCorrelatedOrdersOnFill"] is True

        invalid_source = client.post(
            "/api/v1/account/risk/portfolio/config",
            json={"entryPriceSource": "limit"},
            headers=headers,
        )
        invalid_level = client.post(
            "/api/v1/account/risk/portfolio/config",
            json={"orderBookLevel": 11},
            headers=headers,
        )
        invalid_buffer = client.post(
            "/api/v1/account/risk/portfolio/config",
            json={"trailingProfitBufferPips": "0"},
            headers=headers,
        )
        invalid_stop = client.post(
            "/api/v1/account/risk/portfolio/config",
            json={"globalStopLossPercent": "0"},
            headers=headers,
        )
        invalid_enabled = client.post(
            "/api/v1/account/risk/portfolio/config",
            json={"globalStopLossEnabled": "true"},
            headers=headers,
        )
        invalid_correlated_orders = client.post(
            "/api/v1/account/risk/portfolio/config",
            json={"cancelCorrelatedOrdersOnFill": "true"},
            headers=headers,
        )
        invalid_stop_mode = client.post(
            "/api/v1/account/risk/portfolio/config",
            json={"globalStopLossMode": "per_pair"},
            headers=headers,
        )
        invalid_filter_enabled = client.post(
            "/api/v1/account/risk/portfolio/config",
            json={"highRiskFilterEnabled": "true"},
            headers=headers,
        )
        invalid_aggregate_limit = client.post(
            "/api/v1/account/risk/portfolio/config",
            json={"maxAggregateStopRiskPercent": "0"},
            headers=headers,
        )

    with TestClient(create_app(tmp_path / "api.sqlite")) as restarted_client:
        after_restart = restarted_client.get("/api/v1/account/risk/portfolio/config")

    assert invalid_source.status_code == 400
    assert invalid_level.status_code == 400
    assert invalid_buffer.status_code == 400
    assert invalid_stop.status_code == 400
    assert invalid_enabled.status_code == 400
    assert invalid_correlated_orders.status_code == 400
    assert invalid_stop_mode.status_code == 400
    assert invalid_filter_enabled.status_code == 400
    assert invalid_aggregate_limit.status_code == 400
    assert after_restart.json()["entryPriceSource"] == "order_book_level"
    assert after_restart.json()["orderBookLevel"] == 3
    assert after_restart.json()["trailingProfitBufferPips"] == "2.5"
    assert after_restart.json()["globalStopLossEnabled"] is True
    assert after_restart.json()["globalStopLossMode"] == "fixed_percent"
    assert after_restart.json()["globalStopLossPercent"] == "3.5"
    assert after_restart.json()["maxAggregateStopRiskPercent"] == "3.5"
    assert after_restart.json()["cancelCorrelatedOrdersOnFill"] is True


def test_correlated_pending_orders_share_either_pair_currency() -> None:
    open_trades = [{"instrument": "TRY_JPY"}]
    pending_orders = [
        {"id": "usd-jpy", "instrument": "USD_JPY"},
        {"id": "gbp-try", "instrument": "GBP/TRY"},
        {"id": "jpy-chf", "instrument": "JPY_CHF"},
        {"id": "eur-usd", "instrument": "EUR_USD"},
        {"id": "", "instrument": "CHF_JPY"},
        {"id": "malformed-pair", "instrument": "JPY"},
    ]

    correlated = forex_api.correlated_pending_orders(open_trades, pending_orders)

    assert [order["id"] for order in correlated] == [
        "usd-jpy",
        "gbp-try",
        "jpy-chf",
    ]


def test_automatic_ema_mode_overrides_pair_stop_for_every_pair(
    tmp_path,
    monkeypatch,
) -> None:
    monkeypatch.setenv(
        "OANDA_PORTFOLIO_RISK_CONFIG_PATH",
        str(tmp_path / "portfolio-risk.json"),
    )
    monkeypatch.setenv(
        "FOREX_API_USERS_JSON",
        json.dumps({"operator": {"password": "test-operator-password", "role": "operator"}}),
    )

    with TestClient(create_app(tmp_path / "api.sqlite")) as client:
        headers = _auth_headers(client)
        pair_stop = client.post(
            "/api/v1/account/risk/config",
            json={
                "pair": "EUR/USD",
                "stopLoss": "12",
                "stopLossMode": "pips",
            },
            headers=headers,
        )
        daily_mode = client.post(
            "/api/v1/account/risk/portfolio/config",
            json={"globalStopLossMode": "automatic_ema"},
            headers=headers,
        )
        effective = client.get(
            "/api/v1/account/risk/config",
            params={"pair": "EUR/USD"},
        )

    assert pair_stop.status_code == 200, pair_stop.text
    assert daily_mode.status_code == 200, daily_mode.text
    assert daily_mode.json()["globalStopLossEnabled"] is True
    assert daily_mode.json()["globalStopLossMode"] == "automatic_ema"
    assert effective.status_code == 200, effective.text
    assert effective.json()["stopLoss"] is None
    assert effective.json()["stopLossSource"] == "portfolio-automatic-ema"
    assert effective.json()["globalStopLossMode"] == "automatic_ema"


@pytest.mark.asyncio
async def test_auto_market_fallback_marks_aggregate_risk_rejection():
    class FakeClient:
        async def cancel_order(self, _order_id):
            return None

        async def get_open_trades(self):
            return []

    executor = OandaAutoStrategyExecutor(
        FakeClient(),
        SimpleNamespace(
            environment=OandaEnvironment.PRACTICE,
            execution_mode="practice",
        ),
        {},
        {},
    )

    async def reject_risk(*_args, **_kwargs):
        raise RiskFilterRejected("aggregate cap exceeded")

    executor._protected_order_size = reject_risk
    result = await executor._submit_final_market_entry(
        "EUR_USD",
        "EUR/USD",
        "M15",
        OandaPrice(
            instrument="EUR_USD",
            time="2026-02-12T16:00:00Z",
            bid=Decimal("1.0998"),
            ask=Decimal("1.1000"),
        ),
        {},
        None,
        {"clientOrderId": "retry-entry"},
        "pending-entry",
        "long",
        "long",
        "2026-02-12T16:00:00Z",
    )

    assert result["status"] == "blocked"
    assert result["reason"] == "aggregate cap exceeded"
    assert result["riskFilterRejected"] is True


def test_legacy_global_stop_loss_pips_migrates_to_fixed_percent(
    tmp_path,
    monkeypatch,
) -> None:
    config_path = tmp_path / "portfolio-risk.json"
    config_path.write_text(
        json.dumps({"globalStopLossEnabled": True, "globalStopLossPips": "50"}),
        encoding="utf-8",
    )
    monkeypatch.setenv("OANDA_PORTFOLIO_RISK_CONFIG_PATH", str(config_path))

    with TestClient(create_app(tmp_path / "api.sqlite")) as client:
        response = client.get("/api/v1/account/risk/portfolio/config")

    assert response.status_code == 200
    assert response.json()["globalStopLossEnabled"] is True
    assert response.json()["globalStopLossMode"] == "fixed_percent"
    assert response.json()["globalStopLossPercent"] == "2"
    migrated = json.loads(config_path.read_text(encoding="utf-8"))
    assert "globalStopLossPips" not in migrated


@pytest.mark.parametrize(
    (
        "instrument",
        "pip_location",
        "display_precision",
        "bid",
        "ask",
        "stop_pips",
        "buy_stop",
        "sell_stop",
        "manual_stop",
    ),
    [
        (
            "EUR_USD",
            -4,
            5,
            "1.1000",
            "1.1002",
            "50",
            "1.08520",
            "1.11500",
            "1.09800",
        ),
        (
            "HKD_JPY",
            -2,
            3,
            "20.53894",
            "20.53904",
            "200",
            "14.538",
            "26.540",
            "20.500",
        ),
    ],
)
def test_global_stop_loss_is_attached_to_new_manual_market_orders(
    tmp_path,
    monkeypatch,
    instrument,
    pip_location,
    display_precision,
    bid,
    ask,
    stop_pips,
    buy_stop,
    sell_stop,
    manual_stop,
) -> None:
    monkeypatch.setenv("OANDA_PORTFOLIO_RISK_CONFIG_PATH", str(tmp_path / "portfolio-risk.json"))
    monkeypatch.setenv("OANDA_TOKEN", "test-token")
    monkeypatch.setenv("OANDA_ACCOUNT_ID", "test-account")
    monkeypatch.setenv("OANDA_ENVIRONMENT", "practice")
    monkeypatch.setenv("OANDA_EXECUTION_MODE", "practice")
    monkeypatch.setenv("OANDA_INSTRUMENTS", instrument)
    submitted_orders = []

    class FakeOandaClient:
        def __init__(self, *_args, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def get_instruments(self, instruments):
            assert instruments == (instrument,)
            return [
                OandaInstrument(
                    name=instrument,
                    display_name=instrument.replace("_", "/"),
                    pip_location=pip_location,
                    display_precision=display_precision,
                    trade_units_precision=0,
                    minimum_trade_size=Decimal(1),
                )
            ]

        async def get_prices(self, instruments):
            assert instruments == (instrument,)
            return [
                OandaPrice(
                    instrument=instrument,
                    time="2026-10-03T18:00:00Z",
                    bid=Decimal(bid),
                    ask=Decimal(ask),
                )
            ]

        async def create_market_order(self, *args, **kwargs):
            submitted_orders.append(kwargs)
            return OandaOrderResult(
                order_id=f"order-{len(submitted_orders)}",
                transaction_id=f"transaction-{len(submitted_orders)}",
                fill_price=None,
                units=Decimal(str(args[1])),
            )

    monkeypatch.setattr("freqtrade.forex.api.OandaClient", FakeOandaClient)
    with TestClient(create_app(tmp_path / "api.sqlite")) as client:
        headers = _auth_headers(client)
        saved = client.post(
            "/api/v1/account/risk/portfolio/config",
            json={
                "globalStopLossEnabled": True,
                "globalStopLossMode": "fixed_percent",
                "globalStopLossPercent": "2",
                "highRiskFilterEnabled": False,
            },
            headers=headers,
        )
        buy = client.post(
            "/api/v1/orders/market",
            json={
                "symbol": instrument.replace("_", "/"),
                "side": "BUY",
                "units": 1000,
                "clientOrderId": "manual-ui-global-buy",
            },
            headers=headers,
        )
        sell = client.post(
            "/api/v1/orders/market",
            json={
                "symbol": instrument.replace("_", "/"),
                "side": "SELL",
                "units": 1000,
                "clientOrderId": "manual-ui-global-sell",
            },
            headers=headers,
        )
        per_trade = client.post(
            "/api/v1/orders/market",
            json={
                "symbol": instrument.replace("_", "/"),
                "side": "BUY",
                "units": 1000,
                "stopLoss": manual_stop,
                "clientOrderId": "manual-ui-per-trade",
            },
            headers=headers,
        )

    assert saved.status_code == 200, saved.text
    assert buy.status_code == 200, buy.text
    assert sell.status_code == 200, sell.text
    assert per_trade.status_code == 200, per_trade.text
    assert Decimal(submitted_orders[0]["stop_loss_price"]) < Decimal(bid)
    assert Decimal(submitted_orders[1]["stop_loss_price"]) > Decimal(ask)
    assert Decimal(submitted_orders[2]["stop_loss_price"]) != Decimal(manual_stop)


def test_average_order_cleanup_guides_when_oanda_is_not_configured(
    tmp_path, monkeypatch, caplog
) -> None:
    def missing_settings(cls) -> OandaSettings:
        raise ValueError("OANDA token is required")

    monkeypatch.setattr(OandaSettings, "from_environment", classmethod(missing_settings))
    monkeypatch.setattr(forex_api, "AVERAGE_ORDER_CLEANUP_INTERVAL_SECONDS", 0.01)

    with caplog.at_level(logging.WARNING, logger=forex_api.__name__):
        with TestClient(create_app(tmp_path / "api.sqlite")):
            deadline = time.monotonic() + 1
            while not any(
                "Average-entry order cleanup is paused" in record.message
                for record in caplog.records
            ):
                if time.monotonic() >= deadline:
                    pytest.fail("Cleanup guidance warning was not logged")
                time.sleep(0.01)
            time.sleep(0.04)

    records = [
        record
        for record in caplog.records
        if "Average-entry order cleanup is paused" in record.message
    ]
    assert len(records) == 1
    assert "/setup" in records[0].message
    assert "OANDA_TOKEN" in records[0].message
    assert records[0].exc_info is None


class FakeOandaClient:
    def __init__(
        self,
        candles: list[OandaCandle],
        *,
        minimum_trailing_stop_distance: Decimal | None = None,
    ) -> None:
        self.candles = candles
        daily_start = datetime(2026, 9, 1, tzinfo=UTC)
        self.daily_candles = [
            OandaCandle(
                time=(daily_start + timedelta(days=index)).isoformat().replace("+00:00", "Z"),
                complete=True,
                open=Decimal("1.05"),
                high=Decimal("1.10"),
                low=Decimal("1.00"),
                close=Decimal("1.05"),
                volume=0,
            )
            for index in range(35)
        ]
        self.minimum_trailing_stop_distance = minimum_trailing_stop_distance
        self.orders: list[tuple[tuple, dict]] = []
        self.open_trades: list[dict] = []
        self.open_positions: list[OandaPosition] = []
        self.open_positions_requests = 0
        self.pending_orders: list[dict] = []
        self.order_transactions: list[dict] = []
        self.cancelled_order_ids: list[str] = []
        self.cancel_order_error: str | None = None
        self.modified_orders: list[tuple[str, dict]] = []
        self.close_result: dict = {"orderFillTransaction": {"id": "close-1"}}
        self.closed_trade_ids: list[str] = []
        self.order_modifications: list[tuple[str, dict]] = []
        self.candle_requests: list[tuple[str, str, int]] = []

    async def get_account_summary(self) -> OandaAccountState:
        return OandaAccountState(
            account_id="test-account",
            currency="USD",
            balance=Decimal(10000),
            nav=Decimal(10000),
            margin_available=Decimal(9000),
            unrealized_pl=Decimal(0),
        )

    async def get_open_trades(self) -> list[dict]:
        return self.open_trades

    async def get_open_positions(self) -> list[OandaPosition]:
        self.open_positions_requests += 1
        return self.open_positions

    async def get_pending_orders(self) -> list[dict]:
        return self.pending_orders

    async def get_order_transactions(self, *, count: int = 100) -> list[dict]:
        return self.order_transactions[-count:]

    async def cancel_order(self, order_id: str) -> None:
        if self.cancel_order_error:
            raise ValueError(self.cancel_order_error)
        self.cancelled_order_ids.append(order_id)
        self.pending_orders = [
            order for order in self.pending_orders if str(order.get("id")) != order_id
        ]

    async def modify_order(
        self,
        order_id: str,
        *,
        existing_order: dict,
        **kwargs,
    ) -> SimpleNamespace:
        self.modified_orders.append((order_id, {"existing_order": existing_order, **kwargs}))
        replacement_id = f"{order_id}-replacement-{len(self.modified_orders)}"
        replacement_order = {
            **existing_order,
            "id": replacement_id,
            "price": kwargs.get("price", existing_order.get("price")),
            "units": str(kwargs.get("units", existing_order.get("units"))),
        }
        if kwargs.get("stop_loss_price") is not None:
            replacement_order["stopLossOnFill"] = {
                "timeInForce": "GTC",
                "price": kwargs["stop_loss_price"],
            }
        if kwargs.get("take_profit_price") is not None:
            replacement_order["takeProfitOnFill"] = {
                "timeInForce": "GTC",
                "price": kwargs["take_profit_price"],
            }
        if kwargs.get("trade_client_extensions") is not None:
            replacement_order["tradeClientExtensions"] = kwargs[
                "trade_client_extensions"
            ]
        self.pending_orders = [
            replacement_order if str(order.get("id")) == order_id else order
            for order in self.pending_orders
        ]
        return SimpleNamespace(order_id=replacement_id, transaction_id="replace-tx")

    async def close_trade(self, trade_id: str) -> dict:
        self.closed_trade_ids.append(trade_id)
        return self.close_result

    async def modify_trade_orders(self, trade_id: str, **kwargs) -> dict:
        self.order_modifications.append((trade_id, kwargs))
        return {"trailingStopLossOrderTransaction": {"id": "trailing-1"}}

    async def get_candles(self, instrument: str, granularity: str, *, count: int):
        self.candle_requests.append((instrument, granularity, count))
        if granularity == "D":
            return self.daily_candles[-count:]
        return self.candles

    async def get_prices(self, instruments: tuple[str, ...]) -> list[OandaPrice]:
        if instruments != ("EUR_USD",):
            return []
        return [
            OandaPrice(
                instrument="EUR_USD",
                time="2026-10-03T18:00:00Z",
                bid=Decimal("1.1000"),
                ask=Decimal("1.1002"),
                bids=((Decimal("1.1000"), Decimal(4000)),),
                asks=((Decimal("1.1002"), Decimal(2500)),),
                units_available={
                    "default": {"long": "1500", "short": "1800"},
                },
            )
        ]

    async def get_instruments(self, instruments: tuple[str, ...]):
        assert instruments == ("EUR_USD",)
        return [
            OandaInstrument(
                name="EUR_USD",
                display_name="EUR/USD",
                pip_location=-4,
                display_precision=5,
                trade_units_precision=0,
                minimum_trade_size=Decimal(1),
                margin_rate=Decimal("0.02"),
                minimum_trailing_stop_distance=self.minimum_trailing_stop_distance,
            )
        ]

    async def create_market_order(self, *args, **kwargs) -> OandaOrderResult:
        self.orders.append((args, kwargs))
        return OandaOrderResult(
            order_id="order-1",
            transaction_id="transaction-1",
            fill_price=Decimal("1.1001"),
            units=Decimal(str(args[1])),
        )

    async def create_limit_order(
        self,
        instrument: str,
        units: int,
        price: str,
        **kwargs,
    ) -> OandaOrderResult:
        self.orders.append(((instrument, units), {"price": price, **kwargs}))
        return OandaOrderResult(
            order_id="limit-order-1",
            transaction_id="limit-transaction-1",
            fill_price=Decimal("1.1001"),
            units=Decimal(str(units)),
        )


def test_oanda_instrument_parses_order_and_position_limits() -> None:
    instrument = OandaInstrument.from_payload(
        {
            "name": "EUR_USD",
            "displayName": "EUR/USD",
            "pipLocation": -4,
            "displayPrecision": 5,
            "tradeUnitsPrecision": 0,
            "minimumTradeSize": "1",
            "maximumOrderUnits": "250000",
            "maximumPositionSize": "0",
        }
    )

    assert instrument.maximum_order_units == Decimal(250000)
    assert instrument.maximum_position_size == Decimal(0)


def _strategy_directory(tmp_path, monkeypatch, *, use_exit_signal: bool = True) -> None:
    directory = tmp_path / "strategies"
    directory.mkdir()
    (directory / "AutoTestStrategy.py").write_text(
        """from freqtrade.strategy import IStrategy

class AutoTestStrategy(IStrategy):
    timeframe = "5m"
    startup_candle_count = 2
    can_short = True
    use_exit_signal = __USE_EXIT_SIGNAL__
    entry_threshold = 0.0
    minimal_roi = {"0": 0.0005}
    stoploss = -0.50

    def populate_indicators(self, dataframe, metadata):
        return dataframe

    def populate_entry_trend(self, dataframe, metadata):
        close = dataframe["close"]
        threshold = float(self.entry_threshold)
        dataframe["enter_long"] = (
            (close > close.shift(1) * (1 + threshold))
            & (close.shift(1) <= close.shift(2))
        )
        dataframe["enter_short"] = (
            (close < close.shift(1) * (1 - threshold))
            & (close.shift(1) >= close.shift(2))
        )
        return dataframe

    def populate_exit_trend(self, dataframe, metadata):
        dataframe["exit_long"] = False
        dataframe["exit_short"] = False
        return dataframe
""".replace("__USE_EXIT_SIGNAL__", repr(use_exit_signal)),
        encoding="utf-8",
    )
    monkeypatch.setenv("FOREX_STRATEGIES_DIR", str(directory))


def _candles(direction: str) -> list[OandaCandle]:
    closes = (
        [Decimal("1.0"), Decimal("1.0"), Decimal("1.1")]
        if direction == "long"
        else [Decimal("1.1"), Decimal("1.1"), Decimal("1.0")]
    )
    start = datetime(2026, 10, 3, 17, 45, tzinfo=UTC)
    return [
        OandaCandle(
            time=(start + timedelta(minutes=5 * index)).isoformat().replace("+00:00", "Z"),
            complete=True,
            open=value,
            high=value,
            low=value,
            close=value,
            volume=0,
        )
        for index, value in enumerate(closes)
    ]


def _global_signal_candles(
    direction: str,
    *,
    start: datetime | None = None,
    candles_before: int = 10,
    candles_after: int = 10,
) -> list[OandaCandle]:
    closes = (
        [Decimal("1.1")] * candles_before
        + [Decimal("1.0")]
        + [Decimal("1.1")] * candles_after
        if direction == "long"
        else [Decimal("1.0")] * candles_before
        + [Decimal("1.1")]
        + [Decimal("1.0")] * candles_after
    )
    start = start or datetime(2026, 10, 3, 12, 45, tzinfo=UTC)
    return [
        OandaCandle(
            time=(start + timedelta(minutes=15 * index)).isoformat().replace("+00:00", "Z"),
            complete=True,
            open=value,
            high=value,
            low=value,
            close=value,
            volume=0,
        )
        for index, value in enumerate(closes)
    ]


def _executor(
    client: FakeOandaClient,
    *,
    risk_fraction: str = "0.01",
    pre_close_protection_enabled: bool = False,
    entry_price_source: str = "order_book",
    order_book_level: int = 1,
    entry_retries: dict[str, dict[str, object]] | None = None,
    trailing_trade_states: dict[str, dict[str, object]] | None = None,
    persist_trailing_trade_states=None,
) -> OandaAutoStrategyExecutor:
    setup = {
        "pair_approved_revisions": {
            "EUR_USD": {
                "pair": "EUR/USD",
                "timeframe": "5m",
                "strategyClass": "AutoTestStrategy",
            }
        },
        "pair_strategies": {"EUR_USD": "AutoTestStrategy"},
        "pair_timeframes": {"EUR_USD": "5m"},
    }
    risk = {
        "EUR/USD": {
            "side": "BOTH",
            "maxExposure": "$10,000",
            "maxExposureMode": "absolute",
            "stopLoss": "10",
            "stopLossMode": "pips",
            "takeProfit": "20",
            "takeProfitMode": "pips",
        }
    }
    return OandaAutoStrategyExecutor(
        client,
        OandaSettings(
            "token",
            "test-account",
            instruments=("EUR_USD",),
            risk_fraction=risk_fraction,
            execution_mode="practice",
        ),
        setup,
        risk,
        pre_close_protection_enabled=pre_close_protection_enabled,
        entry_price_source=entry_price_source,
        order_book_level=order_book_level,
        entry_retries=entry_retries,
        trailing_trade_states=trailing_trade_states,
        persist_trailing_trade_states=persist_trailing_trade_states,
    )


@pytest.mark.asyncio
async def test_global_signal_breakeven_retries_rejected_tracker_after_24_hours(
    monkeypatch,
) -> None:
    client = FakeOandaClient([])
    executor = _executor(client)
    completed_at = datetime(2020, 1, 1, tzinfo=UTC)
    tracker = {
        "pair": "EUR/USD",
        "instrument": "EUR_USD",
        "side": "LONG",
        "signalTime": "2026-12-01T12:00:00Z",
        "status": "cancelled",
        "completedAt": completed_at.isoformat(),
        "currentPrice": "1.1002",
        "entrySpread": "0.0002",
        "pipSize": "0.0001",
        "settingsKey": "test",
        "samples": [],
    }
    second_completed_at = datetime(2020, 1, 2, tzinfo=UTC)
    second_tracker = {
        **tracker,
        "pair": "GBP/USD",
        "instrument": "GBP_USD",
        "side": "SHORT",
        "signalTime": "2026-12-02T12:00:00Z",
        "status": "triggered",
        "completedAt": second_completed_at.isoformat(),
        "currentPrice": "1.2000",
    }
    executor.global_signal_entry_tracking_history.extend((tracker, second_tracker))
    candle_time = completed_at + timedelta(minutes=1)
    second_candle_time = second_completed_at + timedelta(minutes=2)
    history_by_instrument = {
        "EUR_USD": [
            OandaCandle(
                time=candle_time.isoformat(),
                complete=True,
                open=Decimal("1.1002"),
                high=Decimal("1.1004"),
                low=Decimal("1.1001"),
                close=Decimal("1.1003"),
                volume=0,
            )
        ],
        "GBP_USD": [
            OandaCandle(
                time=second_candle_time.isoformat(),
                complete=True,
                open=Decimal("1.2000"),
                high=Decimal("1.2001"),
                low=Decimal("1.1998"),
                close=Decimal("1.1999"),
                volume=0,
            )
        ],
    }
    requests: list[dict[str, str]] = []

    async def get_history(instrument, granularity, *, from_time, to_time, price):
        requests.append({
            "instrument": instrument,
            "granularity": granularity,
            "from_time": from_time,
            "to_time": to_time,
            "price": price,
        })
        return history_by_instrument[instrument]

    monkeypatch.setattr(client, "get_candles", get_history)

    await executor.update_global_signal_entry_breakeven()

    assert requests == [
        {
            "instrument": "EUR_USD",
            "granularity": "M1",
            "from_time": completed_at.isoformat(),
            "to_time": (completed_at + timedelta(hours=24)).isoformat(),
            "price": "M",
        },
        {
            "instrument": "GBP_USD",
            "granularity": "M1",
            "from_time": second_completed_at.isoformat(),
            "to_time": (second_completed_at + timedelta(hours=24)).isoformat(),
            "price": "M",
        },
    ]
    assert tracker["breakevenEstimate"]["status"] == "reached"
    assert second_tracker["breakevenEstimate"]["status"] == "reached"
    assert executor.global_signal_entry_breakeven["sampleCount"] == 2
    assert executor.global_signal_entry_breakeven["totalElapsedSeconds"] == 300
    assert executor.global_signal_entry_breakeven["averageElapsedSeconds"] == 150
    assert executor.global_signal_entry_breakeven["updatedAt"] is not None
    assert executor.global_signal_entry_breakeven_pending == []


@pytest.mark.asyncio
async def test_global_signal_breakeven_waits_until_24_hour_observation_is_complete(
    monkeypatch,
) -> None:
    client = FakeOandaClient([])
    executor = _executor(client)
    completed_at = datetime.now(UTC) - timedelta(hours=23)
    executor.global_signal_entry_tracking["EUR_USD"] = {
        "pair": "EUR/USD",
        "instrument": "EUR_USD",
        "side": "SHORT",
        "signalTime": completed_at.isoformat(),
        "status": "triggered",
        "completedAt": completed_at.isoformat(),
        "currentPrice": "1.1000",
        "entrySpread": "0.0002",
        "pipSize": "0.0001",
        "settingsKey": "test",
        "samples": [],
    }
    requested = False

    async def get_history(*args, **kwargs):
        nonlocal requested
        requested = True
        return []

    monkeypatch.setattr(client, "get_candles", get_history)

    await executor.update_global_signal_entry_breakeven()

    assert requested is False
    assert len(executor.global_signal_entry_breakeven_pending) == 1
    assert executor.global_signal_entry_breakeven["sampleCount"] == 0


def test_global_signal_gap_entry_is_eligible_on_following_primary_candle() -> None:
    executor = _executor(FakeOandaClient(_candles("long")))

    executor._queue_global_gap_entry(
        "EUR_USD",
        "LONG",
        "2026-10-03T17:00:00+00:00",
        "M15",
    )

    assert executor.global_signal_pending_entries["EUR_USD"]["eligibleAfter"] == (
        "2026-10-03T17:30:00+00:00"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("wait_minutes", "has_followup_candle", "expected_status"),
    [
        (15, False, "entry_tracking"),
        (5, False, "no_entry"),
        (15, True, "entry_tracking"),
        (5, True, "no_entry"),
    ],
)
async def test_global_signal_recovers_only_recent_confirmed_extrema(
    monkeypatch,
    wait_minutes,
    has_followup_candle,
    expected_status,
) -> None:
    start = datetime(2026, 10, 13, 0, 0, tzinfo=UTC)
    closes = [Decimal("1.1")] * 10 + [Decimal("1.0")] + [Decimal("1.1")] * (
        6 if has_followup_candle else 5
    )
    candles = [
        OandaCandle(
            time=(start + timedelta(minutes=5 * index)).isoformat(),
            complete=True,
            open=close,
            high=close,
            low=close,
            close=close,
            volume=0,
        )
        for index, close in enumerate(closes)
    ]
    client = FakeOandaClient(candles)
    executor = _executor(client)
    executor.risk_configs["EUR/USD"].update({
        "side": "BOTH",
        "globalSignalEnabled": True,
        "globalSignalPrimaryTimeframe": "M5",
        "globalSignalExtremaOrder": 10,
        "globalSignalEntryMode": "trailing",
    })
    executor.inverse_trailing_entry_wait_minutes = wait_minutes
    recorded: list[dict[str, object]] = []

    async def strategy_adapter(instrument, pair, timeframe, revision, frame):
        del instrument, pair, timeframe, revision, frame

        class Adapter:
            def signal(self, frame):
                del frame
                return Signal.FLAT

        return Adapter()

    async def get_prices(instruments):
        assert instruments == ("EUR_USD",)
        return [
            OandaPrice(
                instrument="EUR_USD",
                time="2026-10-13T01:25:00Z",
                bid=Decimal("1.1000"),
                ask=Decimal("1.1002"),
                bids=((Decimal("1.1000"), Decimal(4000)),),
                asks=((Decimal("1.1002"), Decimal(2500)),),
            )
        ]

    async def advance_tracking(
        instrument,
        pair,
        side,
        signal_time,
        price,
        settings,
        *,
        pivot_time=None,
    ):
        del price, settings
        recorded.append({
            "instrument": instrument,
            "pair": pair,
            "side": side,
            "signalTime": signal_time,
            "pivotTime": pivot_time,
        })
        return {"status": "tracking", "side": side}, False

    monkeypatch.setattr(executor, "_strategy_adapter", strategy_adapter)
    monkeypatch.setattr(client, "get_prices", get_prices)
    monkeypatch.setattr(
        executor,
        "_advance_global_signal_entry_tracking",
        advance_tracking,
    )

    result = await executor._run_pair(
        "EUR_USD",
        "EUR/USD",
        "M5",
        {"hyperopt": {}},
        SimpleNamespace(),
        [],
        [],
    )

    assert result["status"] == expected_status
    if expected_status == "entry_tracking":
        assert recorded == [{
            "instrument": "EUR_USD",
            "pair": "EUR/USD",
            "side": "LONG",
            "signalTime": "2026-10-13T01:10:00+00:00",
            "pivotTime": "2026-10-13T00:50:00+00:00",
        }]
    else:
        assert recorded == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "scenario",
    [
        "shallow_pullback",
        "sharp",
        "replacement",
    ],
)
async def test_global_signal_trailing_entry_requires_confirmation_or_skips(
    monkeypatch,
    scenario,
) -> None:
    client = FakeOandaClient(_global_signal_candles(
        "long",
        start=datetime(2026, 10, 13, 6, 45, tzinfo=UTC),
        candles_before=15,
        candles_after=3,
    ))
    client.daily_candles = [
        replace(candle, high=Decimal("1.18"))
        for candle in client.daily_candles
    ]
    executor = _executor(client)
    minute_start = datetime(2026, 10, 13, 8, 0, tzinfo=UTC)
    minute_candles = [
        OandaCandle(
            time=(minute_start + timedelta(minutes=index)).isoformat().replace("+00:00", "Z"),
            complete=True,
            open=Decimal("1.1000"),
            high=Decimal("1.1002"),
            low=Decimal("1.0998"),
            close=Decimal("1.1000"),
            volume=0,
        )
        for index in range(220)
    ]
    original_get_candles = client.get_candles

    async def get_candles(instrument, granularity, *, count):
        if granularity == "M1":
            client.candle_requests.append((instrument, granularity, count))
            return minute_candles
        return await original_get_candles(instrument, granularity, count=count)

    def set_minute_supertrend(candles, atr_period, multiplier):
        assert atr_period == 10
        assert multiplier == 3.2
        candles["supertrend"] = candles["close"].astype(float)
        candles["st_dir"] = 1 if scenario == "sharp" else -1
        return candles

    monkeypatch.setattr(client, "get_candles", get_candles)
    monkeypatch.setattr(
        "freqtrade.forex.global_signal.add_supertrend",
        set_minute_supertrend,
    )
    checkpointed_tracking: dict[str, dict[str, object]] = {}
    executor.checkpoint = lambda: checkpointed_tracking.update(
        executor.global_signal_entry_tracking
    )
    executor.risk_configs["EUR/USD"].update({
        "side": "BOTH",
        "globalSignalEnabled": True,
        "globalSignalPrimaryTimeframe": "M15",
        "globalSignalExtremaOrder": 10,
        "globalSignalExitMode": "normal",
        "globalSignalEntryMode": "trailing",
        "globalSignalEntryTrackingSeconds": 900,
    })

    class StrategyAdapter:
        def signal(self, candles):
            del candles
            return Signal.FLAT

    async def strategy_adapter(instrument, pair, timeframe, revision, candles):
        del instrument, pair, timeframe, revision, candles
        return StrategyAdapter()

    quotes = [
        OandaPrice(
            instrument="EUR_USD",
            time="2026-10-13T11:41:00Z",
            bid=Decimal("1.1007") if scenario == "sharp" else Decimal("1.1000"),
            ask=Decimal("1.1009") if scenario == "sharp" else Decimal("1.1002"),
            bids=((
                Decimal("1.1007") if scenario == "sharp" else Decimal("1.1000"),
                Decimal(4000),
            ),),
            asks=((
                Decimal("1.1009") if scenario == "sharp" else Decimal("1.1002"),
                Decimal(2500),
            ),),
        )
    ]

    async def get_prices(instruments):
        assert instruments == ("EUR_USD",)
        return quotes

    executed: dict[str, object] = {}

    async def execute_signal(
        pair,
        timeframe,
        instrument,
        candle_time,
        signal,
        side,
        risk,
        account,
        price,
        *,
        signal_price,
        signal_source,
    ):
        del risk, account, price
        executed.update({
            "pair": pair,
            "timeframe": timeframe,
            "instrument": instrument,
            "candle_time": candle_time,
            "signal": signal,
            "side": side,
            "signal_price": signal_price,
            "signal_source": signal_source,
        })
        return {"status": "filled"}

    monkeypatch.setattr(executor, "_strategy_adapter", strategy_adapter)
    monkeypatch.setattr(client, "get_prices", get_prices)
    monkeypatch.setattr(executor, "_execute_signal_entry", execute_signal)

    first = await executor._run_pair(
        "EUR_USD",
        "EUR/USD",
        "M5",
        {"hyperopt": {}},
        SimpleNamespace(),
        [],
        [],
    )

    if scenario == "sharp":
        assert first["status"] == "filled", first
        assert executed["signal"] is Signal.LONG
        assert executed["signal_price"] == "1.1009"
        assert executor.global_signal_entry_tracking["EUR_USD"]["entryTrigger"] == (
            "supertrend_1m"
        )
        assert executor.global_signal_entry_tracking["EUR_USD"]["entryOrderStatus"] == (
            "filled"
        )
        return
    else:
        assert first["status"] == "entry_tracking"
        assert first["entryTracking"]["status"] == "tracking"
        assert ("EUR_USD", "M1", 220) in client.candle_requests
        assert checkpointed_tracking["EUR_USD"]["status"] == "tracking"
        assert first["entryTracking"]["trackingSeconds"] == 900
    assert not executed

    if scenario == "replacement":
        executor.entry_price_source = "order_book_level"
        executor.global_signal_entry_tracking["EUR_USD"]["status"] = "triggered"
        client.order_transactions.append({
            "type": "ORDER_CANCEL",
            "orderID": "missing-order",
        })
        executor.entry_retries["EUR_USD"] = {
            "orderId": "missing-order",
            "clientOrderId": "auto-eur-usd",
            "side": "long",
            "signal": "long",
            "candleTime": "2026-10-13T11:15:00Z",
            "row": 1,
        }
    elif scenario == "shallow_pullback":
        quotes[0] = replace(
            quotes[0],
            time="2026-10-13T11:41:15Z",
            bid=Decimal("1.1003"),
            ask=Decimal("1.1005"),
        )
    pending_orders = []
    second = await executor._run_pair(
        "EUR_USD",
        "EUR/USD",
        "M5",
        {"hyperopt": {}},
        SimpleNamespace(),
        [],
        pending_orders,
    )
    if scenario == "replacement":
        assert second["status"] == "filled", second
        assert executed["signal"] is Signal.LONG
        assert executed["signal_price"] == "1.1002"
        assert executed["candle_time"] == "2026-10-13T11:41:00Z"
    else:
        assert second["status"] == "entry_tracking", second
        assert not executed
    assert executor.global_signal_entry_tracking["EUR_USD"]["status"] == (
        "triggered" if scenario == "replacement" else "tracking"
    )
    if scenario == "replacement":
        assert (
            executor.global_signal_entry_tracking["EUR_USD"]["replacementCount"]
            == 1
        )
        assert executor.entry_retries == {}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("daily_close", "ema_filter_enabled", "entry_expected"),
    [
        ("1.05", True, True),
        ("1.2", True, False),
        ("1.2", False, True),
    ],
)
async def test_global_signal_replaces_strategy_entry_signal_with_daily_ema7_filter(
    monkeypatch,
    daily_close,
    ema_filter_enabled,
    entry_expected,
) -> None:
    client = FakeOandaClient(_global_signal_candles(
        "long",
        start=datetime(2026, 10, 3, 13, 0, tzinfo=UTC),
        candles_before=15,
        candles_after=3,
    ))
    client.daily_candles = [
        replace(
            candle,
            high=Decimal("1.18"),
            close=Decimal(daily_close),
        )
        for candle in client.daily_candles
    ]
    executor = _executor(client)
    executor.inverse_trailing_entry_enabled = False
    executor.risk_configs["EUR/USD"].update({
        "side": "BOTH",
        "globalSignalEnabled": True,
        "globalSignalEma7FilterEnabled": ema_filter_enabled,
        "globalSignalPrimaryTimeframe": "M15",
        "globalSignalExtremaOrder": 10,
        "globalSignalExitMode": "normal",
        "globalSignalEntryMode": "immediate",
    })

    class StrategyAdapter:
        def signal(self, candles):
            del candles
            raise AssertionError("Global Signal must not evaluate strategy entries")

    async def strategy_adapter(instrument, pair, timeframe, revision, candles):
        del instrument, pair, timeframe, revision, candles
        return StrategyAdapter()

    executed: dict[str, object] = {}

    async def execute_signal(
        pair,
        timeframe,
        instrument,
        candle_time,
        signal,
        side,
        risk,
        account,
        price,
        *,
        signal_price,
        signal_source,
    ):
        del risk, account, price
        executed.update({
            "pair": pair,
            "timeframe": timeframe,
            "instrument": instrument,
            "candle_time": candle_time,
            "signal": signal,
            "side": side,
            "signal_price": signal_price,
            "signal_source": signal_source,
        })
        return {"status": "filled"}

    monkeypatch.setattr(executor, "_strategy_adapter", strategy_adapter)
    monkeypatch.setattr(executor, "_execute_signal_entry", execute_signal)

    result = await executor._run_pair(
        "EUR_USD",
        "EUR/USD",
        "M5",
        {"hyperopt": {}},
        SimpleNamespace(),
        [],
        [],
    )

    if entry_expected:
        assert result["status"] == "filled"
        assert executed["timeframe"] == "M15"
        assert executed["signal"] is Signal.LONG
        assert executed["side"] == "long"
        assert executed["signal_source"] == "global"
    else:
        assert result["signal"] == Signal.FLAT.value
        assert executed == {}


@pytest.mark.parametrize(
    ("direction", "recent_closes", "entry_expected"),
    [
        ("long", ["1.0", "1.01", "1.02", "1.03"], True),
        ("short", ["1.1", "1.09", "1.08", "1.07"], True),
        ("long", ["1.0", "1.03", "1.02", "1.01"], False),
    ],
)
@pytest.mark.asyncio
async def test_global_signal_momentum_filter_only_gates_new_entries(
    monkeypatch,
    direction,
    recent_closes,
    entry_expected,
) -> None:
    client = FakeOandaClient(_global_signal_candles(
        direction,
        start=datetime(2026, 10, 3, 13, 0, tzinfo=UTC),
        candles_before=15,
        candles_after=3,
    ))
    client.candles[-4:] = [
        replace(
            candle,
            open=Decimal(close),
            high=Decimal(close),
            low=Decimal(close),
            close=Decimal(close),
        )
        for candle, close in zip(
            client.candles[-4:],
            recent_closes,
            strict=True,
        )
    ]
    executor = _executor(client)
    executor.inverse_trailing_entry_enabled = False
    executor.risk_configs["EUR/USD"].update({
        "side": "BOTH",
        "globalSignalEnabled": True,
        "globalSignalEma7FilterEnabled": False,
        "globalSignalEntryMomentumFilterEnabled": True,
        "globalSignalPrimaryTimeframe": "M15",
        "globalSignalExtremaOrder": 10,
        "globalSignalExitMode": "normal",
        "globalSignalEntryMode": "immediate",
    })

    class StrategyAdapter:
        def signal(self, candles):
            del candles
            raise AssertionError("Global Signal must not evaluate strategy entries")

    async def strategy_adapter(instrument, pair, timeframe, revision, candles):
        del instrument, pair, timeframe, revision, candles
        return StrategyAdapter()

    executed: list[Signal] = []

    async def execute_signal(
        pair,
        timeframe,
        instrument,
        candle_time,
        signal,
        side,
        risk,
        account,
        price,
        *,
        signal_price,
        signal_source,
    ):
        del pair, timeframe, instrument, candle_time, side, risk, account, price
        del signal_price, signal_source
        executed.append(signal)
        return {"status": "filled"}

    monkeypatch.setattr(executor, "_strategy_adapter", strategy_adapter)
    monkeypatch.setattr(executor, "_execute_signal_entry", execute_signal)

    result = await executor._run_pair(
        "EUR_USD",
        "EUR/USD",
        "M5",
        {"hyperopt": {}},
        SimpleNamespace(),
        [],
        [],
    )

    if entry_expected:
        assert result["status"] == "filled"
        assert executed == [
            Signal.LONG if direction == "long" else Signal.SHORT
        ]
    else:
        assert result["status"] == "no_entry"
        assert "three completed primary-timeframe closes" in result["reason"]
        assert executed == []


@pytest.mark.parametrize(
    ("exit_mode", "unrealized_pl", "expected_status"),
    [
        ("signal", "-5", "no_entry"),
        ("signal", "5", "closed"),
        ("signal", "NaN", "invalid"),
        ("signal_trailing", "-5", "loss_exit_suppressed"),
        ("signal_trailing", "5", "trailing_exit_requested"),
    ],
)
@pytest.mark.asyncio
async def test_global_signal_exit_modes_close_or_trail_without_confusing_the_actions(
    monkeypatch,
    exit_mode: str,
    unrealized_pl: str,
    expected_status: str,
) -> None:
    client = FakeOandaClient(_candles("long"))
    trailing_trade_states: dict[str, dict[str, object]] = {}
    persisted_trailing_states: list[bool] = []
    executor = _executor(
        client,
        trailing_trade_states=trailing_trade_states,
        persist_trailing_trade_states=lambda: persisted_trailing_states.append(True),
    )
    executor.risk_configs["EUR/USD"].update({
        "side": "BOTH",
        "globalSignalEnabled": True,
        "globalSignalEntryMomentumFilterEnabled": True,
        "globalSignalPrimaryTimeframe": "M15",
        "globalSignalExtremaOrder": 10,
        "globalSignalExitMode": exit_mode,
        "globalSignalEntryMode": "immediate",
    })
    client.open_trades = [
        {
            "id": "global-signal-position",
            "instrument": "EUR_USD",
            "currentUnits": "-1000",
            "unrealizedPL": unrealized_pl,
            "tradeClientExtensions": {"tag": "auto"},
        }
    ]
    base_time = datetime(2026, 10, 3, 12, 45, tzinfo=UTC)
    global_candles = [
        OandaCandle(
            time=(base_time + timedelta(minutes=15 * index)).isoformat(),
            complete=True,
            open=Decimal("0.9") if index == 10 else Decimal("1.1"),
            high=Decimal("0.9") if index == 10 else Decimal("1.1"),
            low=Decimal("0.9") if index == 10 else Decimal("1.1"),
            close=Decimal("0.9") if index == 10 else Decimal("1.1"),
            volume=0,
        )
        for index in range(21)
    ]

    async def get_candles(instrument, granularity, *, count):
        del instrument, count
        if granularity == "M15":
            return global_candles
        if granularity == "D":
            return client.daily_candles
        return client.candles

    class StrategyAdapter:
        pass

    async def strategy_adapter(instrument, pair, timeframe, revision, candles):
        del instrument, pair, timeframe, revision, candles
        return StrategyAdapter()

    monkeypatch.setattr(client, "get_candles", get_candles)
    monkeypatch.setattr(executor, "_strategy_adapter", strategy_adapter)
    if expected_status == "invalid":
        with pytest.raises(AutoExecutionError, match="not finite"):
            await executor._run_pair(
                "EUR_USD",
                "EUR/USD",
                "M5",
                {"hyperopt": {}},
                SimpleNamespace(),
                client.open_trades,
                [],
            )
        assert client.closed_trade_ids == []
        return

    result = await executor._run_pair(
        "EUR_USD",
        "EUR/USD",
        "M5",
        {"hyperopt": {}},
        SimpleNamespace(),
        client.open_trades,
        [],
    )

    assert result["status"] == expected_status
    assert client.closed_trade_ids == (
        ["global-signal-position"] if expected_status == "closed" else []
    )
    if exit_mode == "signal_trailing":
        if expected_status == "trailing_exit_requested":
            assert trailing_trade_states["global-signal-position"][
                "globalSignalExitTrailing"
            ] is True
            assert trailing_trade_states["global-signal-position"][
                "globalSignalExitSignalSide"
            ] == "LONG"
            assert persisted_trailing_states == [True]
        else:
            assert trailing_trade_states == {}
            assert persisted_trailing_states == []


@pytest.mark.asyncio
async def test_pre_close_protection_cancels_orders_and_tightens_profitable_trades() -> None:
    client = FakeOandaClient(_candles("long"))
    client.pending_orders = [
        {
            "id": "pending-1",
            "tradeClientExtensions": {"tag": "auto", "id": "auto-pending-1"},
        }
    ]
    client.open_trades = [
        {
            "id": "profit-1",
            "instrument": "EUR_USD",
            "unrealizedPL": "12.50",
            "tradeClientExtensions": {"tag": "auto", "id": "auto-profit-1"},
        },
        {
            "id": "loss-1",
            "instrument": "EUR_USD",
            "unrealizedPL": "-2.00",
            "tradeClientExtensions": {"tag": "auto", "id": "auto-loss-1"},
        },
    ]

    result = await prepare_for_market_close(
        client,
        now=datetime(2026, 10, 16, 18, 0, tzinfo=UTC),
    )

    assert result is not None
    assert result["cancelledOrderIds"] == ["pending-1"]
    assert result["tightenedTradeIds"] == ["profit-1"]
    assert result["profitableTradeCount"] == 1
    assert result["errors"] == []
    assert client.cancelled_order_ids == ["pending-1"]
    assert client.order_modifications == [
        (
            "profit-1",
            {
                "trailing_stop_loss_distance": "0.0002",
                "instrument": "EUR_USD",
            },
        )
    ]


@pytest.mark.asyncio
async def test_pre_close_protection_ignores_manual_trades_and_orders() -> None:
    client = FakeOandaClient(_candles("long"))
    client.pending_orders = [{"id": "manual-pending"}]
    client.open_trades = [
        {
            "id": "manual-profit",
            "instrument": "EUR_USD",
            "unrealizedPL": "12.50",
            "tradeClientExtensions": {"tag": "manual"},
        }
    ]

    result = await prepare_for_market_close(
        client,
        now=datetime(2026, 10, 16, 18, 0, tzinfo=UTC),
    )

    assert result is not None
    assert result["cancelledOrderIds"] == []
    assert result["tightenedTradeIds"] == []
    assert client.cancelled_order_ids == []
    assert client.order_modifications == []


@pytest.mark.asyncio
async def test_fast_trade_ignores_manual_trades() -> None:
    client = FakeOandaClient(_candles("long"))
    client.open_trades = [
        {
            "id": "manual-profit",
            "instrument": "EUR_USD",
            "openTime": "2026-10-03T17:45:00Z",
            "unrealizedPL": "12.50",
            "tradeClientExtensions": {"tag": "manual"},
        }
    ]

    result = await apply_fast_trade(
        client,
        now=datetime(2026, 10, 3, 18, 45, tzinfo=UTC),
    )

    assert result["closedTradeIds"] == []
    assert client.closed_trade_ids == []


@pytest.mark.asyncio
async def test_pre_close_protection_does_not_replace_a_tighter_trailing_stop() -> None:
    client = FakeOandaClient(_candles("long"))
    client.open_trades = [
        {
            "id": "profit-1",
            "instrument": "EUR_USD",
            "unrealizedPL": "12.50",
            "trailingStopLossOrder": {"distance": "0.0001"},
            "tradeClientExtensions": {"tag": "auto", "id": "auto-profit-1"},
        }
    ]

    result = await prepare_for_market_close(
        client,
        now=datetime(2026, 10, 16, 18, 30, tzinfo=UTC),
    )

    assert result is not None
    assert result["tightenedTradeIds"] == []
    assert client.order_modifications == []


@pytest.mark.asyncio
async def test_pre_close_protection_is_inactive_more_than_three_hours_before_close() -> None:
    client = FakeOandaClient(_candles("long"))
    client.pending_orders = [{"id": "pending-1"}]

    result = await prepare_for_market_close(
        client,
        now=datetime(2026, 10, 16, 17, 59, tzinfo=UTC),
    )

    assert result is None
    assert client.cancelled_order_ids == []


@pytest.mark.asyncio
async def test_pre_close_protection_surfaces_cancellation_failures() -> None:
    client = FakeOandaClient(_candles("long"))
    client.pending_orders = [{"id": "pending-1"}]
    client.cancel_order_error = "broker rejected cancellation"

    result = await prepare_for_market_close(
        client,
        now=datetime(2026, 10, 16, 18, 30, tzinfo=UTC),
    )

    assert result is not None
    assert result["cancelledOrderIds"] == []
    assert result["errors"] == [
        "Could not cancel pending order pending-1: broker rejected cancellation"
    ]


@pytest.mark.asyncio
async def test_auto_executor_blocks_entry_at_the_order_submission_boundary(
    monkeypatch,
) -> None:
    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            del cls, tz
            return datetime(2026, 10, 16, 18, 30, tzinfo=UTC)

    client = FakeOandaClient(_candles("long"))
    executor = _executor(client, pre_close_protection_enabled=True)

    async def protected_order_size(*args, **kwargs):
        del args, kwargs
        metadata = (await client.get_instruments(("EUR_USD",)))[0]
        return Decimal("1.09"), None, 100, Decimal("1.1"), metadata

    monkeypatch.setattr("freqtrade.forex.auto_execution.datetime", FrozenDateTime)
    monkeypatch.setattr(executor, "_protected_order_size", protected_order_size)
    price = (await client.get_prices(("EUR_USD",)))[0]
    account = await client.get_account_summary()

    result = await executor._execute_signal_entry(
        "EUR/USD",
        "5m",
        "EUR_USD",
        "2026-10-16T18:25:00+00:00",
        Signal.LONG,
        "long",
        {},
        account,
        price,
        signal_price="1.1",
    )

    assert result["status"] == "blocked"
    assert "final three hours" in str(result["reason"])
    assert client.orders == []


@pytest.mark.asyncio
async def test_modified_oanda_trailing_stop_uses_instrument_precision_and_minimum() -> None:
    requests: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.method == "GET":
            return httpx.Response(
                200,
                json={
                    "instruments": [
                        {
                            "name": "GBP_USD",
                            "displayName": "GBP/USD",
                            "pipLocation": -4,
                            "displayPrecision": 5,
                            "tradeUnitsPrecision": 0,
                            "minimumTradeSize": "1",
                            "minimumTrailingStopDistance": "0.000605",
                            "maximumTrailingStopDistance": "0.01",
                        }
                    ]
                },
            )
        return httpx.Response(
            200,
            json={"trailingStopLossOrderTransaction": {"id": "trailing-1"}},
        )

    async with httpx.AsyncClient(
        base_url=OandaEnvironment.PRACTICE.rest_url,
        transport=httpx.MockTransport(handler),
    ) as http_client:
        async with OandaClient("ignored", "account", http_client=http_client) as client:
            await client.modify_trade_orders(
                "trade-1",
                trailing_stop_loss_distance="0.000602",
                instrument="GBP_USD",
            )

    assert len(requests) == 2
    assert requests[1].content.decode() == (
        '{"stopLoss":null,"trailingStopLoss":{"distance":"0.00061"}}'
    )


@pytest.mark.asyncio
async def test_quote_to_account_conversion_uses_oanda_home_conversion_factors():
    class ConversionClient:
        async def get_pricing(
            self,
            instruments: tuple[str, ...],
            *,
            include_home_conversions: bool,
        ):
            assert instruments == ("GBP_USD",)
            assert include_home_conversions is True
            return OandaPricing(
                prices=(),
                home_conversions={
                    "GBP": OandaHomeConversion(
                        currency="GBP",
                        account_gain=Decimal("1.24"),
                        account_loss=Decimal("1.26"),
                        position_value=Decimal("1.25"),
                    )
                }
            )

    executor = _executor(ConversionClient())

    conversion = await executor._quote_to_account_conversion(
        "GBP",
        "USD",
        preferred_instrument="GBP_USD",
    )

    assert conversion.account_gain == Decimal("1.24")
    assert conversion.account_loss == Decimal("1.26")
    assert conversion.position_value == Decimal("1.25")


@pytest.mark.asyncio
async def test_quote_to_account_conversion_discovers_supported_instrument_for_currency():
    class ConversionClient:
        async def get_instruments(self):
            return [
                OandaInstrument(
                    name="EUR_USD",
                    display_name="EUR/USD",
                    pip_location=-4,
                    display_precision=5,
                    trade_units_precision=0,
                    minimum_trade_size=Decimal(1),
                ),
                OandaInstrument(
                    name="GBP_USD",
                    display_name="GBP/USD",
                    pip_location=-4,
                    display_precision=5,
                    trade_units_precision=0,
                    minimum_trade_size=Decimal(1),
                ),
            ]

        async def get_pricing(
            self,
            instruments: tuple[str, ...],
            *,
            include_home_conversions: bool,
        ):
            assert instruments == ("GBP_USD",)
            assert include_home_conversions is True
            return OandaPricing(
                prices=(),
                home_conversions={
                    "GBP": OandaHomeConversion(
                        currency="GBP",
                        account_gain=Decimal("1.24"),
                        account_loss=Decimal("1.26"),
                        position_value=Decimal("1.25"),
                    )
                }
            )

    executor = _executor(ConversionClient())

    conversion = await executor._quote_to_account_conversion("GBP", "USD")

    assert conversion.position_value == Decimal("1.25")


@pytest.mark.asyncio
async def test_oanda_pricing_endpoint_returns_home_conversion_factors():
    requests: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200,
            json={
                "prices": [],
                "homeConversions": [
                    {
                        "currency": "GBP",
                        "accountGain": "1.24",
                        "accountLoss": "1.26",
                        "positionValue": "1.25",
                    }
                ],
            },
        )

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(
        base_url=OandaEnvironment.PRACTICE.rest_url,
        transport=transport,
    ) as http_client:
        async with OandaClient("token", "account", http_client=http_client) as client:
            pricing = await client.get_pricing(
                ("GBP_USD",),
                include_home_conversions=True,
            )

    assert requests[0].url.params["instruments"] == "GBP_USD"
    assert requests[0].url.params["includeHomeConversions"] == "true"
    assert pricing.home_conversions["GBP"].account_gain == Decimal("1.24")
    assert pricing.home_conversions["GBP"].account_loss == Decimal("1.26")
    assert pricing.home_conversions["GBP"].position_value == Decimal("1.25")


@pytest.mark.asyncio
@pytest.mark.parametrize(("direction", "expected_units"), [("long", 1500), ("short", -1800)])
async def test_approved_long_and_short_signals_submit_signed_protected_oanda_orders(
    direction: str,
    expected_units: int,
    tmp_path,
    monkeypatch,
) -> None:
    _strategy_directory(tmp_path, monkeypatch)
    client = FakeOandaClient(_candles(direction))
    executor = _executor(client)

    results = await executor.run_cycle()

    assert results[0]["signal"] == direction
    assert results[0]["status"] == "filled"
    assert results[0]["signalPrice"] == str(_candles(direction)[-1].close)
    assert datetime.fromisoformat(str(results[0]["generatedAt"])).tzinfo is not None
    assert client.orders[0][0] == ("EUR_USD", expected_units)
    assert client.orders[0][1]["stop_loss_price"] == (
        "1.09720" if direction == "long" else "1.10300"
    )
    assert client.orders[0][1]["take_profit_price"] == (
        "1.1022" if direction == "long" else "1.0980"
    )
    assert client.orders[0][1]["trade_client_extensions"]["tag"] == "auto"
    assert client.orders[0][1]["trade_client_extensions"]["comment"].startswith(
        "entry-signal:strategy:M5|vsl1:"
    )
    assert results[0]["signalSource"] == "strategy"
    assert results[0]["signalTimeframe"] == "M5"


@pytest.mark.asyncio
async def test_order_book_row_sets_entry_risk_price_for_automatic_orders(
    tmp_path,
    monkeypatch,
) -> None:
    _strategy_directory(tmp_path, monkeypatch)
    client = FakeOandaClient(_candles("long"))
    get_prices = client.get_prices

    async def prices_with_multiple_rows(instruments: tuple[str, ...]) -> list[OandaPrice]:
        current = (await get_prices(instruments))[0]
        return [
            replace(
                current,
                asks=(
                    (Decimal("1.1002"), Decimal(1000)),
                    (Decimal("1.1004"), Decimal(1000)),
                ),
                bids=(
                    (Decimal("1.1000"), Decimal(1000)),
                    (Decimal("1.0998"), Decimal(1000)),
                ),
            )
        ]

    client.get_prices = prices_with_multiple_rows
    executor = _executor(client, entry_price_source="order_book_level", order_book_level=2)

    results = await executor.run_cycle()

    assert results[0]["status"] == "filled"
    assert client.orders[0][1]["price"] == "1.09980"
    assert client.orders[0][1]["stop_loss_price"] == "1.09680"
    assert client.orders[0][1]["take_profit_price"] == "1.1018"


@pytest.mark.asyncio
async def test_order_book_entry_reprices_every_ten_minutes_then_uses_market(
    tmp_path,
    monkeypatch,
) -> None:
    _strategy_directory(tmp_path, monkeypatch)
    current_time = datetime(2026, 10, 13, 12, 0, tzinfo=UTC)

    class MovingDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return (
                current_time.astimezone(tz)
                if tz is not None
                else current_time.replace(tzinfo=None)
            )

    monkeypatch.setattr("freqtrade.forex.auto_execution.datetime", MovingDateTime)
    client = FakeOandaClient(_candles("long"))
    get_prices = client.get_prices

    async def prices_with_three_rows(instruments: tuple[str, ...]) -> list[OandaPrice]:
        current = (await get_prices(instruments))[0]
        return [
            replace(
                current,
                asks=(
                    (Decimal("1.1002"), Decimal(1000)),
                    (Decimal("1.1004"), Decimal(1000)),
                    (Decimal("1.1006"), Decimal(1000)),
                ),
                bids=(
                    (Decimal("1.1000"), Decimal(1000)),
                    (Decimal("1.0998"), Decimal(1000)),
                    (Decimal("1.0996"), Decimal(1000)),
                ),
            )
        ]

    async def create_pending_limit(
        instrument: str,
        units: int,
        price: str,
        **kwargs,
    ) -> OandaOrderResult:
        client.orders.append(((instrument, units), {"price": price, **kwargs}))
        client.pending_orders = [
            {
                "id": "row-order",
                "type": "LIMIT",
                "instrument": instrument,
                "units": str(units),
                "price": price,
                "timeInForce": "GTC",
                "positionFill": "DEFAULT",
                "stopLossOnFill": {
                    "timeInForce": "GTC",
                    "price": kwargs["stop_loss_price"],
                },
                "takeProfitOnFill": {
                    "timeInForce": "GTC",
                    "price": kwargs["take_profit_price"],
                },
                "clientExtensions": {"id": kwargs["client_order_id"]},
            }
        ]
        return OandaOrderResult(
            order_id="row-order",
            transaction_id="row-tx",
            fill_price=None,
            units=Decimal(str(units)),
        )

    client.get_prices = prices_with_three_rows
    client.create_limit_order = create_pending_limit
    retries: dict[str, dict[str, object]] = {}
    executor = _executor(
        client,
        entry_price_source="order_book_level",
        order_book_level=3,
        entry_retries=retries,
    )

    initial = await executor.run_cycle()
    assert initial[0]["status"] == "entry_pending"
    assert initial[0]["row"] == 3
    assert client.orders[0][1]["price"] == "1.09960"
    assert client.orders[0][1]["trade_client_extensions"]["comment"].startswith(
        "entry-signal:strategy:M5|vsl1:"
    )
    assert retries["EUR_USD"]["entrySignalComment"] == "entry-signal:strategy:M5"

    current_time += timedelta(minutes=10)
    second_row = await executor.run_cycle()
    assert second_row[0]["status"] == "entry_repriced"
    assert second_row[0]["row"] == 2
    assert second_row[0]["orderId"] == "row-order-replacement-1"
    assert retries["EUR_USD"]["orderId"] == "row-order-replacement-1"
    assert client.modified_orders[-1][1]["existing_order"]["type"] == "LIMIT"
    assert client.modified_orders[-1][1]["price"] == "1.09980"

    current_time += timedelta(minutes=10)
    first_row = await executor.run_cycle()
    assert first_row[0]["status"] == "entry_repriced"
    assert first_row[0]["row"] == 1
    assert client.modified_orders[-1][0] == "row-order-replacement-1"
    assert first_row[0]["orderId"] == "row-order-replacement-1-replacement-2"
    assert client.modified_orders[-1][1]["price"] == "1.10000"

    current_time += timedelta(minutes=10)
    final = await executor.run_cycle()
    assert final[0]["status"] == "filled"
    assert final[0]["finalMarketOrder"] is True
    assert client.orders[-1][1]["trade_client_extensions"]["comment"].startswith(
        "entry-signal:strategy:M5|vsl1:"
    )
    assert client.cancelled_order_ids == ["row-order-replacement-1-replacement-2"]
    assert len(client.orders) == 2
    assert retries == {}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("transaction", "algorithm_version", "replacement_expected"),
    [
        (
            {"type": "ORDER_CANCEL", "orderID": "missing-order"},
            "minute-supertrend-v2",
            True,
        ),
        (
            {"type": "ORDER_CANCEL", "orderID": "missing-order"},
            "minute-candle-v1",
            False,
        ),
        (
            {"type": "ORDER_FILL", "orderID": "missing-order"},
            "minute-supertrend-v2",
            False,
        ),
        (None, "minute-supertrend-v2", False),
    ],
)
async def test_missing_global_signal_pending_order_replacement_requires_confirmed_cancel(
    transaction,
    algorithm_version,
    replacement_expected,
) -> None:
    client = FakeOandaClient(_candles("long"))
    retry = {
        "orderId": "missing-order",
        "clientOrderId": "auto-eur-usd",
        "side": "long",
        "signal": "long",
        "candleTime": "2026-10-13T12:00:00Z",
        "row": 1,
    }
    retries = {"EUR_USD": retry}
    executor = _executor(
        client,
        entry_price_source="order_book_level",
        entry_retries=retries,
    )
    tracker = {
        "status": "triggered",
        "side": "LONG",
        "signalTime": "2026-10-13T11:45:00Z",
        "algorithmVersion": algorithm_version,
        "replacementCount": 0,
    }
    executor.global_signal_entry_tracking["EUR_USD"] = tracker
    if transaction is not None:
        client.order_transactions.append(transaction)
    price = (await client.get_prices(("EUR_USD",)))[0]

    result = await executor._advance_order_book_entry(
        "EUR_USD",
        "EUR/USD",
        "M15",
        price,
        {},
        SimpleNamespace(),
        [],
        retry,
    )

    assert retries == {}
    if replacement_expected:
        assert result is None
        assert tracker["replacementRequested"] is True
    else:
        assert result is not None
        assert result["status"] == "blocked"
        assert tracker.get("replacementRequested") is None


@pytest.mark.asyncio
async def test_order_book_entry_blocks_when_selected_row_is_unavailable(
    tmp_path,
    monkeypatch,
) -> None:
    _strategy_directory(tmp_path, monkeypatch)
    client = FakeOandaClient(_candles("long"))
    executor = _executor(
        client,
        entry_price_source="order_book_level",
        order_book_level=3,
    )

    result = await executor.run_cycle()

    assert result[0]["status"] == "blocked"
    assert "Selected order-book row 3 is unavailable" in str(result[0]["reason"])
    assert client.orders == []


@pytest.mark.asyncio
async def test_approved_hyperopt_strategy_parameters_are_used_for_new_orders(
    tmp_path,
    monkeypatch,
) -> None:
    _strategy_directory(tmp_path, monkeypatch)
    client = FakeOandaClient(_candles("long"))
    executor = _executor(client)
    executor.setup["pair_approved_revisions"]["EUR_USD"]["hyperopt"] = {
        "parameters": {"entry_threshold": 0.2},
    }

    results = await executor.run_cycle()

    assert results[0]["signal"] == "flat"
    assert results[0]["status"] == "no_entry"
    assert client.orders == []


@pytest.mark.asyncio
async def test_setup_risk_fraction_sizes_orders_while_panel_stop_overrides_strategy_stoploss(
    tmp_path,
    monkeypatch,
) -> None:
    _strategy_directory(tmp_path, monkeypatch)
    client = FakeOandaClient(_candles("long"))
    executor = _executor(client, risk_fraction="0.0001")

    results = await executor.run_cycle()

    assert results[0]["status"] == "filled"
    assert client.orders[0][0] == ("EUR_USD", 333)
    assert client.orders[0][1]["stop_loss_price"] == "1.09720"


@pytest.mark.asyncio
async def test_signal_candle_is_processed_at_most_once(
    tmp_path,
    monkeypatch,
) -> None:
    _strategy_directory(tmp_path, monkeypatch)
    client = FakeOandaClient(_candles("long"))
    executor = _executor(client)

    first = await executor.run_cycle()
    second = await executor.run_cycle()

    assert first[0]["status"] == "filled"
    assert second[0]["status"] == "already_processed"
    assert len(client.orders) == 1


@pytest.mark.asyncio
async def test_oanda_quote_error_is_reported_and_same_candle_can_retry(
    tmp_path,
    monkeypatch,
) -> None:
    _strategy_directory(tmp_path, monkeypatch)
    client = FakeOandaClient(_candles("long"))
    get_prices = client.get_prices
    calls = 0

    async def fail_once(instruments: tuple[str, ...]) -> list[OandaPrice]:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise OandaAPIError("OANDA 400: temporary pricing error")
        return await get_prices(instruments)

    client.get_prices = fail_once
    executor = _executor(client)

    first = await executor.run_cycle()
    assert executor.last_processed == {}
    second = await executor.run_cycle()

    assert first[0]["status"] == "blocked"
    assert first[0]["reason"] == "OANDA 400: temporary pricing error"
    assert second[0]["status"] == "filled"
    assert len(client.orders) == 1


@pytest.mark.asyncio
async def test_signal_is_blocked_when_oanda_does_not_return_depth(
    tmp_path,
    monkeypatch,
) -> None:
    _strategy_directory(tmp_path, monkeypatch)
    client = FakeOandaClient(_candles("long"))
    client.get_prices = lambda instruments: _no_depth_quote(instruments)
    executor = _executor(client)

    result = await executor.run_cycle()

    assert result[0]["status"] == "blocked"
    assert result[0]["signal"] == "long"
    assert result[0]["candleTime"] == datetime(2026, 10, 3, 17, 55, tzinfo=UTC).isoformat()
    assert "neither long quote liquidity nor available-unit limits" in str(result[0]["reason"])
    assert client.orders == []


@pytest.mark.asyncio
async def test_auto_execution_uses_quote_liquidity_when_oanda_omits_units_available(
    tmp_path,
    monkeypatch,
) -> None:
    _strategy_directory(tmp_path, monkeypatch)
    client = FakeOandaClient(_candles("long"))
    client.get_prices = lambda instruments: _quote_without_units_available(instruments)
    executor = _executor(client)

    result = await executor.run_cycle()

    assert result[0]["status"] == "filled"
    assert result[0]["units"] == 2500


@pytest.mark.asyncio
async def test_auto_execution_falls_back_to_quote_liquidity_when_side_units_are_omitted(
    tmp_path,
    monkeypatch,
) -> None:
    _strategy_directory(tmp_path, monkeypatch)
    client = FakeOandaClient(_candles("long"))
    client.get_prices = lambda instruments: _quote_without_long_units(instruments)
    executor = _executor(client)

    result = await executor.run_cycle()

    assert result[0]["status"] == "filled"
    assert result[0]["units"] == 2500


@pytest.mark.asyncio
async def test_auto_execution_uses_units_available_when_quote_liquidity_is_missing(
    tmp_path,
    monkeypatch,
) -> None:
    _strategy_directory(tmp_path, monkeypatch)
    client = FakeOandaClient(_candles("long"))
    client.get_prices = lambda instruments: _quote_without_visible_depth(instruments)
    executor = _executor(client)

    result = await executor.run_cycle()

    assert result[0]["status"] == "filled"
    assert result[0]["units"] == 1500


@pytest.mark.asyncio
async def test_automatic_order_prices_protection_from_side_book_vwap(
    tmp_path,
    monkeypatch,
) -> None:
    _strategy_directory(tmp_path, monkeypatch)
    client = FakeOandaClient(_candles("long"))

    async def get_book(instruments: tuple[str, ...]) -> list[OandaPrice]:
        del instruments
        return [
            OandaPrice(
                instrument="EUR_USD",
                time="2026-10-03T18:00:00Z",
                bid=Decimal("1.1000"),
                ask=Decimal("1.1002"),
                bids=((Decimal("1.1000"), Decimal(4000)),),
                asks=(
                    (Decimal("1.1002"), Decimal(1000)),
                    (Decimal("1.1012"), Decimal(1500)),
                ),
                units_available={"default": {"long": "2500", "short": "1800"}},
            )
        ]

    client.get_prices = get_book
    executor = _executor(client)
    executor.setup["pair_approved_revisions"]["EUR_USD"]["hyperopt"] = {
        "stopLoss": {"mode": "pips", "value": "10"},
    }

    result = await executor.run_cycle()

    assert result[0]["status"] == "filled"
    assert client.orders[0][1]["stop_loss_price"] == "1.09780"
    assert client.orders[0][1]["take_profit_price"] == "1.1028"


@pytest.mark.asyncio
async def test_short_order_protection_uses_bid_book_vwap(
    tmp_path,
    monkeypatch,
) -> None:
    _strategy_directory(tmp_path, monkeypatch)
    client = FakeOandaClient(_candles("short"))

    async def get_book(instruments: tuple[str, ...]) -> list[OandaPrice]:
        del instruments
        return [
            OandaPrice(
                instrument="EUR_USD",
                time="2026-10-03T18:00:00Z",
                bid=Decimal("1.1000"),
                ask=Decimal("1.1002"),
                bids=(
                    (Decimal("1.1000"), Decimal(1000)),
                    (Decimal("1.0990"), Decimal(1500)),
                ),
                asks=((Decimal("1.1002"), Decimal(4000)),),
                units_available={"default": {"long": "1500", "short": "2500"}},
            )
        ]

    client.get_prices = get_book
    executor = _executor(client)

    result = await executor.run_cycle()

    assert result[0]["status"] == "filled"
    assert client.orders[0][1]["stop_loss_price"] == "1.10240"
    assert client.orders[0][1]["take_profit_price"] == "1.0974"


@pytest.mark.asyncio
async def test_hyperopt_trailing_stop_does_not_manage_existing_open_trade(
    tmp_path,
    monkeypatch,
) -> None:
    _strategy_directory(tmp_path, monkeypatch)
    client = FakeOandaClient(_candles("long"))
    get_instruments = client.get_instruments

    async def instrument_with_trailing_constraints(instruments: tuple[str, ...]):
        metadata = (await get_instruments(instruments))[0]
        return [
            OandaInstrument(
                name=metadata.name,
                display_name=metadata.display_name,
                pip_location=metadata.pip_location,
                display_precision=metadata.display_precision,
                trade_units_precision=metadata.trade_units_precision,
                minimum_trade_size=metadata.minimum_trade_size,
                base_currency=metadata.base_currency,
                quote_currency=metadata.quote_currency,
                margin_rate=metadata.margin_rate,
                minimum_trailing_stop_distance=Decimal("0.000605"),
                maximum_trailing_stop_distance=Decimal("0.01"),
            )
        ]

    client.get_instruments = instrument_with_trailing_constraints
    executor = _executor(client)
    executor.setup["pair_approved_revisions"]["EUR_USD"]["hyperopt"] = {
        "stopLoss": {"mode": "pips", "value": "6.02"},
        "trailingStopLoss": True,
    }
    executor.risk_configs["EUR/USD"]["stopLoss"] = None
    client.open_trades = [
        {
            "id": "auto-trailing",
            "instrument": "EUR_USD",
            "currentUnits": "1000",
            "price": "1.0990",
            "tradeClientExtensions": {"tag": "auto"},
        }
    ]

    result = await executor.run_cycle()

    assert result[0]["status"] == "blocked"
    assert client.order_modifications == []
    assert client.orders == []


@pytest.mark.asyncio
async def test_hyperopt_trailing_stop_setting_does_not_block_non_pip_stop_configuration(
    tmp_path,
    monkeypatch,
) -> None:
    _strategy_directory(tmp_path, monkeypatch)
    client = FakeOandaClient(_candles("long"))
    executor = _executor(client)
    executor.setup["pair_approved_revisions"]["EUR_USD"]["hyperopt"] = {
        "stopLoss": {"mode": "percent", "value": "1"},
        "trailingStopLoss": True,
    }
    executor.risk_configs["EUR/USD"]["stopLoss"] = None

    result = await executor.run_cycle()

    assert result[0]["status"] == "filled"
    assert client.orders[0][1]["trailing_stop_loss_distance"] is None


@pytest.mark.asyncio
async def test_automatic_order_rejection_reports_signal_and_candle(
    tmp_path,
    monkeypatch,
) -> None:
    _strategy_directory(tmp_path, monkeypatch)
    client = FakeOandaClient(_candles("long"))

    async def reject_order(*args, **kwargs):
        del args, kwargs
        raise OandaAPIError("OANDA rejected trailing stop precision")

    client.create_market_order = reject_order
    executor = _executor(client)

    result = await executor.run_cycle()

    assert result[0]["status"] == "blocked"
    assert result[0]["signal"] == "long"
    assert result[0]["candleTime"] == datetime(2026, 10, 3, 17, 55, tzinfo=UTC).isoformat()
    assert "precision" in str(result[0]["reason"])


@pytest.mark.asyncio
async def test_filled_result_reports_oanda_fill_units(
    tmp_path,
    monkeypatch,
) -> None:
    _strategy_directory(tmp_path, monkeypatch)
    client = FakeOandaClient(_candles("long"))

    async def filled_with_different_units(*args, **kwargs) -> OandaOrderResult:
        client.orders.append((args, kwargs))
        return OandaOrderResult(
            order_id="order-1",
            transaction_id="transaction-1",
            fill_price=Decimal("1.1001"),
            units=Decimal("303555"),
        )

    client.create_market_order = filled_with_different_units
    executor = _executor(client)

    result = await executor.run_cycle()

    assert result[0]["status"] == "filled"
    assert result[0]["units"] == 303555


@pytest.mark.asyncio
async def test_automatic_order_respects_panel_units_exposure_cap(
    tmp_path,
    monkeypatch,
) -> None:
    _strategy_directory(tmp_path, monkeypatch)
    client = FakeOandaClient(_candles("short"))
    executor = _executor(client)
    executor.risk_configs["EUR/USD"]["maxExposure"] = "1200"
    executor.risk_configs["EUR/USD"]["maxExposureMode"] = "units"

    results = await executor.run_cycle()

    assert results[0]["status"] == "filled"
    assert client.orders[0][0] == ("EUR_USD", -1200)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("maximum_order_units", "maximum_position_size", "position_units", "expected_units"),
    [
        (Decimal(500), Decimal(0), Decimal(0), -500),
        (Decimal(5000), Decimal(1000), Decimal(-750), -250),
    ],
)
async def test_automatic_order_respects_oanda_instrument_unit_limits(
    tmp_path,
    monkeypatch,
    maximum_order_units,
    maximum_position_size,
    position_units,
    expected_units,
) -> None:
    _strategy_directory(tmp_path, monkeypatch)
    client = FakeOandaClient(_candles("short"))
    client.open_positions = [
        OandaPosition(
            instrument="EUR_USD",
            net_units=position_units,
            long_units=max(position_units, Decimal(0)),
            short_units=min(position_units, Decimal(0)),
            average_price=None,
            unrealized_pl=Decimal(0),
        )
    ]
    original_get_instruments = client.get_instruments

    async def instruments_with_unit_limits(instruments):
        metadata = await original_get_instruments(instruments)
        return [replace(
            metadata[0],
            maximum_order_units=maximum_order_units,
            maximum_position_size=maximum_position_size,
        )]

    client.get_instruments = instruments_with_unit_limits
    executor = _executor(client)

    results = await executor.run_cycle()

    assert results[0]["status"] == "filled"
    assert client.orders[0][0] == ("EUR_USD", expected_units)
    assert client.open_positions_requests == (1 if maximum_position_size > 0 else 0)


@pytest.mark.asyncio
async def test_automatic_order_respects_available_margin_percent_cap(
    tmp_path,
    monkeypatch,
) -> None:
    _strategy_directory(tmp_path, monkeypatch)
    client = FakeOandaClient(_candles("short"))
    executor = _executor(client)
    executor.risk_configs["EUR/USD"]["maxExposure"] = "0.1"
    executor.risk_configs["EUR/USD"]["maxExposureMode"] = "margin_percent"

    results = await executor.run_cycle()

    assert results[0]["status"] == "filled"
    assert client.orders[0][0] == ("EUR_USD", -409)


@pytest.mark.asyncio
async def test_automatic_order_uses_gbp_margin_cap_and_panel_stop_over_strategy_trailing(
    tmp_path,
    monkeypatch,
) -> None:
    _strategy_directory(tmp_path, monkeypatch)
    client = FakeOandaClient(_candles("long"))
    executor = _executor(client)
    executor.setup["pair_approved_revisions"]["EUR_USD"]["hyperopt"] = {
        "trailingStopLoss": True,
        "stopLoss": {"mode": "pips", "value": "40"},
    }
    executor.risk_configs["EUR/USD"]["maxExposure"] = "1"
    executor.risk_configs["EUR/USD"]["maxExposureMode"] = "margin_gbp"

    async def gbp_to_usd(
        source_currency: str | None,
        account_currency: str,
        *,
        preferred_instrument: str | None = None,
    ) -> OandaHomeConversion:
        del preferred_instrument
        if source_currency == "GBP" and account_currency == "USD":
            return OandaHomeConversion(
                currency="GBP",
                account_gain=Decimal("1.25"),
                account_loss=Decimal("1.25"),
                position_value=Decimal("1.25"),
            )
        return OandaHomeConversion(
            currency=account_currency,
            account_gain=Decimal(1),
            account_loss=Decimal(1),
            position_value=Decimal(1),
        )

    executor._quote_to_account_conversion = gbp_to_usd

    results = await executor.run_cycle()

    assert results[0]["status"] == "filled"
    assert client.orders[0][0] == ("EUR_USD", 56)
    assert client.orders[0][1]["stop_loss_price"] == "1.09720"
    assert client.orders[0][1]["trailing_stop_loss_distance"] is None


@pytest.mark.asyncio
async def test_none_side_blocks_new_automatic_entries(
    tmp_path,
    monkeypatch,
) -> None:
    _strategy_directory(tmp_path, monkeypatch)
    client = FakeOandaClient(_candles("long"))
    executor = _executor(client)
    executor.risk_configs["EUR/USD"]["side"] = "NONE"

    results = await executor.run_cycle()

    assert results[0]["status"] == "blocked"
    assert "does not allow long" in str(results[0]["reason"])
    assert client.orders == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("direction", "filter_direction", "expected_status", "expected_side"),
    [
        ("long", "up", "filled", "LONG"),
        ("short", "down", "filled", "SHORT"),
        ("long", "warmup", "filled", "LONG"),
        ("long", "down", "filled", "LONG"),
    ],
)
async def test_auto_entries_ignore_pair_supertrend_direction_filter(
    tmp_path,
    monkeypatch,
    direction,
    filter_direction,
    expected_status,
    expected_side,
) -> None:
    _strategy_directory(tmp_path, monkeypatch)
    client = FakeOandaClient(_candles(direction))
    executor = _executor(client)
    executor.risk_configs["EUR/USD"].update({
        "side": "AUTO",
        "supertrendTimeframe": "H1",
    })
    filter_count = 9 if filter_direction == "warmup" else 200
    filter_start = datetime(2026, 10, 3, 18, tzinfo=UTC) - timedelta(hours=filter_count)
    higher_candles = []
    for index in range(filter_count):
        close = Decimal("1.1")
        high = Decimal("1.101")
        low = Decimal("1.099")
        if filter_direction == "down" and index >= 180:
            decline = min(index - 179, 10)
            close = Decimal("1.1") - Decimal(decline) * Decimal("0.01")
            high = close + Decimal("0.001")
            low = close - Decimal("0.001")
        higher_candles.append(OandaCandle(
            time=(filter_start + timedelta(hours=index)).isoformat(),
            complete=True,
            open=close,
            high=high,
            low=low,
            close=close,
            volume=0,
        ))

    async def candles_by_granularity(instrument, granularity, *, count):
        client.candle_requests.append((instrument, granularity, count))
        return client.candles if granularity == "M5" else higher_candles

    client.get_candles = candles_by_granularity

    results = await executor.run_cycle()

    assert results[0]["signal"] == direction
    assert results[0]["status"] == expected_status
    if expected_status == "blocked":
        assert results[0]["supertrendRejected"] is True
        assert results[0]["approvedSide"] == expected_side
        assert client.orders == []
    else:
        assert expected_side == direction.upper()
        assert client.orders[0][0] == ("EUR_USD", 1500 if direction == "long" else -1800)
    assert [granularity for _, granularity, _ in client.candle_requests] == ["M5"]


@pytest.mark.asyncio
async def test_opposite_signal_closes_automated_trade_before_reversing(
    tmp_path,
    monkeypatch,
) -> None:
    _strategy_directory(tmp_path, monkeypatch)
    client = FakeOandaClient(_candles("short"))
    client.open_trades = [
        {
            "id": "trade-1",
            "instrument": "EUR_USD",
            "currentUnits": "1000",
            "tradeClientExtensions": {"tag": "auto"},
        }
    ]
    executor = _executor(client)
    executor.risk_configs["EUR/USD"]["takeProfit"] = "30"

    results = await executor.run_cycle()

    assert client.closed_trade_ids == ["trade-1"]
    assert len(client.orders) == 1
    assert client.orders[0][0] == ("EUR_USD", -1800)
    assert results[0]["status"] == "filled"


@pytest.mark.asyncio
async def test_opposite_signal_does_not_reverse_when_close_is_not_filled(
    tmp_path,
    monkeypatch,
) -> None:
    _strategy_directory(tmp_path, monkeypatch)
    client = FakeOandaClient(_candles("short"))
    client.open_trades = [
        {
            "id": "trade-1",
            "instrument": "EUR_USD",
            "currentUnits": "1000",
            "tradeClientExtensions": {"tag": "auto"},
        }
    ]
    client.close_result = {"orderCancelTransaction": {"reason": "MARKET_HALTED"}}
    executor = _executor(client)

    results = await executor.run_cycle()

    assert results[0]["status"] == "close_not_filled"
    assert client.orders == []


@pytest.mark.asyncio
async def test_approved_optimized_stop_distance_overrides_risk_config(
    tmp_path,
    monkeypatch,
) -> None:
    _strategy_directory(tmp_path, monkeypatch)
    client = FakeOandaClient(_candles("long"))
    executor = _executor(client)
    executor.setup["pair_approved_revisions"]["EUR_USD"]["hyperopt"] = {
        "stopLoss": {"mode": "pips", "value": "5.0", "optimized": True},
    }
    executor.risk_configs["EUR/USD"]["stopLossSource"] = "approved-hyperopt"

    results = await executor.run_cycle()

    assert results[0]["status"] == "filled"
    assert Decimal(client.orders[0][1]["stop_loss_price"]) == Decimal("1.0987")


@pytest.mark.asyncio
async def test_auto_executor_leaves_open_trade_trailing_to_account_manager(
    tmp_path,
    monkeypatch,
) -> None:
    _strategy_directory(tmp_path, monkeypatch)
    client = FakeOandaClient(_candles("long"))
    client.open_trades = [
        {
            "id": "auto-trailing",
            "instrument": "EUR_USD",
            "currentUnits": "1000",
            "price": "1.0999",
            "tradeClientExtensions": {"tag": "auto"},
        }
    ]
    executor = _executor(client)
    executor.setup["pair_approved_revisions"]["EUR_USD"]["hyperopt"] = {
        "stopLoss": {"mode": "pips", "value": "5.0", "optimized": True},
        "trailingStopLoss": True,
    }

    results = await executor.run_cycle()

    assert results[0]["status"] == "blocked"
    assert client.order_modifications == []
    assert client.open_trades[0]["price"] == "1.0999"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("profit_buffer_pips", "entry_price"),
    [
        ("1", "1.09971"),
        ("1", "1.09970"),
        ("4", "1.09941"),
        ("4", "1.09940"),
    ],
)
async def test_hyperopt_does_not_activate_open_trade_trailing_stop(
    tmp_path,
    monkeypatch,
    profit_buffer_pips,
    entry_price,
) -> None:
    _strategy_directory(tmp_path, monkeypatch)
    client = FakeOandaClient(
        _candles("long"),
        minimum_trailing_stop_distance=Decimal("0.0002"),
    )
    client.open_trades = [
        {
            "id": "auto-early-trailing",
            "instrument": "EUR_USD",
            "currentUnits": "1000",
            "price": entry_price,
            "tradeClientExtensions": {"tag": "auto"},
        }
    ]
    executor = _executor(client)
    executor.setup["pair_approved_revisions"]["EUR_USD"]["hyperopt"] = {
        "stopLoss": {"mode": "pips", "value": "40"},
        "trailingStopLoss": True,
    }
    executor.risk_configs["EUR/USD"]["trailingProfitBufferPips"] = profit_buffer_pips

    results = await executor.run_cycle()

    assert results[0]["status"] == "blocked"
    assert client.order_modifications == []


@pytest.mark.asyncio
async def test_hyperopt_does_not_activate_short_open_trade_trailing_stop(
    tmp_path,
    monkeypatch,
) -> None:
    _strategy_directory(tmp_path, monkeypatch)
    client = FakeOandaClient(_candles("short"))
    client.open_trades = [
        {
            "id": "auto-short-trailing",
            "instrument": "EUR_USD",
            "currentUnits": "-1000",
            "price": "1.1012",
            "tradeClientExtensions": {"tag": "auto"},
        }
    ]
    executor = _executor(client)
    executor.setup["pair_approved_revisions"]["EUR_USD"]["hyperopt"] = {
        "stopLoss": {"mode": "pips", "value": "5.0", "optimized": True},
        "trailingStopLoss": True,
    }

    results = await executor.run_cycle()

    assert results[0]["status"] == "blocked"
    assert client.order_modifications == []


@pytest.mark.asyncio
async def test_hyperopt_does_not_update_existing_trailing_stop(
    tmp_path,
    monkeypatch,
) -> None:
    _strategy_directory(tmp_path, monkeypatch)
    client = FakeOandaClient(_candles("long"))
    client.open_trades = [
        {
            "id": "auto-trailing",
            "instrument": "EUR_USD",
            "currentUnits": "1000",
            "price": "1.0989",
            "trailingStopLossOrder": {
                "id": "existing-trailing",
                "distance": "0.002",
                "trailingStopValue": "1.0980",
            },
            "tradeClientExtensions": {"tag": "auto"},
        }
    ]
    executor = _executor(client)
    executor.setup["pair_approved_revisions"]["EUR_USD"]["hyperopt"] = {
        "stopLoss": {"mode": "pips", "value": "40"},
        "trailingStopLoss": True,
    }

    results = await executor.run_cycle()

    assert results[0]["status"] == "blocked"
    assert client.order_modifications == []


@pytest.mark.asyncio
async def test_adaptive_distance_never_moves_existing_stop_backwards(
    tmp_path,
    monkeypatch,
) -> None:
    _strategy_directory(tmp_path, monkeypatch)
    client = FakeOandaClient(_candles("long"))
    client.open_trades = [
        {
            "id": "auto-trailing",
            "instrument": "EUR_USD",
            "currentUnits": "1000",
            "price": "1.0990",
            "trailingStopLossOrder": {
                "id": "existing-trailing",
                "distance": "0.0005",
                "trailingStopValue": "1.0999",
            },
            "tradeClientExtensions": {"tag": "auto"},
        }
    ]
    executor = _executor(client)
    executor.setup["pair_approved_revisions"]["EUR_USD"]["hyperopt"] = {
        "stopLoss": {"mode": "pips", "value": "5.0", "optimized": True},
        "trailingStopLoss": True,
    }

    await executor.run_cycle()

    assert client.order_modifications == []


def test_trailing_profile_decays_activation_and_gap_together() -> None:
    opening = trailing_profile(0, 45, Decimal("6"), Decimal("12"))
    halfway = trailing_profile(1350, 45, Decimal("6"), Decimal("12"))
    cycle_end = trailing_profile(2700, 45, Decimal("6"), Decimal("12"))

    assert opening.activation_offset_pips == Decimal("6")
    assert opening.gap_pips == Decimal("12")
    assert halfway.activation_offset_pips == Decimal("3")
    assert halfway.gap_pips == Decimal("6")
    assert cycle_end.activation_offset_pips == Decimal(0)
    assert cycle_end.gap_pips == Decimal(0)


@pytest.mark.asyncio
async def test_hyperopt_does_not_change_existing_trailing_gap(
    tmp_path,
    monkeypatch,
) -> None:
    _strategy_directory(tmp_path, monkeypatch)
    client = FakeOandaClient(_candles("long"))
    client.open_trades = [
        {
            "id": "auto-trailing",
            "instrument": "EUR_USD",
            "currentUnits": "1000",
            "price": "1.0970",
            "trailingStopLossOrder": {
                "id": "existing-trailing",
                "distance": "0.0002",
                "trailingStopValue": "1.0988",
            },
            "tradeClientExtensions": {"tag": "auto"},
        }
    ]
    executor = _executor(client)
    executor.setup["pair_approved_revisions"]["EUR_USD"]["hyperopt"] = {
        "stopLoss": {"mode": "pips", "value": "40"},
        "trailingStopLoss": True,
    }

    results = await executor.run_cycle()

    assert results[0]["status"] == "blocked"
    assert client.order_modifications == []


def test_adaptive_trailing_distance_responds_to_pair_volatility() -> None:
    instrument = OandaInstrument(
        name="EUR_USD",
        display_name="EUR/USD",
        pip_location=-4,
        display_precision=5,
        trade_units_precision=0,
        minimum_trade_size=Decimal(1),
    )
    start = datetime(2026, 10, 3, 17, 45, tzinfo=UTC)

    def candle_frame(range_size: str):
        half_range = Decimal(range_size)
        candles = [
            OandaCandle(
                time=(start + timedelta(minutes=index * 5)).isoformat().replace(
                    "+00:00", "Z"
                ),
                complete=True,
                open=Decimal("1.1000"),
                high=Decimal("1.1000") + half_range,
                low=Decimal("1.1000") - half_range,
                close=Decimal("1.1000"),
                volume=0,
            )
            for index in range(15)
        ]
        return _candle_frame(candles)

    gap_pips = Decimal("20")
    quiet_market_distance = adaptive_trailing_distance(
        candle_frame("0.0001"),
        instrument,
        gap_pips=gap_pips,
        profit_pips=Decimal(40),
        activation_offset_pips=Decimal(2),
    )
    volatile_market_distance = adaptive_trailing_distance(
        candle_frame("0.001"),
        instrument,
        gap_pips=gap_pips,
        profit_pips=Decimal(40),
        activation_offset_pips=Decimal(2),
    )

    assert quiet_market_distance < volatile_market_distance <= gap_pips * instrument.pip_size


@pytest.mark.asyncio
@pytest.mark.parametrize("trailing_enabled", [True, False])
async def test_approved_trailing_stop_flag_controls_oanda_order_protection(
    tmp_path,
    monkeypatch,
    trailing_enabled,
) -> None:
    _strategy_directory(tmp_path, monkeypatch)
    client = FakeOandaClient(_candles("long"))
    executor = _executor(client)
    executor.setup["pair_approved_revisions"]["EUR_USD"]["hyperopt"] = {
        "stopLoss": {"mode": "pips", "value": "5.0", "optimized": True},
        "trailingStopLoss": trailing_enabled,
    }
    executor.risk_configs["EUR/USD"]["stopLoss"] = None

    results = await executor.run_cycle()

    assert results[0]["status"] == "filled"
    assert Decimal(client.orders[0][1]["stop_loss_price"]) == Decimal("1.0987")
    assert client.orders[0][1]["trailing_stop_loss_distance"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("roi_enabled", [True, False])
async def test_approved_minimal_roi_closes_profitable_automated_trade(
    tmp_path,
    monkeypatch,
    roi_enabled,
) -> None:
    _strategy_directory(tmp_path, monkeypatch)
    client = FakeOandaClient(_candles("long"))
    client.open_trades = [
        {
            "id": "trade-roi",
            "instrument": "EUR_USD",
            "currentUnits": "1000",
            "price": "1.0990",
            "openTime": "2026-10-03T17:45:00Z",
            "tradeClientExtensions": {"tag": "auto"},
        }
    ]
    executor = _executor(client)
    executor.risk_configs["EUR/USD"]["takeProfit"] = None
    executor.setup["pair_approved_revisions"]["EUR_USD"]["hyperopt"] = {
        "minimal_roi": {"0": 0.0005},
        "optimizeRoi": roi_enabled,
    }

    results = await executor.run_cycle()

    assert client.closed_trade_ids == (["trade-roi"] if roi_enabled else [])
    assert client.orders == []
    if roi_enabled:
        assert results[0]["status"] == "closed"


@pytest.mark.asyncio
@pytest.mark.parametrize("strategy_exit_signal_enabled", [True, False])
@pytest.mark.parametrize("legacy_exit_signal_setting", [True, False])
async def test_legacy_exit_signal_setting_does_not_override_strategy(
    tmp_path,
    monkeypatch,
    strategy_exit_signal_enabled,
    legacy_exit_signal_setting,
) -> None:
    _strategy_directory(
        tmp_path, monkeypatch, use_exit_signal=strategy_exit_signal_enabled
    )
    client = FakeOandaClient(_candles("long"))
    client.open_trades = [
        {
            "id": "trade-exit-signal",
            "instrument": "EUR_USD",
            "currentUnits": "1000",
            "price": "1.0990",
            "openTime": "2026-10-03T17:45:00Z",
            "tradeClientExtensions": {"tag": "auto"},
        }
    ]
    executor = _executor(client)
    executor.risk_configs["EUR/USD"]["takeProfit"] = None
    executor.setup["pair_approved_revisions"]["EUR_USD"]["hyperopt"] = {
        "useExitSignal": legacy_exit_signal_setting,
        "optimizeRoi": False,
    }
    monkeypatch.setattr(
        "freqtrade.forex.auto_execution.FreqtradeStrategyAdapter.exit_signal",
        lambda self, candles, side: True,
    )

    await executor.run_cycle()

    assert client.closed_trade_ids == (
        ["trade-exit-signal"] if strategy_exit_signal_enabled else []
    )


@pytest.mark.asyncio
async def test_legacy_disabled_exit_signals_do_not_prevent_strategy_reversal_exit(
    tmp_path,
    monkeypatch,
) -> None:
    _strategy_directory(tmp_path, monkeypatch)
    client = FakeOandaClient(_candles("short"))
    client.open_trades = [
        {
            "id": "trade-reversal",
            "instrument": "EUR_USD",
            "currentUnits": "1000",
            "price": "1.0990",
            "openTime": "2026-10-03T17:45:00Z",
            "tradeClientExtensions": {"tag": "auto"},
        }
    ]
    executor = _executor(client)
    executor.risk_configs["EUR/USD"]["takeProfit"] = None
    executor.setup["pair_approved_revisions"]["EUR_USD"]["hyperopt"] = {
        "useExitSignal": False,
        "optimizeRoi": False,
    }
    monkeypatch.setattr(
        "freqtrade.forex.auto_execution.FreqtradeStrategyAdapter.exit_signal",
        lambda self, candles, side: False,
    )

    await executor.run_cycle()

    assert client.closed_trade_ids == ["trade-reversal"]
    assert len(client.orders) == 1
    assert client.orders[0][0][1] < 0


@pytest.mark.asyncio
@pytest.mark.parametrize("exit_trigger", ["strategy", "roi"])
async def test_configured_take_profit_suppresses_strategy_and_roi_exits(
    tmp_path,
    monkeypatch,
    exit_trigger,
) -> None:
    _strategy_directory(tmp_path, monkeypatch)
    client = FakeOandaClient(_candles("long"))
    client.open_trades = [
        {
            "id": "trade-take-profit",
            "instrument": "EUR_USD",
            "currentUnits": "1000",
            "price": "1.0990",
            "openTime": "2026-10-03T17:45:00Z",
            "tradeClientExtensions": {"tag": "auto"},
        }
    ]
    executor = _executor(client)
    executor.risk_configs["EUR/USD"]["takeProfit"] = "30"
    if exit_trigger == "strategy":
        monkeypatch.setattr(
            "freqtrade.forex.auto_execution.FreqtradeStrategyAdapter.exit_signal",
            lambda self, candles, side: True,
        )
    else:
        executor.setup["pair_approved_revisions"]["EUR_USD"]["hyperopt"] = {
            "minimal_roi": {"0": 0.0005},
        }

    results = await executor.run_cycle()

    assert client.closed_trade_ids == []
    assert results[0]["status"] == "blocked"
    assert client.orders == []


async def _no_depth_quote(instruments: tuple[str, ...]) -> list[OandaPrice]:
    del instruments
    return [
        OandaPrice(
            instrument="EUR_USD",
            time="2026-10-03T18:00:00Z",
            bid=Decimal("1.1000"),
            ask=Decimal("1.1002"),
        )
    ]


async def _quote_without_units_available(
    instruments: tuple[str, ...],
) -> list[OandaPrice]:
    del instruments
    return [
        OandaPrice(
            instrument="EUR_USD",
            time="2026-10-03T18:00:00Z",
            bid=Decimal("1.1000"),
            ask=Decimal("1.1002"),
            bids=((Decimal("1.1000"), Decimal(4000)),),
            asks=((Decimal("1.1002"), Decimal(2500)),),
        )
    ]


async def _quote_without_visible_depth(
    instruments: tuple[str, ...],
) -> list[OandaPrice]:
    del instruments
    return [
        OandaPrice(
            instrument="EUR_USD",
            time="2026-10-03T18:00:00Z",
            bid=Decimal("1.1000"),
            ask=Decimal("1.1002"),
            units_available={"default": {"long": "1500", "short": "1800"}},
        )
    ]


async def _quote_without_long_units(
    instruments: tuple[str, ...],
) -> list[OandaPrice]:
    del instruments
    return [
        OandaPrice(
            instrument="EUR_USD",
            time="2026-10-03T18:00:00Z",
            bid=Decimal("1.1000"),
            ask=Decimal("1.1002"),
            bids=((Decimal("1.1000"), Decimal(4000)),),
            asks=((Decimal("1.1002"), Decimal(2500)),),
            units_available={"default": {"short": "1800"}},
        )
    ]


def test_live_execution_requires_the_live_account_mode(monkeypatch) -> None:
    with pytest.raises(AutoExecutionError, match="environment and execution mode"):
        OandaAutoStrategyExecutor(
            FakeOandaClient(_candles("long")),
            OandaSettings(
                "token",
                "test-account",
                environment=OandaEnvironment.LIVE,
                execution_mode="practice",
                live_trading_approved=True,
            ),
            {},
            {},
        )


@pytest.mark.asyncio
async def test_find_recent_signal_returns_the_nearest_directional_signal(
    tmp_path,
    monkeypatch,
) -> None:
    _strategy_directory(tmp_path, monkeypatch)
    closes = [
        Decimal("1.0"),
        Decimal("1.0"),
        Decimal("1.1"),
        Decimal("1.1"),
        Decimal("1.0"),
        Decimal("1.0"),
    ]
    start = datetime(2026, 10, 3, 17, 45, tzinfo=UTC)
    candles = [
        OandaCandle(
            time=(start + timedelta(minutes=5 * index)).isoformat().replace("+00:00", "Z"),
            complete=True,
            open=close,
            high=close,
            low=close,
            close=close,
            volume=0,
        )
        for index, close in enumerate(closes)
    ]
    client = FakeOandaClient(candles)
    executor = _executor(client)

    result = await executor.find_recent_signal("EUR/USD")

    assert result == {
        "pair": "EUR/USD",
        "timeframe": "5m",
        "signal": "short",
        "candleTime": candles[4].time.replace("Z", "+00:00"),
        "signalPrice": "1.0",
        "candlesBack": 1,
    }
    assert client.candle_requests == [("EUR_USD", "M5", 500)]


@pytest.mark.asyncio
async def test_find_recent_signal_does_not_search_beyond_200_candles(
    tmp_path,
    monkeypatch,
) -> None:
    _strategy_directory(tmp_path, monkeypatch)
    closes = [Decimal("1.0"), Decimal("1.0"), Decimal("1.1")]
    closes.extend([Decimal("1.1")] * 200)
    start = datetime(2026, 10, 3, 17, 45, tzinfo=UTC)
    candles = [
        OandaCandle(
            time=(start + timedelta(minutes=5 * index)).isoformat().replace("+00:00", "Z"),
            complete=True,
            open=close,
            high=close,
            low=close,
            close=close,
            volume=0,
        )
        for index, close in enumerate(closes)
    ]
    executor = _executor(FakeOandaClient(candles))

    result = await executor.find_recent_signal("EUR/USD")

    assert result["signal"] == "flat"
    assert result["searchedCandles"] == 200


def test_recent_signal_api_returns_signal_and_live_price(
    tmp_path,
    monkeypatch,
) -> None:
    _strategy_directory(tmp_path, monkeypatch)
    setup_path = tmp_path / "config.json"
    setup_path.write_text(
        json.dumps(
            {
                "pair_approved_revisions": {
                    "EUR_USD": {
                        "pair": "EUR/USD",
                        "timeframe": "5m",
                        "strategyClass": "AutoTestStrategy",
                    }
                },
                "pair_strategies": {"EUR_USD": "AutoTestStrategy"},
                "pair_timeframes": {"EUR_USD": "5m"},
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("OANDA_CONFIG_PATH", str(setup_path))
    monkeypatch.setenv("OANDA_TOKEN", "test-token")
    monkeypatch.setenv("OANDA_ACCOUNT_ID", "test-account")
    monkeypatch.setenv("OANDA_ENVIRONMENT", "practice")
    monkeypatch.setenv("OANDA_EXECUTION_MODE", "practice")
    monkeypatch.setenv("OANDA_INSTRUMENTS", "EUR_USD")
    monkeypatch.setenv("OANDA_AUTO_EXECUTION_STATE_PATH", str(tmp_path / "execution.json"))
    fake_client = FakeOandaClient(_candles("long"))

    class FakeOandaClientContext:
        async def __aenter__(self):
            return fake_client

        async def __aexit__(self, *_args):
            return None

    monkeypatch.setattr(
        "freqtrade.forex.api.OandaClient",
        lambda *_args, **_kwargs: FakeOandaClientContext(),
    )

    with TestClient(create_app(tmp_path / "api.sqlite")) as client:
        response = client.get("/api/v1/strategy/recent-signal?pair=EUR%2FUSD")

    assert response.status_code == 200
    assert response.json()["signal"] == "long"
    assert response.json()["signalPrice"] == "1.1"
    assert response.json()["currentPrice"] == "1.1000"
    assert response.json()["candlesBack"] == 0


def test_auto_execution_api_requires_approved_strategy_before_enable(
    tmp_path,
    monkeypatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("OANDA_CONFIG_PATH", str(tmp_path / "config.json"))
    monkeypatch.setenv("OANDA_AUTO_EXECUTION_STATE_PATH", str(tmp_path / "auto-execution.json"))
    monkeypatch.setenv("OANDA_TOKEN", "test-token")
    monkeypatch.setenv("OANDA_ACCOUNT_ID", "test-account")
    monkeypatch.setenv("OANDA_ENVIRONMENT", "practice")
    monkeypatch.setenv("OANDA_EXECUTION_MODE", "practice")
    monkeypatch.setenv("OANDA_INSTRUMENTS", "EUR_USD")
    monkeypatch.setenv("OANDA_RISK_CONFIG_PATH", str(tmp_path / "risk-config.json"))
    monkeypatch.setattr(
        "freqtrade.forex.api.STRATEGY_EXECUTION_PENDING_CHECK_INTERVAL",
        0.01,
    )

    async def no_op_cycle(self):
        return []

    monkeypatch.setattr(
        "freqtrade.forex.api.OandaAutoStrategyExecutor.run_cycle",
        no_op_cycle,
    )
    (tmp_path / "config.json").write_text(
        '{"pair_strategies": {}, "pair_timeframes": {}, "pair_approved_revisions": {}}',
        encoding="utf-8",
    )

    with TestClient(create_app(tmp_path / "api.sqlite")) as client:
        status = client.get("/api/v1/strategy/auto-execution")
        default_risk = client.get("/api/v1/account/risk/config?pair=EUR%2FUSD")
        saved_risk = client.post(
            "/api/v1/account/risk/config",
            json={
                "pair": "EUR/USD",
                "side": "BOTH",
                "riskBudget": "0.5%",
                "maxExposure": "$10,000",
                "maxExposureMode": "absolute",
                "stopLoss": "10",
                "stopLossMode": "pips",
                "trailingProfitBufferPips": "2.5",
            },
            headers=_auth_headers(client),
        )
        saved_other_pair = client.post(
            "/api/v1/account/risk/config",
            json={
                "pair": "GBP/USD",
                "side": "SHORT",
                "riskBudget": "0.25%",
                "maxExposure": "$5,000",
                "maxExposureMode": "absolute",
                "stopLoss": "12",
                "stopLossMode": "pips",
                "trailingProfitBufferPips": "3",
            },
            headers=_auth_headers(client),
        )
        eur_after_gbp_save = client.get("/api/v1/account/risk/config?pair=EUR%2FUSD")
        gbp_after_save = client.get("/api/v1/account/risk/config?pair=GBP%2FUSD")
        enable = client.post(
            "/api/v1/strategy/auto-execution",
            json={
                "enabled": True,
                "preCloseProtectionEnabled": True,
                "marketOpenProtectionEnabled": True,
            },
            headers=_auth_headers(client),
        )
        deferred_enable = client.post(
            "/api/v1/strategy/auto-execution",
            json={"enabled": True, "deferUntilReady": True},
            headers=_auth_headers(client),
        )
        deferred_status = client.get("/api/v1/strategy/auto-execution")
        assert deferred_status.json()["preCloseProtectionEnabled"] is True
        assert deferred_status.json()["marketOpenProtectionEnabled"] is True

        ready_setup = json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))
        ready_setup["pair_strategies"] = {"EUR_USD": "TestStrategy"}
        ready_setup["pair_timeframes"] = {"EUR_USD": "5m"}
        ready_setup["pair_approved_revisions"] = {
            "EUR_USD": {
                "pair": "EUR/USD",
                "strategyClass": "TestStrategy",
                "timeframe": "5m",
            }
        }
        (tmp_path / "config.json").write_text(json.dumps(ready_setup), encoding="utf-8")
        deadline = time.monotonic() + 2
        auto_started = False
        while time.monotonic() < deadline:
            if client.get("/api/v1/strategy/auto-execution").json()["enabled"]:
                auto_started = True
                break
            time.sleep(0.01)
        assert auto_started, "automatic execution did not start after readiness became complete"

        update_protection = client.post(
            "/api/v1/strategy/auto-execution",
            json={
                "enabled": True,
                "preCloseProtectionEnabled": True,
                "marketOpenProtectionEnabled": True,
            },
            headers=_auth_headers(client),
        )
        assert update_protection.status_code == 200, update_protection.text
        assert update_protection.json()["preCloseProtectionEnabled"] is True
        assert update_protection.json()["marketOpenProtectionEnabled"] is True
        assert update_protection.json()["enabled"] is True

        disable_deferred = client.post(
            "/api/v1/strategy/auto-execution",
            json={"enabled": False},
            headers=_auth_headers(client),
        )
        state_path = tmp_path / "auto-execution.json"
        state_path.write_text(
            '{"enabled": true, "lastCycleAt": "2026-10-15T10:00:00Z", '
            '"lastError": null, "results": []}',
            encoding="utf-8",
        )
        active_status = client.get("/api/v1/strategy/auto-execution")
        state_path.write_text(
            '{"enabled": false, "lastProcessed": {}, "results": []}',
            encoding="utf-8",
        )

    with TestClient(create_app(tmp_path / "api-restarted.sqlite")) as restarted_client:
        restored_risk = restarted_client.get("/api/v1/account/risk/config?pair=EUR%2FUSD")
        restored_other_pair = restarted_client.get("/api/v1/account/risk/config?pair=GBP%2FUSD")

    assert status.status_code == 200
    assert status.json()["enabled"] is False
    assert status.json()["preCloseProtectionEnabled"] is False
    assert default_risk.status_code == 200
    assert default_risk.json()["side"] == "BOTH"
    assert default_risk.json()["supertrendTimeframe"] == "H1"
    assert default_risk.json()["trailingProfitBufferPips"] == "2"
    assert "riskBudget" not in default_risk.json()
    assert "riskBudgetMode" not in default_risk.json()
    assert saved_risk.status_code == 200
    assert saved_risk.json()["trailingProfitBufferPips"] == "2"
    assert "riskBudget" not in saved_risk.json()
    assert "riskBudgetMode" not in saved_risk.json()
    assert "units" not in saved_risk.json()
    assert saved_other_pair.status_code == 200
    assert "units" not in saved_other_pair.json()
    assert "units" not in eur_after_gbp_save.json()
    assert eur_after_gbp_save.json()["side"] == "BOTH"
    assert eur_after_gbp_save.json()["trailingProfitBufferPips"] == "2"
    assert "units" not in gbp_after_save.json()
    assert gbp_after_save.json()["side"] == "SHORT"
    assert gbp_after_save.json()["trailingProfitBufferPips"] == "2"
    assert restored_risk.status_code == 200
    assert restored_risk.json()["side"] == "BOTH"
    assert restored_risk.json()["trailingProfitBufferPips"] == "2"
    assert "units" not in restored_risk.json()
    assert restored_other_pair.json()["side"] == "SHORT"
    assert restored_other_pair.json()["trailingProfitBufferPips"] == "2"
    assert "units" not in restored_other_pair.json()
    assert enable.status_code == 409
    assert "approved strategy revision" in enable.json()["detail"]
    assert deferred_enable.status_code == 200, deferred_enable.text
    assert deferred_enable.json()["enabled"] is False
    assert deferred_enable.json()["pendingStart"] is True
    assert deferred_enable.json()["workerRunning"] is True
    assert deferred_status.json()["pendingStart"] is True
    assert "approved strategy revision" in deferred_status.json()["lastError"]
    assert disable_deferred.status_code == 200
    assert disable_deferred.json()["pendingStart"] is False
    assert active_status.status_code == 200
    assert active_status.json()["enabled"] is True
    assert active_status.json()["environment"] == "practice"
    assert active_status.json()["lastCycleAt"] == "2026-10-15T10:00:00Z"
    assert active_status.json()["workerRunning"] is False
    assert "worker is not running" in active_status.json()["lastError"]


def test_auto_execution_status_exposes_and_stop_clears_global_entry_tracking(
    tmp_path,
    monkeypatch,
) -> None:
    state_path = tmp_path / "auto-execution.json"
    monkeypatch.setenv("OANDA_AUTO_EXECUTION_STATE_PATH", str(state_path))
    monkeypatch.setenv(
        "FOREX_API_USERS_JSON",
        json.dumps({"operator": {"password": "test-operator-password", "role": "operator"}}),
    )
    tracker = {
        "pair": "EUR/USD",
        "instrument": "EUR_USD",
        "side": "LONG",
        "signalTime": "2026-10-13T11:45:00Z",
        "status": "tracking",
        "startedAt": "2026-10-13T12:00:00Z",
        "quoteTime": "2026-10-13T12:00:00Z",
        "currentPrice": "1.1002",
        "bestPrice": "1.1002",
        "bestPriceTime": "2026-10-13T12:00:00Z",
        "triggerPrice": "1.1012",
        "adaptiveDistance": "0.0010",
        "pipSize": "0.0001",
        "settingsKey": "M15|H1|normal|10|trailing|minute-candle-v3",
        "displayPrecision": 5,
        "algorithmVersion": "minute-candle-v3",
        "entryTrigger": "confirmed_pullback",
        "minuteHistory": [{"time": "2026-10-13T11:59:00Z", "high": "1.1", "low": "1.0"}],
        "samples": [{
            "time": "2026-10-13T12:00:00Z",
            "price": "1.1002",
            "bestPrice": "1.1002",
            "triggerPrice": "1.1012",
            "adaptiveDistance": "0.0010",
        }],
    }
    previous_tracker = {
        **tracker,
        "expiresAt": "2026-10-13T12:03:00Z",
        "trackingSeconds": 180,
        "status": "expired",
        "settingsKey": "M15|H1|normal|10|trailing|180|minute-candle-v2",
        "algorithmVersion": "minute-candle-v2",
        "fallbackEntryAttempted": True,
    }
    previous_tracker.pop("entryTrigger")
    state_path.write_text(
        json.dumps({
            "enabled": False,
            "globalSignalEntryTracking": {"EUR_USD": tracker},
            "globalSignalEntryTrackingHistory": [previous_tracker],
            "globalSignalEntryBreakeven": {
                "sampleCount": 2,
                "totalElapsedSeconds": 3600,
                "averageElapsedSeconds": 1800,
                "updatedAt": "2026-10-13T12:00:00Z",
            },
        }),
        encoding="utf-8",
    )

    with TestClient(create_app(tmp_path / "execution-state.sqlite")) as client:
        visible = client.get("/api/v1/strategy/auto-execution")
        stopped = client.post(
            "/api/v1/strategy/auto-execution",
            json={"enabled": False},
            headers=_auth_headers(client),
        )
        cleared = client.get("/api/v1/strategy/auto-execution")

    assert visible.status_code == 200
    assert visible.json()["globalSignalEntryTracking"]["EUR_USD"]["status"] == "tracking"
    assert (
        visible.json()["globalSignalEntryTrackingHistory"][0]["status"]
        == "expired"
    )
    assert visible.json()["globalSignalEntryBreakeven"] == {
        "sampleCount": 2,
        "totalElapsedSeconds": 3600,
        "averageElapsedSeconds": 1800,
        "updatedAt": "2026-10-13T12:00:00Z",
    }
    assert stopped.status_code == 200, stopped.text
    assert cleared.status_code == 200
    assert cleared.json()["globalSignalEntryTracking"]["EUR_USD"]["status"] == "cancelled"
    assert (
        cleared.json()["globalSignalEntryTracking"]["EUR_USD"]["cancelReason"]
        == "automation_stopped"
    )


def test_supertrend_filter_settings_default_save_and_validate(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("OANDA_RISK_CONFIG_PATH", str(tmp_path / "risk-config.json"))

    with TestClient(create_app(tmp_path / "risk-config.sqlite")) as client:
        default = client.get("/api/v1/account/risk/config?pair=EUR%2FUSD")
        headers = _auth_headers(client)
        saved = client.post(
            "/api/v1/account/risk/config",
            headers=headers,
            json={
                "pair": "EUR/USD",
                "side": "AUTO",
                "supertrendTimeframe": "H12",
                "globalSignalEnabled": True,
                "globalSignalPrimaryTimeframe": "M5",
                "globalSignalExtremaOrder": 10,
                "globalSignalExitMode": "signal",
                "globalSignalEntryMode": "trailing",
                "globalSignalEntryTrackingSeconds": 240,
            },
        )
        invalid_timeframe = client.post(
            "/api/v1/account/risk/config",
            headers=headers,
            json={"pair": "EUR/USD", "supertrendTimeframe": "M1"},
        )
        invalid_global_timeframe = client.post(
            "/api/v1/account/risk/config",
            headers=headers,
            json={
                "pair": "EUR/USD",
                "globalSignalPrimaryTimeframe": "M1",
            },
        )
        invalid_extrema_order = client.post(
            "/api/v1/account/risk/config",
            headers=headers,
            json={
                "pair": "EUR/USD",
                "globalSignalExtremaOrder": 101,
            },
        )
        invalid_tracking_duration = client.post(
            "/api/v1/account/risk/config",
            headers=headers,
            json={
                "pair": "EUR/USD",
                "globalSignalEntryTrackingSeconds": 3601,
            },
        )
        reloaded = client.get("/api/v1/account/risk/config?pair=EUR%2FUSD")

    assert default.json()["supertrendTimeframe"] == "H1"
    assert default.json()["globalSignalEnabled"] is False
    assert "globalSignalCrossSource" not in default.json()
    assert default.json()["globalSignalEntryMode"] == "trailing"
    assert default.json()["globalSignalEntryTrackingSeconds"] == 900
    assert default.json()["globalSignalExtremaOrder"] == 15
    assert "globalSignalAuxiliaryTimeframe" not in default.json()
    assert "globalSignalLongThresholdPercent" not in default.json()
    assert "globalSignalShortThresholdPercent" not in default.json()
    assert "globalSignalRegimeTimeframe" not in default.json()
    assert "globalSignalEntryRetracementPips" not in default.json()
    assert saved.status_code == 200, saved.text
    assert saved.json()["supertrendTimeframe"] == "H12"
    assert saved.json()["globalSignalEnabled"] is True
    assert saved.json()["globalSignalPrimaryTimeframe"] == "M5"
    assert saved.json()["globalSignalExtremaOrder"] == 10
    assert "globalSignalCrossSource" not in saved.json()
    assert saved.json()["globalSignalExitMode"] == "signal"
    assert saved.json()["globalSignalEntryMode"] == "trailing"
    assert saved.json()["globalSignalEntryTrackingSeconds"] == 240
    assert "globalSignalEntryRetracementPips" not in saved.json()
    assert invalid_timeframe.status_code == 400
    assert invalid_global_timeframe.status_code == 400
    assert invalid_extrema_order.status_code == 400
    assert invalid_tracking_duration.status_code == 400
    assert reloaded.json()["supertrendTimeframe"] == "H12"
    assert reloaded.json()["globalSignalEnabled"] is True
    assert "globalSignalCrossSource" not in reloaded.json()
    assert reloaded.json()["globalSignalPrimaryTimeframe"] == "M5"
    assert reloaded.json()["globalSignalEntryMode"] == "trailing"
    assert reloaded.json()["globalSignalEntryTrackingSeconds"] == 240
    assert reloaded.json()["globalSignalExtremaOrder"] == 10
    assert "globalSignalEntryRetracementPips" not in reloaded.json()


def test_broker_positions_show_the_live_trailing_stop_price(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("OANDA_TOKEN", "test-token")
    monkeypatch.setenv("OANDA_ACCOUNT_ID", "test-account")
    monkeypatch.setenv("OANDA_ENVIRONMENT", "practice")
    monkeypatch.setenv("OANDA_EXECUTION_MODE", "practice")

    class PositionClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def get_account_summary(self):
            return OandaAccountState(
                account_id="test-account",
                currency="GBP",
                balance=Decimal(10000),
                nav=Decimal(10000),
                margin_available=Decimal(9000),
                unrealized_pl=Decimal(209),
            )

        async def get_open_trades(self):
            return [
                {
                    "id": "trailing-trade",
                    "instrument": "GBP_USD",
                    "currentUnits": "1000",
                    "price": "1.33170",
                    "trailingStopLossOrder": {
                        "trailingStopValue": "1.33195",
                        "distance": "0.00070",
                    },
                    "tradeClientExtensions": {"id": "auto-gbp-usd"},
                    "unrealizedPL": "209.2690",
                }
            ]

        async def get_closed_trades(self, *, count):
            return []

        async def get_prices(self, instruments):
            assert tuple(instruments) == ("GBP_USD",)
            return [
                OandaPrice(
                    instrument="GBP_USD",
                    time="2026-10-19T09:30:00Z",
                    bid=Decimal("1.33265"),
                    ask=Decimal("1.33267"),
                    tradeable=False,
                )
            ]

        async def get_instruments(self, instruments):
            return [
                OandaInstrument.from_payload(
                    {
                        "name": "GBP_USD",
                        "pipLocation": -4,
                        "displayPrecision": 5,
                        "tradeUnitsPrecision": 0,
                        "minimumTradeSize": "1",
                    }
                )
            ]

    monkeypatch.setattr("freqtrade.forex.api.OandaClient", PositionClient)

    with TestClient(create_app(tmp_path / "api.sqlite")) as client:
        response = client.get("/api/v1/positions")

    assert response.status_code == 200, response.text
    assert response.json()["open"][0]["stopLoss"] == "1.33195"
    assert response.json()["open"][0]["stopLossType"] == "trailing"
    assert response.json()["open"][0]["trailingStopDistance"] == "0.00070"


def test_default_fixed_percent_stop_policy_passes_auto_execution_readiness(
    tmp_path,
    monkeypatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("OANDA_CONFIG_PATH", str(tmp_path / "config.json"))
    monkeypatch.setenv("OANDA_AUTO_EXECUTION_STATE_PATH", str(tmp_path / "auto-execution.json"))
    monkeypatch.setenv("OANDA_TOKEN", "test-token")
    monkeypatch.setenv("OANDA_ACCOUNT_ID", "test-account")
    monkeypatch.setenv("OANDA_ENVIRONMENT", "practice")
    monkeypatch.setenv("OANDA_EXECUTION_MODE", "practice")
    monkeypatch.setenv("OANDA_INSTRUMENTS", "EUR_USD,GBP_USD")
    monkeypatch.setenv("OANDA_RISK_CONFIG_PATH", str(tmp_path / "risk-config.json"))
    monkeypatch.setenv(
        "OANDA_PORTFOLIO_RISK_CONFIG_PATH",
        str(tmp_path / "portfolio-risk.json"),
    )
    setup = {
        "pair_strategies": {"EUR_USD": "TestStrategy", "GBP_USD": "TestStrategy"},
        "pair_timeframes": {"EUR_USD": "5m", "GBP_USD": "5m"},
        "pair_approved_revisions": {
            "EUR_USD": {
                "pair": "EUR/USD",
                "strategyClass": "TestStrategy",
                "timeframe": "5m",
            },
            "GBP_USD": {
                "pair": "GBP/USD",
                "strategyClass": "TestStrategy",
                "timeframe": "5m",
            },
        },
    }
    (tmp_path / "config.json").write_text(json.dumps(setup), encoding="utf-8")

    async def empty_cycle(_self):
        return []

    monkeypatch.setattr(
        "freqtrade.forex.api.OandaAutoStrategyExecutor.run_cycle",
        empty_cycle,
    )
    with TestClient(create_app(tmp_path / "api.sqlite")) as client:
        headers = _auth_headers(client)
        response = client.post(
            "/api/v1/strategy/auto-execution",
            json={"enabled": True},
            headers=headers,
        )
        status = client.get("/api/v1/strategy/auto-execution")
        client.post(
            "/api/v1/strategy/auto-execution",
            json={"enabled": False},
            headers=headers,
        )

    assert response.status_code == 200, response.text
    assert [
        (pair["pair"], pair["status"], pair["ready"])
        for pair in status.json()["pairStatuses"]
    ] == [
        ("EUR/USD", "running", True),
        ("GBP/USD", "running", True),
    ]


def test_automatic_ema_stop_policy_passes_auto_execution_readiness(
    tmp_path,
    monkeypatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("OANDA_CONFIG_PATH", str(tmp_path / "config.json"))
    monkeypatch.setenv(
        "OANDA_AUTO_EXECUTION_STATE_PATH",
        str(tmp_path / "auto-execution.json"),
    )
    monkeypatch.setenv("OANDA_PORTFOLIO_RISK_CONFIG_PATH", str(tmp_path / "portfolio-risk.json"))
    monkeypatch.setenv("OANDA_RISK_CONFIG_PATH", str(tmp_path / "risk-config.json"))
    monkeypatch.setenv("OANDA_TOKEN", "test-token")
    monkeypatch.setenv("OANDA_ACCOUNT_ID", "test-account")
    monkeypatch.setenv("OANDA_ENVIRONMENT", "practice")
    monkeypatch.setenv("OANDA_EXECUTION_MODE", "practice")
    monkeypatch.setenv("OANDA_INSTRUMENTS", "EUR_USD")
    (tmp_path / "config.json").write_text(
        json.dumps({
            "pair_strategies": {"EUR_USD": "TestStrategy"},
            "pair_timeframes": {"EUR_USD": "5m"},
            "pair_approved_revisions": {
                "EUR_USD": {
                    "pair": "EUR/USD",
                    "strategyClass": "TestStrategy",
                    "timeframe": "5m",
                },
            },
        }),
        encoding="utf-8",
    )
    (tmp_path / "portfolio-risk.json").write_text(
        json.dumps({"globalStopLossMode": "automatic_ema"}),
        encoding="utf-8",
    )

    async def empty_cycle(_self):
        return []

    monkeypatch.setattr(
        "freqtrade.forex.api.OandaAutoStrategyExecutor.run_cycle",
        empty_cycle,
    )
    with TestClient(create_app(tmp_path / "api.sqlite")) as client:
        enable = client.post(
            "/api/v1/strategy/auto-execution",
            json={"enabled": True},
            headers=_auth_headers(client),
        )
        status = client.get("/api/v1/strategy/auto-execution")
        client.post(
            "/api/v1/strategy/auto-execution",
            json={"enabled": False},
            headers=_auth_headers(client),
        )

    assert enable.status_code == 200, enable.text
    pair_status = status.json()["pairStatuses"][0]
    assert pair_status["pair"] == "EUR/USD"
    assert pair_status["ready"] is True
    assert not any("stop loss" in reason.lower() for reason in pair_status["reasons"])


def test_auto_execution_reports_deleted_approved_strategy_and_hides_stale_blocked_results(
    tmp_path,
    monkeypatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("OANDA_CONFIG_PATH", str(tmp_path / "config.json"))
    monkeypatch.setenv("OANDA_AUTO_EXECUTION_STATE_PATH", str(tmp_path / "auto-execution.json"))
    monkeypatch.setenv("OANDA_TOKEN", "test-token")
    monkeypatch.setenv("OANDA_ACCOUNT_ID", "test-account")
    monkeypatch.setenv("OANDA_ENVIRONMENT", "practice")
    monkeypatch.setenv("OANDA_EXECUTION_MODE", "practice")
    monkeypatch.setenv("OANDA_INSTRUMENTS", "AUD_CHF")
    monkeypatch.setenv("OANDA_RISK_CONFIG_PATH", str(tmp_path / "risk-config.json"))
    setup = {
        "pair_strategies": {"AUD_CHF": "DeletedStrategy"},
        "pair_timeframes": {"AUD_CHF": "5m"},
        "pair_approved_revisions": {
            "AUD_CHF": {
                "pair": "AUD/CHF",
                "strategyClass": "DeletedStrategy",
                "timeframe": "5m",
            },
        },
    }
    (tmp_path / "config.json").write_text(json.dumps(setup), encoding="utf-8")
    (tmp_path / "auto-execution.json").write_text(
        json.dumps(
            {
                "enabled": False,
                "results": [
                    {
                        "pair": "AUD/CHF",
                        "timeframe": "5m",
                        "status": "blocked",
                        "reason": "Strategy class DeletedStrategy is not available.",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    with TestClient(create_app(tmp_path / "api.sqlite")) as client:
        status = client.get("/api/v1/strategy/auto-execution").json()

    assert status["results"] == []
    assert status["pairStatuses"][0]["status"] == "stopped"
    assert any(
        "DeletedStrategy" in reason and "missing" in reason
        for reason in status["pairStatuses"][0]["reasons"]
    )


def test_auto_execution_runs_ready_pairs_while_stopping_unready_pairs(
    tmp_path,
    monkeypatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("OANDA_CONFIG_PATH", str(tmp_path / "config.json"))
    monkeypatch.setenv("OANDA_AUTO_EXECUTION_STATE_PATH", str(tmp_path / "auto-execution.json"))
    monkeypatch.setenv("OANDA_TOKEN", "test-token")
    monkeypatch.setenv("OANDA_ACCOUNT_ID", "test-account")
    monkeypatch.setenv("OANDA_ENVIRONMENT", "practice")
    monkeypatch.setenv("OANDA_EXECUTION_MODE", "practice")
    monkeypatch.setenv("OANDA_INSTRUMENTS", "EUR_USD,GBP_USD")
    monkeypatch.setenv("OANDA_RISK_CONFIG_PATH", str(tmp_path / "risk-config.json"))
    setup = {
        "pair_strategies": {"EUR_USD": "TestStrategy", "GBP_USD": "TestStrategy"},
        "pair_timeframes": {"EUR_USD": "5m", "GBP_USD": "5m"},
        "pair_approved_revisions": {
            "EUR_USD": {
                "pair": "EUR/USD",
                "strategyClass": "TestStrategy",
                "timeframe": "5m",
            },
        },
    }
    (tmp_path / "config.json").write_text(json.dumps(setup), encoding="utf-8")
    executed_instruments: list[tuple[str, ...]] = []

    async def capture_execution_instruments(self):
        executed_instruments.append(self.settings.instruments)
        return []

    monkeypatch.setattr(
        "freqtrade.forex.api.OandaAutoStrategyExecutor.run_cycle",
        capture_execution_instruments,
    )

    with TestClient(create_app(tmp_path / "api.sqlite")) as client:
        headers = _auth_headers(client)
        risk_response = client.post(
            "/api/v1/account/risk/config",
            json={
                "pair": "EUR/USD",
                "side": "AUTO",
                "supertrendTimeframe": "M",
                "maxExposure": "$10,000",
                "maxExposureMode": "absolute",
                "stopLoss": "10",
                "stopLossMode": "pips",
            },
            headers=headers,
        )
        invalid_threshold = client.post(
            "/api/v1/account/risk/config",
            json={
                "pair": "EUR/USD",
                "supertrendTimeframe": "MN2",
            },
            headers=headers,
        )
        enable = client.post(
            "/api/v1/strategy/auto-execution",
            json={"enabled": True},
            headers=headers,
        )
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline and not executed_instruments:
            time.sleep(0.01)
        status = client.get("/api/v1/strategy/auto-execution").json()
        client.post(
            "/api/v1/strategy/auto-execution",
            json={"enabled": False},
            headers=headers,
        )

    assert risk_response.status_code == 200, risk_response.text
    assert invalid_threshold.status_code == 400
    assert risk_response.json()["side"] == "AUTO"
    assert risk_response.json()["supertrendTimeframe"] == "M"
    assert enable.status_code == 200, enable.text
    assert executed_instruments
    assert executed_instruments[0] == ("EUR_USD",)
    assert [
        (pair["pair"], pair["status"], pair["ready"])
        for pair in status["pairStatuses"]
    ] == [
        ("EUR/USD", "running", True),
        ("GBP/USD", "stopped", False),
    ]
    stopped_reasons = status["pairStatuses"][1]["reasons"]
    assert any("approved strategy revision" in reason for reason in stopped_reasons)
    assert any("stop loss" in reason.lower() for reason in stopped_reasons)


def test_approved_hyperopt_stop_loss_is_risk_default_until_operator_override(
    tmp_path,
    monkeypatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("OANDA_CONFIG_PATH", str(tmp_path / "config.json"))
    monkeypatch.setenv("OANDA_AUTO_EXECUTION_STATE_PATH", str(tmp_path / "auto-execution.json"))
    monkeypatch.setenv("OANDA_TOKEN", "test-token")
    monkeypatch.setenv("OANDA_ACCOUNT_ID", "test-account")
    monkeypatch.setenv("OANDA_ENVIRONMENT", "practice")
    monkeypatch.setenv("OANDA_EXECUTION_MODE", "practice")
    monkeypatch.setenv("OANDA_INSTRUMENTS", "EUR_USD")
    monkeypatch.setenv("OANDA_RISK_CONFIG_PATH", str(tmp_path / "risk-config.json"))
    setup = {
        "pair_strategies": {"EUR_USD": "TestStrategy"},
        "pair_timeframes": {"EUR_USD": "5m"},
        "pair_approved_revisions": {
            "EUR_USD": {
                "pair": "EUR/USD",
                "strategyClass": "TestStrategy",
                "timeframe": "5m",
                "hyperopt": {
                    "stopLoss": {
                        "mode": "pips",
                        "value": "15",
                        "optimized": False,
                    },
                    "trailingStopLoss": False,
                },
            }
        },
    }
    (tmp_path / "config.json").write_text(json.dumps(setup), encoding="utf-8")

    class NoOandaRequests:
        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, traceback):
            return None

        async def get_account_summary(self):
            return None

        async def get_open_trades(self):
            return []

        async def get_candles(self, instrument, granularity, *, count):
            return []

    monkeypatch.setattr("freqtrade.forex.api.OandaClient", NoOandaRequests)
    with TestClient(create_app(tmp_path / "api.sqlite")) as client:
        headers = _auth_headers(client)
        inherited = client.get("/api/v1/account/risk/config?pair=EUR%2FUSD")
        global_stop_saved = client.post(
            "/api/v1/account/risk/portfolio/config",
            json={
                "globalStopLossEnabled": True,
                "globalStopLossMode": "fixed_percent",
                "globalStopLossPercent": "2",
            },
            headers=headers,
        )
        global_stop_effective = client.get(
            "/api/v1/account/risk/config?pair=EUR%2FUSD"
        )
        global_stop_disabled = client.post(
            "/api/v1/account/risk/portfolio/config",
            json={"globalStopLossEnabled": False},
            headers=headers,
        )
        enable = client.post(
            "/api/v1/strategy/auto-execution",
            json={"enabled": True},
            headers=headers,
        )
        disable = client.post(
            "/api/v1/strategy/auto-execution",
            json={"enabled": False},
            headers=headers,
        )
        unrelated_update = client.post(
            "/api/v1/account/risk/config",
            json={
                **inherited.json(),
                "maxExposure": "25",
            },
            headers=headers,
        )
        after_unrelated_update = client.get(
            "/api/v1/account/risk/config?pair=EUR%2FUSD"
        )
        explicit_override = client.post(
            "/api/v1/account/risk/config",
            json={
                **after_unrelated_update.json(),
                "stopLoss": "20",
            },
            headers=headers,
        )
        after_override = client.get("/api/v1/account/risk/config?pair=EUR%2FUSD")

    assert inherited.status_code == 200
    assert inherited.json()["stopLoss"] == "15"
    assert inherited.json()["stopLossMode"] == "pips"
    assert inherited.json()["stopLossSource"] == "approved-hyperopt"
    assert inherited.json()["stopLossOverride"] is False
    assert global_stop_saved.status_code == 200, global_stop_saved.text
    assert global_stop_effective.json()["stopLoss"] == "2"
    assert global_stop_effective.json()["stopLossMode"] == "percent"
    assert global_stop_effective.json()["stopLossSource"] == "portfolio-global-fixed-percent"
    assert global_stop_effective.json()["stopLossOverride"] is False
    assert global_stop_disabled.status_code == 400
    assert enable.status_code == 200, enable.text
    assert enable.json()["enabled"] is True
    assert disable.status_code == 200, disable.text
    assert unrelated_update.status_code == 200, unrelated_update.text
    assert unrelated_update.json()["stopLossOverride"] is False
    assert after_unrelated_update.json()["stopLoss"] == "15"
    assert after_unrelated_update.json()["stopLossSource"] == "approved-hyperopt"
    assert explicit_override.status_code == 200, explicit_override.text
    assert explicit_override.json()["stopLossOverride"] is True
    assert after_override.json()["stopLoss"] == "20"
    assert after_override.json()["stopLossSource"] == "operator-config"


@pytest.mark.asyncio
async def test_calendar_holiday_closure_returns_market_closed_without_ordering(
    tmp_path,
    monkeypatch,
) -> None:
    from freqtrade.forex.market_calendar import build_calendar, set_active_calendar

    _strategy_directory(tmp_path, monkeypatch)
    now = datetime(2026, 10, 13, 12, 0, tzinfo=UTC)
    start = (now - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M")
    end = (now + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M")
    calendar = build_calendar(
        {
            "schemaVersion": 1,
            "validFrom": (now - timedelta(days=30)).date().isoformat(),
            "validUntil": (now + timedelta(days=30)).date().isoformat(),
            "closuresTimezone": "UTC",
            "weekly": {
                "forex": {
                    "timezone": "UTC",
                    "days": ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"],
                    "open": "00:00",
                    "close": "23:59",
                }
            },
            "closures": [{"group": "forex", "name": "Test holiday", "start": start, "end": end}],
        }
    )
    set_active_calendar(calendar)
    try:
        client = FakeOandaClient(_candles("long"))
        results = await _executor(client).run_cycle()
    finally:
        set_active_calendar(None)

    assert results[0]["status"] == "market_closed"
    assert client.orders == []


@pytest.mark.asyncio
async def test_weekly_market_closure_skips_oanda_requests(monkeypatch) -> None:
    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            del cls, tz
            return datetime(2026, 11, 7, 9, 31, tzinfo=UTC)

    monkeypatch.setattr("freqtrade.forex.auto_execution.datetime", FrozenDateTime)
    client = FakeOandaClient(_candles("long"))

    async def unexpected_request():
        raise AssertionError("OANDA must not be queried while the weekly market is closed")

    monkeypatch.setattr(client, "get_account_summary", unexpected_request)
    monkeypatch.setattr(client, "get_open_trades", unexpected_request)

    results = await _executor(client).run_cycle()

    assert results[0]["status"] == "market_closed"
    assert results[0]["nextMarketOpenAt"]
    assert client.candle_requests == []


@pytest.mark.asyncio
async def test_oanda_client_retries_transient_520_gateway_errors(monkeypatch) -> None:
    attempts = 0
    retry_delays: list[float] = []

    async def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return httpx.Response(520, text="<html>Internal Server Error</html>")
        return httpx.Response(200, json={"ok": True})

    async def record_sleep(delay: float) -> None:
        retry_delays.append(delay)

    monkeypatch.setattr("freqtrade.forex.oanda.asyncio.sleep", record_sleep)
    async with httpx.AsyncClient(
        base_url=OandaEnvironment.PRACTICE.rest_url,
        transport=httpx.MockTransport(handler),
    ) as http_client:
        async with OandaClient(
            "ignored",
            "account",
            http_client=http_client,
            max_retries=1,
            retry_backoff=0,
        ) as client:
            result = await client._request("GET", "/test")

    assert result == {"ok": True}
    assert attempts == 2
    assert retry_delays == [0]


@pytest.mark.asyncio
async def test_oanda_client_keeps_html_gateway_errors_concise() -> None:
    async def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(520, text="<html>Internal Server Error</html>")

    async with httpx.AsyncClient(
        base_url=OandaEnvironment.PRACTICE.rest_url,
        transport=httpx.MockTransport(handler),
    ) as http_client:
        async with OandaClient(
            "ignored",
            "account",
            http_client=http_client,
            max_retries=0,
        ) as client:
            with pytest.raises(OandaAPIError) as error:
                await client._request("GET", "/test")

    assert "OANDA 520:" in str(error.value)
    assert "HTML response body omitted" in str(error.value)
    assert "<html>" not in str(error.value)
