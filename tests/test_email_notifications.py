import json
import os
import smtplib
import ssl
from email.message import EmailMessage

import pytest
from fastapi.testclient import TestClient

from freqtrade.forex import api as forex_api
from freqtrade.forex.email_notifications import (
    EMAIL_EVENT_TYPES,
    GMAIL_SMTP_HOST,
    GMAIL_SMTP_PORT,
    EmailNotificationError,
    default_email_notification_settings,
    load_email_notification_settings,
    save_email_notification_settings,
    send_gmail_email,
    validate_email_notification_settings,
)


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
