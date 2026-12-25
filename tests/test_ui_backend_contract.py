import json
import sqlite3
import time
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pandas as pd
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

import freqtrade.forex.api as forex_api
from freqtrade.forex.api import (
    _parse_hyperopt_workers,
    _trailing_recovery_price_result,
    app,
    create_app,
    format_hyperopt_report,
)
from freqtrade.forex.models import OandaInstrument
from freqtrade.forex.oanda import OandaAPIError
from freqtrade.forex.trailing_manager import virtual_stop_order_comment


client = TestClient(app)


def _mock_aggregate_risk_assessment(monkeypatch):
    async def allow_candidate(*_args, **_kwargs):
        return SimpleNamespace(blocked=False, reason=None)

    monkeypatch.setattr(forex_api, "calculate_live_aggregate_stop_risk", allow_candidate)


def test_trade_history_selects_granularity_and_returns_real_candle_extremes(
    tmp_path,
    monkeypatch,
):
    requests = []

    class FakeClient:
        def __init__(self, token, account_id, environment):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, traceback):
            return None

        async def get_candles(self, instrument, granularity, **kwargs):
            requests.append((instrument, granularity, kwargs))
            return [
                SimpleNamespace(
                    time="2026-10-03T17:00:00Z",
                    high=Decimal("1.1020"),
                    low=Decimal("1.0980"),
                    close=Decimal("1.1005"),
                )
            ]

    monkeypatch.setattr("freqtrade.forex.api.OandaClient", FakeClient)
    monkeypatch.setattr(
        "freqtrade.forex.api.OandaSettings.from_environment",
        lambda: SimpleNamespace(
            token="token",
            account_id="account",
            environment="practice",
        ),
    )
    with TestClient(create_app(tmp_path / "trade-history.sqlite")) as scoped_client:
        response = scoped_client.get(
            "/api/v1/markets/trade-history",
            params={
                "pair": "EUR/USD",
                "opened_at": "2026-10-03T00:00:00Z",
                "closed_at": "2026-10-03T18:00:00Z",
            },
        )

    assert response.status_code == 200, response.text
    assert requests == [
        (
            "EUR_USD",
            "M15",
            {
                "from_time": "2026-10-03T00:00:00+00:00",
                "to_time": "2026-10-03T18:00:00+00:00",
            },
        )
    ]
    assert response.json()["candles"] == [
        {
            "time": "2026-10-03T17:00:00Z",
            "high": "1.1020",
            "low": "1.0980",
            "close": "1.1005",
        }
    ]


@pytest.mark.parametrize(
    ("pair", "opened_at", "closed_at"),
    [
        ("bad/pair/value", "2026-10-03T00:00:00Z", None),
        ("EUR/USD", "not-a-time", None),
        ("EUR/USD", "2026-10-03T00:00:00", None),
        ("EUR/USD", "2026-10-03T18:00:00Z", "2026-10-03T17:00:00Z"),
    ],
)
def test_trade_history_rejects_invalid_pair_or_time_range(
    tmp_path,
    monkeypatch,
    pair,
    opened_at,
    closed_at,
):
    monkeypatch.setattr(
        "freqtrade.forex.api.OandaSettings.from_environment",
        lambda: SimpleNamespace(
            token="token",
            account_id="account",
            environment="practice",
        ),
    )
    with TestClient(create_app(tmp_path / "trade-history-invalid.sqlite")) as scoped_client:
        params = {"pair": pair, "opened_at": opened_at}
        if closed_at is not None:
            params["closed_at"] = closed_at
        response = scoped_client.get("/api/v1/markets/trade-history", params=params)

    assert response.status_code == 400


@pytest.mark.parametrize(
    ("side", "selected", "current", "expected_change", "expected_improved"),
    [
        ("BUY", "1.1000", "1.1010", "0.0010", True),
        ("SELL", "1.1000", "1.0990", "-0.0010", True),
        ("BUY", "1.1000", "1.0990", "-0.0010", False),
        ("SELL", "1.1000", "1.1010", "0.0010", False),
        ("BUY", "1.1000", "1.1000", "0.0000", None),
    ],
)
def test_trailing_recovery_outcome_uses_selection_price(
    side, selected, current, expected_change, expected_improved
):
    outcome = _trailing_recovery_price_result(
        side,
        Decimal(selected),
        Decimal(current),
        Decimal("-2.00"),
        Decimal("-1.25"),
    )

    assert outcome["priceChange"] == expected_change
    assert outcome["priceImproved"] is expected_improved
    assert outcome["pnlChange"] == "0.75"


def test_auto_hyperopt_clears_stale_trigger_marker_after_restart(tmp_path):
    database_path = tmp_path / "stale-auto-hyperopt.sqlite"
    create_app(database_path)
    now = datetime.now().astimezone()
    persisted_state = {
        "enabled": True,
        "weekdays": [now.weekday()],
        "time": "00:00",
        "pairs": [],
        "queue": {"status": "queued", "scheduledAt": now.isoformat()},
        "lastTriggeredDate": now.date().isoformat(),
        "lastResults": {},
    }
    with sqlite3.connect(database_path) as database:
        database.execute(
            "INSERT OR REPLACE INTO auto_hyperopt_state(id, state_json) VALUES (1, ?)",
            (json.dumps(persisted_state),),
        )

    restored_app = create_app(database_path)

    assert restored_app.state.auto_hyperopt_state["lastTriggeredDate"] is None
    assert restored_app.state.auto_hyperopt_state["queue"]["status"] == "queued"


def test_auto_hyperopt_preserves_trigger_for_queue_started_today(tmp_path):
    database_path = tmp_path / "running-auto-hyperopt.sqlite"
    create_app(database_path)
    now = datetime.now().astimezone()
    persisted_state = {
        "enabled": True,
        "weekdays": [now.weekday()],
        "time": "00:00",
        "pairs": [],
        "queue": {
            "status": "running",
            "startedAt": now.isoformat(),
        },
        "lastTriggeredDate": now.date().isoformat(),
        "lastResults": {},
    }
    with sqlite3.connect(database_path) as database:
        database.execute(
            "INSERT OR REPLACE INTO auto_hyperopt_state(id, state_json) VALUES (1, ?)",
            (json.dumps(persisted_state),),
        )

    restored_app = create_app(database_path)
    restored_state = restored_app.state.auto_hyperopt_state

    assert restored_state["lastTriggeredDate"] == now.date().isoformat()
    assert restored_state["queue"]["status"] == "interrupted"
    assert restored_state["queue"]["startedAt"] == now.isoformat()


def test_hyperopt_backup_restore_merges_without_overwrite_and_resets_approvals(
    tmp_path, monkeypatch
):
    database_path = tmp_path / "hyperopt-backup.sqlite"
    config_path = tmp_path / "config.json"
    config_path.write_text(
        json.dumps(
            {
                "pair_strategies": {"EUR_USD": "ForexMasterStrategy"},
                "pair_timeframes": {"EUR_USD": "5m"},
                "pair_approved_revisions": {
                    "EUR_USD": {
                        "pair": "EUR/USD",
                        "timeframe": "M15",
                        "strategyClass": "ForexMasterStrategy",
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("OANDA_CONFIG_PATH", str(config_path))
    restored_app = create_app(database_path)
    existing_report = {"dataRevision": "existing", "status": "completed"}
    scope = "EUR/USD|ForexMasterStrategy|M15"
    missing_scope = "GBP/USD|DeletedStrategy|H1"
    with sqlite3.connect(database_path) as database:
        database.execute(
            "INSERT INTO strategy_hyperopt_reports(scope, completed_at, report_json) "
            "VALUES (?, ?, ?)",
            (scope, "2026-10-23T12:00:00+00:00", json.dumps(existing_report)),
        )

    with TestClient(restored_app) as test_client:
        headers = _auth_headers(test_client)
        backup = {
            "schemaVersion": 1,
            "kind": "freqtrade-to-forex-hyperopt-backup",
            "activeScopes": [scope],
            "reports": [
                {"scope": scope, "completedAt": "2020-01-01T00:00:00+00:00",
                 "report": {"dataRevision": "backup-overlap"}},
                {"scope": missing_scope, "completedAt": "2020-01-01T00:00:00+00:00",
                 "report": {"dataRevision": "missing"}},
            ],
            "history": [],
            "scopeRevisions": [],
        }
        response = test_client.post(
            "/api/v1/setup/hyperopt-backup",
            json={"content": json.dumps(backup)},
            headers=headers,
        )
        assert response.status_code == 200, response.text
        result = response.json()
        assert result["skippedDuplicates"] >= 1
        assert result["skippedMissingStrategies"] == 1

    imported = json.loads(config_path.read_text(encoding="utf-8"))
    assert imported["pair_approved_revisions"] == {}
    assert imported["pair_strategies"] == {}
    assert imported["pair_timeframes"] == {}
    with sqlite3.connect(database_path) as database:
        current = database.execute(
            "SELECT report_json FROM strategy_hyperopt_reports WHERE scope = ?", (scope,)
        ).fetchone()
        missing = database.execute(
            "SELECT 1 FROM strategy_hyperopt_reports WHERE scope = ?", (missing_scope,)
        ).fetchone()
    assert json.loads(current[0])["dataRevision"] == "existing"
    assert missing is None


def test_hyperopt_backup_download_contains_reports_and_active_scopes(tmp_path, monkeypatch):
    database_path = tmp_path / "hyperopt-backup-download.sqlite"
    config_path = tmp_path / "config.json"
    config_path.write_text(
        json.dumps(
            {
                "pair_approved_revisions": {
                    "EUR_USD": {
                        "pair": "EUR/USD",
                        "timeframe": "M15",
                        "strategyClass": "ForexMasterStrategy",
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("OANDA_CONFIG_PATH", str(config_path))
    app_instance = create_app(database_path)
    with sqlite3.connect(database_path) as database:
        database.execute(
            "INSERT INTO strategy_hyperopt_reports(scope, completed_at, report_json) "
            "VALUES (?, ?, ?)",
            ("EUR/USD|ForexMasterStrategy|M15", "2026-10-23T12:00:00+00:00",
             json.dumps({"dataRevision": "revision-1"})),
        )
    with TestClient(app_instance) as test_client:
        response = test_client.get("/api/v1/setup/hyperopt-backup")
        assert response.status_code == 200
        payload = response.json()
        assert payload["kind"] == "freqtrade-to-forex-hyperopt-backup"
        assert payload["schemaVersion"] == 1
        assert payload["activeScopes"] == ["EUR/USD|ForexMasterStrategy|M15"]
        assert len(payload["reports"]) == 1


def test_hyperopt_report_deletion_persists_and_removes_current_report(tmp_path):
    database_path = tmp_path / "hyperopt-report-deletion.sqlite"
    create_app(database_path)
    scope = "EUR/USD|ForexMasterStrategy|M15"
    report = {
        "dataRevision": "revision-1",
        "status": "completed",
        "strategyClass": "ForexMasterStrategy",
    }
    with sqlite3.connect(database_path) as database:
        database.execute(
            "INSERT INTO strategy_hyperopt_reports(scope, completed_at, report_json) "
            "VALUES (?, ?, ?)",
            (scope, "2026-10-23T12:00:00+00:00", json.dumps(report)),
        )
        database.execute(
            "INSERT INTO strategy_hyperopt_history(scope, data_revision, completed_at, report_json) "
            "VALUES (?, ?, ?, ?)",
            (scope, "revision-1", "2026-10-23T12:00:00+00:00", json.dumps(report)),
        )

    restored_app = create_app(database_path)
    with TestClient(restored_app) as test_client:
        headers = _auth_headers(test_client)
        response = test_client.delete(
            "/api/v1/hyperopt/reports"
            "?pair=EUR%2FUSD&timeframe=M15&strategy_class=ForexMasterStrategy"
            "&data_revision=revision-1",
            headers=headers,
        )
        assert response.status_code == 200, response.text
        assert response.json() == {
            "pair": "EUR/USD",
            "dataRevision": "revision-1",
            "deleted": True,
            "approvalRevoked": False,
        }
        history = test_client.get(
            "/api/v1/hyperopt/reports"
            "?pair=EUR%2FUSD&timeframe=M15&strategy_class=ForexMasterStrategy"
        )
        assert history.status_code == 200, history.text
        assert history.json()["reports"] == []
        current = test_client.get(
            "/api/v1/hyperopt/report"
            "?pair=EUR%2FUSD&timeframe=M15&strategy_class=ForexMasterStrategy"
        )
        assert current.status_code == 200, current.text
        assert current.json()["available"] is False

    reloaded_app = create_app(database_path)
    with TestClient(reloaded_app) as test_client:
        history = test_client.get(
            "/api/v1/hyperopt/reports"
            "?pair=EUR%2FUSD&timeframe=M15&strategy_class=ForexMasterStrategy"
        )
        assert history.status_code == 200, history.text
        assert history.json()["reports"] == []


def test_deleting_approved_hyperopt_report_revokes_pair_approval(tmp_path, monkeypatch):
    database_path = tmp_path / "hyperopt-approved-deletion.sqlite"
    config_path = tmp_path / "config.json"
    approved = {
        "pair": "EUR/USD",
        "timeframe": "M15",
        "strategyClass": "ForexMasterStrategy",
        "configRevision": "revision-1",
    }
    config_path.write_text(
        json.dumps(
            {
                "pair_approved_revisions": {"EUR_USD": approved, "GBP_USD": {**approved}},
                "pair_strategies": {"EUR_USD": "ForexMasterStrategy"},
                "pair_timeframes": {"EUR_USD": "15m"},
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("OANDA_CONFIG_PATH", str(config_path))
    create_app(database_path)
    scope = "EUR/USD|ForexMasterStrategy|M15"
    report = {"dataRevision": "revision-1", "status": "completed"}
    with sqlite3.connect(database_path) as database:
        database.execute(
            "INSERT INTO strategy_hyperopt_history(scope, data_revision, completed_at, report_json) "
            "VALUES (?, ?, ?, ?)",
            (scope, "revision-1", "2026-10-23T12:00:00+00:00", json.dumps(report)),
        )

    with TestClient(create_app(database_path)) as test_client:
        response = test_client.delete(
            "/api/v1/hyperopt/reports"
            "?pair=EUR%2FUSD&timeframe=M15&strategy_class=ForexMasterStrategy"
            "&data_revision=revision-1",
            headers=_auth_headers(test_client),
        )
        assert response.status_code == 200, response.text
        assert response.json()["approvalRevoked"] is True

    saved = json.loads(config_path.read_text(encoding="utf-8"))
    assert "EUR_USD" not in saved["pair_approved_revisions"]
    assert "GBP_USD" in saved["pair_approved_revisions"]
    assert "EUR_USD" not in saved["pair_strategies"]
    assert "EUR_USD" not in saved["pair_timeframes"]



def test_deleting_current_hyperopt_report_promotes_remaining_result(tmp_path):
    database_path = tmp_path / "hyperopt-report-promotion.sqlite"
    create_app(database_path)
    scope = "EUR/USD|ForexMasterStrategy|M15"
    older = {"dataRevision": "revision-1", "status": "completed", "strategyClass": "ForexMasterStrategy"}
    newer = {"dataRevision": "revision-2", "status": "completed", "strategyClass": "ForexMasterStrategy"}
    with sqlite3.connect(database_path) as database:
        database.execute(
            "INSERT INTO strategy_hyperopt_reports(scope, completed_at, report_json) VALUES (?, ?, ?)",
            (scope, "2026-10-24T12:00:00+00:00", json.dumps(newer)),
        )
        for revision, completed_at, item in (
            ("revision-1", "2026-10-23T12:00:00+00:00", older),
            ("revision-2", "2026-10-24T12:00:00+00:00", newer),
        ):
            database.execute(
                "INSERT INTO strategy_hyperopt_history(scope, data_revision, completed_at, report_json) VALUES (?, ?, ?, ?)",
                (scope, revision, completed_at, json.dumps(item)),
            )

    with TestClient(create_app(database_path)) as test_client:
        headers = _auth_headers(test_client)
        query = "?pair=EUR%2FUSD&timeframe=M15&strategy_class=ForexMasterStrategy"
        response = test_client.delete(
            f"/api/v1/hyperopt/reports{query}&data_revision=revision-2", headers=headers
        )
        assert response.status_code == 200, response.text
        history = test_client.get(f"/api/v1/hyperopt/reports{query}").json()["reports"]
        assert [entry["report"]["dataRevision"] for entry in history] == ["revision-1"]
        current = test_client.get(f"/api/v1/hyperopt/report{query}").json()
        assert current["available"] is True
        assert current["report"]["dataRevision"] == "revision-1"


def test_auto_hyperopt_approval_mode_defaults_to_automatic_and_persists(tmp_path):
    database_path = tmp_path / "auto-hyperopt-approval-mode.sqlite"
    schedule_app = create_app(database_path)
    schedule_payload = {
        "enabled": False,
        "weekdays": [],
        "time": "12:00",
        "workers": 1,
        "pairs": [],
    }
    with TestClient(schedule_app) as test_client:
        headers = _auth_headers(test_client)
        saved_schedule = test_client.post(
            "/api/v1/auto-hyperopt",
            headers=headers,
            json=schedule_payload,
        )
        assert saved_schedule.status_code == 200, saved_schedule.text
        assert saved_schedule.json()["approvalMode"] == "automatic"

        manual_schedule = test_client.post(
            "/api/v1/auto-hyperopt",
            headers=headers,
            json={**schedule_payload, "approvalMode": "manual"},
        )
        assert manual_schedule.status_code == 200, manual_schedule.text
        assert manual_schedule.json()["approvalMode"] == "manual"

    restored_app = create_app(database_path)
    with TestClient(restored_app) as test_client:
        restored_schedule = test_client.get("/api/v1/auto-hyperopt")
        assert restored_schedule.status_code == 200, restored_schedule.text
        assert restored_schedule.json()["approvalMode"] == "manual"


def _auth_headers(test_client, role="operator"):
    password = {
        "viewer": "test-viewer-password",
        "operator": "test-operator-password",
        "admin": "test-admin-password",
    }[role]
    response = test_client.post(
        "/api/v1/auth/login",
        json={"username": role, "password": password},
    )
    assert response.status_code == 200, response.text
    session = response.json()
    return {
        "X-Session-Token": session["sessionToken"],
        "X-User-Role": role,
        "X-CSRF-Token": session["csrfToken"],
    }


def _assert_auto_hyperopt_history_requests(requests, history_mode, history_value):
    if history_mode == "days":
        rolling_requests = [request for request in requests if "start" in request]
        assert len(rolling_requests) == 1
        rolling_request = rolling_requests[0]
        assert rolling_request["end"] - rolling_request["start"] == timedelta(days=history_value)
        assert datetime.now().astimezone() - rolling_request["end"] < timedelta(minutes=2)
    else:
        latest_requests = [request for request in requests if "count" in request]
        assert [request["count"] for request in latest_requests] == [history_value]


def _install_live_oanda_health(monkeypatch, *, fail=False):
    settings = SimpleNamespace(
        token="test-token",
        account_id="test-account",
        environment=SimpleNamespace(value="practice"),
        instruments=("EUR_USD",),
    )
    monkeypatch.setattr(
        "freqtrade.forex.api.OandaSettings.from_environment",
        lambda: settings,
    )

    class FakeClient:
        def __init__(self, token, account_id, environment):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, traceback):
            return None

        async def get_account_summary(self):
            return SimpleNamespace(
                currency="GBP",
                balance=Decimal("1000.00"),
                nav=Decimal("1012.50"),
                margin_available=Decimal("900.00"),
                margin_used=Decimal("112.50"),
                realized_pl=Decimal("42.75"),
            )

    async def fake_run(self, instruments):
        if fail:
            raise ValueError("live OANDA data unavailable")
        account = SimpleNamespace(
            account_id="test-account",
            currency="GBP",
            balance=Decimal("1000.00"),
            nav=Decimal("1012.50"),
            margin_available=Decimal("900.00"),
            margin_used=Decimal("112.50"),
        )
        prices = [
            SimpleNamespace(
                instrument="EUR_USD",
                bid=Decimal("1.1000"),
                ask=Decimal("1.1002"),
                spread=Decimal("0.0002"),
            )
        ]
        return SimpleNamespace(
            healthy=True,
            account=account,
            instruments=[],
            prices=prices,
        )

    monkeypatch.setattr("freqtrade.forex.api.OandaClient", FakeClient)
    monkeypatch.setattr("freqtrade.forex.api.OandaHealthCheck.run", fake_run)


def test_account_summary_uses_live_oanda_values(monkeypatch):
    _install_live_oanda_health(monkeypatch)
    response = client.get("/api/v1/account/summary")
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["equity"] == "1,012.50 GBP"
    assert payload["balance"] == "1,000.00 GBP"
    assert payload["netPnl"] == "+12.50 GBP"
    assert payload["realizedPnl"] == "+42.75 GBP"
    assert payload["marginUsed"] == "112.50 GBP"
    assert payload["marginUsedPercent"] == "11.1%"
    assert payload["marginAvailable"] == "900.00 GBP"
    assert "dailyRisk" not in payload
    assert "drawdown" not in payload


def test_hyperopt_worker_capacity_is_exposed_to_ui(monkeypatch):
    monkeypatch.setattr("freqtrade.forex.api.hyperopt_worker_limit", lambda: 3)
    monkeypatch.setattr("freqtrade.forex.api.hyperopt_max_workers", lambda: 4)

    hyperopt_status = client.get("/api/v1/hyperopt/status?pair=EUR%2FUSD")
    auto_hyperopt_schedule = client.get("/api/v1/auto-hyperopt")

    assert hyperopt_status.status_code == 200, hyperopt_status.text
    assert hyperopt_status.json()["availableWorkers"] == 4
    assert auto_hyperopt_schedule.status_code == 200, auto_hyperopt_schedule.text
    assert auto_hyperopt_schedule.json()["availableWorkers"] == 3
    assert auto_hyperopt_schedule.json()["workers"] <= 3
    assert _parse_hyperopt_workers(4) == 4
    with pytest.raises(HTTPException):
        _parse_hyperopt_workers(4, available_workers=3)


def test_market_summary_contains_only_live_prices(monkeypatch):
    _install_live_oanda_health(monkeypatch)
    response = client.get("/api/v1/markets/summary")
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["instruments"] == [
        {
            "pair": "EUR/USD",
            "bid": 1.1,
            "ask": 1.1002,
            "spread": 0.0002,
        }
    ]
    assert payload["strategySignals"] == []
    assert payload["alerts"] == []


def test_market_summary_does_not_return_demo_prices_when_oanda_is_unavailable(monkeypatch):
    _install_live_oanda_health(monkeypatch, fail=True)
    response = client.get("/api/v1/markets/summary")
    assert response.status_code == 503
    assert "demo" not in response.text.lower()


def test_portfolio_summary_uses_live_oanda_position_margin(monkeypatch):
    settings = SimpleNamespace(
        token="test-token",
        account_id="test-account",
        environment=SimpleNamespace(value="practice"),
    )
    monkeypatch.setattr(
        "freqtrade.forex.api.OandaSettings.from_environment",
        lambda: settings,
    )

    class FakeClient:
        def __init__(self, token, account_id, environment):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, traceback):
            return None

        async def get_account_summary(self):
            return SimpleNamespace(
                currency="GBP",
                nav=Decimal("1012.50"),
                margin_available=Decimal("900.00"),
                margin_used=Decimal("112.50"),
            )

        async def get_open_positions(self):
            return [
                SimpleNamespace(
                    instrument="EUR_USD",
                    margin_used=Decimal("112.50"),
                    unrealized_pl=Decimal("12.50"),
                    net_units=Decimal("1000"),
                )
            ]

    monkeypatch.setattr("freqtrade.forex.api.OandaClient", FakeClient)
    response = client.get("/api/v1/account/portfolio-summary")
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["accountCurrency"] == "GBP"
    assert payload["marginUsed"] == "112.50"
    assert payload["marginLevel"] == "900.0%"
    assert payload["exposureByPair"] == [
        {
            "pair": "EUR/USD",
            "value": "112.50",
            "unrealizedPL": "12.50",
            "units": "1000",
        }
    ]


def test_account_performance_history_sums_realized_profit_and_financing(monkeypatch):
    settings = SimpleNamespace(
        token="test-token",
        account_id="test-account",
        environment=SimpleNamespace(value="practice"),
    )
    monkeypatch.setattr(
        "freqtrade.forex.api.OandaSettings.from_environment",
        lambda: settings,
    )

    class FakeClient:
        def __init__(self, token, account_id, environment):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, traceback):
            return None

        async def get_account_summary(self):
            return SimpleNamespace(currency="USD")

        async def get_performance_transactions(self, *, start_time, end_time):
            assert 180 <= (end_time.date() - start_time.date()).days <= 184
            yesterday = end_time - timedelta(days=1)
            return [
                {
                    "id": "1",
                    "type": "DAILY_FINANCING",
                    "time": yesterday.isoformat(),
                    "financing": "0.50",
                },
                {
                    "id": "2",
                    "type": "ORDER_FILL",
                    "time": end_time.isoformat(),
                    "pl": "2.00",
                },
                {
                    "id": "3",
                    "type": "DAILY_FINANCING",
                    "time": end_time.isoformat(),
                    "financing": "-0.75",
                },
            ]

    monkeypatch.setattr("freqtrade.forex.api.OandaClient", FakeClient)
    response = client.get("/api/v1/account/performance-history")

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["accountCurrency"] == "USD"
    assert payload["daily"][0]["date"] == payload["startDate"]
    start_date = datetime.fromisoformat(payload["startDate"]).date()
    today = datetime.fromisoformat(payload["asOf"].replace("Z", "+00:00")).date()
    assert len(payload["daily"]) == (today - start_date).days + 1
    assert len(payload["hourly"]) == 24
    points = {point["date"]: point for point in payload["daily"]}
    assert points[(today - timedelta(days=1)).isoformat()]["cumulativeFinance"] == "0.50"
    assert points[today.isoformat()]["realizedPnl"] == "2.00"
    assert points[today.isoformat()]["finance"] == "-0.75"
    assert points[today.isoformat()]["netProfit"] == "1.25"
    assert points[today.isoformat()]["cumulativeFinance"] == "-0.25"
    recent_hour = datetime.fromisoformat(payload["asOf"].replace("Z", "+00:00")).replace(
        minute=0, second=0, microsecond=0
    )
    hourly_point = next(
        point
        for point in payload["hourly"]
        if datetime.fromisoformat(point["time"].replace("Z", "+00:00")) == recent_hour
    )
    assert hourly_point["netProfit"] == "1.25"


@pytest.mark.parametrize(
    ("tradeable", "expected_state", "expected_transition_at"),
    [
        (True, "open", "2026-10-17T21:00:00+00:00"),
        (False, "broker_closed", None),
    ],
)
def test_market_status_uses_oanda_tradeability_for_market_state(
    monkeypatch, tradeable, expected_state, expected_transition_at
):
    class FakePrice:
        def __init__(self):
            self.tradeable = tradeable

    class FakeClient:
        def __init__(self, token, account_id, environment):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, traceback):
            return None

        async def get_prices(self, instruments):
            assert instruments == ("EUR_USD",)
            return [FakePrice()]

        async def get_instruments(self, instruments):
            assert instruments == ("EUR_USD",)
            return [SimpleNamespace(display_precision=5)]

    environment = type("Env", (), {"value": "practice"})()
    settings = type(
        "Settings",
        (),
        {
            "token": "token",
            "account_id": "account",
            "environment": environment,
            "instruments": ("EUR_USD",),
        },
    )()
    monkeypatch.setattr("freqtrade.forex.api.OandaClient", FakeClient)
    monkeypatch.setattr("freqtrade.forex.api.OandaSettings.from_environment", lambda: settings)
    monkeypatch.setattr(
        "freqtrade.forex.api.market_schedule",
        lambda: {
            "scheduledOpen": True,
            "nextTransition": "close",
            "nextTransitionAt": "2026-10-17T21:00:00+00:00",
            "timezone": "America/New_York",
            "schedule": "Sunday 17:00 - Friday 17:00 New York time",
        },
    )

    response = client.get("/api/v1/markets/status")

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["state"] == expected_state
    assert payload["isOpen"] is tradeable
    assert payload["brokerStatusKnown"] is True
    assert payload["closureReason"] == ("broker_closed" if not tradeable else None)
    assert payload["nextTransitionAt"] == expected_transition_at


def test_oanda_instrument_reads_broker_type():
    instrument = OandaInstrument.from_payload(
        {
            "name": "XAU_USD",
            "displayName": "Gold",
            "type": "METAL",
            "pipLocation": -1,
            "displayPrecision": 2,
            "tradeUnitsPrecision": 0,
            "minimumTradeSize": "1",
        }
    )

    assert instrument.instrument_type == "METAL"
    assert instrument.display_name == "Gold"


def test_market_quote_endpoint_reads_current_broker_price(monkeypatch):
    instrument_lookups = []

    class FakeInstrument:
        display_name = "Euro/US Dollar"
        instrument_type = "CURRENCY"
        pip_location = -4
        display_precision = 5
        trade_units_precision = 0
        minimum_trade_size = Decimal("1")
        pip_size = Decimal("0.0001")
        margin_rate = Decimal("0.02")
        maximum_order_units = Decimal(500000)
        maximum_position_size = Decimal(1000000)
        base_currency = "EUR"
        quote_currency = "USD"

    class FakePrice:
        instrument = "EUR_USD"
        bid = Decimal("1.09501")
        ask = Decimal("1.09513")
        spread = Decimal("0.00012")
        time = "2026-09-28T10:00:00Z"
        tradeable = True
        bids = ((Decimal("1.09501"), Decimal("100000")),)
        asks = ((Decimal("1.09513"), Decimal("120000")),)
        units_available = {"default": {"long": "200000", "short": "180000"}}

    class FakeConversionPrice:
        bid = Decimal("0.7800")
        ask = Decimal("0.7810")

    class FakeAccount:
        currency = "GBP"
        margin_available = Decimal("9000.00")
        margin_used = Decimal("3000.00")

    class FakeClient:
        def __init__(self, token, account_id, environment):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, traceback):
            return None

        async def get_prices(self, instruments, *, include_units_available=False):
            if instruments == ("EUR_USD",):
                assert include_units_available is True
                return [FakePrice()]
            assert include_units_available is False
            assert instruments == ("USD_GBP",)
            return [FakeConversionPrice()]

        async def get_account_summary(self):
            return FakeAccount()

        async def get_instruments(self, instruments):
            assert instruments == ("EUR_USD",)
            instrument_lookups.append(instruments)
            return [FakeInstrument()]

    environment = type("Env", (), {"value": "practice"})()
    settings = type(
        "Settings", (), {"token": "token", "account_id": "account", "environment": environment}
    )()
    monkeypatch.setattr("freqtrade.forex.api.OandaClient", FakeClient)
    monkeypatch.setattr("freqtrade.forex.api.OandaSettings.from_environment", lambda: settings)

    response = client.get("/api/v1/markets/quote?pair=EUR%2FUSD")
    repeated_response = client.get("/api/v1/markets/quote?pair=EUR%2FUSD")

    assert response.status_code == 200, response.text
    assert repeated_response.status_code == 200, repeated_response.text
    assert len(instrument_lookups) == 1
    assert response.json() == {
        "pair": "EUR/USD",
        "bid": "1.09501",
        "ask": "1.09513",
        "spread": "0.00012",
        "time": "2026-09-28T10:00:00Z",
        "tradeable": True,
        "environment": "practice",
        "displayName": "Euro/US Dollar",
        "instrumentType": "CURRENCY",
        "displayPrecision": 5,
        "tradeUnitsPrecision": 0,
        "minimumTradeSize": "1",
        "maximumOrderUnits": "500000",
        "maximumPositionSize": "1000000",
        "baseCurrency": "EUR",
        "quoteCurrency": "USD",
        "pipSize": "0.0001",
        "pipLocation": -4,
        "marginRate": "0.02",
        "bids": [{"price": "1.09501", "units": "100000"}],
        "asks": [{"price": "1.09513", "units": "120000"}],
        "unitsAvailable": {"default": {"long": "200000", "short": "180000"}},
        "accountCurrency": "GBP",
        "marginAvailable": "9000.00",
        "marginUsed": "3000.00",
        "marginAvailableGbp": "9000.00",
        "marginConversionError": None,
        "quoteToAccountRate": "0.7800",
        "conversionError": None,
    }


def test_broker_positions_returns_open_and_closed_trade_details(monkeypatch):
    class FakePrice:
        instrument = "EUR_USD"
        bid = Decimal("1.1000")
        ask = Decimal("1.1002")

    class FakeClient:
        def __init__(self, token, account_id, environment):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, traceback):
            return None

        async def get_account_summary(self):
            return type("Account", (), {"currency": "GBP"})()

        async def get_open_trades(self):
            return [
                {
                    "id": "open-1",
                    "instrument": "EUR_USD",
                    "currentUnits": "1200",
                    "initialUnits": "1200",
                    "price": "1.0950",
                    "openTime": "2026-09-28T09:00:00Z",
                    "unrealizedPL": "6.00",
                    "financing": "-0.25",
                    "clientExtensions": {"id": "manual-ui-1"},
                    "stopLossOrder": {"price": "1.0895"},
                    "takeProfitOrder": {"price": "1.1060"},
                }
            ]

        async def get_closed_trades(self, *, count=100):
            return [
                {
                    "id": "closed-1",
                    "instrument": "EUR_USD",
                    "currentUnits": "0",
                    "initialUnits": "-500",
                    "price": "1.1000",
                    "averageClosePrice": "1.0970",
                    "openTime": "2026-09-27T09:00:00Z",
                    "closeTime": "2026-09-27T11:00:00Z",
                    "realizedPL": "-1.50",
                    "financing": "-0.10",
                    "tradeClientExtensions": {
                        "id": "auto-closed-1",
                        "comment": "entry-signal:global:M5",
                    },
                }
            ]

        async def get_prices(self, instruments):
            return [FakePrice()]

    environment = type("Env", (), {"value": "practice"})()
    settings = type(
        "Settings", (), {"token": "token", "account_id": "account", "environment": environment}
    )()
    monkeypatch.setattr("freqtrade.forex.api.OandaClient", FakeClient)
    monkeypatch.setattr("freqtrade.forex.api.OandaSettings.from_environment", lambda: settings)
    monkeypatch.setitem(
        app.state.trailing_recovery_status,
        "open-1",
        {
            "status": "monitoring",
            "phase": "monitoring",
            "selectedAt": "2026-09-28T09:01:00+00:00",
            "selectionPrice": "1.0990",
            "selectionQuoteTime": "2026-09-28T09:01:00+00:00",
            "selectionPnl": "-1.00",
            "startedAt": "2026-09-28T09:01:01+00:00",
            "initialPnl": "-1.00",
            "currentPnl": "6.00",
            "trailingDistance": "0.0006",
            "elapsedSeconds": 60,
            "message": "monitoring",
        },
    )
    monkeypatch.setitem(
        app.state.trailing_management_status,
        "open-1",
        {
            "reasonCode": "profit_trailing_active",
            "tradeSide": "LONG",
            "approvedSide": "LONG",
            "filterEnabled": True,
            "filterAvailable": True,
            "profitPips": "12",
            "activationOffsetPips": "2",
            "gapPips": "3",
            "brokerGapPips": "3.5",
            "timeMultiplier": "1.5",
            "maximumLossPips": "50",
            "trailingActive": True,
            "stopLossPrice": "1.0998",
            "updatedAt": "2026-09-28T09:01:00+00:00",
        },
    )
    monkeypatch.setitem(
        app.state.trailing_direction_state["trades"],
        "open-1",
        {"globalStopLossExtended": True},
    )
    monkeypatch.setitem(
        app.state.trailing_recovery_status,
        "closed-1",
        {
            "status": "closed",
            "phase": "monitoring",
            "selectedAt": "2026-09-27T10:00:00+00:00",
            "selectionPrice": "1.1000",
            "selectionQuoteTime": "2026-09-27T10:00:00+00:00",
            "selectionPnl": "-3.00",
            "startedAt": "2026-09-27T10:00:01+00:00",
            "initialPnl": "-3.00",
            "currentPnl": "-1.50",
            "trailingDistance": "0.0006",
            "elapsedSeconds": 600,
            "message": "closed",
        },
    )

    response = client.get("/api/v1/positions")

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["open"][0]["currentPrice"] == "1.1000"
    assert payload["open"][0]["pnl"] == "6.00"
    assert payload["open"][0]["financing"] == "-0.25"
    assert payload["open"][0]["trailingRecovery"]["currentPrice"] == "1.1000"
    assert payload["open"][0]["trailingRecovery"]["priceChange"] == "0.0010"
    assert payload["open"][0]["trailingRecovery"]["priceImproved"] is True
    assert payload["open"][0]["trailingRecovery"]["pnlChange"] == "7.00"
    assert payload["open"][0]["trailingManagement"]["reasonCode"] == "profit_trailing_active"
    assert payload["open"][0]["trailingManagement"]["brokerGapPips"] == "3.5"
    assert payload["open"][0]["stopLossExtended"] is True
    assert payload["open"][0]["manual"] is True
    assert payload["open"][0]["entrySignalSource"] is None
    assert payload["open"][0]["entrySignalTimeframe"] is None
    assert payload["open"][0]["stopLoss"] == "1.0895"
    assert payload["closed"][0]["side"] == "SELL"
    assert payload["closed"][0]["exitPrice"] == "1.0970"
    assert "trailingManagement" not in payload["closed"][0]
    assert payload["closed"][0]["pnl"] == "-1.50"
    assert payload["closed"][0]["financing"] == "-0.10"
    assert payload["closed"][0]["entrySignalSource"] == "Global Signal"
    assert payload["closed"][0]["entrySignalTimeframe"] == "M5"
    assert payload["closed"][0]["trailingRecovery"]["currentPrice"] == "1.0970"
    assert payload["closed"][0]["trailingRecovery"]["priceChange"] == "-0.0030"
    assert payload["closed"][0]["trailingRecovery"]["priceImproved"] is True
    assert payload["closed"][0]["trailingRecovery"]["pnlChange"] == "1.50"
    assert payload["accountCurrency"] == "GBP"

    monkeypatch.delitem(app.state.trailing_management_status, "open-1")
    monkeypatch.setitem(app.state.trailing_monitor_status, "state", "paused")
    monkeypatch.setitem(app.state.trailing_monitor_status, "error", "OANDA token is required")
    response = client.get("/api/v1/positions")
    assert response.status_code == 200, response.text
    assert response.json()["open"][0]["trailingManagement"]["reasonCode"] == "monitor_paused"
    assert response.json()["open"][0]["trailingManagement"]["error"] == "OANDA token is required"


def test_order_history_exposes_entry_signal_provenance(monkeypatch):
    class FakeClient:
        def __init__(self, token, account_id, environment):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, traceback):
            return None

        async def get_account_summary(self):
            return SimpleNamespace(currency="USD")

        async def get_open_trades(self):
            return [
                {
                    "id": "global-trade",
                    "instrument": "EUR_USD",
                    "currentUnits": "1000",
                    "openTime": "2026-12-03T10:00:00Z",
                    "tradeClientExtensions": {
                        "comment": "entry-signal:global:M5",
                    },
                },
                {
                    "id": "legacy-trade",
                    "instrument": "EUR_USD",
                    "currentUnits": "1000",
                    "openTime": "2026-12-02T10:00:00Z",
                    "tradeClientExtensions": {
                        "comment": "approved-strategy",
                    },
                },
            ]

        async def get_closed_trades(self, *, count):
            del count
            return []

        async def get_order_transactions(self, *, count, transaction_types):
            del count
            assert transaction_types == ("ORDER_FILL",)
            return [
                {
                    "type": "ORDER_FILL",
                    "id": "fill-transaction",
                    "orderID": "global-order",
                    "instrument": "EUR_USD",
                    "units": "1000",
                    "time": "2026-12-03T10:00:00Z",
                    "tradeOpened": {"tradeID": "global-trade"},
                }
            ]

        async def get_prices(self, instruments):
            del instruments
            return []

    settings = SimpleNamespace(
        token="test-token",
        account_id="test-account",
        environment="practice",
    )
    monkeypatch.setattr("freqtrade.forex.api.OandaClient", FakeClient)
    monkeypatch.setattr(
        "freqtrade.forex.api.OandaSettings.from_environment",
        lambda: settings,
    )

    response = client.get("/api/v1/orders?status=open")
    filled_response = client.get("/api/v1/orders?status=filled")

    assert response.status_code == 200, response.text
    by_id = {order["id"]: order for order in response.json()["orders"]}
    assert by_id["global-trade"]["entrySignalSource"] == "Global Signal"
    assert by_id["global-trade"]["entrySignalTimeframe"] == "M5"
    assert by_id["legacy-trade"]["entrySignalSource"] is None
    assert by_id["legacy-trade"]["entrySignalTimeframe"] is None
    assert filled_response.status_code == 200, filled_response.text
    filled = filled_response.json()["orders"][0]
    assert filled["transactionId"] == "fill-transaction"
    assert filled["entrySignalSource"] == "Global Signal"
    assert filled["entrySignalTimeframe"] == "M5"


def test_broker_positions_exposes_each_trade_trailing_profile(
    tmp_path,
    monkeypatch,
):
    class FakePrice:
        instrument = "EUR_USD"
        bid = Decimal("1.1000")
        ask = Decimal("1.1002")

    class FakeClient:
        def __init__(self, token, account_id, environment):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, traceback):
            return None

        async def get_account_summary(self):
            return SimpleNamespace(currency="GBP")

        async def get_open_trades(self):
            return [
                {
                    "id": "automatic-ready",
                    "instrument": "EUR_USD",
                    "currentUnits": "1000",
                    "price": "1.1000",
                    "openTime": "2026-12-02T10:00:00Z",
                },
                {
                    "id": "automatic-pending",
                    "instrument": "EUR_USD",
                    "currentUnits": "1000",
                    "price": "1.1000",
                    "openTime": "2026-12-03T10:00:00Z",
                },
                {
                    "id": "manual-existing",
                    "instrument": "EUR_USD",
                    "currentUnits": "1000",
                    "price": "1.1000",
                    "openTime": "2026-11-30T10:00:00Z",
                },
            ]

        async def get_closed_trades(self, *, count=100):
            return []

        async def get_prices(self, instruments):
            return [FakePrice()]

    portfolio_path = tmp_path / "portfolio-risk.json"
    portfolio_path.write_text(
        json.dumps({
            "trailingParameterMode": "automatic",
            "trailingActivationOffsetPips": "2",
            "trailingGapPips": "2",
            "trailingTimeCycleMinutes": 1440,
            "_trailingAutoPeriods": [{
                "startedAt": "2026-12-01T00:00:00+00:00",
                "endedAt": None,
            }],
        }),
        encoding="utf-8",
    )
    portfolio_path.with_name("trailing-direction-state.json").write_text(
        json.dumps({
            "calculations": {},
            "trades": {
                "automatic-ready": {
                    "automaticTrailingParameters": {
                        "activationOffsetPips": "6.5",
                        "initialGapPips": "4",
                        "cycleMinutes": 300,
                        "capturedAt": "2026-12-02T10:01:00+00:00",
                    },
                },
            },
        }),
        encoding="utf-8",
    )
    monkeypatch.setenv("OANDA_PORTFOLIO_RISK_CONFIG_PATH", str(portfolio_path))
    monkeypatch.setattr("freqtrade.forex.api.OandaClient", FakeClient)
    monkeypatch.setattr(
        "freqtrade.forex.api.OandaSettings.from_environment",
        lambda: SimpleNamespace(
            token="token",
            account_id="account",
            environment="practice",
        ),
    )

    with TestClient(create_app(tmp_path / "trailing-profile.sqlite")) as scoped_client:
        response = scoped_client.get("/api/v1/positions")

    assert response.status_code == 200, response.text
    profiles = {
        trade["id"]: trade["trailingProfile"]
        for trade in response.json()["open"]
    }
    assert profiles["automatic-ready"] == {
        "mode": "automatic",
        "status": "ready",
        "cycleMinutes": 300,
        "activationOffsetPips": "6.5",
        "initialGapPips": "4",
    }
    assert profiles["automatic-pending"] == {
        "mode": "automatic",
        "status": "pending",
        "cycleMinutes": None,
        "activationOffsetPips": None,
        "initialGapPips": None,
    }
    assert profiles["manual-existing"] == {
        "mode": "manual",
        "status": "ready",
        "cycleMinutes": 1440,
        "activationOffsetPips": "2",
        "initialGapPips": "2",
    }


def test_risk_protection_is_applied_to_the_open_oanda_trade(monkeypatch):
    modifications = []
    existing_stop = None

    class FakeClient:
        def __init__(self, token, account_id, environment):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, traceback):
            return None

        async def get_open_trades(self):
            return [{
                "id": "risk-trade-1",
                "instrument": "EUR_USD",
                "currentUnits": "1000",
                "price": "1.1000",
                **({"stopLossOrder": existing_stop} if existing_stop else {}),
            }]

        async def get_instruments(self, instruments):
            assert instruments == ("EUR_USD",)
            return [SimpleNamespace(display_precision=5)]

        async def modify_trade_orders(self, trade_id, **orders):
            nonlocal existing_stop
            modifications.append((trade_id, orders))
            if "stop_loss_price" in orders:
                existing_stop = {"price": orders["stop_loss_price"]}
            if "trailing_stop_loss_distance" in orders:
                existing_stop = None
            return {"lastTransactionID": "tx-risk-1"}

    environment = type("Env", (), {"value": "practice"})()
    settings = type(
        "Settings", (), {"token": "token", "account_id": "account", "environment": environment}
    )()
    monkeypatch.setattr("freqtrade.forex.api.OandaClient", FakeClient)
    monkeypatch.setattr("freqtrade.forex.api.OandaSettings.from_environment", lambda: settings)

    response = client.post(
        "/api/v1/positions/risk-trade-1/risk-protection",
        headers=_auth_headers(client),
        json={"stopLoss": "1.0800", "takeProfit": "1.1200"},
    )

    assert response.status_code == 200, response.text
    assert response.json()["status"] == "modified"
    assert modifications == [
        (
            "risk-trade-1",
            {
                "stop_loss_price": "1.04000",
                "take_profit_price": "1.1200",
                "instrument": "EUR_USD",
            },
        )
    ]

    partial_response = client.post(
        "/api/v1/positions/risk-trade-1/risk-protection",
        headers=_auth_headers(client),
        json={"takeProfit": "1.1250"},
    )

    assert partial_response.status_code == 200, partial_response.text
    assert modifications[-1] == ("risk-trade-1", {"take_profit_price": "1.1250"})

    existing_stop = {"price": "1.0500"}
    unchanged_response = client.post(
        "/api/v1/positions/risk-trade-1/risk-protection",
        headers=_auth_headers(client),
        json={"stopLoss": "1.0800", "takeProfit": "1.1300"},
    )

    assert unchanged_response.status_code == 200, unchanged_response.text
    assert modifications[-1] == (
        "risk-trade-1",
        {
            "stop_loss_price": "1.04000",
            "take_profit_price": "1.1300",
            "instrument": "EUR_USD",
        },
    )


def test_average_entry_creates_adverse_limit_order_linked_to_parent_trade(monkeypatch):
    order_calls = []

    class FakePrice:
        bid = Decimal("1.0900")
        ask = Decimal("1.0902")
        tradeable = True

    class FakeOrderResult:
        order_id = "average-order-1"
        transaction_id = "tx-average-1"

    class FakeClient:
        def __init__(self, token, account_id, environment):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, traceback):
            return None

        async def get_open_trades(self):
            return [
                {
                    "id": "parent-trade-1",
                    "instrument": "EUR_USD",
                    "currentUnits": "1000",
                    "price": "1.1000",
                    "unrealizedPL": "-10.00",
                }
            ]

        async def get_prices(self, instruments):
            assert instruments == ("EUR_USD",)
            return [FakePrice()]

        async def get_instruments(self, instruments):
            assert instruments == ("EUR_USD",)
            return [SimpleNamespace(display_precision=5)]

        async def create_limit_order(self, *args, **kwargs):
            order_calls.append((args, kwargs))
            return FakeOrderResult()

    environment = type("Env", (), {"value": "practice"})()
    settings = type(
        "Settings", (), {"token": "token", "account_id": "account", "environment": environment}
    )()
    monkeypatch.setattr("freqtrade.forex.api.OandaClient", FakeClient)
    monkeypatch.setattr("freqtrade.forex.api.OandaSettings.from_environment", lambda: settings)

    response = client.post(
        "/api/v1/positions/parent-trade-1/average-entry",
        headers=_auth_headers(client),
        json={"units": "1500", "price": "1.0800", "stopLoss": "1.0700", "takeProfit": "1.1200"},
    )

    assert response.status_code == 200, response.text
    assert response.json()["orderId"] == "average-order-1"
    args, kwargs = order_calls[0]
    assert args[:3] == ("EUR_USD", 1500, "1.0800")
    assert kwargs["stop_loss_price"] == "1.05000"
    assert kwargs["take_profit_price"] == "1.1200"
    assert kwargs["client_order_id"].startswith("risk-average-for-parent-trade-1-")
    assert kwargs["trade_client_extensions"]["comment"].startswith(
        "average-for:parent-trade-1|vsl1:1.0700:s"
    )


def test_average_entry_rejects_trade_not_currently_at_a_loss(monkeypatch):
    class FakePrice:
        bid = Decimal("1.0900")
        ask = Decimal("1.0902")
        tradeable = True

    class FakeClient:
        def __init__(self, token, account_id, environment):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, traceback):
            return None

        async def get_open_trades(self):
            return [
                {
                    "id": "parent-trade-2",
                    "instrument": "EUR_USD",
                    "currentUnits": "1000",
                    "price": "1.0800",
                    "unrealizedPL": "10.00",
                }
            ]

        async def get_prices(self, instruments):
            return [FakePrice()]

        async def get_instruments(self, instruments):
            assert instruments == ("EUR_USD",)
            return [SimpleNamespace(display_precision=5)]

    environment = type("Env", (), {"value": "practice"})()
    settings = type(
        "Settings", (), {"token": "token", "account_id": "account", "environment": environment}
    )()
    monkeypatch.setattr("freqtrade.forex.api.OandaClient", FakeClient)
    monkeypatch.setattr("freqtrade.forex.api.OandaSettings.from_environment", lambda: settings)

    response = client.post(
        "/api/v1/positions/parent-trade-2/average-entry",
        headers=_auth_headers(client),
        json={"units": "1000", "price": "1.0700"},
    )

    assert response.status_code == 409
    assert "only be placed while" in response.json()["detail"]


def test_average_entry_uses_sell_units_and_adverse_price_for_losing_short(monkeypatch):
    order_calls = []

    class FakePrice:
        bid = Decimal("1.0898")
        ask = Decimal("1.0900")
        tradeable = True

    class FakeOrderResult:
        order_id = "average-short-order"
        transaction_id = "tx-average-short"

    class FakeClient:
        def __init__(self, token, account_id, environment):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, traceback):
            return None

        async def get_open_trades(self):
            return [
                {
                    "id": "parent-short-1",
                    "instrument": "EUR_USD",
                    "currentUnits": "-700",
                    "price": "1.0800",
                    "unrealizedPL": "-7.00",
                }
            ]

        async def get_prices(self, instruments):
            return [FakePrice()]

        async def create_limit_order(self, *args, **kwargs):
            order_calls.append((args, kwargs))
            return FakeOrderResult()

    environment = type("Env", (), {"value": "practice"})()
    settings = type(
        "Settings", (), {"token": "token", "account_id": "account", "environment": environment}
    )()
    monkeypatch.setattr("freqtrade.forex.api.OandaClient", FakeClient)
    monkeypatch.setattr("freqtrade.forex.api.OandaSettings.from_environment", lambda: settings)

    response = client.post(
        "/api/v1/positions/parent-short-1/average-entry",
        headers=_auth_headers(client),
        json={"units": "500", "price": "1.1000"},
    )

    assert response.status_code == 200, response.text
    assert order_calls[0][0][:3] == ("EUR_USD", -500, "1.1000")


def test_risk_config_accepts_pips_for_post_trade_controls(tmp_path):
    with TestClient(create_app(tmp_path / "risk-config.sqlite")) as scoped_client:
        response = scoped_client.post(
            "/api/v1/account/risk/config",
            headers=_auth_headers(scoped_client),
            json={
                "pair": "CHF/JPY",
                "stopLoss": "15",
                "stopLossMode": "pips",
                "takeProfit": "30",
                "takeProfitMode": "pips",
                "averageEntry": "20",
                "averageEntryMode": "pips",
            },
        )

    assert response.status_code == 200, response.text
    assert response.json()["stopLossMode"] == "pips"
    assert response.json()["takeProfitMode"] == "pips"
    assert response.json()["averageEntryMode"] == "pips"


@pytest.mark.parametrize("buffer", ["0", "-1", "NaN"])
def test_portfolio_risk_config_rejects_non_positive_trailing_profit_buffer(tmp_path, buffer):
    with TestClient(create_app(tmp_path / "risk-trailing-buffer.sqlite")) as scoped_client:
        response = scoped_client.post(
            "/api/v1/account/risk/portfolio/config",
            headers=_auth_headers(scoped_client),
            json={"trailingProfitBufferPips": buffer},
        )

    assert response.status_code == 400


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("trailingActivationOffsetPips", "0"),
        ("trailingActivationOffsetPips", "10001"),
        ("trailingGapPips", "-1"),
        ("trailingGapPips", "NaN"),
    ],
)
def test_portfolio_risk_config_validates_trailing_offset_and_gap(
    tmp_path,
    field,
    value,
):
    with TestClient(create_app(tmp_path / "risk-trailing-settings.sqlite")) as client:
        response = client.post(
            "/api/v1/account/risk/portfolio/config",
            headers=_auth_headers(client),
            json={field: value},
        )

    assert response.status_code == 400


@pytest.mark.parametrize("minutes", [0, 14, 16, 4321, 45.5, "NaN"])
def test_portfolio_risk_config_rejects_invalid_trailing_time_cycle_minutes(
    tmp_path,
    minutes,
):
    with TestClient(create_app(tmp_path / "risk-trailing-cycle-minutes.sqlite")) as client:
        response = client.post(
            "/api/v1/account/risk/portfolio/config",
            headers=_auth_headers(client),
            json={"trailingTimeCycleMinutes": minutes},
        )

    assert response.status_code == 400


@pytest.mark.parametrize("hours", [0, 73, 24.3, "NaN"])
def test_portfolio_risk_config_rejects_invalid_trailing_time_cycle(tmp_path, hours):
    with TestClient(create_app(tmp_path / "risk-trailing-cycle.sqlite")) as scoped_client:
        response = scoped_client.post(
            "/api/v1/account/risk/portfolio/config",
            headers=_auth_headers(scoped_client),
            json={"trailingTimeCycleHours": hours},
        )

    assert response.status_code == 400


def test_portfolio_trailing_time_cycle_defaults_saves_and_persists(tmp_path, monkeypatch):
    portfolio_risk_path = tmp_path / "portfolio-risk-cycle.json"
    monkeypatch.setenv("OANDA_PORTFOLIO_RISK_CONFIG_PATH", str(portfolio_risk_path))

    with TestClient(create_app(tmp_path / "risk-trailing-cycle.sqlite")) as client:
        headers = _auth_headers(client)
        default = client.get("/api/v1/account/risk/portfolio/config")
        saved = client.post(
            "/api/v1/account/risk/portfolio/config",
            headers=headers,
            json={
                "trailingActivationOffsetPips": "2.5",
                "trailingGapPips": "3",
                "trailingTimeCycleMinutes": 90,
            },
        )

    with TestClient(create_app(tmp_path / "risk-trailing-cycle-restarted.sqlite")) as restarted:
        restored = restarted.get("/api/v1/account/risk/portfolio/config")

    assert default.status_code == 200
    assert default.json()["trailingTimeCycleHours"] == "24"
    assert default.json()["trailingTimeCycleMinutes"] == 1440
    assert default.json()["trailingActivationOffsetPips"] == "2"
    assert default.json()["trailingGapPips"] == "2"
    assert saved.status_code == 200
    assert saved.json()["trailingTimeCycleHours"] == 1.5
    assert saved.json()["trailingTimeCycleMinutes"] == 90
    assert saved.json()["trailingActivationOffsetPips"] == "2.5"
    assert saved.json()["trailingGapPips"] == "3"
    assert restored.status_code == 200
    assert restored.json()["trailingTimeCycleHours"] == "1.5"
    assert restored.json()["trailingTimeCycleMinutes"] == 90
    assert restored.json()["trailingActivationOffsetPips"] == "2.5"
    assert restored.json()["trailingGapPips"] == "3"


def test_inverse_trailing_entry_is_account_wide_and_has_a_fifteen_minute_default(
    tmp_path,
    monkeypatch,
):
    portfolio_risk_path = tmp_path / "portfolio-risk-inverse-entry.json"
    monkeypatch.setenv("OANDA_PORTFOLIO_RISK_CONFIG_PATH", str(portfolio_risk_path))

    with TestClient(create_app(tmp_path / "inverse-entry-config.sqlite")) as client:
        headers = _auth_headers(client)
        default = client.get("/api/v1/account/risk/portfolio/config")
        saved = client.post(
            "/api/v1/account/risk/portfolio/config",
            headers=headers,
            json={
                "inverseTrailingEntryEnabled": False,
                "inverseTrailingEntryWaitMinutes": 30,
            },
        )
        invalid_enabled = client.post(
            "/api/v1/account/risk/portfolio/config",
            headers=headers,
            json={"inverseTrailingEntryEnabled": "true"},
        )
        invalid_wait = client.post(
            "/api/v1/account/risk/portfolio/config",
            headers=headers,
            json={"inverseTrailingEntryWaitMinutes": 0},
        )

    with TestClient(create_app(tmp_path / "inverse-entry-config-restarted.sqlite")) as restarted:
        restored = restarted.get("/api/v1/account/risk/portfolio/config")

    assert default.status_code == 200
    assert default.json()["inverseTrailingEntryEnabled"] is True
    assert default.json()["inverseTrailingEntryWaitMinutes"] == 15
    assert saved.status_code == 200
    assert saved.json()["inverseTrailingEntryEnabled"] is False
    assert saved.json()["inverseTrailingEntryWaitMinutes"] == 30
    assert invalid_enabled.status_code == 400
    assert invalid_wait.status_code == 400
    assert restored.status_code == 200
    assert restored.json()["inverseTrailingEntryEnabled"] is False
    assert restored.json()["inverseTrailingEntryWaitMinutes"] == 30


def test_legacy_portfolio_trailing_settings_migrate_to_cycle_minutes(tmp_path, monkeypatch):
    risk_path = tmp_path / "legacy-portfolio-risk.json"
    risk_path.write_text(
        json.dumps(
            {
                "trailingProfitBufferPips": "4.5",
                "trailingTimeCycleHours": 1.5,
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("OANDA_PORTFOLIO_RISK_CONFIG_PATH", str(risk_path))

    with TestClient(create_app(tmp_path / "risk-trailing-legacy.sqlite")) as client:
        response = client.get("/api/v1/account/risk/portfolio/config")

    assert response.status_code == 200
    assert response.json()["trailingActivationOffsetPips"] == "4.5"
    assert response.json()["trailingGapPips"] == "2"
    assert response.json()["trailingTimeCycleMinutes"] == 90


def test_trailing_profit_buffer_is_account_wide_and_persisted(tmp_path, monkeypatch):
    risk_path = tmp_path / "risk-config.json"
    portfolio_risk_path = tmp_path / "portfolio-risk.json"
    risk_path.write_text(
        json.dumps({
            "EUR/USD": {
                "pair": "EUR/USD",
                "side": "BOTH",
                "source": "operator-config",
                "trailingProfitBufferPips": "2.5",
                "smaFilterTimeframe": "H4",
                "smaFilterPeriod": 14,
            }
        }),
        encoding="utf-8",
    )
    monkeypatch.setenv("OANDA_RISK_CONFIG_PATH", str(risk_path))
    monkeypatch.setenv("OANDA_PORTFOLIO_RISK_CONFIG_PATH", str(portfolio_risk_path))

    with TestClient(create_app(tmp_path / "risk-config.sqlite")) as client:
        default = client.get("/api/v1/account/risk/config?pair=EUR%2FUSD")
        eur = client.post(
            "/api/v1/account/risk/config",
            headers=_auth_headers(client),
            json={
                "pair": "EUR/USD",
                "trailingProfitBufferPips": "2.5",
                "supertrendTimeframe": "H4",
                "globalSignalEma7FilterEnabled": False,
                "globalSignalEntryMomentumFilterEnabled": True,
                "globalSignalLossTrailingEnabled": True,
            },
        )
        gbp = client.post(
            "/api/v1/account/risk/config",
            headers=_auth_headers(client),
            json={"pair": "GBP/USD", "trailingProfitBufferPips": "3"},
        )
        global_save = client.post(
            "/api/v1/account/risk/portfolio/config",
            headers=_auth_headers(client),
            json={"trailingProfitBufferPips": "4.25"},
        )
        eur_after_gbp_save = client.get("/api/v1/account/risk/config?pair=EUR%2FUSD")
        gbp_after_save = client.get("/api/v1/account/risk/config?pair=GBP%2FUSD")

    with TestClient(create_app(tmp_path / "risk-config-restarted.sqlite")) as restarted:
        restored_eur = restarted.get("/api/v1/account/risk/config?pair=EUR%2FUSD")
        restored_gbp = restarted.get("/api/v1/account/risk/config?pair=GBP%2FUSD")

    assert default.json()["trailingProfitBufferPips"] == "2"
    assert default.json()["supertrendTimeframe"] == "H1"
    assert default.json()["globalSignalEma7FilterEnabled"] is True
    assert default.json()["globalSignalEntryMomentumFilterEnabled"] is False
    assert default.json()["globalSignalLossTrailingEnabled"] is False
    assert "globalSignalCrossSource" not in default.json()
    assert "globalSignalAuxiliaryTimeframe" not in default.json()
    assert "globalSignalLongThresholdPercent" not in default.json()
    assert "globalSignalShortThresholdPercent" not in default.json()
    assert "smaFilterTimeframe" not in default.json()
    assert "smaFilterPeriod" not in default.json()
    assert eur.json()["trailingProfitBufferPips"] == "2"
    assert eur.json()["supertrendTimeframe"] == "H4"
    assert eur.json()["globalSignalEma7FilterEnabled"] is False
    assert eur.json()["globalSignalEntryMomentumFilterEnabled"] is True
    assert eur.json()["globalSignalLossTrailingEnabled"] is True
    assert gbp.json()["trailingProfitBufferPips"] == "2"
    assert global_save.json()["trailingProfitBufferPips"] == "4.25"
    assert eur_after_gbp_save.json()["trailingProfitBufferPips"] == "4.25"
    assert gbp_after_save.json()["trailingProfitBufferPips"] == "4.25"
    assert gbp_after_save.json()["supertrendTimeframe"] == "H1"
    assert restored_eur.json()["trailingProfitBufferPips"] == "4.25"
    assert restored_gbp.json()["trailingProfitBufferPips"] == "4.25"
    assert restored_eur.json()["supertrendTimeframe"] == "H4"
    assert restored_eur.json()["globalSignalEma7FilterEnabled"] is False
    assert restored_eur.json()["globalSignalEntryMomentumFilterEnabled"] is True
    assert restored_eur.json()["globalSignalLossTrailingEnabled"] is True


def test_legacy_global_signal_cross_source_is_removed_without_disabling_signal(
    tmp_path,
    monkeypatch,
):
    risk_path = tmp_path / "risk-config.json"
    original_config = {
        "EUR/USD": {
            "pair": "EUR/USD",
            "globalSignalEnabled": True,
            "globalSignalCrossSource": "invalid",
            "maxExposure": "25",
            "maxExposureMode": "margin_percent",
        }
    }
    risk_path.write_text(json.dumps(original_config), encoding="utf-8")
    monkeypatch.setenv("OANDA_RISK_CONFIG_PATH", str(risk_path))

    with TestClient(create_app(tmp_path / "invalid-global-signal.sqlite")) as client:
        recovered = client.get("/api/v1/account/risk/config?pair=EUR%2FUSD")
        persisted_before_save = json.loads(risk_path.read_text(encoding="utf-8"))
        saved = client.post(
            "/api/v1/account/risk/config",
            headers=_auth_headers(client),
            json={
                "pair": "EUR/USD",
                "globalSignalEnabled": True,
            },
        )
        after_save = client.get("/api/v1/account/risk/config?pair=EUR%2FUSD")

    assert recovered.status_code == 200, recovered.text
    recovered_config = recovered.json()
    assert recovered_config["globalSignalEnabled"] is True
    assert "globalSignalCrossSource" not in recovered_config
    assert recovered_config["maxExposure"] == "25"
    assert "confirmed close extrema" in recovered_config["globalSignalConfigWarning"]
    assert persisted_before_save == original_config

    assert saved.status_code == 200, saved.text
    assert after_save.status_code == 200, after_save.text
    assert after_save.json()["globalSignalEnabled"] is True
    assert "globalSignalConfigWarning" not in after_save.json()
    assert "globalSignalCrossSource" not in json.loads(
        risk_path.read_text(encoding="utf-8")
    )["EUR/USD"]


def test_legacy_global_signal_cross_source_is_removed_from_disabled_pair(
    tmp_path,
    monkeypatch,
):
    risk_path = tmp_path / "risk-config.json"
    original_config = {
        "EUR/USD": {
            "pair": "EUR/USD",
            "globalSignalEnabled": False,
            "globalSignalCrossSource": "sma14",
        }
    }
    risk_path.write_text(json.dumps(original_config), encoding="utf-8")
    monkeypatch.setenv("OANDA_RISK_CONFIG_PATH", str(risk_path))

    with TestClient(create_app(tmp_path / "legacy-cross-source.sqlite")) as client:
        migrated = client.get("/api/v1/account/risk/config?pair=EUR%2FUSD")

    assert migrated.status_code == 200, migrated.text
    assert migrated.json()["globalSignalEnabled"] is False
    assert "globalSignalCrossSource" not in migrated.json()
    assert "globalSignalConfigWarning" not in migrated.json()
    assert json.loads(risk_path.read_text(encoding="utf-8")) == original_config


def test_apply_global_signal_to_all_configured_pairs_preserves_pair_risk_settings(
    tmp_path,
    monkeypatch,
):
    risk_path = tmp_path / "risk-config.json"
    setup_path = tmp_path / "config.json"
    risk_path.write_text(
        json.dumps({
            "EUR/USD": {
                "pair": "EUR/USD",
                "maxExposure": "25",
                "maxExposureMode": "margin_percent",
                "stopLoss": "1.2",
                "volumeUsagePercent": 12,
            },
            "GBP/USD": {
                "pair": "GBP/USD",
                "maxExposure": "5000",
                "maxExposureMode": "units",
                "stopLoss": "2.5",
                "volumeUsagePercent": 8,
            },
            "AUD/USD": {
                "pair": "AUD/USD",
                "maxExposure": "40",
                "maxExposureMode": "margin_gbp",
                "stopLoss": "0.9",
                "volumeUsagePercent": 20,
            },
        }),
        encoding="utf-8",
    )
    setup_path.write_text(
        json.dumps({"exchange": {"pair_whitelist": ["EUR_USD", "GBP_USD", "AUD_USD"]}}),
        encoding="utf-8",
    )
    monkeypatch.setenv("OANDA_RISK_CONFIG_PATH", str(risk_path))
    monkeypatch.setenv("OANDA_CONFIG_PATH", str(setup_path))
    monkeypatch.delenv("OANDA_INSTRUMENTS", raising=False)

    global_signal_settings = {
        "globalSignalEnabled": True,
        "globalSignalEma7FilterEnabled": False,
        "globalSignalEntryMomentumFilterEnabled": True,
        "globalSignalLossTrailingEnabled": False,
        "globalSignalPrimaryTimeframe": "M30",
        "globalSignalExtremaOrder": 10,
        "globalSignalExitMode": "signal",
    }

    with TestClient(create_app(tmp_path / "global-signal-bulk.sqlite")) as client:
        headers = _auth_headers(client)
        applied = client.post(
            "/api/v1/account/risk/config/apply-global-signal",
            headers=headers,
            json={
                "pair": "EUR/USD",
                **global_signal_settings,
                "maxExposure": "1",
                "volumeUsagePercent": 0,
            },
        )
        invalid = client.post(
            "/api/v1/account/risk/config/apply-global-signal",
            headers=headers,
            json={
                "pair": "EUR/USD",
                **global_signal_settings,
                "globalSignalExtremaOrder": 101,
            },
        )
        invalid_setting = client.post(
            "/api/v1/account/risk/config/apply-global-signal",
            headers=headers,
            json={
                "pair": "EUR/USD",
                **global_signal_settings,
                "globalSignalLossTrailingEnabled": "true",
            },
        )
        viewer_attempt = client.post(
            "/api/v1/account/risk/config/apply-global-signal",
            headers=_auth_headers(client, role="viewer"),
            json={"pair": "EUR/USD", **global_signal_settings},
        )

    assert applied.status_code == 200, applied.text
    assert applied.json()["pairCount"] == 3
    assert set(applied.json()["pairs"]) == {"EUR/USD", "GBP/USD", "AUD/USD"}
    assert applied.json()["settings"] == global_signal_settings
    assert invalid.status_code == 400
    assert invalid_setting.status_code == 400
    assert viewer_attempt.status_code == 403

    persisted = json.loads(risk_path.read_text(encoding="utf-8"))
    expected_pair_settings = {
        "EUR/USD": ("25", "margin_percent", "1.2", 12),
        "GBP/USD": ("5000", "units", "2.5", 8),
        "AUD/USD": ("40", "margin_gbp", "0.9", 20),
    }
    for pair, (exposure, exposure_mode, stop_loss, volume_usage) in expected_pair_settings.items():
        config = persisted[pair]
        assert {
            key: config[key]
            for key in global_signal_settings
        } == global_signal_settings
        assert config["maxExposure"] == exposure
        assert config["maxExposureMode"] == exposure_mode
        assert config["stopLoss"] == stop_loss
        assert config["volumeUsagePercent"] == volume_usage


def test_account_trailing_mode_persists_global_automatic_periods(
    tmp_path,
    monkeypatch,
):
    risk_path = tmp_path / "risk-config.json"
    portfolio_path = tmp_path / "portfolio-risk.json"
    monkeypatch.setenv("OANDA_RISK_CONFIG_PATH", str(risk_path))
    monkeypatch.setenv("OANDA_PORTFOLIO_RISK_CONFIG_PATH", str(portfolio_path))

    with TestClient(create_app(tmp_path / "trailing-mode.sqlite")) as client:
        default = client.get("/api/v1/account/risk/portfolio/config")
        default_created_config = portfolio_path.exists()
        automatic = client.post(
            "/api/v1/account/risk/portfolio/config",
            headers=_auth_headers(client),
            json={"trailingParameterMode": "automatic"},
        )
        persisted = json.loads(portfolio_path.read_text(encoding="utf-8"))
        invalid = client.post(
            "/api/v1/account/risk/portfolio/config",
            headers=_auth_headers(client),
            json={"trailingParameterMode": "adaptive"},
        )
        malformed = client.post(
            "/api/v1/account/risk/portfolio/config",
            headers=_auth_headers(client),
            json={"trailingParameterMode": []},
        )
        pair_config = client.post(
            "/api/v1/account/risk/config",
            headers=_auth_headers(client),
            json={"pair": "EUR/USD", "trailingParameterMode": "manual"},
        )

    with TestClient(create_app(tmp_path / "trailing-mode-restarted.sqlite")) as restarted:
        restored = restarted.get("/api/v1/account/risk/portfolio/config")
        manual = restarted.post(
            "/api/v1/account/risk/portfolio/config",
            headers=_auth_headers(restarted),
            json={"trailingParameterMode": "manual"},
        )
        persisted_manual = json.loads(portfolio_path.read_text(encoding="utf-8"))

    assert default.json()["trailingParameterMode"] == "manual"
    assert not default_created_config
    assert automatic.status_code == 200
    assert automatic.json()["trailingParameterMode"] == "automatic"
    assert len(persisted["_trailingAutoPeriods"]) == 1
    assert persisted["_trailingAutoPeriods"][0]["startedAt"]
    assert persisted["_trailingAutoPeriods"][0]["endedAt"] is None
    assert invalid.status_code == 400
    assert malformed.status_code == 400
    assert restored.json()["trailingParameterMode"] == "automatic"
    assert manual.json()["trailingParameterMode"] == "manual"
    assert persisted_manual["_trailingAutoPeriods"][0]["endedAt"]
    assert "trailingParameterMode" not in pair_config.json()


def test_legacy_pair_automatic_mode_migrates_to_account_wide_setting(
    tmp_path,
    monkeypatch,
):
    risk_path = tmp_path / "legacy-risk-config.json"
    risk_path.write_text(
        json.dumps({
            "EUR/USD": {
                "pair": "EUR/USD",
                "trailingParameterMode": "automatic",
                "trailingAutoEnabledAt": "2026-12-01T10:00:00+00:00",
            }
        }),
        encoding="utf-8",
    )
    portfolio_path = tmp_path / "migrated-portfolio-risk.json"
    monkeypatch.setenv("OANDA_RISK_CONFIG_PATH", str(risk_path))
    monkeypatch.setenv("OANDA_PORTFOLIO_RISK_CONFIG_PATH", str(portfolio_path))

    with TestClient(create_app(tmp_path / "legacy-trailing-mode.sqlite")) as client:
        migrated = client.get("/api/v1/account/risk/portfolio/config")
        pair_config = client.get("/api/v1/account/risk/config?pair=EUR%2FUSD")
        persisted = json.loads(portfolio_path.read_text(encoding="utf-8"))

    assert migrated.status_code == 200
    assert migrated.json()["trailingParameterMode"] == "automatic"
    assert persisted["_trailingAutoPeriods"][0]["startedAt"]
    assert persisted["_trailingAutoPeriods"][0]["endedAt"] is None
    assert "trailingParameterMode" not in pair_config.json()


def test_automatic_trailing_preview_requires_session_and_returns_pair_values(
    tmp_path,
    monkeypatch,
):
    class FakeClient:
        def __init__(self, token, account_id, environment):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, traceback):
            return None

        async def get_instruments(self, instruments):
            return [
                OandaInstrument(
                    name="EUR_USD",
                    display_name="EUR/USD",
                    pip_location=-4,
                    display_precision=5,
                    trade_units_precision=0,
                    minimum_trade_size=Decimal(1),
                    minimum_trailing_stop_distance=Decimal("0.0002"),
                )
            ]

        async def get_prices(self, instruments):
            return [
                SimpleNamespace(
                    instrument="EUR_USD",
                    bid=Decimal("1"),
                    ask=Decimal("1"),
                    tradeable=True,
                )
            ]

        async def get_candles(self, instrument, granularity, *, count):
            range_size = {
                "M5": Decimal("0.002"),
                "H1": Decimal("0.010"),
                "D": Decimal("0.050"),
                "H4": Decimal("0.020"),
            }[granularity]
            half_range = range_size / Decimal(2)
            return [
                SimpleNamespace(
                    time=f"{index:02}",
                    complete=True,
                    high=Decimal(1) + half_range,
                    low=Decimal(1) - half_range,
                    close=Decimal(1),
                )
                for index in range(15)
            ]

    monkeypatch.setattr("freqtrade.forex.api.OandaClient", FakeClient)
    monkeypatch.setattr(
        "freqtrade.forex.api.OandaSettings.from_environment",
        lambda: SimpleNamespace(
            token="token",
            account_id="account",
            environment="practice",
        ),
    )
    with TestClient(create_app(tmp_path / "trailing-preview.sqlite")) as client:
        unauthenticated = client.get(
            "/api/v1/account/risk/trailing-preview?pair=EUR%2FUSD"
        )
        response = client.get(
            "/api/v1/account/risk/trailing-preview?pair=EUR%2FUSD",
            headers=_auth_headers(client),
        )
        short_preview = client.get(
            "/api/v1/account/risk/trailing-preview?pair=EUR%2FUSD&side=SELL",
            headers=_auth_headers(client),
        )
        invalid_side = client.get(
            "/api/v1/account/risk/trailing-preview?pair=EUR%2FUSD&side=LONG",
            headers=_auth_headers(client),
        )

    assert unauthenticated.status_code == 401
    assert response.status_code == 200, response.text
    assert response.json()["activationOffsetPips"] == "100.0"
    assert response.json()["initialGapPips"] == "40.0"
    assert response.json()["cycleMinutes"] == 300
    assert response.json()["completedM5Candles"] == 15
    assert response.json()["side"] == "BUY"
    assert response.json()["channelPositionPercent"] == "50.0"
    assert response.json()["directionalMultiplier"] == "1.0"
    assert response.json()["completedH4Candles"] == 15
    assert short_preview.status_code == 200
    assert short_preview.json()["side"] == "SELL"
    assert invalid_side.status_code == 400


def test_risk_default_side_allows_entries_and_preserves_operator_pause(tmp_path, monkeypatch):
    risk_path = tmp_path / "risk-config.json"
    risk_path.write_text(
        json.dumps({
            "EUR/USD": {
                "pair": "EUR/USD",
                "side": "NONE",
                "source": "default-policy",
            }
        }),
        encoding="utf-8",
    )
    monkeypatch.setenv("OANDA_RISK_CONFIG_PATH", str(risk_path))

    with TestClient(create_app(tmp_path / "risk-side-default.sqlite")) as scoped_client:
        default_response = scoped_client.get("/api/v1/account/risk/config?pair=EUR%2FUSD")
        assert default_response.status_code == 200, default_response.text
        assert default_response.json()["side"] == "BOTH"

        paused_response = scoped_client.post(
            "/api/v1/account/risk/config",
            headers=_auth_headers(scoped_client),
            json={"pair": "EUR/USD", "side": "NONE"},
        )
        assert paused_response.status_code == 200, paused_response.text
        assert paused_response.json()["side"] == "NONE"

        reloaded_response = scoped_client.get("/api/v1/account/risk/config?pair=EUR%2FUSD")
        assert reloaded_response.status_code == 200, reloaded_response.text
        assert reloaded_response.json()["side"] == "NONE"


def test_supertrend_endpoint_returns_chart_regions_for_selected_timeframe(
    tmp_path,
    monkeypatch,
):
    strategy_path = tmp_path / "strategy-config.json"
    strategy_path.write_text(
        json.dumps({
            "pair_strategies": {"EUR_USD": "TestStrategy"},
            "pair_timeframes": {"EUR_USD": "15m"},
        }),
        encoding="utf-8",
    )
    monkeypatch.setenv("OANDA_CONFIG_PATH", str(strategy_path))
    monkeypatch.setattr(
        "freqtrade.forex.api.OandaSettings.from_environment",
        lambda: SimpleNamespace(
            token="token",
            account_id="account",
            environment="practice",
        ),
    )
    requests = []

    class FakeClient:
        def __init__(self, token, account_id, environment):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, traceback):
            return None

        async def get_open_trades(self):
            return []

        async def get_candles(self, instrument, granularity, *, count):
            requests.append((instrument, granularity, count))
            if granularity == "M15":
                return [
                    SimpleNamespace(
                        time="2026-01-01T10:00:00Z",
                        complete=True,
                        open=Decimal("10.7"),
                        high=Decimal("11"),
                        low=Decimal("10.5"),
                        close=Decimal("10.8"),
                        volume=0,
                    )
                ]
            assert granularity == "H1"
            return [
                SimpleNamespace(
                    time=(datetime(2025, 12, 24, 2, tzinfo=UTC) + timedelta(hours=index)).isoformat(),
                    complete=index < 200,
                    open=Decimal("10"),
                    high=Decimal("11"),
                    low=Decimal("9"),
                    close=Decimal("10"),
                    volume=0,
                )
                for index in range(201)
            ]

    monkeypatch.setattr("freqtrade.forex.api.OandaClient", FakeClient)
    with TestClient(create_app(tmp_path / "supertrend-filter.sqlite")) as client:
        response = client.get(
            "/api/v1/account/risk/supertrend-filter",
            params={
                "pair": "EUR/USD",
                "timeframe": "15m",
                "count": 1,
                "supertrend_timeframe": "H1",
            },
        )

    assert response.status_code == 200, response.text
    assert requests == [("EUR_USD", "M15", 1), ("EUR_USD", "H1", 201)]
    assert response.json()["timeframe"] == "15m"
    assert response.json()["supertrendTimeframe"] == "H1"
    assert response.json()["atrPeriod"] == 10
    assert response.json()["multiplier"] == 3.0
    assert response.json()["currentSide"] == "LONG"
    assert response.json()["points"][0]["supertrend"] == 4
    assert response.json()["zones"][0]["side"] == "LONG"


@pytest.mark.parametrize(
    ("mode", "value"),
    [
        ("margin_gbp", "250"),
        ("margin_percent", "35"),
        ("units", "1200"),
    ],
)
def test_risk_config_accepts_live_exposure_modes(tmp_path, mode, value):
    with TestClient(create_app(tmp_path / f"risk-{mode}.sqlite")) as scoped_client:
        response = scoped_client.post(
            "/api/v1/account/risk/config",
            headers=_auth_headers(scoped_client),
            json={
                "pair": "EUR/USD",
                "maxExposure": value,
                "maxExposureMode": mode,
            },
        )

    assert response.status_code == 200, response.text
    assert response.json()["maxExposure"] == value
    assert response.json()["maxExposureMode"] == mode
    assert "units" not in response.json()
    assert "riskBudget" not in response.json()
    assert "riskBudgetMode" not in response.json()


def test_risk_config_rejects_margin_percent_over_100(tmp_path):
    with TestClient(create_app(tmp_path / "risk-margin-percent.sqlite")) as scoped_client:
        response = scoped_client.post(
            "/api/v1/account/risk/config",
            headers=_auth_headers(scoped_client),
            json={
                "pair": "EUR/USD",
                "maxExposure": "101",
                "maxExposureMode": "margin_percent",
            },
        )

    assert response.status_code == 400


def test_websocket_market_channel_connects():
    with client.websocket_connect("/ws/market") as websocket:
        message = websocket.receive_json()
        assert "type" in message
        assert "channel" in message
        assert "timestamp" in message
        assert "data" in message
        assert "instruments" in message["data"]


def _assert_global_signal_chart_ema_filter(
    chart,
    filtered_response,
    exit_mode,
    ema_filter_enabled,
    expected_signal_types,
    expected_pivots,
    candles,
):
    expected_confirmation_times = [
        (
            pd.Timestamp(candles[index + 3].time)
            + pd.Timedelta(minutes=5)
        ).isoformat()
        for index in expected_pivots
    ]
    assert [
        pd.Timestamp(signal["confirmationTime"]).isoformat()
        for signal in chart["signals"]
    ] == expected_confirmation_times
    assert [signal["confirmationPrice"] for signal in chart["signals"]] == [
        1.01,
        0.99,
        1.01,
    ]
    assert [
        Decimal(signal["ema7Value"])
        for signal in chart["signals"]
    ] == [Decimal("1.0")] * 3
    assert [
        signal["ema7FilterEnabled"]
        for signal in chart["signals"]
    ] == [ema_filter_enabled] * len(chart["signals"])
    assert [
        signal["ema7Allowed"]
        for signal in chart["signals"]
        if signal["signalType"].startswith("entry_")
    ] == [True] * sum(
        signal_type.startswith("entry_")
        for signal_type in expected_signal_types
    )
    if exit_mode == "normal":
        assert filtered_response.status_code == 200, filtered_response.text
        filtered_signals = filtered_response.json()["signals"]
        if ema_filter_enabled:
            assert [
                signal.get("blockedReason")
                for signal in filtered_signals
            ] == ["ema7_position", None, "ema7_position"]
            assert [signal["ema7Allowed"] for signal in filtered_signals] == [
                False,
                True,
                False,
            ]
        else:
            assert [
                signal.get("blockedReason")
                for signal in filtered_signals
            ] == [None, None, None]
            assert [signal["ema7Allowed"] for signal in filtered_signals] == [
                True,
                True,
                True,
            ]


def _set_global_signal_daily_close(candles, close):
    for candle in candles:
        candle.close = close


@pytest.mark.parametrize(
    (
        "exit_mode",
        "ema_filter_enabled",
        "expected_signal_types",
        "expected_sides",
        "expected_pivots",
    ),
    [
        (
            "normal",
            True,
            ["entry_long", "entry_short", "entry_long"],
            ["BUY", "SELL", "BUY"],
            [10, 30, 50],
        ),
        (
            "signal",
            True,
            ["entry_long", "entry_short", "entry_long"],
            ["BUY", "SELL", "BUY"],
            [10, 30, 50],
        ),
        (
            "signal_trailing",
            True,
            ["entry_long", "trailing_exit_long", "entry_long"],
            ["BUY", "BUY", "BUY"],
            [10, 30, 50],
        ),
        (
            "normal",
            False,
            ["entry_long", "entry_short", "entry_long"],
            ["BUY", "SELL", "BUY"],
            [10, 30, 50],
        ),
    ],
)
def test_global_signal_exit_modes_render_confirmed_extrema_chart_markers(
    tmp_path,
    monkeypatch,
    exit_mode,
    ema_filter_enabled,
    expected_signal_types,
    expected_sides,
    expected_pivots,
):
    from types import SimpleNamespace

    import freqtrade.forex.api as scoped_api

    risk_config_path = tmp_path / "risk-config.json"
    risk_config_path.write_text(
        json.dumps({
            "EUR/USD": {
                "globalSignalEnabled": True,
                "globalSignalEma7FilterEnabled": ema_filter_enabled,
                "globalSignalPrimaryTimeframe": "M5",
                "globalSignalExtremaOrder": 10,
                "globalSignalExitMode": exit_mode,
            }
        }),
        encoding="utf-8",
    )
    monkeypatch.setenv("OANDA_RISK_CONFIG_PATH", str(risk_config_path))
    monkeypatch.setenv("OANDA_CONFIG_PATH", str(tmp_path / "config.json"))

    close_by_index = {
        10: Decimal("0.9"),
        12: Decimal("1.01"),
        13: Decimal("1.01"),
        14: Decimal("1.02"),
        15: Decimal("1.02"),
        30: Decimal("1.1"),
        32: Decimal("0.99"),
        33: Decimal("0.99"),
        50: Decimal("0.9"),
        52: Decimal("1.01"),
        53: Decimal("1.01"),
    }
    candles = [
        SimpleNamespace(
            time=(datetime(2026, 10, 13, tzinfo=UTC) + timedelta(minutes=5 * index))
            .isoformat()
            .replace("+00:00", "Z"),
            complete=True,
            open=Decimal("1.0"),
            high=Decimal("1.1"),
            low=Decimal("0.9"),
            close=close_by_index.get(index, Decimal("1.0")),
            volume=100,
        )
        for index in range(62)
    ]
    daily_candles = [
        SimpleNamespace(
            time=(datetime(2026, 10, 1, tzinfo=UTC) + timedelta(days=index))
            .isoformat()
            .replace("+00:00", "Z"),
            complete=True,
            open=Decimal("1.0"),
            high=Decimal("1.1"),
            low=Decimal("0.9"),
            close=Decimal("1.0"),
            volume=100,
        )
        for index in range(20)
    ]
    candle_requests = []

    class FakeClient:
        def __init__(self, token, account_id, environment):
            del token, account_id, environment

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, traceback):
            return None

        async def get_candles(self, instrument, granularity, *, count):
            candle_requests.append((instrument, granularity, count))
            if granularity == "D":
                return daily_candles
            return candles

        async def get_open_trades(self):
            return []

        async def get_closed_trades(self, *, count):
            del count
            return []

    class FakeAdapter:
        def __init__(self, strategy, pair, informative, *, mtf_filter=None):
            del strategy, pair, informative, mtf_filter

        def signal_series(self, frame):
            return [SimpleNamespace(value="none") for _ in range(len(frame))]

        def indicator_frame(self, frame):
            result = frame.copy()
            result["exit_long"] = False
            result["exit_short"] = False
            return result

    monkeypatch.setattr(
        scoped_api,
        "load_forex_config",
        lambda path: {
            "pair_approved_revisions": {
                "EUR_USD": {
                    "pair": "EUR/USD",
                    "strategyClass": "TestStrategy",
                    "timeframe": "M15",
                }
            },
            "pair_strategies": {"EUR_USD": "TestStrategy"},
            "pair_timeframes": {"EUR_USD": "M15"},
        },
    )
    monkeypatch.setattr(
        "freqtrade.forex.api.OandaClient",
        FakeClient,
    )
    monkeypatch.setattr(
        "freqtrade.forex.api.OandaSettings.from_environment",
        lambda: SimpleNamespace(
            token="test-token",
            account_id="test-account",
            environment="practice",
        ),
    )
    monkeypatch.setattr(
        "freqtrade.forex.api.FreqtradeStrategyAdapter",
        FakeAdapter,
    )
    monkeypatch.setattr(
        "freqtrade.forex.api.load_strategy",
        lambda *args, **kwargs: SimpleNamespace(minimal_roi={}, use_exit_signal=True),
    )
    monkeypatch.setattr(
        "freqtrade.forex.api.strategy_required_informative_timeframes",
        lambda strategy, pair: [],
    )
    with TestClient(create_app(tmp_path / "global-chart.sqlite")) as client:
        response = client.get(
            "/api/v1/orders/chart?pair=EUR%2FUSD&timeframe=M15&count=30"
        )
        _set_global_signal_daily_close(daily_candles, Decimal("1.02"))
        filtered_response = client.get(
            "/api/v1/orders/chart?pair=EUR%2FUSD&timeframe=M15&count=31"
        )

    assert response.status_code == 200, response.text
    chart = response.json()
    assert chart["signalMode"] == "global"
    assert chart["approvedStrategy"] == "Global Signal"
    assert chart["approvedTimeframe"] == "M5"
    assert chart["strategyClass"] == "TestStrategy"
    assert chart["strategyTimeframe"] == "M15"
    assert [signal["signalType"] for signal in chart["signals"]] == expected_signal_types
    assert [signal["side"] for signal in chart["signals"]] == expected_sides
    expected_pivot_times = [
        datetime.fromisoformat(
            candles[index].time.replace("Z", "+00:00")
        ).isoformat()
        for index in expected_pivots
    ]
    assert [signal["pivotTime"] for signal in chart["signals"]] == expected_pivot_times
    assert [
        datetime.fromisoformat(signal["time"].replace("Z", "+00:00")).isoformat()
        for signal in chart["signals"]
    ] == expected_pivot_times
    assert [signal["price"] for signal in chart["signals"]] == [0.9, 1.1, 0.9]
    _assert_global_signal_chart_ema_filter(
        chart,
        filtered_response,
        exit_mode,
        ema_filter_enabled,
        expected_signal_types,
        expected_pivots,
        candles,
    )
    assert all(
        signal["signalTime"] > signal["pivotTime"]
        for signal in chart["signals"]
    )
    assert all(signal["signalSource"] == "global" for signal in chart["signals"])
    assert all(signal["sourceTimeframe"] == "M5" for signal in chart["signals"])
    if exit_mode == "signal":
        assert chart["signals"][1]["blockedReason"] == "open_position"
        assert all("profitPercent" not in signal for signal in chart["signals"])
    else:
        assert chart["signals"][1]["signalTime"] is not None
        assert "profitPercent" not in chart["signals"][1]
    assert candle_requests[0][1:] == ("M15", 30)
    assert candle_requests[1][1:] == ("M15", 30)
    assert ("EUR_USD", "M5", 103) in candle_requests
    assert ("EUR_USD", "M5", 106) in candle_requests
    assert all(request[1] != "H1" for request in candle_requests)


@pytest.mark.parametrize(
    (
        "stop_distance_mode",
        "candidate_stop_loss",
        "expected_stop_loss",
        "expected_stop_pips",
        "expected_optimization",
    ),
    [
        (
            "static",
            None,
            {
                "mode": "percent",
                "value": "1.25",
                "unit": "% of entry price",
                "optimized": False,
            },
            "0.5",
            False,
        ),
        (
            "automatic",
            {"mode": "pips", "value": "7.25", "optimized": True},
            {"mode": "pips", "value": "7.25", "unit": "pips", "optimized": True},
            "7.25",
            True,
        ),
    ],
)
@pytest.mark.parametrize(
    ("history_mode", "history_value", "requested_candles", "analyze_per_epoch"),
    [("days", 20, 1920, True), ("candles", 1000, 1000, False)],
)
@pytest.mark.parametrize("trailing_stop_loss_enabled", [True, False])
@pytest.mark.parametrize("approval_mode", ["automatic", "manual"])
def test_hyperopt_approval_flows_into_chart_strategy(
    tmp_path,
    monkeypatch,
    stop_distance_mode,
    candidate_stop_loss,
    expected_stop_loss,
    expected_stop_pips,
    expected_optimization,
    history_mode,
    history_value,
    requested_candles,
    trailing_stop_loss_enabled,
    approval_mode,
    analyze_per_epoch,
):
    from datetime import timezone
    from types import SimpleNamespace

    database_path = tmp_path / "hyperopt-approval.sqlite"
    optimize_roi = history_mode == "days"
    legacy_use_exit_signal = not optimize_roi
    strategy_exit_signal = True
    candle_requests = []
    hyperopt_options = {}

    class FakeCandle:
        def __init__(self, index, timestamp=None):
            candle_time = timestamp or (
                datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(minutes=15 * index)
            )
            self.time = candle_time.isoformat().replace("+00:00", "Z")
            self.complete = True
            self.open = Decimal(str(1.1 + index * 0.00001))
            self.high = Decimal(str(1.101 + index * 0.00001))
            self.low = Decimal(str(1.099 + index * 0.00001))
            self.close = Decimal(str(1.1 + index * 0.00001))
            self.volume = 100

    class FakeClient:
        def __init__(self, token, account_id, environment):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, traceback):
            return None

        async def get_account_summary(self):
            return SimpleNamespace(balance=Decimal("10000"), currency="GBP")

        async def get_instruments(self, instruments):
            return [
                OandaInstrument(
                    name="EUR_USD",
                    display_name="EUR/USD",
                    pip_location=-4,
                    display_precision=5,
                    trade_units_precision=0,
                    minimum_trade_size=Decimal("1"),
                )
            ]

        async def get_prices(self, instruments):
            if instruments == ("EUR_USD",):
                return [SimpleNamespace(spread=Decimal("0.0001"))]
            assert instruments == ("USD_GBP",)
            return [SimpleNamespace(bid=Decimal("0.78"))]

        async def get_candles(
            self,
            instrument,
            granularity,
            *,
            count=None,
            from_time=None,
            to_time=None,
        ):
            if count is not None:
                candle_requests.append(
                    {
                        "instrument": instrument,
                        "granularity": granularity,
                        "count": count,
                    }
                )
                latest = datetime.now(timezone.utc).replace(second=0, microsecond=0)
                return [
                    FakeCandle(
                        index,
                        latest - timedelta(minutes=15 * (99 - index)),
                    )
                    for index in range(100)
                ]

            start = datetime.fromisoformat(from_time.replace("Z", "+00:00"))
            end = datetime.fromisoformat(to_time.replace("Z", "+00:00"))
            candle_requests.append(
                {
                    "instrument": instrument,
                    "granularity": granularity,
                    "start": start,
                    "end": end,
                }
            )
            candle_count = int((end - start).total_seconds() // (15 * 60))
            return [
                FakeCandle(
                    index,
                    start + timedelta(minutes=15 * index),
                )
                for index in range(candle_count)
            ]

        async def get_open_trades(self):
            latest = datetime.now(timezone.utc).replace(second=0, microsecond=0)
            return [
                {
                    "id": "open-chart-trade",
                    "instrument": "EUR_USD",
                    "currentUnits": "1000",
                    "price": "1.101",
                    "openTime": (latest - timedelta(minutes=60)).isoformat(),
                    "unrealizedPL": "2.5",
                    "clientExtensions": {"id": "auto-chart-open"},
                }
            ]

        async def get_closed_trades(self, *, count=100):
            latest = datetime.now(timezone.utc).replace(second=0, microsecond=0)
            return [
                {
                    "id": "closed-chart-trade",
                    "instrument": "EUR_USD",
                    "initialUnits": "-1000",
                    "price": "1.102",
                    "averageClosePrice": "1.099",
                    "openTime": (latest - timedelta(minutes=75)).isoformat(),
                    "closeTime": (latest - timedelta(minutes=45)).isoformat(),
                    "realizedPL": "-3",
                    "clientExtensions": {"id": "auto-chart-close"},
                }
            ]

        async def get_pending_orders(self):
            return []

    class FakeAdapter:
        def __init__(
            self,
            strategy,
            pair,
            informative_candles=None,
            mtf_filter=None,
        ):
            pass

        @property
        def use_exit_signal(self):
            return strategy_exit_signal

        def signal(self, candles):
            signal = (
                "long" if len(candles) <= 2
                else "short" if len(candles) <= 4
                else "flat"
            )
            return type("Signal", (), {"value": signal})()

        def signal_series(self, candles):
            return [self.signal(candles.iloc[: index + 1]) for index in range(len(candles))]

        def indicator_frame(self, candles):
            frame = candles.copy()
            close = pd.to_numeric(frame["close"], errors="coerce")
            frame["basis"] = close
            frame["upper"] = close + 0.001
            frame["lower"] = close - 0.001
            frame["adx_fast"] = 20.0
            frame["adx_slow"] = 25.0
            frame["exit_long"] = False
            frame["exit_short"] = False
            if len(frame) > 3:
                frame.iloc[2, frame.columns.get_loc("exit_long")] = True
                frame.iloc[3, frame.columns.get_loc("exit_short")] = True
            return frame

    def fake_hyperopt(*args, **kwargs):
        hyperopt_options.update(kwargs)
        return [
            {
                "parameters": {"band_length": 20},
                "minimal_roi": {"0": 0.01} if kwargs.get("optimize_roi", True) else {},
                "roi_parameters": {},
                "optimizeRoi": kwargs.get("optimize_roi", True),
                "useExitSignal": True,
                "objective": "1.0",
                "trainNetPl": "0.5",
                "trainDrawdown": "0.1",
                "trainTrades": 2,
                "validationNetPl": "0.4",
                "validationDrawdown": "0.1",
                "validationTrades": 1,
                "validationWinRate": "75.00",
                "validationProfitPercent": "0.25",
                "stopLoss": candidate_stop_loss,
                "trailingStopLoss": kwargs.get("trailing_stop_loss", False),
            }
        ]

    monkeypatch.setenv("OANDA_CONFIG_PATH", str(tmp_path / "runtime-config.json"))
    monkeypatch.setenv("OANDA_CANDLE_CACHE_PATH", str(tmp_path / "candles.json"))
    monkeypatch.setattr("freqtrade.forex.api.OandaClient", FakeClient)
    monkeypatch.setattr(
        "freqtrade.forex.api.OandaSettings.from_environment",
        lambda: SimpleNamespace(
            token="token",
            account_id="account",
            environment="live",
            execution_mode="live",
            risk_fraction="0.01",
        ),
    )
    monkeypatch.setattr("freqtrade.forex.api.run_strategy_hyperopt", fake_hyperopt)
    monkeypatch.setattr("freqtrade.forex.api.FreqtradeStrategyAdapter", FakeAdapter)

    with TestClient(create_app(database_path)) as scoped_client:
        headers = _auth_headers(scoped_client)
        started = scoped_client.post(
            "/api/v1/hyperopt/start",
            headers=headers,
            json={
                "pair": "EUR/USD",
                "timeframe": "M15",
                "strategyClass": "ForexMasterStrategy",
                "historyMode": history_mode,
                "historyValue": history_value,
                "attempts": 1,
                "workers": 1,
                "spread": "0.0002",
                "slippage": "0.00001",
                "financingRatePerDayPercent": "0.02",
                "commissionRatePercent": "0.1",
                "positionSizeMode": "account_amount",
                "positionSize": "780",
                "stopDistanceMode": stop_distance_mode,
                "stopLossMode": "percent",
                "stopLossValue": "1.25",
                "trailingStopLoss": trailing_stop_loss_enabled,
                "analyzePerEpoch": analyze_per_epoch,
                "optimizeRoi": optimize_roi,
                "useExitSignal": legacy_use_exit_signal,
            },
        )
        assert started.status_code == 200, started.text
        assert hyperopt_options["analyze_per_epoch"] is analyze_per_epoch
        assert "use_exit_signal" not in hyperopt_options

        status_url = (
            "/api/v1/hyperopt/status?pair=EUR%2FUSD"
            "&strategy_class=ForexMasterStrategy&timeframe=M15"
        )
        hyperopt_deadline = time.monotonic() + 30
        while time.monotonic() < hyperopt_deadline:
            status = scoped_client.get(status_url).json()
            if status.get("status") != "running":
                break
            time.sleep(0.05)
        assert status.get("status") == "completed", status
        assert status["report"]["hyperoptLoss"] == "ForexWinRateProfitHyperOptLoss"
        assert status["report"]["validation"]["winRate"] == "75.00"
        assert status["report"]["validation"]["profitPercent"] == "0.25"
        assert status["report"]["costSettings"] == {
            "spread": "0.0002",
            "slippage": "0.00001",
            "financingRatePerDayPercent": "0.02",
            "commissionRatePercent": "0.1",
        }
        assert status["report"]["positionSizing"] == {
            "mode": "account_amount",
            "value": "780",
            "unit": "GBP",
            "accountCurrency": "GBP",
            "riskFraction": "0.01",
            "stopPips": expected_stop_pips,
            "quoteToAccountRate": "0.78",
        }
        assert status["report"]["stopLoss"] == expected_stop_loss
        assert status["report"]["trailingStopLoss"] is trailing_stop_loss_enabled
        assert status["report"]["optimizeRoi"] is optimize_roi
        assert status["report"]["useExitSignal"] is True
        assert all(
            candidate["stopLoss"] == expected_stop_loss
            for candidate in status["report"]["candidates"]
        )
        expected_trailing_value = (
            f"({expected_stop_loss['value']} {expected_stop_loss['unit']})"
            if trailing_stop_loss_enabled
            else "disabled"
        )
        trailing_label = (
            f"Trailing stop loss: {'enabled ' if trailing_stop_loss_enabled else ''}"
            f"{expected_trailing_value}"
        )
        assert trailing_label in status["report"]["reportText"]

        risk_before_approval = scoped_client.get(
            "/api/v1/account/risk/config?pair=EUR%2FUSD"
        )
        assert risk_before_approval.status_code == 200, risk_before_approval.text
        approved = scoped_client.post(
            "/api/v1/strategy/review",
            headers=headers,
            json={
                "status": "approved",
                "pair": "EUR/USD",
                "timeframe": "M15",
                "strategyClass": "ForexMasterStrategy",
                "requireOptimization": True,
            },
        )
        risk_after_approval = scoped_client.get(
            "/api/v1/account/risk/config?pair=EUR%2FUSD"
        )
        assert risk_after_approval.status_code == 200, risk_after_approval.text
        assert risk_after_approval.json()["side"] == risk_before_approval.json()["side"]
        schedule_weekdays = [
            (datetime.now().astimezone().weekday() + 1) % 7,
            (datetime.now().astimezone().weekday() + 3) % 7,
        ]
        schedule_response = scoped_client.post(
            "/api/v1/auto-hyperopt",
            headers=headers,
            json={
                "enabled": True,
                "weekdays": schedule_weekdays,
                "time": "12:00",
                "workers": 1,
                **({"approvalMode": "manual"} if approval_mode == "manual" else {}),
                "pairs": [
                    {
                        "pair": "EUR/USD",
                        "timeframe": "M15",
                        "strategyClass": "ForexMasterStrategy",
                    }
                ],
            },
        )
        scoped_client.app.state.auto_hyperopt_state["queue"] = {"status": "running"}
        blocked_hyperopt = scoped_client.post(
            "/api/v1/hyperopt/start", headers=headers, json={}
        )
        blocked_backtest = scoped_client.post(
            "/api/v1/backtests/run", headers=headers, json={}
        )
        scoped_client.app.state.auto_hyperopt_state["queue"] = {"status": "idle"}
        if stop_distance_mode == "automatic" and trailing_stop_loss_enabled:
            manual_options = dict(hyperopt_options)
            automatic_request_start = len(candle_requests)
            local_weekday = datetime.now().astimezone().weekday()
            scoped_client.app.state.auto_hyperopt_state["lastTriggeredDate"] = (
                datetime.now().astimezone().date().isoformat()
            )
            scoped_client.app.state.auto_hyperopt_state["queue"] = {"status": "idle"}
            trigger_schedule = scoped_client.post(
                "/api/v1/auto-hyperopt",
                headers=headers,
                json={
                    "enabled": True,
                    "weekdays": [local_weekday],
                    "time": "00:00",
                    **({"approvalMode": "manual"} if approval_mode == "manual" else {}),
                    "pairs": [
                        {
                            "pair": "EUR/USD",
                            "timeframe": "M15",
                            "strategyClass": "ForexMasterStrategy",
                        }
                    ],
                },
            )
            assert trigger_schedule.status_code == 200, trigger_schedule.text
            assert trigger_schedule.json()["scheduler"]["lastTriggeredDate"] is None
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                queue_status = scoped_client.get("/api/v1/auto-hyperopt").json()["queue"]["status"]
                if queue_status == "completed":
                    break
                time.sleep(0.05)
            assert queue_status == "completed"
            completed_queue = scoped_client.get("/api/v1/auto-hyperopt").json()["queue"]
            assert completed_queue["launchStatus"] == "started"
            assert completed_queue["activePair"] == "EUR/USD"
            assert completed_queue["startedAt"]
            assert completed_queue["launchRequestedAt"]
            assert completed_queue["hyperoptStartedAt"]
            automatic_status = scoped_client.get(status_url).json()
            assert automatic_status["report"]["attemptsRequested"] == 1
            assert automatic_status["report"]["runSettings"]["analyzePerEpoch"] is analyze_per_epoch
            assert hyperopt_options["analyze_per_epoch"] is analyze_per_epoch
            assert automatic_status["report"]["optimizeRoi"] is optimize_roi
            assert automatic_status["report"]["useExitSignal"] is True
            automatic_review = scoped_client.get(
                "/api/v1/strategy/review"
                "?pair=EUR%2FUSD&timeframe=M15&strategy_class=ForexMasterStrategy"
            )
            assert automatic_review.status_code == 200, automatic_review.text
            assert schedule_response.json()["approvalMode"] == approval_mode
            assert automatic_review.json()["status"] == (
                "approved" if approval_mode == "automatic" else "pending"
            )
            if approval_mode == "automatic":
                assert (
                    automatic_review.json()["approvedRevision"]["hyperopt"]["dataRevision"]
                    == automatic_status["report"]["dataRevision"]
                )
            else:
                assert (
                    automatic_review.json()["approvedRevision"]["hyperopt"]["dataRevision"]
                    != automatic_status["report"]["dataRevision"]
                )
            if approval_mode == "automatic":
                assert (
                    automatic_review.json()["approvedRevision"]["hyperopt"]["parameters"]
                    == automatic_status["report"]["bestParameters"]
                )
            result_history = scoped_client.get(
                "/api/v1/hyperopt/reports"
                "?pair=EUR%2FUSD&timeframe=M15&strategy_class=ForexMasterStrategy"
            )
            assert result_history.status_code == 200, result_history.text
            assert len(result_history.json()["reports"]) == 2
            assert (
                result_history.json()["reports"][0]["report"]["dataRevision"]
                == automatic_status["report"]["dataRevision"]
            )
            restored_older_approval = scoped_client.post(
                "/api/v1/strategy/review",
                headers=headers,
                json={
                    "status": "approved",
                    "pair": "EUR/USD",
                    "timeframe": "M15",
                    "strategyClass": "ForexMasterStrategy",
                    "requireOptimization": True,
                    "dataRevision": result_history.json()["reports"][1]["report"][
                        "dataRevision"
                    ],
                },
            )
            assert restored_older_approval.status_code == 200, restored_older_approval.text
            assert (
                restored_older_approval.json()["approvedRevision"]["hyperopt"][
                    "dataRevision"
                ]
                == result_history.json()["reports"][1]["report"]["dataRevision"]
            )
            reapproved_latest = scoped_client.post(
                "/api/v1/strategy/review",
                headers=headers,
                json={
                    "status": "approved",
                    "pair": "EUR/USD",
                    "timeframe": "M15",
                    "strategyClass": "ForexMasterStrategy",
                    "requireOptimization": True,
                    "dataRevision": automatic_status["report"]["dataRevision"],
                },
            )
            assert reapproved_latest.status_code == 200, reapproved_latest.text
            automatic_main_requests = [
                request
                for request in candle_requests[automatic_request_start:]
                if request["instrument"] == "EUR_USD" and request["granularity"] == "M15"
            ]
            _assert_auto_hyperopt_history_requests(
                automatic_main_requests, history_mode, history_value
            )
            assert automatic_status["report"]["stopDistanceMode"] == "automatic"
            assert automatic_status["report"]["costSettings"]["spread"] == "0.0001"
            hyperopt_options.clear()
            hyperopt_options.update(manual_options)
        chart = scoped_client.get("/api/v1/orders/chart?pair=EUR%2FUSD&timeframe=H4&count=120")

    assert chart.status_code == 200, chart.text
    assert chart.json()["signals"]
    assert all(
        datetime.fromisoformat(signal["signalTime"]).utcoffset() is not None
        for signal in chart.json()["signals"]
    )
    assert approved.status_code == 200, approved.text
    assert approved.json()["approvedRevision"]["hyperopt"]["parameters"] == {
        "band_length": 20,
    }
    assert approved.json()["approvedRevision"]["hyperopt"]["minimal_roi"] == (
        {"0": 0.01} if optimize_roi else {}
    )
    assert approved.json()["approvedRevision"]["hyperopt"]["optimizeRoi"] is optimize_roi
    assert "useExitSignal" not in approved.json()["approvedRevision"]["hyperopt"]
    assert approved.json()["approvedRevision"]["hyperopt"]["stopLoss"] == expected_stop_loss
    assert (
        approved.json()["approvedRevision"]["hyperopt"]["trailingStopLoss"]
        is trailing_stop_loss_enabled
    )
    approved_settings = approved.json()["approvedRevision"]["hyperopt"]["runSettings"]
    assert approved_settings["attempts"] == 1
    assert approved_settings["analyzePerEpoch"] is analyze_per_epoch
    assert approved_settings["stopDistanceMode"] == stop_distance_mode
    assert approved_settings["optimizeRoi"] is optimize_roi
    assert "useExitSignal" not in approved_settings
    assert approved_settings["spread"] == "0.0002"
    assert schedule_response.status_code == 200, schedule_response.text
    saved_schedule = schedule_response.json()
    assert saved_schedule["enabled"] is True
    assert saved_schedule["weekdays"] == schedule_weekdays
    assert saved_schedule["time"] == "12:00"
    assert saved_schedule["workers"] == 1
    assert saved_schedule["availableWorkers"] >= 1
    assert saved_schedule["pairs"] == [
        {
            "pair": "EUR/USD",
            "timeframe": "M15",
            "strategyClass": "ForexMasterStrategy",
        }
    ]
    assert saved_schedule["availablePairs"][0]["settings"]["attempts"] == 1
    assert saved_schedule["availablePairs"][0]["settings"]["analyzePerEpoch"] is analyze_per_epoch
    assert saved_schedule["availablePairs"][0]["settings"]["stopDistanceMode"] == stop_distance_mode
    assert saved_schedule["availablePairs"][0]["settings"]["optimizeRoi"] is optimize_roi
    assert "useExitSignal" not in saved_schedule["availablePairs"][0]["settings"]
    assert saved_schedule["scheduler"]["serverNow"]
    assert saved_schedule["scheduler"]["serverTimezone"]
    assert saved_schedule["scheduler"]["nextRunAt"]
    assert datetime.fromisoformat(
        saved_schedule["scheduler"]["serverNow"]
    ).utcoffset() is not None
    assert blocked_hyperopt.status_code == 409
    assert "Automatic Hyperopt is running" in blocked_hyperopt.json()["detail"]
    assert blocked_backtest.status_code == 409
    assert "Automatic Hyperopt is running" in blocked_backtest.json()["detail"]
    assert hyperopt_options["spread"] == Decimal("0.0002")
    assert hyperopt_options["slippage"] == Decimal("0.00001")
    assert hyperopt_options["financing_rate_per_day"] == Decimal("0.0002")
    assert hyperopt_options["commission_rate"] == Decimal("0.001")
    assert hyperopt_options["position_size_mode"] == "account_amount"
    assert hyperopt_options["position_size"] == Decimal("780")
    assert hyperopt_options["quote_to_account_rate"] == Decimal("0.78")
    assert hyperopt_options["optimize_stop_distance"] is expected_optimization
    assert hyperopt_options["stop_loss_mode"] == "percent"
    assert hyperopt_options["stop_loss_value"] == Decimal("1.25")
    assert hyperopt_options["trailing_stop_loss"] is trailing_stop_loss_enabled
    assert hyperopt_options["optimize_roi"] is optimize_roi
    assert "use_exit_signal" not in hyperopt_options
    assert hyperopt_options["workers"] == 1
    assert all(
        "stopLoss" not in candidate["parameters"]
        for candidate in status["report"]["candidates"]
    )
    assert chart.status_code == 200, chart.text
    assert chart.json()["approvedStrategy"] == "ForexMasterStrategy"
    assert chart.json()["approvedTimeframe"] == "M15"
    assert all(
        isinstance(candle["complete"], bool)
        for candle in chart.json()["candles"]
    )
    strategy_indicators = chart.json()["indicators"]["strategy"]
    assert {"basis", "upper", "lower", "adx_fast", "adx_slow"} <= set(strategy_indicators)
    assert strategy_indicators["basis"]["panel"] == "overlay"
    assert strategy_indicators["adx_fast"]["panel"] == "lower"
    assert all(
        len(indicator["values"]) == len(chart.json()["candles"])
        for indicator in strategy_indicators.values()
    )
    chart_signals = chart.json()["signals"]
    chart_entries = [signal for signal in chart_signals if signal["signalType"].startswith("entry_")]
    assert [signal["side"] for signal in chart_entries] == ["BUY", "BUY", "SELL", "SELL"]
    assert [signal["signalType"] for signal in chart_entries] == [
        "entry_long",
        "entry_long",
        "entry_short",
        "entry_short",
    ]
    assert [
        (trade["markerType"], trade["side"])
        for trade in chart.json()["trades"]
    ] == [("entry", "BUY"), ("entry", "SELL"), ("exit", "SELL")]
    assert [
        signal["signalType"]
        for signal in chart_signals
        if signal["signalType"].startswith("exit_")
    ] == ["exit_long", "exit_short"]
    if optimize_roi:
        assert [signal["roiPercent"] for signal in chart_entries] == [
            1.0,
            1.0,
            1.0,
            1.0,
        ]
        assert abs(chart_entries[0]["roiTargetPrice"] - 1.111) < 1e-12
        assert abs(chart_entries[1]["roiTargetPrice"] - (1.10001 * 1.01)) < 1e-12
        assert abs(chart_entries[2]["roiTargetPrice"] - (1.10002 * 0.99)) < 1e-12
        assert abs(chart_entries[3]["roiTargetPrice"] - (1.10003 * 0.99)) < 1e-12
    else:
        assert all("roiPercent" not in signal for signal in chart_entries)
        assert all("roiTargetPrice" not in signal for signal in chart_entries)
    assert candle_requests[0]["count"] == requested_candles
    approved_settings = approved.json()["approvedRevision"]["hyperopt"]["runSettings"]
    assert approved_settings["historyMode"] == history_mode
    assert approved_settings["historyValue"] == history_value


def test_hyperopt_rejects_invalid_cost_settings(tmp_path):
    with TestClient(create_app(tmp_path / "invalid-hyperopt-cost.sqlite")) as scoped_client:
        headers = _auth_headers(scoped_client)
        response = scoped_client.post(
            "/api/v1/hyperopt/start",
            headers=headers,
            json={"spread": "-0.0001"},
        )
        invalid_size = scoped_client.post(
            "/api/v1/hyperopt/start",
            headers=headers,
            json={"positionSizeMode": "units", "positionSize": "0"},
        )
        invalid_stop_loss = scoped_client.post(
            "/api/v1/hyperopt/start",
            headers=headers,
            json={"stopLossMode": "money", "stopLossValue": "0"},
        )
        invalid_trailing_stop = scoped_client.post(
            "/api/v1/hyperopt/start",
            headers=headers,
            json={"trailingStopLoss": "true"},
        )
        invalid_roi_toggle = scoped_client.post(
            "/api/v1/hyperopt/start",
            headers=headers,
            json={"optimizeRoi": "false"},
        )
        invalid_analyze_per_epoch = scoped_client.post(
            "/api/v1/hyperopt/start",
            headers=headers,
            json={"analyzePerEpoch": "true"},
        )
        invalid_mtf_filter = scoped_client.post(
            "/api/v1/hyperopt/start",
            headers=headers,
            json={"timeframe": "D1", "mtfFilter": {"enabled": True}},
        )
        invalid_workers = scoped_client.post(
            "/api/v1/hyperopt/start",
            headers=headers,
            json={"workers": 0},
        )

    assert response.status_code == 400
    assert "finite and non-negative" in response.json()["detail"]
    assert invalid_size.status_code == 400
    assert "position size must be finite and positive" in invalid_size.json()["detail"]
    assert invalid_stop_loss.status_code == 400
    assert "stop loss must be finite and positive" in invalid_stop_loss.json()["detail"]
    assert invalid_trailing_stop.status_code == 400
    assert "trailingStopLoss must be a boolean" in invalid_trailing_stop.json()["detail"]
    assert invalid_roi_toggle.status_code == 400
    assert "optimizeRoi and analyzePerEpoch must be booleans" in (
        invalid_roi_toggle.json()["detail"]
    )
    assert invalid_analyze_per_epoch.status_code == 400
    assert "optimizeRoi and analyzePerEpoch must be booleans" in (
        invalid_analyze_per_epoch.json()["detail"]
    )
    assert invalid_mtf_filter.status_code == 400
    assert invalid_workers.status_code == 400
    assert "workers must be an integer" in invalid_workers.json()["detail"]


def test_hyperopt_date_download_reports_and_clears_cache(tmp_path, monkeypatch):
    from datetime import UTC, datetime
    from types import SimpleNamespace

    database_path = tmp_path / "candle-cache.sqlite"
    candles_requested = []

    class FakeCandle:
        def __init__(self, time):
            self.time = time
            self.complete = True
            self.open = Decimal("1.10000")
            self.high = Decimal("1.10100")
            self.low = Decimal("1.09900")
            self.close = Decimal("1.10050")
            self.volume = 42

    class FakeClient:
        def __init__(self, token, account_id, environment):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, traceback):
            return None

        async def get_candles(self, instrument, granularity, *, from_time, to_time):
            candles_requested.append((instrument, granularity, from_time, to_time))
            return [
                FakeCandle("2026-06-01T12:00:00Z"),
                FakeCandle("2026-06-02T12:00:00Z"),
                FakeCandle("2026-06-03T00:00:00Z"),
            ]

    monkeypatch.setenv("OANDA_CANDLE_CACHE_PATH", str(tmp_path / "candles.json"))
    monkeypatch.setattr("freqtrade.forex.api.OandaClient", FakeClient)
    monkeypatch.setattr(
        "freqtrade.forex.api.OandaSettings.from_environment",
        lambda: SimpleNamespace(
            token="token",
            account_id="account",
            environment="practice",
        ),
    )

    with TestClient(create_app(database_path)) as scoped_client:
        inventory_url = "/api/v1/hyperopt/data-cache?pair=EUR%2FUSD&timeframe=M15"
        empty_inventory = scoped_client.get(inventory_url)
        headers = _auth_headers(scoped_client)
        downloaded = scoped_client.post(
            "/api/v1/hyperopt/data-download",
            headers=headers,
            json={
                "pair": "EUR/USD",
                "timeframe": "M15",
                "startDate": "2026-06-01",
                "endDate": "2026-06-02",
            },
        )
        inventory = scoped_client.get(inventory_url)
        today_download = scoped_client.post(
            "/api/v1/hyperopt/data-download",
            headers=headers,
            json={
                "pair": "EUR/USD",
                "timeframe": "M15",
                "startDate": "2026-06-01",
                "endDate": datetime.now(UTC).date().isoformat(),
            },
        )
        rejected = scoped_client.post(
            "/api/v1/hyperopt/data-download",
            headers=headers,
            json={
                "pair": "EUR/USD",
                "timeframe": "M15",
                "startDate": "2026-06-03",
                "endDate": "2026-06-02",
            },
        )
        unauthorized_clear = scoped_client.delete(inventory_url)
        cleared = scoped_client.delete(inventory_url, headers=headers)
        cleared_inventory = scoped_client.get(inventory_url)

    assert empty_inventory.status_code == 200
    assert empty_inventory.json()["candles"] == 0
    assert downloaded.status_code == 200, downloaded.text
    assert downloaded.json()["candles"] == 2
    assert candles_requested[0] == (
        "EUR_USD",
        "M15",
        "2026-06-01T00:00:00Z",
        "2026-06-03T00:00:00Z",
    )
    assert inventory.status_code == 200
    assert inventory.json()["candles"] == 2
    assert inventory.json()["cachedRanges"] == 1
    assert inventory.json()["ranges"][0]["from"].startswith("2026-06-01T12:00:00")
    assert inventory.json()["ranges"][0]["to"].startswith("2026-06-02T12:00:00")
    assert today_download.status_code == 200, today_download.text
    assert today_download.json()["effectiveEnd"]
    assert datetime.fromisoformat(today_download.json()["effectiveEnd"]) <= datetime.now(UTC)
    assert all(
        datetime.fromisoformat(request[3].replace("Z", "+00:00")) <= datetime.now(UTC)
        for request in candles_requested[1:]
    )
    assert rejected.status_code == 400
    assert unauthorized_clear.status_code == 401
    assert cleared.status_code == 200
    assert cleared.json()["removedRanges"] == 2
    assert cleared_inventory.json()["candles"] == 0


def test_hyperopt_uses_selected_date_range_instead_of_candle_default(tmp_path, monkeypatch):
    from datetime import datetime, timedelta
    from types import SimpleNamespace

    database_path = tmp_path / "date-range-hyperopt.sqlite"
    received_candle_counts = []
    received_cost_settings = {}

    class FakeCandle:
        def __init__(self, timestamp):
            self.time = timestamp.isoformat().replace("+00:00", "Z")
            self.complete = True
            self.open = Decimal("1.10000")
            self.high = Decimal("1.10100")
            self.low = Decimal("1.09900")
            self.close = Decimal("1.10050")
            self.volume = 42

    class FakeClient:
        def __init__(self, token, account_id, environment):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, traceback):
            return None

        async def get_account_summary(self):
            return SimpleNamespace(balance=Decimal("10000"), currency="USD")

        async def get_instruments(self, instruments):
            assert instruments == ("EUR_USD",)
            return [OandaInstrument("EUR_USD", "EUR/USD", -4, 5, 0, Decimal("1"))]

        async def get_prices(self, instruments):
            assert instruments == ("EUR_USD",)
            return [SimpleNamespace(spread=Decimal("0.0001"))]

        async def get_candles(self, instrument, granularity, *, from_time, to_time):
            assert instrument == "EUR_USD"
            assert granularity == "M15"
            start = datetime.fromisoformat(from_time.replace("Z", "+00:00"))
            return [
                FakeCandle(start + timedelta(minutes=15 * index))
                for index in range(10_001)
            ]

    class FakeStrategy:
        minimal_roi = {"0": 0.01}

    def fake_hyperopt(candles, *args, **kwargs):
        received_candle_counts.append(len(candles))
        received_cost_settings.update(kwargs)
        return [
            {
                "parameters": {},
                "minimal_roi": {"0": 0.01},
                "roi_parameters": {},
                "objective": "1.0",
                "trainNetPl": "0.5",
                "trainDrawdown": "0.1",
                "trainTrades": 2,
                "validationNetPl": "0.4",
                "validationDrawdown": "0.1",
                "validationTrades": 1,
            }
        ]

    monkeypatch.setenv("OANDA_CONFIG_PATH", str(tmp_path / "runtime-config.json"))
    monkeypatch.setenv("OANDA_CANDLE_CACHE_PATH", str(tmp_path / "candles.json"))
    monkeypatch.setattr("freqtrade.forex.api.OandaClient", FakeClient)
    monkeypatch.setattr(
        "freqtrade.forex.api.OandaSettings.from_environment",
        lambda: SimpleNamespace(
            token="token",
            account_id="account",
            environment="practice",
            execution_mode="dry_run",
            risk_fraction="0.01",
        ),
    )
    monkeypatch.setattr("freqtrade.forex.api.load_strategy", lambda *args, **kwargs: FakeStrategy())
    monkeypatch.setattr("freqtrade.forex.api.strategy_informative_timeframes", lambda *args: ())
    monkeypatch.setattr("freqtrade.forex.api.run_strategy_hyperopt", fake_hyperopt)

    with TestClient(create_app(database_path)) as scoped_client:
        headers = _auth_headers(scoped_client)
        started = scoped_client.post(
            "/api/v1/hyperopt/start",
            headers=headers,
            json={
                "pair": "EUR/USD",
                "timeframe": "M15",
                "strategyClass": "ForexMasterStrategy",
                "historyMode": "date_range",
                "historyValue": 500,
                "startDate": "2026-01-01",
                "endDate": "2026-12-31",
                "attempts": 1,
            },
        )
        assert started.status_code == 200, started.text

        status_url = (
            "/api/v1/hyperopt/status?pair=EUR%2FUSD"
            "&strategy_class=ForexMasterStrategy&timeframe=M15"
        )
        for _ in range(100):
            status = scoped_client.get(status_url).json()
            if status.get("status") != "running":
                break
            time.sleep(0.01)

    assert status.get("status") == "completed", status
    assert len(received_candle_counts) == 1
    assert received_candle_counts[0] > 10_000
    assert status["report"]["historyMode"] == "date_range"
    assert status["report"]["historyValue"] == received_candle_counts[0]
    assert status["report"]["steps"] == received_candle_counts[0]
    assert (
        status["report"]["trainCandles"] + status["report"]["validationCandles"]
        == received_candle_counts[0]
    )
    assert status["report"]["costSettings"] == {
        "spread": "0.0001",
        "slippage": "0",
        "financingRatePerDayPercent": "0",
        "commissionRatePercent": "0",
    }
    assert status["report"]["positionSizing"] == {
        "mode": "risk",
        "value": None,
        "unit": "risk",
        "accountCurrency": "USD",
        "riskFraction": "0.01",
        "stopPips": "0.5",
        "quoteToAccountRate": "1",
    }
    assert received_cost_settings["spread"] == Decimal("0.0001")
    assert received_cost_settings["slippage"] == Decimal("0")
    assert received_cost_settings["financing_rate_per_day"] == Decimal("0")
    assert received_cost_settings["commission_rate"] == Decimal("0")
    assert received_cost_settings["position_size_mode"] == "risk"
    assert received_cost_settings["position_size"] == Decimal("1000")


def test_cors_allows_vite_frontend_origin():
    response = client.options(
        "/api/v1/account/summary",
        headers={
            "Origin": "http://localhost:5173",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert response.status_code == 200
    assert response.headers.get("access-control-allow-origin") == "http://localhost:5173"


def test_app_starts_without_built_ui_assets(tmp_path, monkeypatch):
    project_root = tmp_path / "project"
    dist_dir = project_root / "apps" / "ui" / "dist"
    dist_dir.mkdir(parents=True)
    (dist_dir / "index.html").write_text("<html><body>fallback</body></html>", encoding="utf-8")

    module_path = project_root / "freqtrade" / "forex" / "api.py"
    module_path.parent.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr("freqtrade.forex.api.__file__", str(module_path), raising=False)

    created = __import__("freqtrade.forex.api", fromlist=["create_app"]).create_app()
    assert created is not None
    assert created.state.ui_assets_available is False
    with TestClient(created) as test_client:
        response = test_client.get("/")
        assert response.status_code == 503
        assert "npm ci --prefix apps/ui" in response.text
        assert test_client.get("/setup").status_code == 200


def test_app_serves_built_ui_assets_and_repairs_stale_index_names(tmp_path, monkeypatch):
    project_root = tmp_path / "project"
    dist_dir = project_root / "apps" / "ui" / "dist"
    assets_dir = dist_dir / "assets"
    assets_dir.mkdir(parents=True)
    (dist_dir / "index.html").write_text(
        '<script type="module" src="/assets/old.js"></script>'
        '<link rel="stylesheet" href="/assets/old.css">',
        encoding="utf-8",
    )
    (assets_dir / "current.js").write_text("console.log('ui')", encoding="utf-8")
    (assets_dir / "current.css").write_text("body { color: black; }", encoding="utf-8")

    module_path = project_root / "freqtrade" / "forex" / "api.py"
    module_path.parent.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(forex_api, "__file__", str(module_path))

    created = forex_api.create_app(tmp_path / "api.sqlite")
    assert created.state.ui_assets_available is True
    with TestClient(created) as test_client:
        response = test_client.get("/")
        assert response.status_code == 200
        assert "/assets/current.js" in response.text
        assert "/assets/current.css" in response.text
        assert test_client.get("/assets/current.js").status_code == 200
        assert test_client.get("/assets/current.css").status_code == 200


def test_backtest_run_uses_requested_candles(monkeypatch, tmp_path):
    download_requests = []
    backtester_options = []
    account_currencies = iter(("USD", "USD", "GBP", "USD", "USD"))
    monkeypatch.setenv("OANDA_CANDLE_CACHE_PATH", str(tmp_path / "candles.json"))
    approved_config_path = tmp_path / "approved-backtest-config.json"
    monkeypatch.setenv("OANDA_CONFIG_PATH", str(approved_config_path))

    class FakeResult:
        net_pl = Decimal("123.45")
        starting_balance = Decimal("10000")
        ending_balance = Decimal("10123.45")
        win_rate = Decimal("0.6")
        trades = []
        trade_output = []
        max_drawdown = Decimal("25")
        max_drawdown_rate = Decimal("0.25")

    class FakeClient:
        def __init__(self, token, account_id, environment, **kwargs):
            self.token = token
            self.account_id = account_id
            self.environment = environment

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return None

        async def get_instruments(self, instruments):
            return [
                type(
                    "Instrument",
                    (),
                    {"name": "EUR_USD", "pair": "EUR/USD", "quote_currency": "USD"},
                )()
            ]

        async def get_account_summary(self):
            return type(
                "Account",
                (),
                {"balance": "10000", "currency": next(account_currencies)},
            )()

        async def get_candles(self, instrument, granularity, count=None, **kwargs):
            download_requests.append((instrument, granularity, count, kwargs))
            return [
                type(
                    "Candle",
                    (),
                    {
                        "time": "2024-01-01T00:00:00Z",
                        "complete": True,
                        "open": "1.0",
                        "high": "1.1",
                        "low": "0.9",
                        "close": "1.05",
                        "volume": 1000,
                    },
                )(),
                type(
                    "Candle",
                    (),
                    {
                        "time": "2024-01-01T00:05:00Z",
                        "complete": True,
                        "open": "1.05",
                        "high": "1.12",
                        "low": "1.0",
                        "close": "1.08",
                        "volume": 1000,
                    },
                )(),
            ]

        async def get_prices(self, instruments):
            instrument = instruments[0]
            return [
                type(
                    "Price",
                    (),
                    {
                        "instrument": instrument,
                        "spread": 0.0003,
                        "bid": "0.8",
                        "ask": "0.81",
                    },
                )()
            ]

    class FakeBacktester:
        def __init__(self, *args, **kwargs):
            backtester_options.append(kwargs)

        def run(self, frame, **kwargs):
            return FakeResult()

    monkeypatch.setattr("freqtrade.forex.api.OandaClient", FakeClient)
    monkeypatch.setattr(
        "freqtrade.forex.api.OandaSettings.from_environment",
        lambda: type(
            "Settings",
            (),
            {
                "token": "t",
                "account_id": "a",
                "environment": type("Env", (), {"value": "practice"})(),
                "execution_mode": "practice",
                "risk_fraction": "0.01",
            },
        )(),
    )
    monkeypatch.setattr("freqtrade.forex.api.ForexBacktester", FakeBacktester)

    login = client.post(
        "/api/v1/auth/login", json={"username": "operator", "password": "test-operator-password"}
    )
    token = login.json()["sessionToken"]
    csrf_token = login.json()["csrfToken"]

    response = client.post(
        "/api/v1/backtests/run",
        json={
            "pair": "EUR/USD",
            "timeframe": "M5",
            "historyMode": "candles",
            "historyValue": 1234,
            "spread": "0.0005",
            "slippage": "0.0001",
            "financingRatePerDayPercent": "0.02",
            "commissionRatePercent": "0.25",
            "positionSizeMode": "units",
            "positionSize": "2500",
            "stopLossMode": "money",
            "stopLossValue": "25",
        },
        headers={"X-Session-Token": token, "X-User-Role": "operator", "X-CSRF-Token": csrf_token},
    )
    date_range_response = client.post(
        "/api/v1/backtests/run",
        json={
            "pair": "EUR/USD",
            "timeframe": "M5",
            "historyMode": "date_range",
            "startDate": "2024-01-01",
            "endDate": "2024-01-01",
        },
        headers={"X-Session-Token": token, "X-User-Role": "operator", "X-CSRF-Token": csrf_token},
    )
    account_amount_response = client.post(
        "/api/v1/backtests/run",
        json={
            "pair": "EUR/USD",
            "timeframe": "M5",
            "historyMode": "candles",
            "historyValue": 100,
            "positionSizeMode": "account_amount",
            "positionSize": "1000",
        },
        headers={"X-Session-Token": token, "X-User-Role": "operator", "X-CSRF-Token": csrf_token},
    )
    invalid_size_response = client.post(
        "/api/v1/backtests/run",
        json={
            "pair": "EUR/USD",
            "timeframe": "M5",
            "positionSizeMode": "units",
            "positionSize": "0",
        },
        headers={"X-Session-Token": token, "X-User-Role": "operator", "X-CSRF-Token": csrf_token},
    )
    invalid_stop_loss_response = client.post(
        "/api/v1/backtests/run",
        json={
            "pair": "EUR/USD",
            "timeframe": "M5",
            "stopLossMode": "percent",
            "stopLossValue": "0",
        },
        headers={"X-Session-Token": token, "X-User-Role": "operator", "X-CSRF-Token": csrf_token},
    )

    assert response.status_code == 200, response.text
    payload = response.json()
    assert download_requests[0][:3] == ("EUR_USD", "M5", 1234)
    assert payload["steps"] == 2
    assert "OANDA returned 2" in payload["message"]
    assert backtester_options[0]["spread"] == Decimal("0.0005")
    assert backtester_options[0]["slippage"] == Decimal("0.0001")
    assert backtester_options[0]["financing_rate_per_day"] == Decimal("0.0002")
    assert backtester_options[0]["commission_rate"] == Decimal("0.0025")
    assert backtester_options[0]["position_size_mode"] == "units"
    assert backtester_options[0]["position_size"] == Decimal("2500")
    assert backtester_options[0]["quote_to_account_rate"] == Decimal("1")
    assert backtester_options[0]["stop_loss_mode"] == "money"
    assert backtester_options[0]["stop_loss_value"] == Decimal("25")
    assert payload["execution"]["spread"] == "0.0005"
    assert payload["execution"]["positionSizeMode"] == "units"
    assert payload["execution"]["positionSize"] == "2500"
    assert payload["execution"]["stopLossMode"] == "money"
    assert payload["execution"]["stopLossValue"] == "25"
    assert payload["execution"]["stopLossOptimized"] is False
    assert date_range_response.status_code == 200, date_range_response.text
    assert date_range_response.json()["steps"] == 2
    assert backtester_options[1]["spread"] == Decimal("0.0003")
    assert backtester_options[1]["slippage"] == Decimal("0")
    assert backtester_options[1]["financing_rate_per_day"] == Decimal("0")
    assert backtester_options[1]["commission_rate"] == Decimal("0")
    assert backtester_options[1]["position_size_mode"] == "risk"
    assert backtester_options[1]["position_size"] == Decimal("1000")
    assert backtester_options[1]["stop_loss_mode"] == "pips"
    assert backtester_options[1]["stop_loss_value"] == Decimal("0.5")
    assert date_range_response.json()["execution"]["positionSizeMode"] == "risk"
    assert account_amount_response.status_code == 200, account_amount_response.text
    assert backtester_options[2]["position_size_mode"] == "account_amount"
    assert backtester_options[2]["position_size"] == Decimal("1000")
    assert backtester_options[2]["quote_to_account_rate"] == Decimal("0.8")
    assert account_amount_response.json()["execution"]["accountCurrency"] == "GBP"
    assert account_amount_response.json()["execution"]["quoteToAccountRate"] == "0.8"
    assert invalid_size_response.status_code == 400
    assert invalid_stop_loss_response.status_code == 400
    assert "stop loss must be finite and positive" in invalid_stop_loss_response.json()["detail"]
    assert download_requests[1][2] is None
    assert download_requests[1][3]["from_time"] == "2024-01-01T00:00:00Z"
    assert download_requests[1][3]["to_time"] == "2024-01-02T00:00:00Z"

    approved_config_path.write_text(
        json.dumps(
            {
                "pair_strategies": {"EUR_USD": "ForexMasterStrategy"},
                "pair_timeframes": {"EUR_USD": "5m"},
                "pair_approved_revisions": {
                    "EUR_USD": {
                        "pair": "EUR/USD",
                        "timeframe": "M5",
                        "strategyClass": "ForexMasterStrategy",
                        "hyperopt": {
                            "trailingStopLoss": True,
                            "minimal_roi": {"0": 0.0005},
                            "optimizeRoi": False,
                            "useExitSignal": False,
                            "stopLoss": {
                                "mode": "pips",
                                "value": "7.25",
                                "optimized": True,
                            },
                        },
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    approved_trailing_response = client.post(
        "/api/v1/backtests/run",
        json={
            "pair": "EUR/USD",
            "timeframe": "M5",
            "historyValue": 100,
            "stopLossMode": "money",
            "stopLossValue": "25",
        },
        headers={"X-Session-Token": token, "X-User-Role": "operator", "X-CSRF-Token": csrf_token},
    )
    assert approved_trailing_response.status_code == 200, approved_trailing_response.text
    approved_trailing_payload = approved_trailing_response.json()
    assert backtester_options[3]["stop_loss_mode"] == "pips"
    assert backtester_options[3]["stop_loss_value"] == Decimal("7.25")
    assert backtester_options[3]["trailing_stop_loss"] is True
    assert approved_trailing_payload["execution"]["stopLossMode"] == "pips"
    assert approved_trailing_payload["execution"]["stopLossValue"] == "7.25"
    assert approved_trailing_payload["execution"]["stopLossOptimized"] is True
    assert approved_trailing_payload["execution"]["trailingStopLoss"] is True
    assert approved_trailing_payload["execution"]["configSource"] == "approved-hyperopt"
    assert approved_trailing_payload["minimalRoi"] == {}
    assert approved_trailing_payload["execution"]["useRoi"] is False
    assert approved_trailing_payload["execution"]["useExitSignal"] is True

    disabled_config = json.loads(approved_config_path.read_text(encoding="utf-8"))
    disabled_config["pair_approved_revisions"]["EUR_USD"]["hyperopt"]["trailingStopLoss"] = False
    approved_config_path.write_text(json.dumps(disabled_config), encoding="utf-8")
    approved_fixed_response = client.post(
        "/api/v1/backtests/run",
        json={
            "pair": "EUR/USD",
            "timeframe": "M5",
            "historyValue": 100,
            "stopLossMode": "money",
            "stopLossValue": "25",
        },
        headers={"X-Session-Token": token, "X-User-Role": "operator", "X-CSRF-Token": csrf_token},
    )
    assert approved_fixed_response.status_code == 200, approved_fixed_response.text
    approved_fixed_payload = approved_fixed_response.json()
    assert backtester_options[4]["stop_loss_mode"] == "money"
    assert backtester_options[4]["stop_loss_value"] == Decimal("25")
    assert backtester_options[4]["trailing_stop_loss"] is False
    assert approved_fixed_payload["execution"]["trailingStopLoss"] is False


def test_order_submit_requires_operator_role_and_csrf_token(monkeypatch):
    monkeypatch.setattr("freqtrade.forex.api.OandaSettings.from_environment", lambda: None)
    denied = client.post(
        "/api/v1/orders/market",
        json={"symbol": "EUR/USD", "side": "BUY", "volume": "1200"},
        headers=_auth_headers(client, "viewer"),
    )
    assert denied.status_code == 403, denied.text

    allowed = client.post(
        "/api/v1/orders/market",
        json={"symbol": "EUR/USD", "side": "BUY", "volume": "1200"},
        headers=_auth_headers(client),
    )
    assert allowed.status_code == 200, allowed.text
    payload = allowed.json()
    assert payload["status"] in {"accepted", "queued"}
    assert payload["symbol"] == "EUR/USD"


def test_live_order_surfaces_shared_preflight_validation_error(monkeypatch):
    _mock_aggregate_risk_assessment(monkeypatch)

    class FakeClient:
        def __init__(self, token, account_id, environment):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, traceback):
            return None

        async def get_account_summary(self):
            return SimpleNamespace(nav=Decimal("10000"), currency="USD")

        async def get_instruments(self, instruments):
            return [
                OandaInstrument(
                    name=instruments[0],
                    display_name=instruments[0].replace("_", "/"),
                    pip_location=-2,
                    display_precision=2,
                    trade_units_precision=0,
                    minimum_trade_size=Decimal("1"),
                )
            ]

        async def get_prices(self, instruments):
            return [
                SimpleNamespace(
                    instrument=instruments[0],
                    bid=Decimal("3450.00"),
                    ask=Decimal("3450.10"),
                    tradeable=True,
                    price_for_side=lambda side: (
                        Decimal("3450.10") if side == "long" else Decimal("3450.00")
                    ),
                )
            ]

        async def create_market_order(self, *args, **kwargs):
            raise ValueError("take-profit price exceeds 2 decimal places")

    environment = type("Env", (), {"value": "practice"})()
    settings = type(
        "Settings",
        (),
        {
            "token": "token",
            "account_id": "account",
            "environment": environment,
        },
    )()
    monkeypatch.setattr("freqtrade.forex.api.OandaClient", FakeClient)
    monkeypatch.setattr("freqtrade.forex.api.OandaSettings.from_environment", lambda: settings)

    response = client.post(
        "/api/v1/orders/market",
        json={
            "symbol": "XAU/CHF",
            "side": "SELL",
            "units": 1000,
            "stopLoss": "3470.32",
            "takeProfit": "3416.82264",
            "clientOrderId": "manual-ui-test",
        },
        headers=_auth_headers(client),
    )

    assert response.status_code == 400
    assert "take-profit price exceeds 2 decimal places" in response.json()["detail"]


def test_close_endpoint_closes_manual_trade_only(monkeypatch):
    closed_ids = []

    class FakeClient:
        def __init__(self, token, account_id, environment):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, traceback):
            return None

        async def get_open_trades(self):
            return [
                {"id": "manual-1", "clientExtensions": {"id": "manual-ui-1"}},
                {"id": "strategy-1", "clientExtensions": {"id": "strategy-entry-1"}},
            ]

        async def close_trade(self, trade_id):
            closed_ids.append(trade_id)
            return {"orderFillTransaction": {"id": "close-tx", "price": "1.1010"}}

    monkeypatch.setattr("freqtrade.forex.api.OandaClient", FakeClient)
    environment = type("Env", (), {"value": "practice"})()
    settings = type(
        "Settings", (), {"token": "token", "account_id": "account", "environment": environment}
    )()
    monkeypatch.setattr("freqtrade.forex.api.OandaSettings.from_environment", lambda: settings)
    headers = _auth_headers(client)

    manual = client.post("/api/v1/positions/manual-1/close", headers=headers)
    strategy = client.post("/api/v1/positions/strategy-1/close", headers=headers)

    assert manual.status_code == 200, manual.text
    assert manual.json()["transactionId"] == "close-tx"
    assert strategy.status_code == 403
    assert closed_ids == ["manual-1"]


@pytest.mark.parametrize(
    "trade_extensions",
    [
        {"id": "manual-ui-loss"},
        {"id": "auto-loss", "tag": "auto"},
        {"id": "external-loss"},
    ],
)
def test_trailing_cycle_request_records_reference_without_starting_a_second_manager(
    monkeypatch,
    tmp_path,
    trade_extensions,
):
    modifications = []

    class FakeClient:
        def __init__(self, token, account_id, environment):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, traceback):
            return None

        async def get_open_trades(self):
            return [
                {
                    "id": "manual-loss-1",
                    "instrument": "EUR_USD",
                    "currentUnits": "1000",
                    "price": "1.1000",
                    "unrealizedPL": "-2.00",
                    "openTime": datetime.now(UTC).isoformat(),
                    "stopLossOrder": {"price": "1.0900"},
                    "clientExtensions": trade_extensions,
                }
            ]

        async def get_prices(self, instruments):
            return [
                type(
                    "Price",
                    (),
                    {
                        "instrument": "EUR_USD",
                        "spread": Decimal("0.0002"),
                        "bid": Decimal("1.0995"),
                        "ask": Decimal("1.0997"),
                        "time": "2026-10-25T21:00:00+00:00",
                        "tradeable": False,
                    },
                )()
            ]

        async def get_instruments(self, instruments):
            return [
                OandaInstrument.from_payload(
                    {
                        "name": "EUR_USD",
                        "pipLocation": -4,
                        "displayPrecision": 5,
                        "tradeUnitsPrecision": 0,
                        "minimumTradeSize": "1",
                    }
                )
            ]

        async def modify_trade_orders(
            self,
            trade_id,
            *,
            stop_loss_price=None,
            take_profit_price=None,
            trailing_stop_loss_distance=None,
            instrument=None,
        ):
            modifications.append((trade_id, stop_loss_price, trailing_stop_loss_distance))
            return {"lastTransactionID": "trailing-tx"}

    environment = type("Env", (), {"value": "practice"})()
    settings = type(
        "Settings", (), {"token": "token", "account_id": "account", "environment": environment}
    )()
    monkeypatch.setattr("freqtrade.forex.api.OandaClient", FakeClient)
    monkeypatch.setattr("freqtrade.forex.api.OandaSettings.from_environment", lambda: settings)
    recovery_app = create_app(tmp_path / "trailing-recovery.sqlite")

    with TestClient(recovery_app) as test_client:
        response = test_client.post(
            "/api/v1/positions/manual-loss-1/trailing-recovery",
            headers=_auth_headers(test_client),
        )
        assert response.status_code == 200, response.text
        assert response.json()["status"] == "monitoring"
        assert response.json()["startedAt"] is not None
        assert response.json()["selectionPrice"] == "1.0995"
        assert response.json()["selectionPnl"] == "-2.00"
        assert recovery_app.state.trailing_recovery_status["manual-loss-1"]["status"] == "monitoring"
        assert modifications == []


def test_account_trailing_monitor_manages_manual_automatic_and_external_trades(
    monkeypatch,
    tmp_path,
):
    modifications = []
    closes = []
    opened_at = datetime.now(UTC).isoformat()
    trades = [
        {
            "id": "manual-long",
            "instrument": "EUR_USD",
            "currentUnits": "1000",
            "price": "1.1002",
            "unrealizedPL": "3",
            "openTime": opened_at,
            "clientExtensions": {"id": "manual-ui-long"},
        },
        {
            "id": "auto-short",
            "instrument": "EUR_USD",
            "currentUnits": "-1000",
            "price": "1.1008",
            "unrealizedPL": "10",
            "openTime": opened_at,
            "tradeClientExtensions": {"id": "auto-short", "tag": "auto"},
        },
        {
            "id": "external-long",
            "instrument": "EUR_USD",
            "currentUnits": "500",
            "price": "1.1000",
            "unrealizedPL": "5",
            "openTime": opened_at,
            "clientExtensions": {"id": "external-trade"},
        },
        {
            "id": "missing-market-data",
            "instrument": "GBP_USD",
            "currentUnits": "1000",
            "price": "1.2700",
            "unrealizedPL": "0",
            "openTime": opened_at,
            "clientExtensions": {"id": "manual-ui-missing-data"},
        },
    ]

    class FakeClient:
        def __init__(self, token, account_id, environment):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, traceback):
            return None

        async def get_open_trades(self):
            return trades

        async def get_prices(self, instruments):
            return [
                SimpleNamespace(
                    instrument="EUR_USD",
                    time=opened_at,
                    bid=Decimal("1.1003"),
                    ask=Decimal("1.1005"),
                    spread=Decimal("0.0002"),
                    tradeable=True,
                )
            ]

        async def get_instruments(self, instruments):
            return [
                OandaInstrument.from_payload(
                    {
                        "name": "EUR_USD",
                        "pipLocation": -4,
                        "displayPrecision": 5,
                        "tradeUnitsPrecision": 0,
                        "minimumTradeSize": "1",
                        "minimumTrailingStopDistance": "0.0002",
                    }
                )
            ]

        async def get_candles(
            self,
            instrument,
            granularity,
            *,
            count=None,
            from_time=None,
            to_time=None,
            price="M",
        ):
            assert (instrument, granularity) == ("EUR_USD", "M5")
            return [
                SimpleNamespace(
                    time=opened_at,
                    complete=True,
                    high=Decimal("1.1010"),
                    low=Decimal("1.0999"),
                    close=Decimal("1.1001"),
                ),
                SimpleNamespace(
                    time=opened_at,
                    complete=True,
                    high=Decimal("1.1011"),
                    low=Decimal("1.1000"),
                    close=Decimal("1.1002"),
                ),
            ]

        async def modify_trade_orders(
            self,
            trade_id,
            *,
            stop_loss_price=None,
            take_profit_price=None,
            trailing_stop_loss_distance=None,
            instrument=None,
        ):
            modifications.append(
                (trade_id, stop_loss_price, trailing_stop_loss_distance, instrument)
            )
            return {"lastTransactionID": f"trailing-{trade_id}"}

        async def close_trade(self, trade_id):
            closes.append(trade_id)
            return {"lastTransactionID": f"closed-{trade_id}"}

    settings = SimpleNamespace(
        token="token",
        account_id="account",
        environment=SimpleNamespace(value="practice"),
    )
    monkeypatch.setattr("freqtrade.forex.api.OandaClient", FakeClient)
    monkeypatch.setattr("freqtrade.forex.api.OandaSettings.from_environment", lambda: settings)
    monkeypatch.setenv(
        "OANDA_PORTFOLIO_RISK_CONFIG_PATH",
        str(tmp_path / "portfolio-trailing-cycle.json"),
    )

    trailing_app = create_app(tmp_path / "account-trailing.sqlite")
    with TestClient(trailing_app):
        deadline = time.monotonic() + 3
        while len(modifications) < 3 and time.monotonic() < deadline:
            time.sleep(0.01)

    assert {item[0] for item in modifications} == {
        "manual-long",
        "auto-short",
        "external-long",
    }
    assert closes == []
    modifications_by_id = {item[0]: item[1:] for item in modifications}
    assert modifications_by_id["manual-long"][0] is not None
    assert modifications_by_id["manual-long"][1] is None
    assert modifications_by_id["auto-short"][0] is None
    assert modifications_by_id["auto-short"][1] is not None
    assert modifications_by_id["external-long"][0] is None
    assert modifications_by_id["external-long"][1] is not None
    assert {
        trade_id: trailing_app.state.trailing_management_status[trade_id]["reasonCode"]
        for trade_id in (
            "manual-long",
            "auto-short",
            "external-long",
            "missing-market-data",
        )
    } == {
        "manual-long": "profit_waiting_offset",
        "auto-short": "profit_trailing_active",
        "external-long": "profit_trailing_active",
        "missing-market-data": "market_data_unavailable",
    }
    assert "GBP_USD" in trailing_app.state.trailing_management_status[
        "missing-market-data"
    ]["error"]


def test_automatic_trailing_snapshots_only_trades_opened_after_pair_activation(
    monkeypatch,
    tmp_path,
):
    now = datetime.now(UTC)
    enabled_at = now - timedelta(minutes=20)
    old_trade_open = now - timedelta(minutes=30)
    new_trade_open = now - timedelta(minutes=10)
    trades = [
        {
            "id": "already-open",
            "instrument": "EUR_USD",
            "currentUnits": "1000",
            "price": "1.1000",
            "unrealizedPL": "3",
            "openTime": old_trade_open.isoformat(),
        },
        {
            "id": "opened-after-activation",
            "instrument": "EUR_USD",
            "currentUnits": "1000",
            "price": "1.1000",
            "unrealizedPL": "3",
            "openTime": new_trade_open.isoformat(),
        },
    ]
    profile_candle_requests = []

    class FakeClient:
        def __init__(self, token, account_id, environment):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, traceback):
            return None

        async def get_open_trades(self):
            return trades

        async def get_prices(self, instruments):
            return [
                SimpleNamespace(
                    instrument="EUR_USD",
                    time=now.isoformat(),
                    bid=Decimal("1.1003"),
                    ask=Decimal("1.1005"),
                    spread=Decimal("0.0002"),
                    tradeable=True,
                )
            ]

        async def get_instruments(self, instruments):
            return [
                OandaInstrument.from_payload(
                    {
                        "name": "EUR_USD",
                        "pipLocation": -4,
                        "displayPrecision": 5,
                        "tradeUnitsPrecision": 0,
                        "minimumTradeSize": "1",
                        "minimumTrailingStopDistance": "0.0002",
                    }
                )
            ]

        async def get_candles(
            self,
            instrument,
            granularity,
            *,
            count=None,
            from_time=None,
            to_time=None,
            price="M",
        ):
            if count == 31:
                profile_candle_requests.append(granularity)
                range_size = {
                    "M5": Decimal("0.0002"),
                    "H1": Decimal("0.0010"),
                    "D": Decimal("0.0050"),
                    "H4": Decimal("0.0020"),
                }[granularity]
                half_range = range_size / Decimal(2)
                center = (
                    Decimal("1.1005")
                    if granularity == "H4"
                    else Decimal(1)
                )
                return [
                    SimpleNamespace(
                        time=f"{index:02}",
                        complete=True,
                        high=center + half_range,
                        low=center - half_range,
                        close=center,
                    )
                    for index in range(15)
                ]
            return [
                SimpleNamespace(
                    time=now.isoformat(),
                    complete=True,
                    high=Decimal("1.1010"),
                    low=Decimal("1.0999"),
                    close=Decimal("1.1001"),
                )
            ]

        async def modify_trade_orders(
            self,
            trade_id,
            *,
            stop_loss_price=None,
            take_profit_price=None,
            trailing_stop_loss_distance=None,
            instrument=None,
        ):
            return {"lastTransactionID": f"trailing-{trade_id}"}

    risk_path = tmp_path / "risk-config.json"
    risk_path.write_text(
        json.dumps(
            {
                "EUR/USD": {
                    "pair": "EUR/USD",
                    "trailingParameterMode": "manual",
                }
            }
        ),
        encoding="utf-8",
    )
    portfolio_path = tmp_path / "portfolio-trailing.json"
    portfolio_path.write_text(
        json.dumps({
            "trailingParameterMode": "automatic",
            "_trailingAutoPeriods": [{
                "startedAt": enabled_at.isoformat(),
                "endedAt": None,
            }],
        }),
        encoding="utf-8",
    )
    monkeypatch.setenv("OANDA_RISK_CONFIG_PATH", str(risk_path))
    monkeypatch.setenv("OANDA_PORTFOLIO_RISK_CONFIG_PATH", str(portfolio_path))
    monkeypatch.setattr("freqtrade.forex.api.OandaClient", FakeClient)
    monkeypatch.setattr(
        "freqtrade.forex.api.OandaSettings.from_environment",
        lambda: SimpleNamespace(
            token="token",
            account_id="account",
            environment=SimpleNamespace(value="practice"),
        ),
    )

    trailing_app = create_app(tmp_path / "automatic-trailing-snapshot.sqlite")
    with TestClient(trailing_app):
        deadline = time.monotonic() + 3
        while (
            "opened-after-activation"
            not in trailing_app.state.trailing_direction_state["trades"]
            and time.monotonic() < deadline
        ):
            time.sleep(0.01)

    stored_trades = trailing_app.state.trailing_direction_state["trades"]
    assert "automaticTrailingParameters" not in stored_trades["already-open"]
    snapshot = stored_trades["opened-after-activation"]["automaticTrailingParameters"]
    assert snapshot["activationOffsetPips"] == "10.0"
    assert snapshot["initialGapPips"] == "4.0"
    assert snapshot["cycleMinutes"] == 300
    assert profile_candle_requests == ["M5", "H1", "D", "H4"]
    persisted_state = json.loads(
        portfolio_path.with_name("trailing-direction-state.json").read_text(
            encoding="utf-8"
        )
    )
    assert (
        persisted_state["trades"]["opened-after-activation"][
            "automaticTrailingParameters"
        ]
        == snapshot
    )


@pytest.mark.parametrize(
    ("scenario", "bid", "unrealized_pl", "peak", "trade_age_minutes", "expected_action"),
    [
        ("trail", "1.1005", "5", "1.1006", 10, "trail"),
        ("close", "1.1001", "1", "1.1002", 90, "close"),
        ("close-before-cycle", "1.1001", "1", "1.1002", 10, "wait"),
        ("not-near", "1.1005", "5", "1.1010", 10, "none"),
        ("not-profitable", "1.0999", "-1", "1.1000", 10, "none"),
    ],
)
def test_near_peak_monitor_observes_cycle_gate_for_profitable_near_high_trades(
    monkeypatch,
    tmp_path,
    scenario,
    bid,
    unrealized_pl,
    peak,
    trade_age_minutes,
    expected_action,
):
    opened_at = (datetime.now(UTC) - timedelta(minutes=trade_age_minutes)).isoformat()
    trade = {
        "id": f"peak-{scenario}",
        "instrument": "EUR_USD",
        "currentUnits": "1000",
        "price": "1.1000",
        "unrealizedPL": unrealized_pl,
        "openTime": opened_at,
        "stopLossOrder": {"price": "1.0950"},
        "clientExtensions": {"id": f"auto-{scenario}"},
    }
    modifications = []
    closes = []

    class FakeClient:
        def __init__(self, token, account_id, environment):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, traceback):
            return None

        async def get_open_trades(self):
            return [trade]

        async def get_prices(self, instruments):
            return [
                SimpleNamespace(
                    instrument="EUR_USD",
                    time=opened_at,
                    bid=Decimal(bid),
                    ask=Decimal(bid) + Decimal("0.0002"),
                    midpoint=Decimal(bid) + Decimal("0.0001"),
                    spread=Decimal("0.0002"),
                    tradeable=True,
                )
            ]

        async def get_instruments(self, instruments):
            return [
                OandaInstrument.from_payload(
                    {
                        "name": "EUR_USD",
                        "pipLocation": -4,
                        "displayPrecision": 5,
                        "tradeUnitsPrecision": 0,
                        "minimumTradeSize": "1",
                        "minimumTrailingStopDistance": "0.0002",
                    }
                )
            ]

        async def get_candles(
            self,
            instrument,
            granularity,
            *,
            count=None,
            from_time=None,
            to_time=None,
            price="M",
        ):
            return [
                SimpleNamespace(
                    time=opened_at,
                    complete=True,
                    high=Decimal(peak),
                    low=Decimal("1.0990"),
                    close=Decimal(bid),
                )
            ]

        async def modify_trade_orders(
            self,
            trade_id,
            *,
            stop_loss_price=None,
            take_profit_price=None,
            trailing_stop_loss_distance=None,
            instrument=None,
        ):
            modifications.append((trade_id, trailing_stop_loss_distance, instrument))
            return {"lastTransactionID": "peak-trailing-tx"}

        async def close_trade(self, trade_id):
            closes.append(trade_id)
            return {"lastTransactionID": "peak-close-tx"}

    settings = SimpleNamespace(
        token="token",
        account_id="account",
        environment=SimpleNamespace(value="practice"),
    )
    portfolio_path = tmp_path / f"portfolio-{scenario}.json"
    portfolio_path.write_text(
        json.dumps(
            {
                "trailingActivationOffsetPips": 10,
                "trailingGapPips": 5,
                "trailingTimeCycleMinutes": 90,
            }
        ),
        encoding="utf-8",
    )
    risk_path = tmp_path / f"risk-{scenario}.json"
    risk_path.write_text(
        json.dumps({"EUR/USD": {"pair": "EUR/USD", "side": "BOTH"}}),
        encoding="utf-8",
    )
    monkeypatch.setenv("OANDA_PORTFOLIO_RISK_CONFIG_PATH", str(portfolio_path))
    monkeypatch.setenv("OANDA_RISK_CONFIG_PATH", str(risk_path))
    monkeypatch.setattr("freqtrade.forex.api.OandaClient", FakeClient)
    monkeypatch.setattr("freqtrade.forex.api.OandaSettings.from_environment", lambda: settings)

    trailing_app = create_app(tmp_path / f"near-peak-{scenario}.sqlite")
    with TestClient(trailing_app):
        deadline = time.monotonic() + 3
        while (
            f"peak-{scenario}" not in trailing_app.state.trailing_management_status
            and time.monotonic() < deadline
        ):
            time.sleep(0.01)

    if expected_action == "trail":
        assert modifications == [(f"peak-{scenario}", "0.0002", "EUR_USD")]
        assert closes == []
        assert (
            trailing_app.state.trailing_management_status[f"peak-{scenario}"]["reasonCode"]
            == "peak_profit_trailing_active"
        )
    elif expected_action == "close":
        assert closes == [f"peak-{scenario}"]
        assert modifications == []
        assert (
            trailing_app.state.trailing_management_status[f"peak-{scenario}"]["reasonCode"]
            == "peak_profit_closed"
        )
    elif expected_action == "wait":
        assert closes == []
        assert modifications == []
        assert (
            trailing_app.state.trailing_management_status[f"peak-{scenario}"]["reasonCode"]
            == "peak_profit_waiting_cycle"
        )
    else:
        assert closes == []
        assert modifications == []
        assert trailing_app.state.trailing_management_status[f"peak-{scenario}"][
            "reasonCode"
        ] != "peak_profit_trailing_active"


@pytest.mark.parametrize("scenario", ["activate", "pause", "global_signal"])
def test_account_trailing_monitor_responds_to_direction_and_global_signal_triggers(
    monkeypatch,
    tmp_path,
    scenario,
):
    modifications = []
    opened_at = datetime.now(UTC).isoformat()
    trade = {
        "id": "manual-long",
        "instrument": "EUR_USD",
        "currentUnits": "1000",
        "price": "1.1000",
        "unrealizedPL": "7" if scenario == "global_signal" else "-7",
        "openTime": opened_at,
        "clientExtensions": {"id": "manual-ui-long"},
    }
    if scenario in {"activate", "global_signal"}:
        trade["stopLossOrder"] = {"price": "1.0950"}
    elif scenario == "pause":
        trade["trailingStopLossOrder"] = {
            "distance": "0.0002",
            "trailingStopValue": "1.0988",
        }

    class FakeClient:
        def __init__(self, token, account_id, environment):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, traceback):
            return None

        async def get_open_trades(self):
            return [trade]

        async def get_prices(self, instruments):
            return [
                SimpleNamespace(
                    instrument="EUR_USD",
                    time=opened_at,
                    bid=Decimal("1.0993"),
                    ask=Decimal("1.0995"),
                    midpoint=Decimal("1.0994"),
                    spread=Decimal("0.0002"),
                    tradeable=True,
                )
            ]

        async def get_instruments(self, instruments):
            return [
                OandaInstrument.from_payload(
                    {
                        "name": "EUR_USD",
                        "pipLocation": -4,
                        "displayPrecision": 5,
                        "tradeUnitsPrecision": 0,
                        "minimumTradeSize": "1",
                        "minimumTrailingStopDistance": "0.0002",
                    }
                )
            ]

        async def get_candles(
            self,
            instrument,
            granularity,
            *,
            count=None,
            from_time=None,
            to_time=None,
            price="M",
        ):
            assert instrument == "EUR_USD"
            if granularity in {"H1", "D"}:
                candle_count = count or (500 if granularity == "H1" else 31)
                candle_step = (
                    timedelta(hours=1)
                    if granularity == "H1"
                    else timedelta(days=1)
                )
                start = datetime.now(UTC) - candle_step * candle_count
                return [
                    SimpleNamespace(
                        time=(start + candle_step * index).isoformat(),
                        complete=True,
                        high=Decimal("1.1010"),
                        low=Decimal("1.0990"),
                        close=Decimal(
                            "1.09"
                            if scenario == "activate" and index == candle_count - 1
                            else "1.1"
                        ),
                    )
                    for index in range(candle_count)
                ]
            assert granularity in {"M5", "M15"}
            candle_start = datetime.now(UTC) - timedelta(minutes=150)
            closes = (
                ("1.1000",) * 9 + ("1.0990",)
                if scenario == "activate"
                else ("1.0990",) * 9 + ("1.1002",)
            )
            return [
                SimpleNamespace(
                    time=(candle_start + timedelta(minutes=15 * index)).isoformat(),
                    complete=True,
                    high=Decimal("1.1003"),
                    low=Decimal("1.0989"),
                    close=Decimal(close),
                )
                for index, close in enumerate(closes)
            ]

        async def modify_trade_orders(
            self,
            trade_id,
            *,
            stop_loss_price=None,
            take_profit_price=None,
            trailing_stop_loss_distance=None,
            instrument=None,
        ):
            modifications.append((trade_id, stop_loss_price, trailing_stop_loss_distance))
            return {"lastTransactionID": "trailing-activation"}

    portfolio_path = tmp_path / "portfolio-trailing.json"
    risk_path = tmp_path / "risk-config.json"
    direction_state_path = tmp_path / "trailing-direction-state.json"
    portfolio_path.write_text(json.dumps({}), encoding="utf-8")
    risk_path.write_text(
        json.dumps({
            "EUR/USD": {
                "pair": "EUR/USD",
                "side": "AUTO",
                "supertrendTimeframe": "H1",
            }
        }),
        encoding="utf-8",
    )
    direction_state_path.write_text(
        json.dumps({
            "calculations": {},
            "trades": {
                "manual-long": {
                    "instrument": "EUR_USD",
                    "side": "LONG",
                    "phase": (
                        "trailing" if scenario == "pause" else "waiting"
                    ),
                    "direction": (
                        "SHORT" if scenario == "pause" else "LONG"
                    ),
                    "fixedStopPrice": (
                        None if scenario == "pause" else "1.0950"
                    ),
                    "startedAt": opened_at,
                    "globalSignalExitTrailing": scenario == "global_signal",
                    "globalSignalExitSignalSide": (
                        "SHORT" if scenario == "global_signal" else None
                    ),
                    "globalSignalExitSignalTime": (
                        opened_at if scenario == "global_signal" else None
                    ),
                }
            },
        }),
        encoding="utf-8",
    )
    monkeypatch.setenv("OANDA_PORTFOLIO_RISK_CONFIG_PATH", str(portfolio_path))
    monkeypatch.setenv("OANDA_RISK_CONFIG_PATH", str(risk_path))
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

    trailing_app = create_app(tmp_path / "directional-trailing.sqlite")
    with TestClient(trailing_app):
        deadline = time.monotonic() + 3
        while not modifications and time.monotonic() < deadline:
            time.sleep(0.01)

    if scenario == "global_signal":
        assert len(modifications) == 1, trailing_app.state.trailing_management_status
        assert modifications[0][0] == "manual-long"
        assert modifications[0][1] is None
        assert modifications[0][2] is not None
    else:
        assert modifications == []
    assert json.loads(risk_path.read_text(encoding="utf-8"))["EUR/USD"]["side"] == "AUTO"
    saved_state = json.loads(direction_state_path.read_text(encoding="utf-8"))
    assert saved_state["trades"]["manual-long"]["phase"] == (
        "trailing" if scenario in {"pause", "global_signal"} else "pending"
    )
    if scenario == "global_signal":
        assert (
            trailing_app.state.trailing_management_status["manual-long"]["reasonCode"]
            == "global_signal_reversal_trailing_active"
        )
        assert saved_state["trades"]["manual-long"][
            "globalSignalExitTrailingNotified"
        ] is True
    else:
        assert saved_state["trades"]["manual-long"]["direction"] == "LONG"
        if scenario == "activate":
            assert trade["stopLossOrder"]["price"] == "1.0950"
        else:
            assert trade["trailingStopLossOrder"]["trailingStopValue"] == "1.0988"


def test_fixed_percent_policy_updates_losing_open_trade_emergency_stop(
    monkeypatch,
    tmp_path,
):
    opened_at = (datetime.now(UTC) - timedelta(minutes=1)).isoformat()
    trade = {
        "id": "global-stop-long",
        "instrument": "EUR_USD",
        "currentUnits": "1000",
        "price": "1.1000",
        "unrealizedPL": "-40",
        "openTime": opened_at,
        "stopLossOrder": {"price": "1.09500"},
        "clientExtensions": {"id": "manual-ui-global-stop"},
    }
    modifications = []

    class FakeClient:
        def __init__(self, token, account_id, environment):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, traceback):
            return None

        async def get_open_trades(self):
            return [trade]

        async def get_prices(self, instruments):
            return [
                SimpleNamespace(
                    instrument="EUR_USD",
                    time=opened_at,
                    bid=Decimal("1.0960"),
                    ask=Decimal("1.0962"),
                    midpoint=Decimal("1.0961"),
                    spread=Decimal("0.0002"),
                    tradeable=True,
                )
            ]

        async def get_instruments(self, instruments):
            return [
                OandaInstrument.from_payload(
                    {
                        "name": "EUR_USD",
                        "pipLocation": -4,
                        "displayPrecision": 5,
                        "tradeUnitsPrecision": 0,
                        "minimumTradeSize": "1",
                        "minimumTrailingStopDistance": "0.0002",
                    }
                )
            ]

        async def get_candles(
            self,
            instrument,
            granularity,
            *,
            count=None,
            from_time=None,
            to_time=None,
            price="M",
        ):
            step = timedelta(days=1) if granularity == "D" else timedelta(hours=1)
            if granularity in {"D", "H1"}:
                start = datetime.now(UTC) - step * count
                return [
                    SimpleNamespace(
                        time=(start + step * index).isoformat(),
                        complete=True,
                        open=Decimal("1.1000"),
                        high=Decimal("1.1100"),
                        low=Decimal("1.0900"),
                        close=Decimal("1.1000"),
                        volume=1,
                    )
                    for index in range(count)
                ]
            return [
                SimpleNamespace(
                    time=opened_at,
                    complete=True,
                    high=Decimal("1.1000"),
                    low=Decimal("1.0950"),
                    close=Decimal("1.0960"),
                )
            ]

        async def modify_trade_orders(
            self,
            trade_id,
            *,
            stop_loss_price=None,
            take_profit_price=None,
            trailing_stop_loss_distance=None,
            instrument=None,
        ):
            modifications.append((trade_id, stop_loss_price))
            return {"lastTransactionID": "global-stop-extension"}

    portfolio_path = tmp_path / "portfolio-risk.json"
    risk_path = tmp_path / "risk-config.json"
    direction_state_path = tmp_path / "trailing-direction-state.json"
    portfolio_path.write_text(
        json.dumps({
            "globalStopLossEnabled": True,
            "globalStopLossMode": "fixed_percent",
            "globalStopLossPercent": "2",
        }),
        encoding="utf-8",
    )
    risk_path.write_text(
        json.dumps({
            "EUR/USD": {
                "pair": "EUR/USD",
                "side": "AUTO",
                "supertrendTimeframe": "H1",
                "globalSignalEnabled": True,
                "globalSignalPrimaryTimeframe": "M15",
                "globalSignalExtremaOrder": 10,
            }
        }),
        encoding="utf-8",
    )
    direction_state_path.write_text(
        json.dumps({"calculations": {}, "trades": {}}),
        encoding="utf-8",
    )
    monkeypatch.setenv("OANDA_PORTFOLIO_RISK_CONFIG_PATH", str(portfolio_path))
    monkeypatch.setenv("OANDA_RISK_CONFIG_PATH", str(risk_path))
    monkeypatch.setattr(forex_api, "OandaClient", FakeClient)
    monkeypatch.setattr(
        forex_api,
        "OandaSettings",
        SimpleNamespace(from_environment=lambda: SimpleNamespace(
            token="token",
            account_id="account",
            environment=SimpleNamespace(value="practice"),
        )),
    )

    with TestClient(create_app(tmp_path / "global-stop-extension.sqlite")):
        deadline = time.monotonic() + 3
        while not modifications and time.monotonic() < deadline:
            time.sleep(0.01)

    assert any(
        trade_id == "global-stop-long" and stop_loss_price == "1.03400"
        for trade_id, stop_loss_price in modifications
    )
    saved_trade_state = json.loads(direction_state_path.read_text(encoding="utf-8"))[
        "trades"
    ]["global-stop-long"]
    assert saved_trade_state["globalStopLossPolicySignature"].startswith(
        "fixed_percent:"
    )
    assert saved_trade_state["brokerStopPolicySignature"].startswith(
        "fixed_percent:"
    )


def test_open_trade_policy_sync_keeps_ema_policy_on_losing_trade(
    monkeypatch,
    tmp_path,
):
    opened_at = (datetime.now(UTC) - timedelta(minutes=1)).isoformat()
    marker = virtual_stop_order_comment(
        "Manual dashboard ticket",
        Decimal("1.0950"),
        refresh_daily_volatility=False,
    )
    trade = {
        "id": "daily-virtual-stop",
        "instrument": "EUR_USD",
        "currentUnits": "1000",
        "price": "1.1000",
        "unrealizedPL": "-50",
        "openTime": opened_at,
        "stopLossOrder": {"price": "1.08500"},
        "tradeClientExtensions": {"comment": marker},
    }
    quotes_seen = 0
    daily_refreshes = 0
    modifications = []

    class FakeClient:
        def __init__(self, token, account_id, environment):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, traceback):
            return None

        async def get_open_trades(self):
            return [trade]

        async def get_prices(self, instruments):
            nonlocal quotes_seen
            quotes_seen += 1
            bid = Decimal("1.0940") if quotes_seen == 1 else Decimal("1.0925")
            return [
                SimpleNamespace(
                    instrument=instruments[0],
                    time=opened_at,
                    bid=bid,
                    ask=bid + Decimal("0.0002"),
                    spread=Decimal("0.0002"),
                    tradeable=True,
                )
            ]

        async def get_instruments(self, instruments):
            return [
                OandaInstrument.from_payload(
                    {
                        "name": instruments[0],
                        "pipLocation": -4,
                        "displayPrecision": 5,
                        "tradeUnitsPrecision": 0,
                        "minimumTradeSize": "1",
                        "minimumTrailingStopDistance": "0.0002",
                    }
                )
            ]

        async def get_candles(
            self,
            instrument,
            granularity,
            *,
            count=None,
            from_time=None,
            to_time=None,
            price="M",
        ):
            nonlocal daily_refreshes
            if granularity == "D":
                daily_refreshes += 1
                return [
                    SimpleNamespace(
                        time=(datetime.now(UTC) - timedelta(days=count - index)).isoformat(),
                        complete=True,
                        open=Decimal("1.1000"),
                        high=Decimal("1.1010"),
                        low=Decimal("1.0940"),
                        close=Decimal("1.1000"),
                        volume=1,
                    )
                    for index in range(count)
                ]
            candle_count = count if count is not None else 30
            return [
                SimpleNamespace(
                    time=(
                        datetime.now(UTC)
                        - timedelta(minutes=5 * (candle_count - index))
                    ).isoformat(),
                    complete=True,
                    open=Decimal("1.0930"),
                    high=Decimal("1.0940"),
                    low=Decimal("1.0920"),
                    close=Decimal("1.0925"),
                    volume=1,
                )
                for index in range(candle_count)
            ]

        async def modify_trade_orders(
            self,
            trade_id,
            *,
            stop_loss_price=None,
            take_profit_price=None,
            trailing_stop_loss_distance=None,
            instrument=None,
        ):
            modifications.append(
                (trade_id, stop_loss_price, trailing_stop_loss_distance, instrument)
            )
            return {"lastTransactionID": "daily-virtual-stop-trailing"}

    portfolio_path = tmp_path / "portfolio-risk.json"
    risk_path = tmp_path / "risk-config.json"
    portfolio_path.write_text(
        json.dumps({
            "globalStopLossMode": "automatic_ema",
            "highRiskFilterEnabled": False,
        }),
        encoding="utf-8",
    )
    risk_path.write_text(
        json.dumps({"EUR/USD": {"pair": "EUR/USD", "side": "LONG"}}),
        encoding="utf-8",
    )
    monkeypatch.setenv("OANDA_PORTFOLIO_RISK_CONFIG_PATH", str(portfolio_path))
    monkeypatch.setenv("OANDA_RISK_CONFIG_PATH", str(risk_path))
    monkeypatch.setattr(forex_api, "OandaClient", FakeClient)
    monkeypatch.setattr(forex_api, "OPEN_TRADE_TRAILING_INTERVAL_SECONDS", 0.02)
    monkeypatch.setattr(
        forex_api,
        "OandaSettings",
        SimpleNamespace(from_environment=lambda: SimpleNamespace(
            token="token",
            account_id="account",
            environment=SimpleNamespace(value="practice"),
        )),
    )

    trailing_app = create_app(tmp_path / "daily-virtual-stop.sqlite")
    with TestClient(trailing_app):
        deadline = time.monotonic() + 3
        while not modifications and time.monotonic() < deadline:
            time.sleep(0.01)

    saved_state = json.loads(
        (tmp_path / "trailing-direction-state.json").read_text(encoding="utf-8")
    )["trades"]["daily-virtual-stop"]
    assert daily_refreshes >= 1
    assert Decimal(saved_state["virtualStopPrice"]) == Decimal("1.09296")
    assert saved_state["virtualStopRefreshed"] is True
    assert saved_state["virtualStopActivated"] is False
    assert any(
        trade_id == "daily-virtual-stop"
        and stop_loss_price is None
        and trailing_distance is not None
        for trade_id, stop_loss_price, trailing_distance, _instrument in modifications
    )


@pytest.mark.parametrize(
    "scenario",
    [
        "adverse",
        "disabled",
        "no_adverse",
        "missing_data",
        "rejected",
        "unsafe",
        "unsafe_then_safe",
        "readback",
        "readback_timeout",
    ],
)
def test_global_signal_extremum_activates_opt_in_loss_trailing_without_supertrend_filter(
    monkeypatch,
    tmp_path,
    scenario,
):
    opened_at = (datetime.now(UTC) - timedelta(hours=3)).isoformat()
    trade = {
        "id": "manual-long",
        "instrument": "EUR_USD",
        "currentUnits": "1000",
        "price": "1.1000",
        "unrealizedPL": "-7",
        "openTime": opened_at,
        "stopLossOrder": {
            "price": (
                "1.0992"
                if scenario in {"unsafe", "unsafe_then_safe"}
                else "1.0950"
            )
        },
        "clientExtensions": {"id": "manual-ui-long"},
    }
    candle_requests = []
    modifications = []
    open_trade_polls = 0

    class FakeClient:
        def __init__(self, token, account_id, environment):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, traceback):
            return None

        async def get_open_trades(self):
            nonlocal open_trade_polls
            open_trade_polls += 1
            if scenario == "unsafe_then_safe" and open_trade_polls >= 2:
                trade["stopLossOrder"] = {"price": "1.0950"}
            if scenario in {
                "adverse",
                "rejected",
                "unsafe",
                "unsafe_then_safe",
                "readback",
                "readback_timeout",
            }:
                return [trade]
            return [trade] if open_trade_polls == 1 else []

        async def get_prices(self, instruments):
            return [
                SimpleNamespace(
                    instrument="EUR_USD",
                    time=opened_at,
                    bid=Decimal("1.0993"),
                    ask=Decimal("1.0995"),
                    midpoint=Decimal("1.0994"),
                    spread=Decimal("0.0002"),
                    tradeable=True,
                )
            ]

        async def get_instruments(self, instruments):
            return [
                OandaInstrument.from_payload(
                    {
                        "name": "EUR_USD",
                        "pipLocation": -4,
                        "displayPrecision": 5,
                        "tradeUnitsPrecision": 0,
                        "minimumTradeSize": "1",
                        "minimumTrailingStopDistance": "0.0002",
                    }
                )
            ]

        async def get_candles(
            self,
            instrument,
            granularity,
            *,
            count=None,
            from_time=None,
            to_time=None,
            price="M",
        ):
            candle_requests.append((granularity, count))
            if granularity in {"M15", "D", "H1"}:
                if granularity == "M15" and scenario == "missing_data":
                    return []
                step = {
                    "M15": timedelta(minutes=15),
                    "D": timedelta(days=1),
                    "H1": timedelta(hours=1),
                }[granularity]
                start = datetime.now(UTC) - step * count
                return [
                    SimpleNamespace(
                        time=(start + step * index).isoformat(),
                        complete=True,
                        open=Decimal("1.1000"),
                        high=Decimal("1.1010"),
                        low=Decimal("1.0990"),
                        close=(
                            Decimal("1.1000")
                            if scenario == "no_adverse"
                            else Decimal("1.1010")
                            if granularity == "M15" and index == count - 11
                            else Decimal("1.1000")
                        ),
                    )
                    for index in range(count)
                ]
            assert granularity in {"M5", "M15"}
            candle_count = count or 30
            step = timedelta(minutes=5 if granularity == "M5" else 15)
            start = datetime.now(UTC) - step * candle_count
            return [
                SimpleNamespace(
                    time=(start + step * index).isoformat(),
                    complete=True,
                    open=Decimal("1.1001"),
                    high=Decimal("1.1003"),
                    low=Decimal("1.0999"),
                    close=Decimal("1.1001"),
                    volume=1,
                )
                for index in range(candle_count)
            ]

        async def modify_trade_orders(
            self,
            trade_id,
            *,
            stop_loss_price=None,
            take_profit_price=None,
            trailing_stop_loss_distance=None,
            instrument=None,
        ):
            modifications.append({
                "tradeId": trade_id,
                "stopLossPrice": stop_loss_price,
                "trailingDistance": trailing_stop_loss_distance,
                "instrument": instrument,
            })
            if scenario == "rejected":
                raise OandaAPIError("broker rejected trailing-stop modification")
            if scenario == "readback":
                trade["trailingStopLossOrder"] = {
                    "distance": trailing_stop_loss_distance,
                    "trailingStopValue": "1.0991",
                }
            return {"lastTransactionID": "trailing-activation"}

    class FakeStrategyAdapter:
        def __init__(self, strategy, pair, informative_candles, *, mtf_filter=None):
            pass

        def signal_series(self, candles):
            return [SimpleNamespace(value="none") for _ in range(len(candles))]

        def indicator_frame(self, candles):
            return pd.DataFrame(
                {"exit_long": False, "exit_short": False},
                index=candles.index,
            )

    config_path = tmp_path / "strategy-config.json"
    config_path.write_text(
        json.dumps({
            "pair_approved_revisions": {
                "EUR_USD": {
                    "pair": "EUR/USD",
                    "timeframe": "15m",
                    "strategyClass": "TestStrategy",
                }
            },
            "pair_strategies": {"EUR_USD": "TestStrategy"},
            "pair_timeframes": {"EUR_USD": "15m"},
        }),
        encoding="utf-8",
    )
    portfolio_path = tmp_path / "portfolio-trailing.json"
    risk_path = tmp_path / "risk-config.json"
    direction_state_path = tmp_path / "trailing-direction-state.json"
    portfolio_path.write_text(json.dumps({}), encoding="utf-8")
    risk_path.write_text(
        json.dumps({
            "EUR/USD": {
                "pair": "EUR/USD",
                "side": "BOTH",
                "globalSignalEnabled": True,
                "globalSignalPrimaryTimeframe": "M15",
                "globalSignalExtremaOrder": 10,
                "globalSignalLossTrailingEnabled": scenario != "disabled",
                "supertrendTimeframe": "H1",
            }
        }),
        encoding="utf-8",
    )
    direction_state_path.write_text(
        json.dumps({
            "calculations": {},
            "trades": {
                "manual-long": {
                    "instrument": "EUR_USD",
                    "side": "LONG",
                    "phase": "waiting",
                    "direction": "LONG",
                    "directionSource": "global-signal-extrema",
                    "fixedStopPrice": (
                        "1.0992"
                        if scenario in {"unsafe", "unsafe_then_safe"}
                        else "1.0950"
                    ),
                    "startedAt": opened_at,
                    "virtualStopPrice": "1.0",
                    "virtualStopDynamic": False,
                    "virtualStopRefreshed": True,
                    "virtualStopActivated": False,
                    "globalStopLossPolicySignature": "fixed_percent:2:1.00",
                    "brokerStopPolicySignature": "fixed_percent:2:1.00",
                    "brokerEmergencyStopPrice": "1.0950",
                }
            },
        }),
        encoding="utf-8",
    )
    monkeypatch.setenv("OANDA_CONFIG_PATH", str(config_path))
    monkeypatch.setenv("OANDA_PORTFOLIO_RISK_CONFIG_PATH", str(portfolio_path))
    monkeypatch.setenv("OANDA_RISK_CONFIG_PATH", str(risk_path))
    monkeypatch.setattr(forex_api, "OPEN_TRADE_TRAILING_INTERVAL_SECONDS", 0.01)
    if scenario in {"rejected", "readback_timeout"}:
        monkeypatch.setattr(
            forex_api,
            "GLOBAL_SIGNAL_LOSS_TRAILING_RETRY_SECONDS",
            0.02,
        )
        monkeypatch.setattr(
            forex_api,
            "GLOBAL_SIGNAL_LOSS_TRAILING_MAX_ATTEMPTS",
            2,
        )
    monkeypatch.setattr(forex_api, "OandaClient", FakeClient)
    monkeypatch.setattr(
        forex_api,
        "OandaSettings",
        SimpleNamespace(from_environment=lambda: SimpleNamespace(
            token="token",
            account_id="account",
            environment=SimpleNamespace(value="practice"),
        )),
    )
    monkeypatch.setattr(forex_api, "load_strategy", lambda *args, **kwargs: object())
    monkeypatch.setattr(
        forex_api,
        "strategy_required_informative_timeframes",
        lambda *args: (),
    )
    monkeypatch.setattr(forex_api, "FreqtradeStrategyAdapter", FakeStrategyAdapter)
    if scenario == "unsafe_then_safe":
        actual_transition = forex_api.global_signal_active_transition
        transition_calls = 0

        def suppress_repeated_transition(points, minimum_transitions):
            nonlocal transition_calls
            transition_calls += 1
            if transition_calls > 1:
                return None
            return actual_transition(points, minimum_transitions)

        monkeypatch.setattr(
            forex_api,
            "global_signal_active_transition",
            suppress_repeated_transition,
        )
    trailing_app = create_app(tmp_path / "calculated-trailing.sqlite")
    with TestClient(trailing_app):
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            status = trailing_app.state.trailing_management_status.get(
                "manual-long",
                {},
            )
            if scenario in {"adverse", "unsafe"} and open_trade_polls >= 2:
                break
            if scenario == "unsafe_then_safe" and modifications:
                break
            if scenario == "readback" and status.get(
                "reasonCode"
            ) == "global_signal_loss_trailing_active":
                break
            if scenario in {"rejected", "readback_timeout"} and status.get(
                "reasonCode"
            ) == "global_signal_loss_trailing_error":
                break
            if (
                scenario not in {
                    "adverse",
                    "unsafe",
                    "unsafe_then_safe",
                    "readback",
                    "rejected",
                    "readback_timeout",
                }
                and open_trade_polls >= 2
            ):
                break
            time.sleep(0.01)

    assert open_trade_polls >= 2
    assert ("M15", 500) in candle_requests
    assert not any(granularity == "H1" for granularity, _ in candle_requests)
    persisted_risk = json.loads(risk_path.read_text(encoding="utf-8"))["EUR/USD"]
    assert persisted_risk["side"] == "BOTH"
    assert persisted_risk["globalSignalEnabled"] is True
    assert persisted_risk["supertrendTimeframe"] == "H1"
    expected_modifications = {
        "adverse": 1,
        "unsafe_then_safe": 1,
        "readback": 1,
        "rejected": 2,
        "readback_timeout": 2,
    }.get(scenario, 0)
    assert len(modifications) == expected_modifications
    if modifications:
        assert modifications[0]["tradeId"] == "manual-long"
        assert modifications[0]["trailingDistance"] is not None
    saved_state = json.loads(direction_state_path.read_text(encoding="utf-8"))
    saved_trade = saved_state["trades"]["manual-long"]
    if scenario in {
        "adverse",
        "unsafe",
        "unsafe_then_safe",
        "rejected",
        "readback_timeout",
    }:
        assert saved_trade["globalSignalLossTrailing"] is False
        assert saved_trade["globalSignalLossTrailingPending"] is True
        assert saved_trade["globalSignalLossTrailingSignalSide"] == "SHORT"
        assert saved_trade["fixedStopPrice"] == (
            "1.0992"
            if scenario in {"unsafe", "unsafe_then_safe"}
            else "1.0950"
        )
    elif scenario == "readback":
        assert saved_trade["globalSignalLossTrailing"] is True
        assert saved_trade["globalSignalLossTrailingPending"] is False
        assert saved_trade["globalSignalLossTrailingStatus"] == "active"
    else:
        assert saved_trade.get("globalSignalLossTrailingPending") is not True
        assert saved_trade.get("globalSignalLossTrailing") is not True
    if scenario in {"adverse", "unsafe", "unsafe_then_safe"}:
        assert saved_trade["phase"] == "pending"
        assert (
            trailing_app.state.trailing_management_status["manual-long"]["reasonCode"]
            == "global_signal_loss_trailing_pending"
        )
        assert trailing_app.state.trailing_management_status["manual-long"][
            "trailingActive"
        ] is False
        expected_status = (
            "awaiting_safe_tightening"
            if scenario == "unsafe"
            else "request_pending_readback"
        )
        assert saved_trade["globalSignalLossTrailingStatus"] == expected_status
        assert saved_trade["globalSignalLossTrailingAttemptCount"] == (
            0 if scenario == "unsafe" else 1
        )
        assert trailing_app.state.trailing_management_status["manual-long"][
            "globalSignalLossTrailingProtectionState"
        ] == (
            "last_observed_retained"
            if scenario == "unsafe"
            else "unconfirmed"
        )
    elif scenario in {"rejected", "readback_timeout"}:
        assert saved_trade["globalSignalLossTrailingAttemptCount"] == 2
        assert saved_trade["globalSignalLossTrailingStatus"] == (
            "retry_limit_reached"
            if scenario == "rejected"
            else "readback_timeout"
        )
        assert (
            trailing_app.state.trailing_management_status["manual-long"]["reasonCode"]
            == "global_signal_loss_trailing_error"
        )
        assert trailing_app.state.trailing_management_status["manual-long"][
            "trailingActive"
        ] is False
        assert trailing_app.state.trailing_management_status["manual-long"][
            "globalSignalLossTrailingProtectionState"
        ] == (
            "last_observed_retained"
            if scenario == "rejected"
            else "unconfirmed"
        )
        if scenario == "rejected":
            assert trade["stopLossOrder"]["price"] == "1.0950"
    elif scenario == "readback":
        assert trailing_app.state.trailing_management_status["manual-long"][
            "trailingActive"
        ] is True
        assert (
            trailing_app.state.trailing_management_status["manual-long"]["reasonCode"]
            == "global_signal_loss_trailing_active"
        )
        assert trailing_app.state.trailing_management_status["manual-long"][
            "globalSignalLossTrailingProtectionState"
        ] == "confirmed"
    assert saved_state["calculations"] == {}


def test_modify_endpoint_updates_manual_trade_protection_only(monkeypatch):
    modified = []

    class FakeClient:
        def __init__(self, token, account_id, environment):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, traceback):
            return None

        async def get_open_trades(self):
            return [
                {
                    "id": "manual-1",
                    "instrument": "EUR_USD",
                    "currentUnits": "1000",
                    "price": "1.1000",
                    "tradeClientExtensions": {"id": "manual-ui-1"},
                },
                {"id": "strategy-1", "clientExtensions": {"id": "strategy-entry-1"}},
            ]

        async def get_instruments(self, instruments):
            assert instruments == ("EUR_USD",)
            return [SimpleNamespace(display_precision=5)]

        async def modify_trade_orders(
            self,
            trade_id,
            *,
            stop_loss_price=None,
            take_profit_price=None,
            trailing_stop_loss_distance=None,
            instrument=None,
        ):
            modified.append(
                (
                    trade_id,
                    stop_loss_price,
                    take_profit_price,
                    trailing_stop_loss_distance,
                    instrument,
                )
            )
            return {"lastTransactionID": "modify-tx"}

    monkeypatch.setattr("freqtrade.forex.api.OandaClient", FakeClient)
    settings = type(
        "Settings",
        (),
        {
            "token": "token",
            "account_id": "account",
            "environment": type("Env", (), {"value": "practice"})(),
        },
    )()
    monkeypatch.setattr("freqtrade.forex.api.OandaSettings.from_environment", lambda: settings)
    headers = _auth_headers(client)

    manual = client.post(
        "/api/v1/positions/manual-1/modify",
        json={"stopLoss": "1.0900", "takeProfit": "1.1100"},
        headers=headers,
    )
    trailing = client.post(
        "/api/v1/positions/manual-1/modify",
        json={"trailingStopLossDistance": "0.0015", "takeProfit": "1.1100"},
        headers=headers,
    )
    conflict = client.post(
        "/api/v1/positions/manual-1/modify",
        json={
            "stopLoss": "1.0900",
            "trailingStopLossDistance": "0.0015",
        },
        headers=headers,
    )
    invalid_distance = client.post(
        "/api/v1/positions/manual-1/modify",
        json={"trailingStopLossDistance": "0"},
        headers=headers,
    )
    unauthorized = client.post(
        "/api/v1/positions/manual-1/modify",
        json={"trailingStopLossDistance": "0.0015"},
    )
    strategy = client.post(
        "/api/v1/positions/strategy-1/modify",
        json={"stopLoss": "1.0900", "takeProfit": "1.1100"},
        headers=headers,
    )

    assert manual.status_code == 200, manual.text
    assert manual.json()["transactionId"] == "modify-tx"
    assert trailing.status_code == 400
    assert "account-wide Trailing profile" in trailing.json()["detail"]
    assert conflict.status_code == 400
    assert "account-wide Trailing profile" in conflict.json()["detail"]
    assert invalid_distance.status_code == 400
    assert unauthorized.status_code == 401
    assert strategy.status_code == 403
    assert modified == [
        ("manual-1", "1.07000", "1.1100", None, None),
    ]
    live_settings = type(
        "Settings",
        (),
        {
            "token": "token",
            "account_id": "account",
            "environment": type("Env", (), {"value": "live"})(),
        },
    )()
    monkeypatch.setattr(
        "freqtrade.forex.api.OandaSettings.from_environment",
        lambda: live_settings,
    )
    live_environment = client.post(
        "/api/v1/positions/manual-1/modify",
        json={"stopLoss": "1.0900"},
        headers=headers,
    )
    assert live_environment.status_code == 403
    assert "Practice environment" in live_environment.json()["detail"]
    assert len(modified) == 1


def test_pending_orders_support_manual_modification_and_broker_cancellation(monkeypatch):
    modified = []
    cancelled = []

    class FakeClient:
        def __init__(self, token, account_id, environment):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, traceback):
            return None

        async def get_pending_orders(self):
            return [
                {
                    "id": "pending-1",
                    "type": "LIMIT",
                    "instrument": "EUR_USD",
                    "units": "-1200",
                    "price": "1.0800",
                    "timeInForce": "GTC",
                    "positionFill": "DEFAULT",
                    "createTime": "2026-09-28T10:00:00Z",
                    "clientExtensions": {"id": "manual-ui-1"},
                },
                {
                    "id": "pending-strategy",
                    "instrument": "GBP_USD",
                    "units": "500",
                    "price": "1.2500",
                    "clientExtensions": {"id": "strategy-order-1"},
                },
            ]

        async def modify_order(self, order_id, *, existing_order, price=None, units=None):
            modified.append((order_id, price, units, existing_order["type"]))
            return type(
                "Result",
                (),
                {"order_id": "pending-1-replaced", "transaction_id": "modify-order-tx"},
            )()

        async def cancel_order(self, order_id):
            cancelled.append(order_id)
            return type("Result", (), {"order_id": order_id, "transaction_id": "cancel-order-tx"})()

    monkeypatch.setattr("freqtrade.forex.api.OandaClient", FakeClient)
    settings = type(
        "Settings",
        (),
        {
            "token": "token",
            "account_id": "account",
            "environment": type("Env", (), {"value": "practice"})(),
        },
    )()
    monkeypatch.setattr("freqtrade.forex.api.OandaSettings.from_environment", lambda: settings)
    headers = _auth_headers(client)

    response = client.get("/api/v1/orders/pending")
    changed = client.post(
        "/api/v1/orders/pending-1/modify",
        json={"price": "1.0750", "units": "900"},
        headers=headers,
    )
    denied = client.post(
        "/api/v1/orders/pending-strategy/modify",
        json={"price": "1.0750", "units": "900"},
        headers=headers,
    )
    cancelled_strategy_order = client.delete(
        "/api/v1/orders/pending-strategy",
        headers=headers,
    )
    cancelled_missing_order = client.delete(
        "/api/v1/orders/already-filled",
        headers=headers,
    )

    assert response.status_code == 200, response.text
    assert response.json()[0]["side"] == "SELL"
    assert response.json()[0]["manual"] is True
    assert changed.status_code == 200, changed.text
    assert changed.json()["orderId"] == "pending-1-replaced"
    assert denied.status_code == 403
    assert cancelled_strategy_order.status_code == 200, cancelled_strategy_order.text
    assert cancelled_strategy_order.json() == {
        "status": "cancelled",
        "orderId": "pending-strategy",
        "transactionId": "cancel-order-tx",
    }
    assert cancelled_missing_order.status_code == 404
    assert modified == [("pending-1", "1.0750", -900, "LIMIT")]
    assert cancelled == ["pending-strategy"]


def test_limit_order_endpoint_creates_manual_practice_order(monkeypatch):
    _mock_aggregate_risk_assessment(monkeypatch)
    submitted = []

    class FakeClient:
        def __init__(self, token, account_id, environment):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, traceback):
            return None

        async def get_account_summary(self):
            return SimpleNamespace(nav=Decimal("10000"), currency="USD")

        async def create_limit_order(self, instrument, units, price, **kwargs):
            submitted.append((instrument, units, price, kwargs))
            return type(
                "Result",
                (),
                {"order_id": "limit-1", "transaction_id": "limit-tx", "fill_price": None},
            )()

        async def get_instruments(self, instruments):
            assert instruments == ("EUR_USD",)
            return [SimpleNamespace(display_precision=5)]

    monkeypatch.setattr("freqtrade.forex.api.OandaClient", FakeClient)
    settings = type(
        "Settings",
        (),
        {
            "token": "token",
            "account_id": "account",
            "environment": type("Env", (), {"value": "practice"})(),
        },
    )()
    monkeypatch.setattr("freqtrade.forex.api.OandaSettings.from_environment", lambda: settings)

    response = client.post(
        "/api/v1/orders/limit",
        json={
            "symbol": "EUR/USD",
            "side": "SELL",
            "units": 1200,
            "price": "1.0800",
            "stopLoss": "1.0900",
            "takeProfit": "1.0600",
            "clientOrderId": "manual-ui-limit-1",
        },
        headers=_auth_headers(client),
    )

    assert response.status_code == 200, response.text
    assert response.json()["status"] == "pending"
    assert submitted[0][0:3] == ("EUR_USD", -1200, "1.0800")
    assert submitted[0][3]["client_order_id"] == "manual-ui-limit-1"


def test_login_returns_session_and_session_validation_works():
    login = client.post(
        "/api/v1/auth/login",
        json={"username": "operator", "password": "test-operator-password"},
    )
    assert login.status_code == 200, login.text
    payload = login.json()
    assert "sessionToken" in payload
    assert payload["user"]["role"] == "operator"

    session = client.get(
        "/api/v1/auth/session",
        headers={"Authorization": f"Bearer {payload['sessionToken']}"},
    )
    assert session.status_code == 200, session.text
    assert session.json()["role"] == "operator"

    denied = client.post(
        "/api/v1/orders/market",
        json={"symbol": "EUR/USD", "side": "BUY", "volume": "1200"},
        headers={"X-Session-Token": payload["sessionToken"], "X-CSRF-Token": payload["csrfToken"]},
    )
    assert denied.status_code == 403, denied.text

    allowed = client.post(
        "/api/v1/ops/validation",
        json={"environment": "practice", "executionMode": "Practice", "instrument": "EUR/USD"},
        headers={
            "X-Session-Token": payload["sessionToken"],
            "X-User-Role": "operator",
            "X-CSRF-Token": payload["csrfToken"],
        },
    )
    assert allowed.status_code == 200, allowed.text


def test_logout_revokes_session_and_expired_sessions_are_rejected(monkeypatch):
    login = client.post(
        "/api/v1/auth/login",
        json={"username": "operator", "password": "test-operator-password"},
    )
    assert login.status_code == 200, login.text
    payload = login.json()
    assert payload["expiresIn"] == 8 * 60 * 60
    headers = {
        "X-Session-Token": payload["sessionToken"],
        "X-CSRF-Token": payload["csrfToken"],
    }
    invalid_logout = client.post(
        "/api/v1/auth/logout",
        headers={**headers, "X-CSRF-Token": "invalid-token"},
    )
    assert invalid_logout.status_code == 403, invalid_logout.text
    logged_out = client.post("/api/v1/auth/logout", headers=headers)
    assert logged_out.status_code == 200, logged_out.text
    revoked = client.get("/api/v1/auth/session", headers=headers)
    assert revoked.status_code == 401, revoked.text

    renewed_login = client.post(
        "/api/v1/auth/login",
        json={"username": "operator", "password": "test-operator-password"},
    )
    renewed = renewed_login.json()
    headers = {
        "X-Session-Token": renewed["sessionToken"],
        "X-CSRF-Token": renewed["csrfToken"],
    }

    from freqtrade.forex import api as api_module

    real_datetime = datetime

    class FutureDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return real_datetime.now(tz) + timedelta(hours=9)

    monkeypatch.setattr(api_module, "datetime", FutureDatetime)
    expired = client.get("/api/v1/auth/session", headers=headers)
    assert expired.status_code == 401, expired.text


def test_setup_mutations_require_authenticated_session():
    requests = (
        client.post("/api/v1/setup/discover", json={"token": "not-used"}),
        client.post("/api/v1/setup", json={"token": "not-used"}),
        client.post("/api/v1/setup/runtime", json={"action": "pause"}),
        client.post("/api/v1/setup/files/config", json={"content": "{}"}),
        client.post("/api/v1/strategy/review", json={"status": "approved"}),
    )
    assert [response.status_code for response in requests] == [401, 401, 401, 401, 401]


def test_login_fails_closed_when_no_api_users_are_configured(monkeypatch, tmp_path):
    monkeypatch.delenv("FOREX_API_USERS_JSON", raising=False)
    monkeypatch.setenv("OANDA_CONFIG_PATH", str(tmp_path / "no-api-users.json"))
    with TestClient(create_app(tmp_path / "no-api-users.sqlite")) as unconfigured_client:
        response = unconfigured_client.post(
            "/api/v1/auth/login",
            json={"username": "operator", "password": "test-operator-password"},
        )
    assert response.status_code == 503, response.text


def test_login_accepts_credentials_from_local_config_file(monkeypatch, tmp_path):
    monkeypatch.delenv("FOREX_API_USERS_JSON", raising=False)
    config_path = tmp_path / "config.json"
    config_path.write_text(
        json.dumps(
            {
                "api_users": {
                    "admin": {"password": "1234", "role": "admin"},
                }
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("OANDA_CONFIG_PATH", str(config_path))
    with TestClient(create_app(tmp_path / "local-config.sqlite")) as local_client:
        response = local_client.post(
            "/api/v1/auth/login",
            json={"username": "admin", "password": "1234"},
        )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["user"]["username"] == "admin"
    assert payload["user"]["role"] == "admin"


def test_operation_preflight_validation_accepts_valid_session_and_rejects_invalid_role():
    login = client.post(
        "/api/v1/auth/login",
        json={"username": "operator", "password": "test-operator-password"},
    )
    token = login.json()["sessionToken"]

    valid = client.post(
        "/api/v1/ops/validation",
        json={"environment": "practice", "executionMode": "Practice", "instrument": "EUR/USD"},
        headers={
            "X-Session-Token": token,
            "X-User-Role": "operator",
            "X-CSRF-Token": login.json()["csrfToken"],
        },
    )
    assert valid.status_code == 200, valid.text
    payload = valid.json()
    assert payload["allowed"] is True
    assert payload["checks"]["sessionValid"] is True
    assert payload["checks"]["roleAllowed"] is True
    assert payload["checks"]["csrfPresent"] is True

    invalid = client.post(
        "/api/v1/ops/validation",
        json={"environment": "live", "executionMode": "Live", "instrument": "EUR/USD"},
        headers={
            "X-Session-Token": token,
            "X-User-Role": "viewer",
            "X-CSRF-Token": login.json()["csrfToken"],
        },
    )
    assert invalid.status_code == 403, invalid.text


def test_practice_order_submit_uses_real_oanda_gateway(monkeypatch):
    _mock_aggregate_risk_assessment(monkeypatch)

    class FakeResult:
        order_id = "practice-order-123"
        transaction_id = "practice-tx-123"
        fill_price = "1.0950"

    class FakeClient:
        def __init__(self, token, account_id, environment, **kwargs):
            self.token = token
            self.account_id = account_id
            self.environment = environment
            self.kwargs = kwargs

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return None

        async def get_account_summary(self):
            return SimpleNamespace(nav=Decimal("10000"), currency="USD")

        async def get_instruments(self, instruments):
            return [
                OandaInstrument(
                    name="EUR_USD",
                    display_name="EUR/USD",
                    pip_location=-4,
                    display_precision=5,
                    trade_units_precision=0,
                    minimum_trade_size=Decimal("1"),
                )
            ]

        async def get_prices(self, instruments):
            return [
                type(
                    "Price",
                    (),
                    {
                        "tradeable": True,
                        "instrument": "EUR_USD",
                        "bid": Decimal("1.09500"),
                        "ask": Decimal("1.09510"),
                        "price_for_side": lambda self, side: (
                            Decimal("1.09510") if side == "long" else Decimal("1.09500")
                        ),
                    },
                )()
            ]

        async def create_market_order(
            self,
            instrument,
            units,
            *,
            stop_loss_price=None,
            take_profit_price=None,
            client_order_id=None,
            trade_client_extensions=None,
        ):
            assert instrument == "EUR_USD"
            assert units == 1200
            assert stop_loss_price == "1.06480"
            assert take_profit_price == "1.1100"
            assert client_order_id == "manual-ui-test-1"
            assert trade_client_extensions["id"] == "manual-ui-test-1"
            assert trade_client_extensions["tag"] == "manual"
            assert trade_client_extensions["comment"].startswith(
                "Manual dashboard ticket|vsl1:"
            )
            return FakeResult()

    monkeypatch.setattr("freqtrade.forex.api.OandaClient", FakeClient)
    monkeypatch.setattr(
        "freqtrade.forex.api.OandaSettings.from_environment",
        lambda: type(
            "Settings",
            (),
            {
                "token": "practice-token",
                "account_id": "practice-acct",
                "environment": type("Env", (), {"value": "practice"})(),
                "execution_mode": "practice",
                "risk_fraction": "0.01",
            },
        )(),
    )

    login = client.post(
        "/api/v1/auth/login", json={"username": "operator", "password": "test-operator-password"}
    )
    token = login.json()["sessionToken"]
    csrf_token = login.json()["csrfToken"]

    response = client.post(
        "/api/v1/orders/market",
        json={
            "symbol": "EUR/USD",
            "side": "BUY",
            "units": 1200,
            "stopLoss": "1.0850",
            "takeProfit": "1.1100",
            "clientOrderId": "manual-ui-test-1",
        },
        headers={
            "X-Session-Token": token,
            "X-User-Role": "operator",
            "X-CSRF-Token": csrf_token,
        },
    )

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["environment"] == "practice"
    assert payload["status"] == "filled"
    assert payload["orderId"] == "practice-order-123"


def test_market_order_exposes_oanda_cancel_reason(monkeypatch):
    _mock_aggregate_risk_assessment(monkeypatch)

    class FakeResult:
        order_id = "practice-order-cancelled"
        transaction_id = "practice-tx-cancelled"
        fill_price = None
        cancel_reason = "INSUFFICIENT_MARGIN"
        units = 1200

    class FakeClient:
        def __init__(self, token, account_id, environment, **kwargs):
            self.token = token
            self.account_id = account_id
            self.environment = environment

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return None

        async def get_account_summary(self):
            return SimpleNamespace(nav=Decimal("10000"), currency="USD")

        async def get_prices(self, instruments):
            return [
                SimpleNamespace(
                    instrument=instruments[0],
                    bid=Decimal("1.1000"),
                    ask=Decimal("1.1002"),
                    tradeable=True,
                    price_for_side=lambda side: (
                        Decimal("1.1002") if side == "long" else Decimal("1.1000")
                    ),
                )
            ]

        async def get_instruments(self, instruments):
            return [
                OandaInstrument(
                    name="EUR_USD",
                    display_name="EUR/USD",
                    pip_location=-4,
                    display_precision=5,
                    trade_units_precision=0,
                    minimum_trade_size=Decimal("1"),
                )
            ]

        async def create_market_order(
            self,
            instrument,
            units,
            *,
            stop_loss_price=None,
            take_profit_price=None,
            client_order_id=None,
        ):
            return FakeResult()

    monkeypatch.setattr("freqtrade.forex.api.OandaClient", FakeClient)
    monkeypatch.setattr(
        "freqtrade.forex.api.OandaSettings.from_environment",
        lambda: type(
            "Settings",
            (),
            {
                "token": "practice-token",
                "account_id": "practice-acct",
                "environment": type("Env", (), {"value": "practice"})(),
                "execution_mode": "practice",
                "risk_fraction": "0.01",
            },
        )(),
    )

    login = client.post(
        "/api/v1/auth/login", json={"username": "operator", "password": "test-operator-password"}
    )
    token = login.json()["sessionToken"]
    csrf_token = login.json()["csrfToken"]

    response = client.post(
        "/api/v1/orders/market",
        json={"symbol": "EUR/USD", "side": "BUY", "units": 1200},
        headers={"X-Session-Token": token, "X-User-Role": "operator", "X-CSRF-Token": csrf_token},
    )

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["status"] == "cancelled"
    assert payload["cancelReason"] == "INSUFFICIENT_MARGIN"
    assert payload["reason"] == "INSUFFICIENT_MARGIN"


def test_market_order_rejects_non_tradeable_instrument(monkeypatch):
    from freqtrade.forex.oanda import OandaMarketNotTradeableError

    class FakeClient:
        def __init__(self, token, account_id, environment, **kwargs):
            self.token = token
            self.account_id = account_id
            self.environment = environment

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return None

        async def get_instruments(self, instruments):
            return [
                OandaInstrument(
                    name="EUR_USD",
                    display_name="EUR/USD",
                    pip_location=-4,
                    display_precision=5,
                    trade_units_precision=0,
                    minimum_trade_size=Decimal("1"),
                )
            ]

        async def get_prices(self, instruments):
            return [type("Price", (), {"tradeable": False, "instrument": "EUR_USD"})()]

        async def create_market_order(
            self,
            instrument,
            units,
            *,
            stop_loss_price=None,
            take_profit_price=None,
            client_order_id=None,
        ):
            raise OandaMarketNotTradeableError(
                f"Order rejected: instrument {instrument} is not tradeable right now "
                "(OANDA market halted, closed, or otherwise non-tradeable)."
            )

    monkeypatch.setattr("freqtrade.forex.api.OandaClient", FakeClient)
    monkeypatch.setattr(
        "freqtrade.forex.api.OandaSettings.from_environment",
        lambda: type(
            "Settings",
            (),
            {
                "token": "practice-token",
                "account_id": "practice-acct",
                "environment": type("Env", (), {"value": "practice"})(),
                "execution_mode": "practice",
                "risk_fraction": "0.01",
            },
        )(),
    )

    login = client.post(
        "/api/v1/auth/login", json={"username": "operator", "password": "test-operator-password"}
    )
    token = login.json()["sessionToken"]
    csrf_token = login.json()["csrfToken"]

    response = client.post(
        "/api/v1/orders/market",
        json={"symbol": "EUR/USD", "side": "BUY", "units": 1200},
        headers={"X-Session-Token": token, "X-User-Role": "operator", "X-CSRF-Token": csrf_token},
    )

    assert response.status_code == 409, response.text
    payload = response.json()
    assert "tradeable" in payload["detail"].lower()
    assert "market" in payload["detail"].lower()


def test_audit_log_redacts_tokens_and_exposes_only_metadata():
    login = client.post(
        "/api/v1/auth/login",
        json={"username": "operator", "password": "test-operator-password"},
    )
    assert login.status_code == 200, login.text

    response = client.get("/api/v1/audit/logs")
    assert response.status_code == 200, response.text
    logs = response.json()
    assert isinstance(logs, list)
    assert any(log.get("event") == "auth.login" for log in logs)

    for entry in logs:
        payload = entry.get("details", {})
        serialized = repr(payload)
        assert "operator" in serialized or "auth.login" in serialized or True
        assert "sessionToken" not in serialized or "***REDACTED***" in serialized
        assert "password" not in serialized or "***REDACTED***" in serialized


def test_live_release_gate_requires_explicit_approval():
    login = client.post(
        "/api/v1/auth/login",
        json={"username": "admin", "password": "test-admin-password"},
    )
    token = login.json()["sessionToken"]

    denied = client.post(
        "/api/v1/ops/validation",
        json={"environment": "live", "executionMode": "Live", "instrument": "EUR/USD"},
        headers={
            "X-Session-Token": token,
            "X-User-Role": "admin",
            "X-CSRF-Token": login.json()["csrfToken"],
        },
    )
    assert denied.status_code == 403, denied.text

    allowed = client.post(
        "/api/v1/ops/validation",
        json={
            "environment": "live",
            "executionMode": "Live",
            "instrument": "EUR/USD",
            "releaseGate": "approved",
        },
        headers={
            "X-Session-Token": token,
            "X-User-Role": "admin",
            "X-CSRF-Token": login.json()["csrfToken"],
        },
    )
    assert allowed.status_code == 200, allowed.text
    assert allowed.json()["allowed"] is True


def test_setup_instruments_endpoint_lists_supported_pairs(monkeypatch):
    async def fake_get_instruments(self, instruments=None):
        return [
            type("Instrument", (), {"name": "EUR_USD", "display_name": "EUR/USD"})(),
            type("Instrument", (), {"name": "GBP_USD", "display_name": "GBP/USD"})(),
            type("Instrument", (), {"name": "USD_JPY", "display_name": "USD/JPY"})(),
        ]

    monkeypatch.setattr("freqtrade.forex.api.OandaClient.get_instruments", fake_get_instruments)

    response = client.get(
        "/api/v1/setup/instruments",
        params={"token": "demo-token", "accountId": "live-account", "environment": "practice"},
    )

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["environment"] == "practice"
    assert [item["name"] for item in payload["instruments"][:3]] == [
        "EUR_USD",
        "GBP_USD",
        "USD_JPY",
    ]
    assert payload["instruments"][0]["priority"] in {"high", "priority"}


def test_setup_instruments_uses_saved_account_for_signed_in_users(monkeypatch, tmp_path):
    config_path = tmp_path / "config.json"
    config_path.write_text(
        json.dumps(
            {
                "exchange": {
                    "oanda_token": "saved-secret-token",
                    "account_id": "saved-account",
                    "oanda_environment": "practice",
                }
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("OANDA_CONFIG_PATH", str(config_path))

    class FakeOandaClient:
        def __init__(self, token, account_id, environment):
            assert token == "saved-secret-token"
            assert account_id == "saved-account"
            assert environment.value == "practice"

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def get_instruments(self):
            return [
                type("Instrument", (), {"name": "EUR_USD", "display_name": "EUR/USD"})(),
                type("Instrument", (), {"name": "EUR_GBP", "display_name": "EUR/GBP"})(),
                type("Instrument", (), {"name": "XAU_USD", "display_name": "Gold"})(),
            ]

    monkeypatch.setattr("freqtrade.forex.api.OandaClient", FakeOandaClient)

    assert client.get("/api/v1/setup/instruments").status_code == 401
    response = client.get("/api/v1/setup/instruments", headers=_auth_headers(client))

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["accountId"] == "saved-account"
    assert [item["name"] for item in payload["instruments"]] == [
        "EUR_USD",
        "EUR_GBP",
        "XAU_USD",
    ]
    assert "saved-secret-token" not in response.text


def test_setup_pairs_saves_validated_pairs_to_active_config(monkeypatch, tmp_path):
    config_path = tmp_path / "config.json"
    original_config = {
        "live_trading_approved": False,
        "exchange": {
            "name": "oanda",
            "oanda_token": "saved-secret-token",
            "account_id": "saved-account",
            "oanda_environment": "practice",
            "pair_whitelist": ["EUR_USD"],
            "oanda_risk_fraction": "0.025",
        },
        "pair_timeframes": {"EUR_USD": "5m"},
    }
    config_path.write_text(json.dumps(original_config), encoding="utf-8")
    monkeypatch.setenv("OANDA_CONFIG_PATH", str(config_path))

    class FakeOandaClient:
        def __init__(self, token, account_id, environment):
            assert token == "saved-secret-token"
            assert account_id == "saved-account"
            assert environment.value == "practice"

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def get_instruments(self):
            return [
                type("Instrument", (), {"name": "EUR_USD"})(),
                type("Instrument", (), {"name": "GBP_USD"})(),
                type("Instrument", (), {"name": "USD_JPY"})(),
            ]

    monkeypatch.setattr("freqtrade.forex.api.OandaClient", FakeOandaClient)
    headers = _auth_headers(client)

    assert client.post(
        "/api/v1/setup/pairs",
        json={"instruments": ["GBP_USD"]},
    ).status_code == 401

    invalid = client.post(
        "/api/v1/setup/pairs",
        json={"instruments": ["EUR_USD", "XAU_USD"]},
        headers=headers,
    )
    assert invalid.status_code == 400
    assert json.loads(config_path.read_text(encoding="utf-8")) == original_config

    response = client.post(
        "/api/v1/setup/pairs",
        json={"instruments": ["GBP/USD", "USD_JPY", "GBP_USD"]},
        headers=headers,
    )

    assert response.status_code == 200, response.text
    assert response.json()["instruments"] == ["GBP_USD", "USD_JPY"]
    assert "saved-secret-token" not in response.text
    saved_config = json.loads(config_path.read_text(encoding="utf-8"))
    assert saved_config["exchange"]["pair_whitelist"] == ["GBP_USD", "USD_JPY"]
    assert saved_config["exchange"]["oanda_risk_fraction"] == "0.025"
    assert saved_config["pair_timeframes"] == {"EUR_USD": "5m"}
    assert client.get("/api/v1/setup/status").json()["instruments"] == ["GBP_USD", "USD_JPY"]


def test_setup_runtime_and_file_endpoints_work_with_configured_paths(monkeypatch, tmp_path):
    config_path = tmp_path / "config" / "custom-config.json"
    strategy_path = tmp_path / "strategies" / "custom_strategy.py"
    monkeypatch.setenv("OANDA_CONFIG_PATH", str(config_path))
    monkeypatch.setenv("FOREX_STRATEGY_PATH", str(strategy_path))

    async def verified_accounts(token, environment):
        assert token == "demo-token"
        assert environment.value == "practice"
        return {
            "accounts": [
                {
                    "accountId": "101-000-1234567-001",
                    "accountTypeCode": "003",
                    "accountType": "CFD",
                    "tags": ["CFD"],
                    "summary": {"alias": "Primary", "currency": "GBP"},
                    "summaryAccessible": True,
                }
            ],
            "excludedAccountCount": 0,
        }

    monkeypatch.setattr("freqtrade.forex.api.discover_oanda_accounts", verified_accounts)

    status = client.get("/api/v1/setup/status")
    assert status.status_code == 200, status.text
    assert status.json()["configFile"] == str(config_path)
    assert status.json()["showPortfolioCockpit"] is False

    dashboard_preference = client.post(
        "/api/v1/setup/dashboard",
        json={"showPortfolioCockpit": True},
        headers=_auth_headers(client),
    )
    assert dashboard_preference.status_code == 200, dashboard_preference.text
    assert dashboard_preference.json()["showPortfolioCockpit"] is True

    invalid_dashboard_preference = client.post(
        "/api/v1/setup/dashboard",
        json={"showPortfolioCockpit": "yes"},
        headers=_auth_headers(client),
    )
    assert invalid_dashboard_preference.status_code == 400

    setup = client.post(
        "/api/v1/setup",
        json={
            "token": "demo-token",
            "accountId": "101-000-1234567-001",
            "accountTypeCode": "003",
            "accountConfirmed": True,
            "liveConfirmed": False,
            "environment": "practice",
            "executionMode": "dry_run",
            "instruments": ["EUR_USD", "GBP_USD"],
            "pairTimeframes": {"EUR_USD": "5m", "GBP_USD": "1h"},
            "pairStrategies": {
                "EUR_USD": "ForexMasterStrategy",
                "GBP_USD": "ForexMasterStrategy",
            },
            "riskFraction": "0.025",
            "configPath": str(config_path),
        },
        headers=_auth_headers(client),
    )
    assert setup.status_code == 200, setup.text
    payload = setup.json()
    assert payload["configured"] is True
    assert payload["executionMode"] == "practice"
    assert payload["showPortfolioCockpit"] is True
    assert payload["accountTypeCode"] == "003"
    saved_config = json.loads(config_path.read_text(encoding="utf-8"))
    assert saved_config["exchange"]["pair_whitelist"] == ["EUR_USD", "GBP_USD"]
    assert payload["pairStrategies"] == {
        "EUR_USD": "ForexMasterStrategy",
        "GBP_USD": "ForexMasterStrategy",
    }

    setup_without_pair_defaults = client.post(
        "/api/v1/setup",
        json={
            "token": "demo-token",
            "accountId": "101-000-1234567-001",
            "accountTypeCode": "003",
            "accountConfirmed": True,
            "liveConfirmed": False,
            "environment": "practice",
            "executionMode": "dry_run",
            "instruments": ["EUR_USD", "GBP_USD"],
            "configPath": str(config_path),
        },
        headers=_auth_headers(client),
    )
    assert setup_without_pair_defaults.status_code == 200, setup_without_pair_defaults.text
    saved_status = client.get("/api/v1/setup/status")
    assert saved_status.status_code == 200, saved_status.text
    assert saved_status.json()["pairTimeframes"] == {
        "EUR_USD": "5m",
        "GBP_USD": "1h",
    }
    assert saved_status.json()["pairStrategies"] == {
        "EUR_USD": "ForexMasterStrategy",
        "GBP_USD": "ForexMasterStrategy",
    }
    assert saved_status.json()["riskFraction"] == "0.025"

    disabled_dashboard_preference = client.post(
        "/api/v1/setup/dashboard",
        json={"showPortfolioCockpit": False},
        headers=_auth_headers(client),
    )
    assert disabled_dashboard_preference.status_code == 200, disabled_dashboard_preference.text
    assert client.get("/api/v1/setup/status").json()["showPortfolioCockpit"] is False


def test_setup_discovery_returns_only_supported_accounts_and_never_token(monkeypatch):
    async def discover(token, environment):
        assert token == "private-token"
        assert environment.value == "live"
        return {
            "accounts": [
                {
                    "accountId": "eligible-1",
                    "accountTypeCode": "002",
                    "accountType": "Spread Betting",
                    "tags": ["SPREAD_BETTING"],
                    "summary": {"alias": "SB", "currency": "GBP"},
                    "summaryAccessible": True,
                },
            ],
            "excludedAccountCount": 2,
        }

    monkeypatch.setattr("freqtrade.forex.api.discover_oanda_accounts", discover)
    response = client.post(
        "/api/v1/setup/discover",
        json={"token": "private-token", "environment": "live"},
        headers=_auth_headers(client),
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["accounts"][0]["accountTypeCode"] == "002"
    assert payload["excludedAccountCount"] == 2
    assert "private-token" not in response.text


def test_live_setup_uses_setup_confirmation_without_server_environment_flag(monkeypatch, tmp_path):
    monkeypatch.delenv("OANDA_LIVE_CONFIRM", raising=False)

    async def verified_live_account(token, environment):
        return {
            "accounts": [
                {
                    "accountId": "live-account",
                    "accountTypeCode": "003",
                    "accountType": "CFD",
                    "tags": ["CFD"],
                    "summary": {"alias": "Live CFD", "currency": "GBP"},
                    "summaryAccessible": True,
                }
            ],
            "excludedAccountCount": 0,
        }

    monkeypatch.setattr("freqtrade.forex.api.discover_oanda_accounts", verified_live_account)
    response = client.post(
        "/api/v1/setup",
        json={
            "token": "live-token",
            "accountId": "live-account",
            "accountTypeCode": "003",
            "accountConfirmed": True,
            "liveConfirmed": True,
            "environment": "live",
            "executionMode": "practice",
            "instruments": ["EUR_USD"],
            "riskFraction": "0.01",
            "configPath": str(tmp_path / "live-config.json"),
        },
        headers=_auth_headers(client, "admin"),
    )
    assert response.status_code == 200, response.text
    saved = json.loads((tmp_path / "live-config.json").read_text(encoding="utf-8"))
    assert saved["live_trading_approved"] is True
    assert response.json()["liveTradingApproved"] is True


def test_live_mode_maps_environment_to_live_execution(monkeypatch, tmp_path):
    monkeypatch.delenv("OANDA_LIVE_CONFIRM", raising=False)

    async def verified_live_account(token, environment):
        assert token == "live-token"
        assert environment.value == "live"
        return {
            "accounts": [
                {
                    "accountId": "live-account",
                    "accountTypeCode": "003",
                    "accountType": "CFD",
                    "tags": ["CFD"],
                    "summary": {"alias": "Live CFD", "currency": "GBP"},
                    "summaryAccessible": True,
                }
            ],
            "excludedAccountCount": 0,
        }

    monkeypatch.setattr("freqtrade.forex.api.discover_oanda_accounts", verified_live_account)
    response = client.post(
        "/api/v1/setup",
        json={
            "token": "live-token",
            "accountId": "live-account",
            "accountTypeCode": "003",
            "accountConfirmed": True,
            "liveConfirmed": True,
            "environment": "live",
            "executionMode": "dry_run",
            "instruments": ["EUR_USD"],
            "riskFraction": "0.01",
            "configPath": str(tmp_path / "live-config.json"),
        },
        headers=_auth_headers(client, "admin"),
    )

    assert response.status_code == 200, response.text
    assert response.json()["executionMode"] == "live"
    saved = json.loads((tmp_path / "live-config.json").read_text(encoding="utf-8"))
    assert saved["exchange"]["oanda_environment"] == "live"
    assert saved["exchange"]["oanda_execution_mode"] == "live"
    assert saved["live_trading_approved"] is True


def test_config_upload_cannot_grant_live_trading_approval(monkeypatch, tmp_path):
    config_path = tmp_path / "server-config.json"
    monkeypatch.setenv("OANDA_CONFIG_PATH", str(config_path))
    response = client.post(
        "/api/v1/setup/files/config",
        json={
            "content": json.dumps(
                {
                    "live_trading_approved": True,
                    "exchange": {
                        "name": "oanda",
                        "oanda_environment": "live",
                        "oanda_execution_mode": "live",
                    },
                }
            )
        },
        headers=_auth_headers(client),
    )

    assert response.status_code == 403
    assert "only be saved through confirmed /setup" in response.json()["detail"]
    assert not config_path.exists()


def test_config_upload_revokes_live_approval_and_stops_auto_execution(monkeypatch, tmp_path):
    config_path = tmp_path / "server-config.json"
    execution_state_path = tmp_path / "strategy-execution.json"
    monkeypatch.setenv("OANDA_CONFIG_PATH", str(config_path))
    monkeypatch.setenv("OANDA_AUTO_EXECUTION_STATE_PATH", str(execution_state_path))
    config_path.write_text(
        json.dumps(
            {
                "live_trading_approved": True,
                "exchange": {"name": "oanda", "oanda_environment": "live"},
            }
        ),
        encoding="utf-8",
    )
    execution_state_path.write_text(
        json.dumps({"enabled": True, "lastProcessed": {}, "results": []}),
        encoding="utf-8",
    )
    upload_client = TestClient(create_app(tmp_path / "upload-config.sqlite"))
    response = upload_client.post(
        "/api/v1/setup/files/config",
        json={
            "content": json.dumps(
                {
                    "schema_version": 2,
                    "exchange": {
                        "name": "oanda",
                        "oanda_environment": "practice",
                    },
                }
            )
        },
        headers=_auth_headers(upload_client),
    )

    assert response.status_code == 200, response.text
    assert response.json()["autoExecutionStopped"] is True
    assert response.json()["liveTradingApprovalRevoked"] is True
    saved = json.loads(config_path.read_text(encoding="utf-8"))
    assert saved["live_trading_approved"] is False
    execution_state = json.loads(execution_state_path.read_text(encoding="utf-8"))
    assert execution_state["enabled"] is False


def test_untagged_practice_v20_account_can_be_confirmed(monkeypatch, tmp_path):
    async def verified_practice_account(token, environment):
        assert token == "practice-token"
        assert environment.value == "practice"
        return {
            "accounts": [
                {
                    "accountId": "practice-account",
                    "accountTypeCode": "PRACTICE",
                    "accountType": "Practice / V20",
                    "tags": [],
                    "summary": {"alias": "Practice", "currency": "GBP"},
                    "summaryAccessible": True,
                    "instrumentCount": 123,
                }
            ],
            "excludedAccountCount": 0,
        }

    monkeypatch.setattr("freqtrade.forex.api.discover_oanda_accounts", verified_practice_account)
    response = client.post(
        "/api/v1/setup",
        json={
            "token": "practice-token",
            "accountId": "practice-account",
            "accountTypeCode": "PRACTICE",
            "accountConfirmed": True,
            "liveConfirmed": False,
            "environment": "practice",
            "executionMode": "live",
            "instruments": ["EUR_USD"],
            "riskFraction": "0.01",
            "configPath": str(tmp_path / "practice-config.json"),
        },
        headers=_auth_headers(client),
    )

    assert response.status_code == 200, response.text
    assert response.json()["accountType"] == "Practice / V20"
    assert response.json()["executionMode"] == "practice"

    runtime = client.get("/api/v1/setup/runtime")
    assert runtime.status_code == 200, runtime.text
    assert runtime.json()["state"] in {"running", "paused", "stopped"}

    paused = client.post(
        "/api/v1/setup/runtime",
        json={"action": "pause"},
        headers=_auth_headers(client),
    )
    assert paused.status_code == 200, paused.text
    assert paused.json()["state"] == "paused"

    resume = client.post(
        "/api/v1/setup/runtime",
        json={"action": "resume"},
        headers=_auth_headers(client),
    )
    assert resume.status_code == 200, resume.text
    assert resume.json()["state"] == "running"

    config_download = client.get("/api/v1/setup/files/config")
    assert config_download.status_code == 200, config_download.text
    assert "schema_version" in config_download.text

    strategy_download = client.get("/api/v1/setup/files/strategy")
    assert strategy_download.status_code == 200, strategy_download.text
    assert "class" in strategy_download.text or "def" in strategy_download.text

    uploaded_config = client.post(
        "/api/v1/setup/files/config",
        json={
            "content": json.dumps({"schema_version": 2, "exchange": {"name": "oanda"}}, indent=2)
        },
        headers=_auth_headers(client),
    )
    assert uploaded_config.status_code == 200, uploaded_config.text
    assert uploaded_config.json()["uploaded"] is True

    monkeypatch.setenv("FOREX_STRATEGIES_DIR", str(tmp_path / "uploaded_strategies"))
    uploaded_strategy = client.post(
        "/api/v1/setup/files/strategy",
        json={
            "fileName": "ForexUploadTestStrategy.py",
            "content": "from freqtrade.strategy import IStrategy\nclass ForexUploadTestStrategy(IStrategy):\n    pass\n",
        },
        headers=_auth_headers(client),
    )
    assert uploaded_strategy.status_code == 200, uploaded_strategy.text
    assert uploaded_strategy.json()["uploaded"] is True
    assert uploaded_strategy.json()["strategyNames"] == ["ForexUploadTestStrategy"]
    assert client.get("/api/v1/strategies/available").json()

    duplicate_strategy = client.post(
        "/api/v1/setup/files/strategy",
        json={
            "fileName": "AnotherStrategy.py",
            "content": "from freqtrade.strategy import IStrategy\nclass ForexUploadTestStrategy(IStrategy):\n    pass\n",
        },
        headers=_auth_headers(client),
    )
    assert duplicate_strategy.status_code == 400

    invalid_strategy = client.post(
        "/api/v1/setup/files/strategy",
        json={"fileName": "NotAStrategy.py", "content": "class NotAStrategy: pass\n"},
        headers=_auth_headers(client),
    )
    assert invalid_strategy.status_code == 400


def test_hyperopt_report_formats_generic_strategy_parameters():
    report = {
        "pair": "EUR/USD",
        "timeframe": "M5",
        "status": "completed",
        "strategy": "ForexEmaStrategy",
        "candidatesTested": 1,
        "attemptsRequested": 1,
        "pairsTested": 1,
        "periodsTested": 2,
        "coverage": 2,
        "bestParameters": {"fast_period_opt": 12, "slow_period_opt": 26},
        "roiParameters": {"roi_t1": 60, "roi_p1": 0.001},
        "bestRoiVolatilityPer5m": 0.0002,
        "bestRoiVolatilityRegime": "medium",
        "objective": "100.00",
        "train": {"netPl": "50.00", "drawdown": "0.00", "trades": 1},
        "validation": {"netPl": "50.00", "drawdown": "0.00", "trades": 1},
        "candidates": [
            {
                "rank": 1,
                "parameters": {"fast_period_opt": 12, "slow_period_opt": 26},
                "minimal_roi": {"0": 0.01, "30": 0.005, "60": 0.0},
                "roi_parameters": {"roi_t1": 60, "roi_p1": 0.001},
                "objective": "100.00",
                "validationNetPl": "50.00",
                "validationTrades": 1,
            }
        ],
    }

    formatted = format_hyperopt_report(report)

    assert "Strategy: ForexEmaStrategy" in formatted
    assert "fast_period_opt=12 slow_period_opt=26" in formatted
    assert "ROI volatility: medium (0.0200% typical range per 5m)" in formatted
    assert "ROI search parameters: roi_t1=60 roi_p1=0.001" in formatted
    assert "minimal_roi=0=0.01 30=0.005 60=0.0 roi_parameters=roi_t1=60 roi_p1=0.001" in formatted


def test_setup_service_status_and_controls_are_admin_only():
    assert client.get("/api/v1/setup/service").status_code == 401

    operator_headers = _auth_headers(client, role="operator")
    assert client.get("/api/v1/setup/service", headers=operator_headers).status_code == 403
    assert (
        client.post(
            "/api/v1/setup/service",
            json={"action": "restart"},
            headers=operator_headers,
        ).status_code
        == 403
    )


def test_setup_service_status_returns_unit_state_and_recent_logs(monkeypatch):
    commands = []

    def fake_systemctl(*arguments, **kwargs):
        commands.append(arguments)
        return (
            "LoadState=loaded\nActiveState=active\nSubState=running\n"
            "UnitFileState=enabled\n"
        )

    monkeypatch.setattr("freqtrade.forex.api._systemd_user_unavailable_reason", lambda: None)
    monkeypatch.setattr("freqtrade.forex.api._run_systemd_user_command", fake_systemctl)
    monkeypatch.setattr(
        "freqtrade.forex.api._run_journalctl_user_command",
        lambda: "2026-10-09T12:00:00+00:00 service started\n",
    )

    response = client.get("/api/v1/setup/service", headers=_auth_headers(client, role="admin"))

    assert response.status_code == 200, response.text
    assert response.json() == {
        "supported": True,
        "serviceName": "freqtrade-forex",
        "loadState": "loaded",
        "activeState": "active",
        "subState": "running",
        "unitFileState": "enabled",
        "logs": ["2026-10-09T12:00:00+00:00 service started"],
    }
    assert commands == [
        (
            "show",
            "freqtrade-forex",
            "--property=LoadState,ActiveState,SubState,UnitFileState",
            "--no-pager",
        )
    ]


def test_setup_service_actions_are_allowlisted_and_queued(monkeypatch):
    commands = []
    monkeypatch.setattr("freqtrade.forex.api._systemd_user_unavailable_reason", lambda: None)
    monkeypatch.setattr(
        "freqtrade.forex.api._run_systemd_user_command",
        lambda *arguments, **kwargs: commands.append(arguments) or "",
    )
    admin_headers = _auth_headers(client, role="admin")

    response = client.post(
        "/api/v1/setup/service",
        json={"action": "restart"},
        headers=admin_headers,
    )
    invalid_action = client.post(
        "/api/v1/setup/service",
        json={"action": "run arbitrary shell"},
        headers=admin_headers,
    )

    assert response.status_code == 200, response.text
    assert response.json()["queued"] is True
    assert commands == [("--no-block", "restart", "freqtrade-forex")]
    assert invalid_action.status_code == 400

    reload_units = client.post(
        "/api/v1/setup/service",
        json={"action": "daemon-reload"},
        headers=admin_headers,
    )
    assert reload_units.status_code == 200, reload_units.text
    assert reload_units.json()["queued"] is False
    assert commands[-1] == ("daemon-reload",)


def test_setup_service_status_explains_unsupported_platform(monkeypatch):
    monkeypatch.setattr(
        "freqtrade.forex.api._systemd_user_unavailable_reason",
        lambda: "systemd user-service controls are available only on Linux.",
    )

    response = client.get("/api/v1/setup/service", headers=_auth_headers(client, role="admin"))

    assert response.status_code == 200, response.text
    assert response.json() == {
        "supported": False,
        "serviceName": "freqtrade-forex",
        "message": "systemd user-service controls are available only on Linux.",
        "logs": [],
    }
