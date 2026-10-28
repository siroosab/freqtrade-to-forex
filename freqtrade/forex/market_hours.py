"""Weekly FX market schedule with transitions calculated independently of server time."""

from datetime import UTC, datetime, time, timedelta

import pytz


_NEW_YORK = pytz.timezone("America/New_York")
_LONDON = pytz.timezone("Europe/London")
_MARKET_OPEN = time(17, 0)
_MARKET_CLOSE = time(17, 0)


def market_open_cooldown(now: datetime | None = None) -> dict[str, str | bool | None]:
    """Return the one-hour protective window after the weekly FX market opens."""
    current = now or datetime.now(UTC)
    if current.tzinfo is None:
        current = current.replace(tzinfo=UTC)
    current_utc = current.astimezone(UTC)
    local_now = current_utc.astimezone(_NEW_YORK)

    days_since_sunday = (local_now.weekday() - 6) % 7
    most_recent_sunday = local_now.date() - timedelta(days=days_since_sunday)
    opening_at_local = _NEW_YORK.localize(
        datetime.combine(most_recent_sunday, _MARKET_OPEN),
        is_dst=None,
    )
    opening_at = opening_at_local.astimezone(UTC)
    cooldown_until = opening_at + timedelta(hours=1)
    scheduled_schedule = market_schedule(current_utc)
    active = bool(scheduled_schedule["scheduledOpen"]) and opening_at <= current_utc < cooldown_until

    return {
        "active": active,
        "openedAt": opening_at.isoformat(),
        "cooldownUntil": cooldown_until.isoformat() if active else None,
    }


def market_schedule(now: datetime | None = None) -> dict[str, str | bool]:
    """Return the next weekly FX transition as UTC, with the schedule shown in London."""
    current = now or datetime.now(UTC)
    if current.tzinfo is None:
        current = current.replace(tzinfo=UTC)
    current_utc = current.astimezone(UTC)
    local_now = current_utc.astimezone(_NEW_YORK)
    weekday = local_now.weekday()
    local_time = local_now.timetz().replace(tzinfo=None)

    is_open = (
        (weekday == 6 and local_time >= _MARKET_OPEN)
        or weekday in (0, 1, 2, 3)
        or (weekday == 4 and local_time < _MARKET_CLOSE)
    )

    transitions: list[tuple[datetime, str]] = []
    for offset in range(8):
        transition_day = local_now.date() + timedelta(days=offset)
        if transition_day.weekday() == 6:
            transitions.append(
                (
                    _NEW_YORK.localize(
                        datetime.combine(transition_day, _MARKET_OPEN),
                        is_dst=None,
                    ),
                    "open",
                )
            )
        elif transition_day.weekday() == 4:
            transitions.append(
                (
                    _NEW_YORK.localize(
                        datetime.combine(transition_day, _MARKET_CLOSE),
                        is_dst=None,
                    ),
                    "close",
                )
            )

    next_transition, transition = min(
        (
            (transition_at, kind)
            for transition_at, kind in transitions
            if transition_at.astimezone(UTC) > current_utc
        ),
        key=lambda item: item[0].astimezone(UTC),
    )
    next_transition_utc = next_transition.astimezone(UTC)
    london_transition = next_transition_utc.astimezone(_LONDON)

    return {
        "scheduledOpen": is_open,
        "nextTransition": transition,
        "nextTransitionAt": next_transition_utc.isoformat(),
        "timezone": "Europe/London",
        "schedule": (
            "Sunday 17:00 - Friday 17:00 New York time "
            f"(shown as {london_transition.strftime('%A %H:%M')} London time)"
        ),
    }
