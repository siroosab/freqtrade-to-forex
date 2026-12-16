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
from decimal import Decimal, InvalidOperation
from pathlib import Path


GMAIL_SMTP_HOST = "smtp.gmail.com"
GMAIL_SMTP_PORT = 587
EMAIL_EVENT_TYPES = (
    "auto_trade_opened",
    "auto_trade_closed",
    "auto_trade_failed",
    "risk_filter_rejected",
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
    status, accent, status_icon, status_background = _email_notification_status(
        event_type, title, details
    )
    reason_key = _notification_reason_key(event_type, details, status)
    reason_row = ""
    if reason_key is not None:
        reason_title = (
            "WHY THIS WAS REJECTED"
            if event_type == "risk_filter_rejected"
            else "CLOSE REASON"
            if event_type in {"auto_trade_closed", "manual_trade_closed"}
            else "WHY THIS DID NOT COMPLETE"
        )
        reason_row = (
            "<tr><td style=\"padding:0 20px 18px\">"
            "<table role=\"presentation\" style=\"width:100%;border-collapse:collapse;"
            f"background:{status_background};border-left:4px solid {accent}\">"
            "<tr><td style=\"padding:14px 16px\">"
            f"<div style=\"font-size:11px;font-weight:800;letter-spacing:.7px;color:{accent}\">"
            f"{reason_title}</div>"
            "<div style=\"padding-top:6px;color:#0f172a;font-size:15px;line-height:1.5;"
            "font-weight:600\">"
            f"{html.escape(str(details[reason_key])).replace(chr(10), '<br>')}"
            "</div></td></tr></table></td></tr>"
        )

    rows = []
    for key, value in details.items():
        if key == reason_key:
            continue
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
        "<table role=\"presentation\" width=\"100%\" cellpadding=\"0\" cellspacing=\"0\" "
        "style=\"margin:0;background:#f1f5f9;font-family:Arial,Segoe UI,sans-serif;color:#0f172a\">"
        "<tr><td align=\"center\" style=\"padding:24px 12px\">"
        "<table role=\"presentation\" width=\"100%\" cellpadding=\"0\" cellspacing=\"0\" "
        "style=\"max-width:680px;background:#ffffff;border:1px solid #e2e8f0\">"
        "<tr><td style=\"padding:22px 24px;background:#0f172a;color:#ffffff;border-top:5px solid "
        f"{accent}\">"
        f"<div style=\"font-size:12px;letter-spacing:.8px;font-weight:800;color:{accent};"
        f"background:{status_background};display:inline-block;padding:6px 10px\">"
        f"{status_icon} {html.escape(status)}</div>"
        "<div style=\"padding-top:12px;font-size:22px;font-weight:800;line-height:1.3\">"
        f"{html.escape(title)}</div>"
        "<div style=\"padding-top:7px;font-size:13px;color:#cbd5e1\">"
        "FX Control · Trade &amp; Risk Alerts</div>"
        "</td></tr>"
        f"{reason_row}"
        "<tr><td style=\"padding:0 20px 20px\">"
        "<table role=\"presentation\" width=\"100%\" cellpadding=\"0\" cellspacing=\"0\" "
        "style=\"border-collapse:collapse\">"
        + "".join(rows)
        + "</table></td></tr>"
        "<tr><td style=\"padding:14px 24px;background:#f8fafc;border-top:1px solid #e2e8f0;"
        "color:#64748b;font-size:12px\">Automated notification from FX Control</td></tr>"
        "</table></td></tr></table>"
    )


def build_email_notification_text(
    title: str,
    details: Mapping[str, object],
    *,
    event_type: str = "",
) -> str:
    status, _accent, status_icon, _background = _email_notification_status(
        event_type, title, details
    )
    lines = [f"{html.unescape(status_icon)} {status}", title]
    reason_key = _notification_reason_key(event_type, details, status)
    if reason_key is not None:
        reason_heading = (
            "Why this was rejected"
            if event_type == "risk_filter_rejected"
            else "Close reason"
            if event_type in {"auto_trade_closed", "manual_trade_closed"}
            else "Why this did not complete"
        )
        lines.extend(("", f"{reason_heading}: {details[reason_key]}"))
    lines.extend(("", "Notification details:"))
    lines.extend(
        f"- {key}: {value}"
        for key, value in details.items()
        if key != reason_key
    )
    lines.extend(("", "Automated notification from FX Control."))
    return "\n".join(lines)


def _email_notification_status(
    event_type: str,
    title: str,
    details: Mapping[str, object],
) -> tuple[str, str, str, str]:
    failure_statuses = {"blocked", "cancelled", "error", "failed", "rejected", "stopped"}
    detail_status = str(details.get("Status", "")).strip().casefold()
    title_status = title.casefold()

    if event_type in {"auto_trade_closed", "manual_trade_closed"}:
        realized_pl = details.get("Realized P/L")
        try:
            profit = Decimal(str(realized_pl).replace(",", ""))
        except (InvalidOperation, ValueError):
            profit = None
        if profit is not None and profit.is_finite():
            if profit < 0:
                return "TRADE CLOSED AT A LOSS", "#b91c1c", "&#128308;", "#fef2f2"
            if profit > 0:
                return "PROFITABLE TRADE CLOSED", "#047857", "&#9989;", "#ecfdf5"
        return "TRADE CLOSED", "#2563eb", "&#8505;", "#eff6ff"

    failed = (
        event_type in {
            "auto_trade_failed",
            "risk_filter_rejected",
            "auto_execution_error",
            "manual_order_failed",
        }
        or event_type.endswith("_error")
        or detail_status in failure_statuses
        or any(word in title_status for word in ("blocked", "failed", "rejected", "error"))
    )
    if failed:
        if event_type == "risk_filter_rejected" or "rejected" in title_status:
            return "ORDER REJECTED", "#b91c1c", "&#9940;", "#fef2f2"
        return "ACTION REQUIRED", "#b91c1c", "&#9888;", "#fef2f2"

    if event_type == "auto_trade_opened":
        return "TRADE OPENED", "#047857", "&#9989;", "#ecfdf5"
    if event_type == "manual_order_submitted":
        return "ORDER SUBMITTED", "#047857", "&#9989;", "#ecfdf5"
    if event_type == "auto_hyperopt_completed":
        return "COMPLETED SUCCESSFULLY", "#047857", "&#9989;", "#ecfdf5"
    if event_type == "auto_hyperopt_started":
        return "PROCESS STARTED", "#2563eb", "&#8505;", "#eff6ff"
    return "TRADE UPDATE", "#2563eb", "&#8505;", "#eff6ff"


def build_email_notification_subject(
    title: str,
    details: Mapping[str, object],
    *,
    event_type: str = "",
) -> str:
    status, _accent, status_icon, _background = _email_notification_status(
        event_type, title, details
    )
    return f"{html.unescape(status_icon)} FX Control · {status} · {title}"


def _notification_reason_key(
    event_type: str,
    details: Mapping[str, object],
    status: str,
) -> str | None:
    if event_type in {"auto_trade_closed", "manual_trade_closed"}:
        return next(
            (key for key in details if str(key).strip().casefold() == "close reason"),
            None,
        )
    reason_keys = {"reason", "error"}
    if status == "COMPLETED SUCCESSFULLY":
        return None
    if status in {"ACTION REQUIRED", "ORDER REJECTED"}:
        reason_keys.add("message")
    return next(
        (
            key
            for key in details
            if str(key).strip().casefold() in reason_keys
        ),
        None,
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
            == "risk_filter_rejected"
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
                event_type == "risk_filter_rejected",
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
    plain_text: str | None = None,
) -> None:
    message = email.message.EmailMessage()
    message["From"] = username
    message["To"] = recipient
    message["Subject"] = subject
    message.set_content(
        plain_text or "This message contains an HTML notification from FX Control."
    )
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
