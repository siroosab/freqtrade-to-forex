"""Gmail SMTP email notifications for Forex operations."""

from __future__ import annotations

import email.message
import json
import os
import re
import smtplib
import ssl
import tempfile
from pathlib import Path


GMAIL_SMTP_HOST = "smtp.gmail.com"
GMAIL_SMTP_PORT = 587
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
    """Raised when notification settings or Gmail SMTP delivery is invalid."""


def default_email_notification_settings() -> dict[str, object]:
    return {
        "enabled": False,
        "recipientEmail": "",
        "smtpUsername": "",
        "smtpAppPassword": "",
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

    expected_settings = {
        "enabled",
        "recipientEmail",
        "smtpUsername",
        "smtpAppPassword",
        "events",
    }
    legacy_format_found = bool(set(saved) - expected_settings)
    events = saved.get("events")
    if isinstance(events, dict):
        settings["events"] = {
            event_type: events.get(event_type) is True
            for event_type in EMAIL_EVENT_TYPES
        }
    for key in ("enabled", "recipientEmail", "smtpUsername", "smtpAppPassword"):
        if key in saved:
            settings[key] = saved[key]
    if legacy_format_found:
        settings["enabled"] = False
        save_email_notification_settings(path, settings)
    return settings


def validate_email_notification_settings(
    payload: dict[str, object],
    existing: dict[str, object],
) -> dict[str, object]:
    enabled = payload.get("enabled")
    if not isinstance(enabled, bool):
        raise EmailNotificationError("enabled must be a boolean")

    recipient = _validated_email(payload.get("recipientEmail"), "recipientEmail")
    username = _validated_email(payload.get("smtpUsername"), "smtpUsername")
    app_password = _resolve_app_password(payload, existing)
    normalized_events = _validated_events(payload.get("events"))

    if enabled and not app_password:
        raise EmailNotificationError("A Gmail App Password is required to enable notifications")
    if enabled and not any(normalized_events.values()):
        raise EmailNotificationError("Select at least one event before enabling notifications")

    return {
        "enabled": enabled,
        "recipientEmail": recipient,
        "smtpUsername": username,
        "smtpAppPassword": app_password,
        "events": normalized_events,
    }


def _resolve_app_password(
    payload: dict[str, object],
    existing: dict[str, object],
) -> str:
    app_password = existing.get("smtpAppPassword", "")
    if payload.get("clearAppPassword") is True:
        app_password = ""
    elif "appPassword" in payload:
        submitted_password = payload["appPassword"]
        if not isinstance(submitted_password, str):
            raise EmailNotificationError("appPassword must be a string")
        if submitted_password.strip():
            app_password = re.sub(r"\s+", "", submitted_password)
    if not isinstance(app_password, str):
        raise EmailNotificationError("Saved Gmail App Password is invalid")
    if app_password and not re.fullmatch(r"[A-Za-z0-9]{16}", app_password):
        raise EmailNotificationError("Gmail App Password must contain 16 letters or digits")
    return app_password


def _validated_events(value: object) -> dict[str, bool]:
    if not isinstance(value, dict):
        raise EmailNotificationError("events must be an object")
    unknown_events = set(value) - set(EMAIL_EVENT_TYPES)
    if unknown_events:
        raise EmailNotificationError(
            f"Unsupported notification event: {min(unknown_events)}"
        )
    normalized_events: dict[str, bool] = {}
    for event_type in EMAIL_EVENT_TYPES:
        event_enabled = value.get(event_type, False)
        if not isinstance(event_enabled, bool):
            raise EmailNotificationError(f"events.{event_type} must be a boolean")
        normalized_events[event_type] = event_enabled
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


def send_gmail_email(
    username: str,
    app_password: str,
    recipient: str,
    subject: str,
    html: str,
) -> None:
    message = email.message.EmailMessage()
    message["From"] = username
    message["To"] = recipient
    message["Subject"] = subject
    message.set_content("This message contains an HTML notification from FX Control.")
    message.add_alternative(html, subtype="html")

    try:
        with smtplib.SMTP(GMAIL_SMTP_HOST, GMAIL_SMTP_PORT, timeout=15) as server:
            server.ehlo()
            server.starttls(context=ssl.create_default_context())
            server.ehlo()
            server.login(username, app_password)
            refused_recipients = server.send_message(message)
    except smtplib.SMTPAuthenticationError as exc:
        raise EmailNotificationError(
            "Gmail SMTP authentication failed. Verify the Gmail address and App Password."
        ) from exc
    except smtplib.SMTPRecipientsRefused as exc:
        raise EmailNotificationError(
            "Gmail SMTP refused the recipient address. Check the recipient email."
        ) from exc
    except (smtplib.SMTPException, OSError, ssl.SSLError) as exc:
        raise EmailNotificationError(f"Gmail SMTP delivery failed: {exc}") from exc

    if refused_recipients:
        raise EmailNotificationError(
            "Gmail SMTP refused the recipient address. Check the recipient email."
        )


def _validated_email(value: object, field: str) -> str:
    if not isinstance(value, str):
        raise EmailNotificationError(f"{field} must be an email address")
    address = value.strip()
    if len(address) > 254 or not re.fullmatch(
        r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+",
        address,
    ):
        raise EmailNotificationError(f"{field} must be a valid email address")
    return address
