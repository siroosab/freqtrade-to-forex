import json
import re
import sqlite3
import time

from fastapi.testclient import TestClient

import freqtrade.forex.api as forex_api
from freqtrade.forex.email_notifications import EMAIL_EVENT_TYPES, EmailNotificationError


AUTH_COOKIE = "fx-control-session"
INITIAL_PASSWORD = "initial-test-password"


def configure_auth(monkeypatch, tmp_path):
    settings_path = tmp_path / "email-notifications.json"
    settings_path.write_text(
        json.dumps(
            {
                "enabled": True,
                "recipientEmail": "security@example.com",
                "smtpUsername": "bot@gmail.com",
                "smtpAppPassword": "test-app-password",
                "events": {event: False for event in EMAIL_EVENT_TYPES},
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv(
        "FOREX_API_USERS_JSON",
        json.dumps({"operator": {"password": INITIAL_PASSWORD, "role": "operator"}}),
    )
    monkeypatch.setenv("EMAIL_NOTIFICATION_SETTINGS_PATH", str(settings_path))
    return settings_path


def test_cookie_session_survives_new_client_and_server_instance(monkeypatch, tmp_path):
    configure_auth(monkeypatch, tmp_path)
    ledger_path = tmp_path / "auth.sqlite"
    app = forex_api.create_app(ledger_path)
    client = TestClient(app)
    login = client.post(
        "/api/v1/auth/login",
        json={"username": "operator", "password": INITIAL_PASSWORD},
    )

    assert login.status_code == 200, login.text
    cookie = login.cookies.get(AUTH_COOKIE)
    assert cookie
    assert "sessionToken" not in login.json()
    assert client.get("/api/v1/auth/session").json()["username"] == "operator"
    assert "max-age=604800" in login.headers["set-cookie"].lower()
    assert "httponly" in login.headers["set-cookie"].lower()
    assert "samesite=lax" in login.headers["set-cookie"].lower()
    assert login.headers["cache-control"] == "no-store"

    next_page_client = TestClient(forex_api.create_app(ledger_path))
    next_page_client.cookies.set(AUTH_COOKIE, cookie)
    session = next_page_client.get("/api/v1/auth/session")
    assert session.status_code == 200, session.text
    assert session.json()["role"] == "operator"
    assert session.headers["cache-control"] == "no-store"


def test_cookie_is_secure_for_public_https_host(monkeypatch, tmp_path):
    configure_auth(monkeypatch, tmp_path)
    client = TestClient(
        forex_api.create_app(tmp_path / "auth.sqlite"),
        base_url="https://fx.example.com",
    )
    login = client.post(
        "/api/v1/auth/login",
        json={"username": "operator", "password": INITIAL_PASSWORD},
    )

    assert login.status_code == 200, login.text
    assert "secure" in login.headers["set-cookie"].lower()


def test_public_http_auth_requires_https(monkeypatch, tmp_path):
    configure_auth(monkeypatch, tmp_path)
    client = TestClient(
        forex_api.create_app(tmp_path / "auth.sqlite"),
        base_url="http://213.32.66.203:8090",
    )

    login = client.post(
        "/api/v1/auth/login",
        json={"username": "operator", "password": INITIAL_PASSWORD},
    )

    assert login.status_code == 426
    assert "HTTPS is required" in login.json()["detail"]
    assert login.headers["cache-control"] == "no-store"
    assert AUTH_COOKIE not in login.cookies


def test_login_rate_limit_blocks_repeated_bad_passwords(monkeypatch, tmp_path):
    configure_auth(monkeypatch, tmp_path)
    client = TestClient(forex_api.create_app(tmp_path / "auth.sqlite"))

    responses = [
        client.post(
            "/api/v1/auth/login",
            json={"username": "operator", "password": "wrong-password"},
        )
        for _ in range(11)
    ]

    assert all(response.status_code == 401 for response in responses[:10])
    assert responses[10].status_code == 429


def test_successful_login_resets_ip_rate_limit(monkeypatch, tmp_path):
    configure_auth(monkeypatch, tmp_path)
    client = TestClient(forex_api.create_app(tmp_path / "auth.sqlite"))
    for _ in range(9):
        response = client.post(
            "/api/v1/auth/login",
            json={"username": "operator", "password": "wrong-password"},
        )
        assert response.status_code == 401

    login = client.post(
        "/api/v1/auth/login",
        json={"username": "operator", "password": INITIAL_PASSWORD},
    )
    assert login.status_code == 200, login.text
    client.cookies.clear()

    responses = [
        client.post(
            "/api/v1/auth/login",
            json={"username": "operator", "password": "wrong-password"},
        )
        for _ in range(11)
    ]
    assert all(response.status_code == 401 for response in responses[:10])
    assert responses[10].status_code == 429


def test_seven_day_login_requires_email_code_and_smtp_failure_blocks(monkeypatch, tmp_path):
    configure_auth(monkeypatch, tmp_path)
    sent_emails = []
    monkeypatch.setattr(
        forex_api,
        "send_gmail_email",
        lambda *args: sent_emails.append(args),
    )
    ledger_path = tmp_path / "auth.sqlite"
    client = TestClient(forex_api.create_app(ledger_path))
    first_login = client.post(
        "/api/v1/auth/login",
        json={"username": "operator", "password": INITIAL_PASSWORD},
    )
    assert first_login.status_code == 200, first_login.text
    client.cookies.clear()

    with sqlite3.connect(ledger_path) as database:
        database.execute(
            "UPDATE auth_user_security SET last_login_at = ? WHERE username = ?",
            (time.time() - 8 * 24 * 60 * 60, "operator"),
        )

    challenge_response = client.post(
        "/api/v1/auth/login",
        json={"username": "operator", "password": INITIAL_PASSWORD},
    )
    assert challenge_response.status_code == 200, challenge_response.text
    challenge = challenge_response.json()
    assert challenge["verificationRequired"] is True
    assert challenge["expiresIn"] == 10 * 60
    assert challenge_response.cookies.get(AUTH_COOKIE) is None
    assert len(sent_emails) == 1
    code = re.findall(r"\b\d{8}\b", sent_emails[0][4])
    assert len(code) == 1
    assert "Date and time (London)" in sent_emails[0][4]

    verified = client.post(
        "/api/v1/auth/verify-email",
        json={"challengeId": challenge["challengeId"], "code": code[0]},
    )
    assert verified.status_code == 200, verified.text
    assert client.cookies.get(AUTH_COOKIE)

    failed_client = TestClient(forex_api.create_app(tmp_path / "smtp-failure.sqlite"))
    failed_client.post(
        "/api/v1/auth/login",
        json={"username": "operator", "password": INITIAL_PASSWORD},
    )
    with sqlite3.connect(tmp_path / "smtp-failure.sqlite") as database:
        database.execute(
            "UPDATE auth_user_security SET last_login_at = ? WHERE username = ?",
            (time.time() - 8 * 24 * 60 * 60, "operator"),
        )

    def fail_email(*_args):
        raise EmailNotificationError("SMTP unavailable")

    monkeypatch.setattr(forex_api, "send_gmail_email", fail_email)
    failed_client.cookies.clear()
    blocked = failed_client.post(
        "/api/v1/auth/login",
        json={"username": "operator", "password": INITIAL_PASSWORD},
    )
    assert blocked.status_code == 503
    assert failed_client.cookies.get(AUTH_COOKIE) is None


def test_new_ip_login_sends_london_time_warning(monkeypatch, tmp_path):
    configure_auth(monkeypatch, tmp_path)
    sent_emails = []
    monkeypatch.setattr(
        forex_api,
        "send_gmail_email",
        lambda *args: sent_emails.append(args),
    )
    app = forex_api.create_app(tmp_path / "auth.sqlite")
    first_client = TestClient(app, client=("198.51.100.11", 50001))
    second_client = TestClient(app, client=("203.0.113.19", 50002))

    first_login = first_client.post(
        "/api/v1/auth/login",
        json={"username": "operator", "password": INITIAL_PASSWORD},
    )
    second_login = second_client.post(
        "/api/v1/auth/login",
        json={"username": "operator", "password": INITIAL_PASSWORD},
    )

    assert first_login.status_code == 200
    assert second_login.status_code == 200
    assert len(sent_emails) == 1
    assert sent_emails[0][2] == "security@example.com"
    assert sent_emails[0][3] == "New FX Control sign-in"
    assert "203.0.113.19" in sent_emails[0][4]
    assert "Date and time (London)" in sent_emails[0][4]


def test_password_change_and_email_recovery_revoke_sessions(monkeypatch, tmp_path):
    configure_auth(monkeypatch, tmp_path)
    sent_emails = []
    monkeypatch.setattr(
        forex_api,
        "send_gmail_email",
        lambda *args: sent_emails.append(args),
    )
    client = TestClient(forex_api.create_app(tmp_path / "auth.sqlite"))
    login = client.post(
        "/api/v1/auth/login",
        json={"username": "operator", "password": INITIAL_PASSWORD},
    )
    csrf_token = login.json()["csrfToken"]
    change = client.post(
        "/api/v1/auth/password/change",
        headers={"X-User-Role": "operator", "X-CSRF-Token": csrf_token},
        json={
            "currentPassword": INITIAL_PASSWORD,
            "newPassword": "changed-password-123",
        },
    )
    assert change.status_code == 200, change.text
    assert client.get("/api/v1/auth/session").status_code == 401
    assert client.post(
        "/api/v1/auth/login",
        json={"username": "operator", "password": INITIAL_PASSWORD},
    ).status_code == 401
    client.cookies.clear()

    restarted_client = TestClient(forex_api.create_app(tmp_path / "auth.sqlite"))
    changed_password_login = restarted_client.post(
        "/api/v1/auth/login",
        json={"username": "operator", "password": "changed-password-123"},
    )
    assert changed_password_login.status_code == 200, changed_password_login.text
    assert restarted_client.post(
        "/api/v1/auth/login",
        json={"username": "operator", "password": INITIAL_PASSWORD},
    ).status_code == 401

    recovery_request = client.post(
        "/api/v1/auth/recovery/request",
        json={"username": "operator"},
    )
    assert recovery_request.status_code == 200
    recovery_code = re.findall(r"\b\d{8}\b", sent_emails[-1][4])
    assert len(recovery_code) == 1
    recovered = client.post(
        "/api/v1/auth/recovery/complete",
        json={
            "recoveryId": recovery_request.json()["recoveryId"],
            "code": recovery_code[0],
            "newPassword": "recovered-password-456",
        },
    )
    assert recovered.status_code == 200, recovered.text
    assert client.post(
        "/api/v1/auth/login",
        json={"username": "operator", "password": "changed-password-123"},
    ).status_code == 401
    assert client.post(
        "/api/v1/auth/login",
        json={"username": "operator", "password": "recovered-password-456"},
    ).status_code == 200
