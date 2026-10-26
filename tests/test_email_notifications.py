import json
import os

import pytest
from fastapi.testclient import TestClient

from freqtrade.forex import api as forex_api
from freqtrade.forex.email_notifications import (
    EMAIL_EVENT_TYPES,
    EmailNotificationError,
    default_email_notification_settings,
    load_email_notification_settings,
    save_email_notification_settings,
    send_resend_email,
    validate_email_notification_settings,
)


def test_email_settings_are_validated_and_secret_is_persisted(tmp_path):
    path = tmp_path / "email-notifications.json"
    settings = default_email_notification_settings()
    submitted = {
        "enabled": True,
        "recipientEmail": "trader@example.com",
        "fromEmail": "alerts@example.com",
        "apiKey": "re_test_secret",
        "events": {event: event == "auto_trade_failed" for event in EMAIL_EVENT_TYPES},
    }

    validated = validate_email_notification_settings(submitted, settings)
    save_email_notification_settings(path, validated)

    assert load_email_notification_settings(path) == validated
    if os.name != "nt":
        assert path.stat().st_mode & 0o777 == 0o600


def test_email_notifications_reject_enabled_config_without_key_or_events():
    settings = default_email_notification_settings()
    payload = {
        "enabled": True,
        "recipientEmail": "trader@example.com",
        "fromEmail": "alerts@example.com",
        "events": {event: False for event in EMAIL_EVENT_TYPES},
    }

    with pytest.raises(EmailNotificationError, match="API key"):
        validate_email_notification_settings(payload, settings)

    payload["apiKey"] = "re_test_secret"
    with pytest.raises(EmailNotificationError, match="Select at least one event"):
        validate_email_notification_settings(payload, settings)


def test_send_resend_email_posts_to_resend_api(monkeypatch):
    captured = {}

    class FakeResponse:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self):
            return b'{"id":"email_test_123"}'

    def fake_urlopen(request, timeout):
        captured["url"] = request.full_url
        captured["authorization"] = request.get_header("Authorization")
        captured["payload"] = json.loads(request.data)
        captured["timeout"] = timeout
        return FakeResponse()

    monkeypatch.setattr("freqtrade.forex.email_notifications.urlopen", fake_urlopen)

    email_id = send_resend_email(
        "re_test_secret",
        "alerts@example.com",
        "trader@example.com",
        "Test",
        "<p>Hello</p>",
    )

    assert email_id == "email_test_123"
    assert captured == {
        "url": "https://api.resend.com/emails",
        "authorization": "Bearer re_test_secret",
        "payload": {
            "from": "alerts@example.com",
            "to": ["trader@example.com"],
            "subject": "Test",
            "html": "<p>Hello</p>",
        },
        "timeout": 15,
    }


def test_email_notification_api_saves_secret_without_returning_it(monkeypatch, tmp_path):
    monkeypatch.setenv(
        "FOREX_API_USERS_JSON",
        json.dumps(
            {"admin": {"password": "test-admin-password", "role": "admin"}}
        ),
    )
    monkeypatch.setattr(forex_api, "send_resend_email", lambda *_args: "email_test_456")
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
    api_key = "re_only_stored_on_server"
    saved = client.post(
        "/api/v1/notifications/email",
        headers=headers,
        json={
            "enabled": True,
            "recipientEmail": "trader@example.com",
            "fromEmail": "alerts@example.com",
            "apiKey": api_key,
            "events": {event: event == "auto_hyperopt_started" for event in EMAIL_EVENT_TYPES},
        },
    )

    assert saved.status_code == 200
    assert saved.json()["apiKeyConfigured"] is True
    assert api_key not in saved.text

    tested = client.post(
        "/api/v1/notifications/email/test",
        headers=headers,
        json={
            "recipientEmail": "trader@example.com",
            "fromEmail": "alerts@example.com",
            "apiKey": "",
        },
    )

    assert tested.status_code == 200
    assert tested.json() == {"sent": True, "emailId": "email_test_456"}
    assert api_key not in client.get("/api/v1/notifications/email", headers=headers).text
