"""Gmail SMTP email notifications for Forex operations."""

from __future__ import annotations

import email.message
import hashlib
import html
import json
import os
import re
import smtplib
import ssl
import tempfile
from collections.abc import Mapping
from pathlib import Path


GMAIL_SMTP_HOST = "smtp.gmail.com"
GMAIL_SMTP_PORT = 587
EMAIL_EVENT_TYPES = (
    "auto_trade_opened",
    "auto_trade_closed",
    "auto_trade_failed",
    "risk_filter_rejected",
    "supertrend_filter_rejected",
    "auto_execution_error",
    "auto_hyperopt_started",
    "auto_hyperopt_completed",
    "manual_order_submitted",
    "manual_order_failed",
    "manual_trade_closed",
    "trailing_direction_changed",
    "global_stop_loss_extended",
)

EMAIL_DUPLICATE_WINDOW_SECONDS = 30 * 60


def notification_fingerprint(
    event_type: str,
    title: str,
    details: Mapping[str, object],
) -> str:
    """Build a stable key that ignores timestamps and presentation-only fields."""
    ignored_keys = {"time", "updated", "timestamp", "cycle", "cycle time"}
    stable_details = [
        (str(key).strip().lower(), str(value).strip())
        for key, value in sorted(details.items(), key=lambda item: str(item[0]).lower())
        if str(key).strip().lower() not in ignored_keys
    ]
    payload = json.dumps(
        {"eventType": event_type, "title": title, "details": stable_details},
        ensure_ascii=False,
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def is_duplicate_email_notification(
    sent_at_by_fingerprint: dict[str, float],
    fingerprint: str,
    now: float,
    window_seconds: int = EMAIL_DUPLICATE_WINDOW_SECONDS,
) -> bool:
    expired = [
        key
        for key, sent_at in sent_at_by_fingerprint.items()
        if now - sent_at >= window_seconds
    ]
    for key in expired:
        sent_at_by_fingerprint.pop(key, None)
    previous = sent_at_by_fingerprint.get(fingerprint)
    if previous is not None and now - previous < window_seconds:
        return True
    sent_at_by_fingerprint[fingerprint] = now
    return False


def build_email_notification_html(
    title: str,
    details: Mapping[str, object],
    *,
    event_type: str = "",
) -> str:
    normalized_title = title.casefold()
    if (
        "failed" in event_type
        or event_type.endswith("_error")
        or event_type == "supertrend_filter_rejected"
        or "failed" in normalized_title
        or "blocked" in normalized_title
        or "rejected" in normalized_title
        or "error" in normalized_title
    ):
        accent = "#dc2626"
        icon = "&#9888;"
        eyebrow = "ACTION REQUIRED"
    elif "closed" in normalized_title or "completed" in normalized_title or "opened" in normalized_title:
        accent = "#059669"
        icon = "&#9989;"
        eyebrow = "TRADE UPDATE"
    else:
        accent = "#2563eb"
        icon = "&#8505;"
        eyebrow = "SYSTEM NOTIFICATION"

    rows = []
    for key, value in details.items():
        display_value = html.escape(str(value)).replace("\n", "<br>")
        rows.append(
            "<tr>"
            "<td style=\"width:34%;padding:12px 14px;border-bottom:1px solid #e2e8f0;"
            "color:#64748b;font-size:13px;font-weight:700;vertical-align:top\">"
            f"{html.escape(str(key))}</td>"
            "<td style=\"padding:12px 14px;border-bottom:1px solid #e2e8f0;"
            "color:#0f172a;font-size:14px;line-height:1.45\">"
            f"{display_value}</td>"
            "</tr>"
        )

    return (
        "<div style=\"margin:0;padding:24px;background:#f1f5f9;"
        "font-family:Segoe UI,Arial,sans-serif;color:#0f172a\">"
        "<div style=\"max-width:680px;margin:auto;background:#ffffff;border-radius:16px;"
        "overflow:hidden;border:1px solid #e2e8f0;box-shadow:0 8px 24px rgba(15,23,42,.08)\">"
        "<div style=\"padding:22px 24px;background:#0f172a;color:#ffffff;border-top:5px solid "
        f"{accent}\">"
        "<div style=\"font-size:11px;letter-spacing:1.4px;font-weight:800;color:#cbd5e1\">"
        f"{eyebrow}</div>"
        "<div style=\"margin-top:9px;font-size:22px;font-weight:800;line-height:1.25\">"
        f"<span style=\"margin-right:8px\">{icon}</span>{html.escape(title)}</div>"
        "<div style=\"margin-top:7px;font-size:13px;color:#94a3b8\">FX Control</div>"
        "</div>"
        "<div style=\"padding:18px 20px 20px\">"
        "<table role=\"presentation\" style=\"width:100%;border-collapse:collapse;"
        "border-radius:10px;overflow:hidden\">"
        + "".join(rows)
        + "</table></div>"
        "<div style=\"padding:14px 24px;background:#f8fafc;border-top:1px solid #e2e8f0;"
        "color:#64748b;font-size:12px\">Automated notification from FX Control</div>"
        "</div></div>"
    )


class EmailNotificationError(ValueError):
    """Raised when notification settings or Gmail SMTP delivery is invalid."""


def default_email_notification_settings() -> dict[str, object]:
    return {
        "enabled": False,
        "recipientEmail": "",
        "smtpUsername": "",
        "smtpAppPassword": "",
        "events": {
            event_type: event_type
            in {"supertrend_filter_rejected", "risk_filter_rejected"}
            for event_type in EMAIL_EVENT_TYPES
        },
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
            event_type: events.get(
                event_type,
                event_type
                in {"supertrend_filter_rejected", "risk_filter_rejected"},
            ) is True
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
