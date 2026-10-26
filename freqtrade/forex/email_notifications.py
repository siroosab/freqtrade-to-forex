"""Resend-backed email notifications for Forex operations."""

from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


EMAIL_EVENT_TYPES = (
    "auto_trade_opened",
    "auto_trade_closed",
    "auto_trade_failed",
    "auto_execution_error",
    "auto_hyperopt_started",
    "auto_hyperopt_completed",
    "manual_order_submitted",
    "manual_order_failed",
    "manual_trade_closed",
)


class EmailNotificationError(ValueError):
    """Raised when notification settings or Resend delivery is invalid."""


def default_email_notification_settings() -> dict[str, object]:
    return {
        "enabled": False,
        "recipientEmail": "",
        "fromEmail": "onboarding@resend.dev",
        "apiKey": "",
        "events": {event_type: False for event_type in EMAIL_EVENT_TYPES},
    }


def load_email_notification_settings(path: Path) -> dict[str, object]:
    settings = default_email_notification_settings()
    if not path.exists():
        return settings
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise EmailNotificationError(
            f"Could not read email notification settings: {exc}"
        ) from exc
    if not isinstance(saved, dict):
        raise EmailNotificationError("Email notification settings must be an object")
    events = saved.get("events")
    if isinstance(events, dict):
        settings["events"] = {
            event_type: events.get(event_type) is True
            for event_type in EMAIL_EVENT_TYPES
        }
    for key in ("enabled", "recipientEmail", "fromEmail", "apiKey"):
        if key in saved:
            settings[key] = saved[key]
    return settings


def validate_email_notification_settings(
    payload: dict[str, object],
    existing: dict[str, object],
) -> dict[str, object]:
    enabled = payload.get("enabled")
    if not isinstance(enabled, bool):
        raise EmailNotificationError("enabled must be a boolean")

    recipient = _validated_email(payload.get("recipientEmail"), "recipientEmail")
    sender = _validated_email(payload.get("fromEmail"), "fromEmail")
    api_key = _resolve_api_key(payload, existing)
    normalized_events = _validated_events(payload.get("events"))

    if enabled and not api_key:
        raise EmailNotificationError("A Resend API key is required to enable notifications")
    if enabled and not any(normalized_events.values()):
        raise EmailNotificationError("Select at least one event before enabling notifications")

    return {
        "enabled": enabled,
        "recipientEmail": recipient,
        "fromEmail": sender,
        "apiKey": api_key,
        "events": normalized_events,
    }


def _resolve_api_key(
    payload: dict[str, object],
    existing: dict[str, object],
) -> str:
    api_key = existing.get("apiKey", "")
    if payload.get("clearApiKey") is True:
        api_key = ""
    elif "apiKey" in payload:
        submitted_key = payload["apiKey"]
        if not isinstance(submitted_key, str):
            raise EmailNotificationError("apiKey must be a string")
        if submitted_key.strip():
            api_key = submitted_key.strip()
    if not isinstance(api_key, str):
        raise EmailNotificationError("Saved Resend API key is invalid")
    if len(api_key) > 512:
        raise EmailNotificationError("apiKey is too long")
    return api_key


def _validated_events(value: object) -> dict[str, bool]:
    events = value
    if not isinstance(events, dict):
        raise EmailNotificationError("events must be an object")
    unknown_events = set(events) - set(EMAIL_EVENT_TYPES)
    if unknown_events:
        raise EmailNotificationError(
            f"Unsupported notification event: {min(unknown_events)}"
        )
    normalized_events: dict[str, bool] = {}
    for event_type in EMAIL_EVENT_TYPES:
        value = events.get(event_type, False)
        if not isinstance(value, bool):
            raise EmailNotificationError(f"events.{event_type} must be a boolean")
        normalized_events[event_type] = value
    return normalized_events


def save_email_notification_settings(path: Path, settings: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as temporary_file:
            temporary_path = Path(temporary_file.name)
            json.dump(settings, temporary_file, ensure_ascii=True, indent=2)
            temporary_file.write("\n")
        if os.name != "nt":
            temporary_path.chmod(0o600)
        temporary_path.replace(path)
        if os.name != "nt":
            path.chmod(0o600)
    except OSError as exc:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)
        raise EmailNotificationError(
            f"Could not save email notification settings: {exc}"
        ) from exc


def send_resend_email(
    api_key: str,
    sender: str,
    recipient: str,
    subject: str,
    html: str,
) -> str:
    request = Request(
        "https://api.resend.com/emails",
        data=json.dumps(
            {"from": sender, "to": [recipient], "subject": subject, "html": html}
        ).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        # The URL is fixed to Resend's HTTPS API; callers cannot supply a URL.
        with urlopen(request, timeout=15) as response:  # noqa: S310
            result = json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:500]
        raise EmailNotificationError(
            f"Resend rejected the email (HTTP {exc.code}): {detail or exc.reason}"
        ) from exc
    except (TimeoutError, URLError, OSError) as exc:
        raise EmailNotificationError(f"Could not reach Resend: {exc}") from exc
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise EmailNotificationError("Resend returned an invalid response") from exc
    if not isinstance(result, dict) or not isinstance(result.get("id"), str):
        raise EmailNotificationError("Resend did not return an email ID")
    return result["id"]


def _validated_email(value: object, field: str) -> str:
    if not isinstance(value, str):
        raise EmailNotificationError(f"{field} must be an email address")
    email = value.strip()
    if len(email) > 254 or not re.fullmatch(
        r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+",
        email,
    ):
        raise EmailNotificationError(f"{field} must be a valid email address")
    return email
