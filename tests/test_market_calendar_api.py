import json

from fastapi.testclient import TestClient

from freqtrade.forex.api import create_app
from freqtrade.forex.market_calendar import set_active_calendar

CALENDAR = {
    "schemaVersion": 1,
    "source": "OANDA UK",
    "validFrom": "2026-01-01",
    "validUntil": "2099-12-31",
    "weekly": {
        "forex": {
            "timezone": "America/New_York",
            "days": ["Sun", "Mon", "Tue", "Wed", "Thu"],
            "open": "17:05",
            "close": "16:59",
        }
    },
    "closures": [
        {
            "group": "forex",
            "name": "Christmas Day",
            "start": "2026-12-24T16:59",
            "end": "2026-12-25T17:05",
        }
    ],
}


def _headers(test_client, role):
    passwords = {
        "viewer": "test-viewer-password",
        "operator": "test-operator-password",
        "admin": "test-admin-password",
    }
    response = test_client.post(
        "/api/v1/auth/login", json={"username": role, "password": passwords[role]}
    )
    assert response.status_code == 200, response.text
    session = response.json()
    return {
        "X-Session-Token": response.cookies.get("fx-control-session"),
        "X-User-Role": role,
        "X-CSRF-Token": session["csrfToken"],
    }


def test_market_calendar_endpoints(tmp_path, monkeypatch):
    monkeypatch.setenv("OANDA_MARKET_CALENDAR_PATH", str(tmp_path / "calendar.json"))
    try:
        app = create_app(tmp_path / "ledger.sqlite")
        with TestClient(app) as client:
            admin = _headers(client, "admin")
            operator = _headers(client, "operator")

            assert client.get("/api/v1/markets/calendar", headers=admin).json()["status"] == (
                "built_in"
            )
            assert client.get("/api/v1/markets/calendar", headers=operator).status_code == 403

            body = {"content": json.dumps(CALENDAR)}
            assert (
                client.post("/api/v1/markets/calendar", headers=operator, json=body).status_code
                == 403
            )

            preview = client.post(
                "/api/v1/markets/calendar",
                headers=admin,
                json={**body, "validateOnly": True},
            )
            assert preview.status_code == 200, preview.text
            assert not (tmp_path / "calendar.json").exists()

            bad = client.post(
                "/api/v1/markets/calendar",
                headers=admin,
                json={"content": '{"schemaVersion": 1,}'},
            )
            assert bad.status_code == 400
            assert bad.json()["detail"]["issues"]

            saved = client.post("/api/v1/markets/calendar", headers=admin, json=body)
            assert saved.status_code == 200, saved.text
            assert saved.json()["status"] == "active"
            assert saved.json()["closureCount"] == 1
            assert (tmp_path / "calendar.json").exists()

            rejected = client.post(
                "/api/v1/markets/calendar", headers=admin, json={"content": "[]"}
            )
            assert rejected.status_code == 400
            assert client.get("/api/v1/markets/calendar", headers=admin).json()["closureCount"] == 1

            reset = client.delete("/api/v1/markets/calendar", headers=admin)
            assert reset.status_code == 200
            assert reset.json()["status"] == "built_in"
            assert not (tmp_path / "calendar.json").exists()
    finally:
        set_active_calendar(None)
