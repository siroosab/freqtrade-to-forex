"""Weekly FX market schedule with transitions calculated independently of server time."""

from datetime import UTC, datetime, timedelta

import pytz

from freqtrade.forex.market_calendar import (
    get_active_calendar,
    group_schedule,
    weekly_label,
)


_LONDON = pytz.timezone("Europe/London")
_OPEN_COOLDOWN = timedelta(hours=1)


def _as_utc(moment: datetime | None) -> datetime:
    current = moment or datetime.now(UTC)
    if current.tzinfo is None:
        current = current.replace(tzinfo=UTC)
    return current.astimezone(UTC)


def market_open_cooldown(now: datetime | None = None) -> dict[str, str | bool | None]:
    """Return the one-hour protective window after the FX market reopens.

    The market reopens after the weekend and after any holiday closure listed in the
    uploaded OANDA calendar.
    """
    current_utc = _as_utc(now)
    schedule = group_schedule("forex", current_utc)
    opened_at = schedule["openedAt"]
    cooldown_until = opened_at + _OPEN_COOLDOWN if opened_at else None
    active = bool(
        schedule["open"]
        and opened_at
        and cooldown_until
        and opened_at <= current_utc < cooldown_until
    )
    return {
        "active": active,
        "openedAt": opened_at.isoformat() if opened_at else None,
        "cooldownUntil": cooldown_until.isoformat() if active and cooldown_until else None,
    }


def market_schedule(now: datetime | None = None) -> dict[str, str | bool | None]:
    """Return the next FX transition as UTC, with the schedule shown in London."""
    current_utc = _as_utc(now)
    schedule = group_schedule("forex", current_utc)
    next_transition_utc = schedule["nextTransitionAt"]
    london_transition = next_transition_utc.astimezone(_LONDON)
    rule = get_active_calendar().rule_for("forex")
    zone_label = rule.timezone.rpartition("/")[2].replace("_", " ")

    return {
        "scheduledOpen": schedule["open"],
        "nextTransition": schedule["nextTransition"],
        "nextTransitionAt": next_transition_utc.isoformat(),
        "nextTransitionReason": schedule["nextTransitionReason"],
        "closureReason": schedule["closureReason"],
        "holidayName": schedule["holidayName"],
        "timezone": "Europe/London",
        "schedule": (
            f"{weekly_label(rule)} {zone_label} time "
            f"(shown as {london_transition.strftime('%A %H:%M')} London time)"
        ),
    }
