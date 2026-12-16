import json
import os
import smtplib
import ssl
import threading
from email.message import EmailMessage

import pytest
from fastapi.testclient import TestClient

from freqtrade.forex import api as forex_api
from freqtrade.forex.email_notifications import (
    EMAIL_EVENT_TYPES,
    GMAIL_SMTP_HOST,
    GMAIL_SMTP_PORT,
    EmailNotificationError,
    build_email_notification_html,
    build_email_notification_subject,
    build_email_notification_text,
    default_email_notification_settings,
    is_duplicate_email_notification,
    load_email_notification_settings,
    notification_fingerprint,
    save_email_notification_settings,
    send_gmail_email,
    validate_email_notification_settings,
)
from freqtrade.forex.models import OandaOrderResult


def test_email_settings_are_validated_and_app_password_is_persisted(tmp_path):
    path = tmp_path / "email-notifications.json"
    settings = default_email_notification_settings()
    submitted = {
        "enabled": True,
        "recipientEmail": "trader@example.com",
        "smtpUsername": "bot@gmail.com",
        "appPassword": "abcd efgh ijkl mnop",
        "events": {event: event == "auto_trade_failed" for event in EMAIL_EVENT_TYPES},
    }

    validated = validate_email_notification_settings(submitted, settings)
    save_email_notification_settings(path, validated)

    assert validated["smtpAppPassword"] == "abcdefghijklmnop"
    assert load_email_notification_settings(path) == validated
    if os.name != "nt":
        assert path.stat().st_mode & 0o777 == 0o600


def test_risk_filter_rejection_email_is_enabled_by_default(tmp_path):
    settings = default_email_notification_settings()
    assert "supertrend_filter_rejected" not in settings["events"]
    assert settings["events"]["risk_filter_rejected"] is True
    assert settings["events"]["trailing_direction_changed"] is False
    assert settings["events"]["global_stop_loss_extended"] is False

    path = tmp_path / "email-notifications.json"
    path.write_text(
        json.dumps({
            "enabled": True,
            "recipientEmail": "trader@example.com",
            "smtpUsername": "bot@gmail.com",
            "smtpAppPassword": "abcdefghijklmnop",
            "events": {"auto_trade_failed": True},
        }),
        encoding="utf-8",
    )

    loaded = load_email_notification_settings(path)

    assert "supertrend_filter_rejected" not in loaded["events"]
    assert loaded["events"]["risk_filter_rejected"] is True
    assert loaded["events"]["global_stop_loss_extended"] is False


def test_filled_order_result_includes_opened_trade_id():
    result = OandaOrderResult.from_payload(
        {
            "lastTransactionID": "11",
            "orderCreateTransaction": {"id": "10", "units": "1000"},
            "orderFillTransaction": {
                "price": "1.10012",
                "units": "1000",
                "tradeOpened": {"tradeID": "trade-10"},
            },
        }
    )

    assert result.trade_id == "trade-10"


def test_email_notifications_require_app_password_and_an_event():
    settings = default_email_notification_settings()
    payload = {
        "enabled": True,
        "recipientEmail": "trader@example.com",
        "smtpUsername": "bot@gmail.com",
        "events": {event: False for event in EMAIL_EVENT_TYPES},
    }

    with pytest.raises(EmailNotificationError, match="App Password"):
        validate_email_notification_settings(payload, settings)

    payload["appPassword"] = "abcdefghijklmnop"
    with pytest.raises(EmailNotificationError, match="Select at least one event"):
        validate_email_notification_settings(payload, settings)


def test_email_settings_can_remove_saved_app_password():
    settings = default_email_notification_settings()
    settings.update(
        {
            "recipientEmail": "trader@example.com",
            "smtpUsername": "bot@gmail.com",
            "smtpAppPassword": "abcdefghijklmnop",
        }
    )
    payload = {
        "enabled": False,
        "recipientEmail": "trader@example.com",
        "smtpUsername": "bot@gmail.com",
        "appPassword": "",
        "clearAppPassword": True,
        "events": {event: False for event in EMAIL_EVENT_TYPES},
    }

    updated = validate_email_notification_settings(payload, settings)

    assert updated["smtpAppPassword"] == ""


def test_legacy_provider_credentials_are_removed_and_notifications_disabled(tmp_path):
    path = tmp_path / "email-notifications.json"
    legacy_secret = "legacy-provider-secret"
    path.write_text(
        json.dumps(
            {
                "enabled": True,
                "recipientEmail": "trader@example.com",
                "fromEmail": "alerts@example.com",
                "apiKey": legacy_secret,
                "events": {"auto_trade_failed": True},
            }
        ),
        encoding="utf-8",
    )

    settings = load_email_notification_settings(path)
    migrated_file = json.loads(path.read_text(encoding="utf-8"))

    assert settings["enabled"] is False
    assert settings["recipientEmail"] == "trader@example.com"
    assert settings["events"]["auto_trade_failed"] is True
    assert "apiKey" not in migrated_file
    assert "fromEmail" not in migrated_file
    assert legacy_secret not in path.read_text(encoding="utf-8")


def test_send_gmail_email_uses_tls_and_gmail_smtp(monkeypatch):
    captured = {}
    tls_context = object()

    class FakeSMTP:
        def __init__(self, host, port, timeout):
            captured.update(host=host, port=port, timeout=timeout)

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def ehlo(self):
            captured["ehlo"] = captured.get("ehlo", 0) + 1

        def starttls(self, *, context):
            captured["tls_context"] = context

        def login(self, username, app_password):
            captured["login"] = (username, app_password)

        def send_message(self, message):
            captured["message"] = message
            return {}

    monkeypatch.setattr("freqtrade.forex.email_notifications.smtplib.SMTP", FakeSMTP)
    monkeypatch.setattr(
        "freqtrade.forex.email_notifications.ssl.create_default_context",
        lambda: tls_context,
    )

    result = send_gmail_email(
        "bot@gmail.com",
        "abcdefghijklmnop",
        "trader@example.com",
        "Test",
        "<p>Hello</p>",
        "Hello in plain text",
    )

    assert result is None
    assert captured["host"] == GMAIL_SMTP_HOST
    assert captured["port"] == GMAIL_SMTP_PORT
    assert captured["timeout"] == 15
    assert captured["ehlo"] == 2
    assert captured["tls_context"] is tls_context
    assert captured["login"] == ("bot@gmail.com", "abcdefghijklmnop")
    assert isinstance(captured["message"], EmailMessage)
    assert captured["message"]["From"] == "bot@gmail.com"
    assert captured["message"]["To"] == "trader@example.com"
    assert captured["message"]["Subject"] == "Test"
    text_part = next(
        part
        for part in captured["message"].walk()
        if part.get_content_type() == "text/plain"
    )
    assert text_part.get_content() == "Hello in plain text\n"
    html_part = next(
        part
        for part in captured["message"].walk()
        if part.get_content_type() == "text/html"
    )
    assert html_part.get_content() == "<p>Hello</p>\n"


def test_gmail_authentication_error_does_not_expose_app_password(monkeypatch):
    class FailingSMTP:
        def __init__(self, *_args, **_kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def ehlo(self):
            pass

        def starttls(self, **_kwargs):
            pass

        def login(self, *_args):
            raise smtplib.SMTPAuthenticationError(535, b"Authentication failed")

    monkeypatch.setattr("freqtrade.forex.email_notifications.smtplib.SMTP", FailingSMTP)
    monkeypatch.setattr(
        "freqtrade.forex.email_notifications.ssl.create_default_context",
        ssl.create_default_context,
    )

    with pytest.raises(EmailNotificationError, match="Gmail SMTP authentication failed") as error:
        send_gmail_email(
            "bot@gmail.com",
            "abcdefghijklmnop",
            "trader@example.com",
            "Test",
            "<p>Hello</p>",
        )
    assert "abcdefghijklmnop" not in str(error.value)


def test_duplicate_email_notification_is_suppressed_by_stable_fingerprint():
    sent_at = {}
    details = {
        "Pair": "SUGAR/USD",
        "Side": "—",
        "Status": "blocked",
        "Reason": "SUGAR/USD is not currently tradeable",
        "Time": "2026-10-29T19:39:18+00:00",
    }
    fingerprint = notification_fingerprint(
        "auto_trade_failed",
        "Automatic trade was not completed",
        details,
    )

    assert not is_duplicate_email_notification(sent_at, fingerprint, 1000.0, 1800)
    details["Time"] = "2026-10-29T19:40:00+00:00"
    repeated_fingerprint = notification_fingerprint(
        "auto_trade_failed",
        "Automatic trade was not completed",
        details,
    )
    assert repeated_fingerprint == fingerprint
    assert is_duplicate_email_notification(sent_at, repeated_fingerprint, 1200.0, 1800)
    assert not is_duplicate_email_notification(sent_at, repeated_fingerprint, 3000.0, 1800)


def test_email_html_is_structured_escaped_and_status_styled():
    html_message = build_email_notification_html(
        "Automatic trade was not completed",
        {
            "Pair": "SUGAR/USD",
            "Reason": "Trade blocked <script>alert(1)</script>",
        },
        event_type="auto_trade_failed",
    )

    assert "ACTION REQUIRED" in html_message
    assert "#b91c1c" in html_message
    assert "SUGAR/USD" in html_message
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html_message
    assert "FX Control" in html_message


def test_email_rejection_emphasizes_reason_in_html_text_and_subject():
    details = {
        "Pair": "EUR/USD",
        "Reason": "Projected risk exceeds the account-wide limit.",
        "Projected risk": "120.00",
    }

    html_message = build_email_notification_html(
        "High-risk order rejected",
        details,
        event_type="risk_filter_rejected",
    )
    text_message = build_email_notification_text(
        "High-risk order rejected",
        details,
        event_type="risk_filter_rejected",
    )
    subject = build_email_notification_subject(
        "High-risk order rejected",
        details,
        event_type="risk_filter_rejected",
    )

    assert "ORDER REJECTED" in html_message
    assert "WHY THIS WAS REJECTED" in html_message
    assert "Projected risk exceeds the account-wide limit." in html_message
    assert "Projected risk exceeds the account-wide limit." in text_message
    assert "&#9940;" not in text_message
    assert subject.startswith("⛔ FX Control · ORDER REJECTED")


def test_positive_email_is_visually_distinct_from_rejection():
    positive = build_email_notification_html(
        "Automatic trade opened",
        {"Pair": "EUR/USD"},
        event_type="auto_trade_opened",
    )
    negative = build_email_notification_html(
        "Automatic trade was not completed",
        {"Reason": "Broker did not confirm a fill."},
        event_type="auto_trade_failed",
    )

    assert "TRADE OPENED" in positive
    assert "#047857" in positive
    assert "ACTION REQUIRED" in negative
    assert "#b91c1c" in negative


def test_closed_trade_email_uses_realized_profit_loss_for_outcome():
    loss = build_email_notification_html(
        "Automatic trade closed",
        {"Realized P/L": "-5.00", "Close reason": "Stop loss"},
        event_type="auto_trade_closed",
    )
    profit = build_email_notification_html(
        "Automatic trade closed",
        {"Realized P/L": "5.00", "Close reason": "Take profit"},
        event_type="auto_trade_closed",
    )

    assert "TRADE CLOSED AT A LOSS" in loss
    assert "CLOSE REASON" in loss
    assert "#b91c1c" in loss
    assert "PROFITABLE TRADE CLOSED" in profit
    assert "#047857" in profit


def test_email_notification_api_saves_app_password_without_returning_it(monkeypatch, tmp_path):
    monkeypatch.setenv(
        "FOREX_API_USERS_JSON",
        json.dumps(
            {"admin": {"password": "test-admin-password", "role": "admin"}}
        ),
    )
    monkeypatch.setattr(forex_api, "send_gmail_email", lambda *_args: None)
    client = TestClient(forex_api.create_app(tmp_path / "paper.sqlite"))
    login = client.post(
        "/api/v1/auth/login",
        json={"username": "admin", "password": "test-admin-password"},
    )
    assert login.status_code == 200
    session = login.json()
    headers = {
        "X-Session-Token": session["sessionToken"],
        "X-User-Role": "admin",
        "X-CSRF-Token": session["csrfToken"],
    }
    assert client.get("/api/v1/notifications/email").status_code == 401
    app_password = "abcdefghijklmnop"
    saved = client.post(
        "/api/v1/notifications/email",
        headers=headers,
        json={
            "enabled": True,
            "recipientEmail": "trader@example.com",
            "smtpUsername": "bot@gmail.com",
            "appPassword": app_password,
            "events": {event: event == "auto_hyperopt_started" for event in EMAIL_EVENT_TYPES},
        },
    )

    assert saved.status_code == 200
    assert saved.json()["appPasswordConfigured"] is True
    assert saved.json()["smtpHost"] == GMAIL_SMTP_HOST
    assert saved.json()["smtpPort"] == GMAIL_SMTP_PORT
    assert app_password not in saved.text

    tested = client.post(
        "/api/v1/notifications/email/test",
        headers=headers,
        json={
            "recipientEmail": "trader@example.com",
            "smtpUsername": "bot@gmail.com",
            "appPassword": "",
        },
    )

    assert tested.status_code == 200
    assert tested.json() == {
        "sent": True,
        "message": "Test email sent using Gmail SMTP",
    }
    assert app_password not in client.get(
        "/api/v1/notifications/email", headers=headers
    ).text


@pytest.mark.parametrize(
    ("trade_id", "client_order_id", "tag", "event_type", "title"),
    [
        (
            "manual-trade-1",
            "manual-ui-order-1",
            "manual",
            "manual_trade_closed",
            "Manual trade closed",
        ),
        (
            "auto-trade-1",
            "auto-order-1",
            "auto",
            "auto_trade_closed",
            "Automatic trade closed",
        ),
    ],
)
def test_broker_closed_trade_sends_one_close_notification(
    monkeypatch, tmp_path, trade_id, client_order_id, tag, event_type, title
):
    settings_path = tmp_path / "email-notifications.json"
    settings = default_email_notification_settings()
    settings.update(
        validate_email_notification_settings(
            {
                "enabled": True,
                "recipientEmail": "trader@example.com",
                "smtpUsername": "bot@gmail.com",
                "appPassword": "abcdefghijklmnop",
                "events": {
                    event: event == event_type for event in EMAIL_EVENT_TYPES
                },
            },
            settings,
        )
    )
    save_email_notification_settings(settings_path, settings)
    monkeypatch.setenv("EMAIL_NOTIFICATION_SETTINGS_PATH", str(settings_path))
    monkeypatch.setenv("OANDA_TOKEN", "test-token")
    monkeypatch.setenv("OANDA_ACCOUNT_ID", "test-account")
    monkeypatch.setenv("OANDA_ENVIRONMENT", "practice")
    monkeypatch.setenv("OANDA_EXECUTION_MODE", "practice")
    monkeypatch.setattr(
        forex_api, "EMAIL_TRADE_CLOSE_MONITOR_INTERVAL_SECONDS", 0.01
    )

    notifications = []
    notification_sent = threading.Event()
    reconciliation_finished = threading.Event()

    def fake_send_email(*args):
        notifications.append(args)
        notification_sent.set()

    class FakeClient:
        poll_count = 0

        def __init__(self, *_args, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def get_open_trades(self):
            type(self).poll_count += 1
            if type(self).poll_count >= 4:
                reconciliation_finished.set()
            if type(self).poll_count <= 2:
                return [
                    {
                        "id": trade_id,
                        "instrument": "EUR_USD",
                        "tradeClientExtensions": {
                            "id": client_order_id,
                            "tag": tag,
                        },
                    }
                ]
            return []

        async def get_prices(self, instruments):
            return []

        async def get_closed_trades(self, *, count):
            assert count == 500
            if type(self).poll_count >= 2:
                return [
                    {
                        "id": trade_id,
                        "instrument": "EUR_USD",
                        "tradeClientExtensions": {
                            "id": client_order_id,
                            "tag": tag,
                        },
                        "averageClosePrice": "1.0950",
                        "realizedPL": "-5.00",
                        "closeTime": "2026-01-02T03:04:05Z",
                        "closingTransactionIDs": ["close-1"],
                    }
                ]
            return []

    monkeypatch.setattr(forex_api, "send_gmail_email", fake_send_email)
    monkeypatch.setattr(forex_api, "OandaClient", FakeClient)
    app = forex_api.create_app(tmp_path / "paper.sqlite")

    with TestClient(app):
        assert notification_sent.wait(timeout=2)
        assert reconciliation_finished.wait(timeout=2)

    assert len(notifications) == 1
    assert notifications[0][3] == f"🔴 FX Control · TRADE CLOSED AT A LOSS · {title}"
    assert trade_id in notifications[0][4]
    assert "Close reason:" in notifications[0][5]
    monitor_state = json.loads(
        app.state.email_trade_close_monitor_state_path.read_text(encoding="utf-8")
    )
    assert trade_id in monitor_state["notifiedTradeIds"]
    assert trade_id not in monitor_state["trackedTrades"]
