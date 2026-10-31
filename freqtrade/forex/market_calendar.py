"""OANDA trading-hours calendar: weekly sessions plus holiday closures.

The calendar is a small JSON document (see ``CALENDAR_SCHEMA_VERSION``) that the
operator refreshes about once a year from OANDA's published trading hours. Every
timeline calculation is done in UTC, independent of the server's local time.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any

import pytz


CALENDAR_SCHEMA_VERSION = 1
CALENDAR_GROUPS = ("forex", "forex_try", "metals")
CLOSURE_GROUPS = (*CALENDAR_GROUPS, "all")
DEFAULT_CLOSURE_TIMEZONE = "America/New_York"
MAX_CALENDAR_BYTES = 256 * 1024
MAX_CLOSURES = 500
MAX_CLOSURE_DURATION = timedelta(days=10)
MAX_REPORTED_ISSUES = 25
EXPIRY_WARNING_DAYS = 30
# Closures shorter than this (for example OANDA's six-minute daily break) do not
# count as a market closure for market-wide status, cooldowns, or pre-close logic.
SHORT_BREAK = timedelta(minutes=30)
_LOOKBACK = timedelta(days=8)
_LOOKAHEAD = timedelta(days=21)
_METAL_CODES = frozenset({"XAU", "XAG", "XPT", "XPD"})
_INSTRUMENT_PATTERN = re.compile(r"^[A-Z]{3}_[A-Z]{3}$")
_DAY_NAMES = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
_DAY_ALIASES = {
    name[:3].lower(): index for index, name in enumerate(_DAY_NAMES)
} | {name.lower(): index for index, name in enumerate(_DAY_NAMES)}
_CLOSED_MARKET_PATTERN = re.compile(
    r"not (currently )?tradeable|market (is )?(halted|closed)|pricing is unavailable",
    re.IGNORECASE,
)


class MarketCalendarError(ValueError):
    """Raised when a calendar document is unreadable or invalid."""

    def __init__(self, issues: Iterable[str]) -> None:
        self.issues = [str(issue) for issue in issues][:MAX_REPORTED_ISSUES]
        super().__init__("; ".join(self.issues) or "Invalid market calendar")


@dataclass(frozen=True)
class WeeklyRule:
    """A session starting at ``open`` on each listed weekday and ending at ``close``."""

    timezone: str
    days: tuple[int, ...]
    open: time
    close: time


@dataclass(frozen=True)
class Closure:
    group: str
    start: datetime
    end: datetime
    name: str


@dataclass(frozen=True)
class MarketCalendar:
    weekly: dict[str, WeeklyRule]
    closures: tuple[Closure, ...] = ()
    source: str = "built-in"
    generated_at: str | None = None
    valid_from: date | None = None
    valid_until: date | None = None
    uploaded_at: str | None = None
    custom: bool = False
    warnings: tuple[str, ...] = field(default=(), compare=False)

    def rule_for(self, group: str) -> WeeklyRule:
        return self.weekly.get(group) or self.weekly["forex"]

    def closures_for(self, group: str) -> list[Closure]:
        return [item for item in self.closures if item.group in {group, "all"}]


def _built_in_calendar() -> MarketCalendar:
    return MarketCalendar(
        weekly={
            "forex": WeeklyRule(
                timezone="America/New_York",
                days=(6, 0, 1, 2, 3),
                open=time(17, 0),
                close=time(17, 0),
            )
        }
    )


_active_calendar: MarketCalendar | None = None


def set_active_calendar(calendar: MarketCalendar | None) -> None:
    global _active_calendar
    _active_calendar = calendar


def get_active_calendar() -> MarketCalendar:
    return _active_calendar or _built_in_calendar()


def instrument_group(instrument: str) -> str | None:
    """Return the calendar group for a currency or metal pair, else None."""
    normalized = instrument.strip().upper().replace("/", "_")
    if not _INSTRUMENT_PATTERN.match(normalized):
        return None
    base, quote = normalized.split("_")
    if base in _METAL_CODES:
        return "metals"
    if "TRY" in (base, quote):
        return "forex_try"
    return "forex"


def is_market_closed_reason(message: object) -> bool:
    """Whether a broker or engine message only says that the market is closed."""
    return bool(_CLOSED_MARKET_PATTERN.search(str(message)))


# ---------------------------------------------------------------- parsing


def _parse_time(value: object, path: str, issues: list[str]) -> time | None:
    if not isinstance(value, str) or not re.fullmatch(r"\d{1,2}:\d{2}", value.strip()):
        issues.append(f"{path}: expected a 24-hour time such as \"17:05\", got {value!r}")
        return None
    hour, minute = (int(part) for part in value.strip().split(":"))
    if hour > 23 or minute > 59:
        issues.append(f"{path}: {value!r} is not a valid time of day")
        return None
    return time(hour, minute)


def _parse_date(value: object, path: str, issues: list[str]) -> date | None:
    if not isinstance(value, str):
        issues.append(f"{path}: expected a date such as \"2026-12-31\", got {value!r}")
        return None
    try:
        return date.fromisoformat(value.strip())
    except ValueError:
        issues.append(f"{path}: {value!r} is not a valid YYYY-MM-DD date")
        return None


def _parse_local_datetime(value: object, path: str, issues: list[str]) -> datetime | None:
    if not isinstance(value, str):
        issues.append(f"{path}: expected \"YYYY-MM-DDTHH:MM\", got {value!r}")
        return None
    text = value.strip().replace(" ", "T")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        issues.append(f"{path}: {value!r} is not a valid YYYY-MM-DDTHH:MM date-time")
        return None
    if parsed.tzinfo is not None:
        issues.append(f"{path}: {value!r} must not include a UTC offset; use local New York time")
        return None
    return parsed


def _parse_timezone(value: object, path: str, issues: list[str]) -> str | None:
    if not isinstance(value, str) or value not in pytz.all_timezones_set:
        issues.append(f"{path}: {value!r} is not a valid IANA timezone such as \"America/New_York\"")
        return None
    return value


def _parse_weekly_rule(group: str, value: object, issues: list[str]) -> WeeklyRule | None:
    path = f"weekly.{group}"
    if not isinstance(value, dict):
        issues.append(f"{path}: expected an object with timezone, days, open and close")
        return None
    before = len(issues)
    timezone = _parse_timezone(value.get("timezone"), f"{path}.timezone", issues)
    opens = _parse_time(value.get("open"), f"{path}.open", issues)
    closes = _parse_time(value.get("close"), f"{path}.close", issues)
    raw_days = value.get("days")
    days: list[int] = []
    if not isinstance(raw_days, list) or not raw_days:
        issues.append(f"{path}.days: expected a non-empty list such as [\"Sun\", \"Mon\"]")
    else:
        for item in raw_days:
            index = _DAY_ALIASES.get(str(item).strip().lower())
            if index is None:
                issues.append(f"{path}.days: {item!r} is not a weekday name")
            elif index not in days:
                days.append(index)
    if opens is not None and opens == closes:
        issues.append(f"{path}: open and close must differ")
    if len(issues) != before or timezone is None or opens is None or closes is None:
        return None
    return WeeklyRule(timezone, tuple(sorted(days, key=lambda day: (day + 1) % 7)), opens, closes)


def parse_calendar_text(text: str) -> object:
    """Parse JSON text, tolerating Markdown fences or commentary around the object."""
    if len(text.encode("utf-8")) > MAX_CALENDAR_BYTES:
        raise MarketCalendarError(
            [f"The calendar is larger than {MAX_CALENDAR_BYTES // 1024} KB"]
        )
    cleaned = text.lstrip("\ufeff").strip()
    if not cleaned:
        raise MarketCalendarError(["The calendar is empty; paste or upload the JSON first"])
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError as first_error:
        start, end = cleaned.find("{"), cleaned.rfind("}")
        if start != -1 and end > start:
            try:
                return json.loads(cleaned[start : end + 1])
            except json.JSONDecodeError:
                pass
        raise MarketCalendarError(
            [
                "The text is not valid JSON: "
                f"{first_error.msg} (line {first_error.lineno}, column {first_error.colno}). "
                "Ask ChatGPT to return only the JSON object, without comments or trailing commas."
            ]
        ) from first_error


def build_calendar(payload: object, *, now: datetime | None = None) -> MarketCalendar:
    """Validate a calendar document and return it, or raise ``MarketCalendarError``."""
    issues: list[str] = []
    warnings: list[str] = []
    if not isinstance(payload, dict):
        raise MarketCalendarError(["The top level must be a JSON object"])
    if payload.get("schemaVersion") != CALENDAR_SCHEMA_VERSION:
        issues.append(f"schemaVersion: must be {CALENDAR_SCHEMA_VERSION}")

    weekly: dict[str, WeeklyRule] = {}
    raw_weekly = payload.get("weekly")
    if not isinstance(raw_weekly, dict):
        issues.append("weekly: expected an object keyed by group (forex, forex_try, metals)")
    else:
        for group, value in raw_weekly.items():
            if group not in CALENDAR_GROUPS:
                warnings.append(f"weekly.{group}: unknown group ignored")
                continue
            rule = _parse_weekly_rule(group, value, issues)
            if rule is not None:
                weekly[group] = rule
        if "forex" not in raw_weekly:
            issues.append("weekly.forex: the forex weekly schedule is required")

    valid_from = _parse_date(payload.get("validFrom"), "validFrom", issues)
    valid_until = _parse_date(payload.get("validUntil"), "validUntil", issues)
    if valid_from and valid_until and valid_until < valid_from:
        issues.append("validUntil: must not be earlier than validFrom")

    closure_timezone = payload.get("closuresTimezone", DEFAULT_CLOSURE_TIMEZONE)
    closure_zone_name = _parse_timezone(closure_timezone, "closuresTimezone", issues)
    closure_zone = pytz.timezone(closure_zone_name) if closure_zone_name else None

    closures: list[Closure] = []
    raw_closures = payload.get("closures")
    if not isinstance(raw_closures, list):
        issues.append("closures: expected a list (it may be empty)")
        raw_closures = []
    if len(raw_closures) > MAX_CLOSURES:
        issues.append(f"closures: more than {MAX_CLOSURES} entries")
        raw_closures = raw_closures[:MAX_CLOSURES]
    for index, item in enumerate(raw_closures):
        path = f"closures[{index}]"
        if not isinstance(item, dict):
            issues.append(f"{path}: expected an object with group, start and end")
            continue
        group = item.get("group")
        if group not in CLOSURE_GROUPS:
            issues.append(f"{path}.group: must be one of {', '.join(CLOSURE_GROUPS)}")
        start = _parse_local_datetime(item.get("start"), f"{path}.start", issues)
        end = _parse_local_datetime(item.get("end"), f"{path}.end", issues)
        name = str(item.get("name") or "Market closure").strip()[:120]
        if start is None or end is None or group not in CLOSURE_GROUPS or closure_zone is None:
            continue
        if end <= start:
            issues.append(f"{path}: end must be after start")
            continue
        start_utc = closure_zone.localize(start, is_dst=False).astimezone(UTC)
        end_utc = closure_zone.localize(end, is_dst=False).astimezone(UTC)
        if end_utc - start_utc > MAX_CLOSURE_DURATION:
            issues.append(f"{path}: a closure longer than {MAX_CLOSURE_DURATION.days} days looks like a mistake")
            continue
        if valid_from and valid_until and not (
            valid_from - timedelta(days=1) <= start.date() <= valid_until + timedelta(days=1)
        ):
            warnings.append(f"{path} ({name}): falls outside validFrom/validUntil")
        closures.append(Closure(str(group), start_utc, end_utc, name))

    if issues:
        raise MarketCalendarError(issues)

    deduplicated = sorted(set(closures), key=lambda item: (item.start, item.group, item.end))
    if len(deduplicated) != len(closures):
        warnings.append("Duplicate closures were merged")
    for first, second in zip(deduplicated, deduplicated[1:], strict=False):
        if first.group == second.group and second.start < first.end:
            warnings.append(
                f"Overlapping closures in {first.group}: {first.name} and {second.name}"
            )
    current = (now or datetime.now(UTC)).astimezone(UTC).date()
    assert valid_until is not None
    if valid_until < current:
        warnings.append(f"The calendar expired on {valid_until.isoformat()}; upload a new one")
    return MarketCalendar(
        weekly=weekly,
        closures=tuple(deduplicated),
        source=str(payload.get("source") or "OANDA")[:80],
        generated_at=str(payload["generatedAt"])[:40] if payload.get("generatedAt") else None,
        valid_from=valid_from,
        valid_until=valid_until,
        custom=True,
        warnings=tuple(warnings[:MAX_REPORTED_ISSUES]),
    )


# ---------------------------------------------------------------- timeline


def _open_windows(
    calendar: MarketCalendar,
    group: str,
    start: datetime,
    end: datetime,
    *,
    merge_gaps: timedelta,
) -> list[tuple[datetime, datetime]]:
    rule = calendar.rule_for(group)
    zone = pytz.timezone(rule.timezone)
    first_day = start.astimezone(zone).date() - timedelta(days=2)
    last_day = end.astimezone(zone).date() + timedelta(days=1)
    windows: list[tuple[datetime, datetime]] = []
    day = first_day
    while day <= last_day:
        if day.weekday() in rule.days:
            end_day = day if rule.close > rule.open else day + timedelta(days=1)
            window_start = zone.localize(datetime.combine(day, rule.open), is_dst=False)
            window_end = zone.localize(datetime.combine(end_day, rule.close), is_dst=False)
            windows.append((window_start.astimezone(UTC), window_end.astimezone(UTC)))
        day += timedelta(days=1)

    for closure in calendar.closures_for(group):
        trimmed: list[tuple[datetime, datetime]] = []
        for window_start, window_end in windows:
            if closure.end <= window_start or closure.start >= window_end:
                trimmed.append((window_start, window_end))
                continue
            if window_start < closure.start:
                trimmed.append((window_start, closure.start))
            if closure.end < window_end:
                trimmed.append((closure.end, window_end))
        windows = trimmed

    merged: list[tuple[datetime, datetime]] = []
    for window_start, window_end in sorted(windows):
        if merged and window_start - merged[-1][1] <= merge_gaps:
            merged[-1] = (merged[-1][0], max(merged[-1][1], window_end))
        else:
            merged.append((window_start, window_end))
    return merged


def _closure_at(calendar: MarketCalendar, group: str, moment: datetime) -> Closure | None:
    for closure in calendar.closures_for(group):
        if closure.start <= moment <= closure.end:
            return closure
    return None


def group_schedule(
    group: str,
    now: datetime | None = None,
    *,
    calendar: MarketCalendar | None = None,
    merge_short_breaks: bool = True,
) -> dict[str, Any]:
    """Describe whether a group is open, when it changes, and why."""
    active_calendar = calendar or get_active_calendar()
    current = (now or datetime.now(UTC))
    current = current.replace(tzinfo=UTC) if current.tzinfo is None else current.astimezone(UTC)
    windows = _open_windows(
        active_calendar,
        group,
        current - _LOOKBACK,
        current + _LOOKAHEAD,
        merge_gaps=SHORT_BREAK if merge_short_breaks else timedelta(0),
    )
    current_window = next((item for item in windows if item[0] <= current < item[1]), None)
    previous_starts = [item[0] for item in windows if item[0] <= current]
    opened_at = previous_starts[-1] if previous_starts else None
    if current_window is not None:
        next_at, next_kind = current_window[1], "close"
        next_closure = _closure_at(active_calendar, group, next_at)
        holiday = None
        next_reason = "holiday" if next_closure else "weekly"
        holiday_name = next_closure.name if next_closure else None
    else:
        upcoming = next((item[0] for item in windows if item[0] > current), None)
        if upcoming is None:
            raise MarketCalendarError(["The calendar defines no upcoming market open"])
        next_at, next_kind = upcoming, "open"
        holiday = _closure_at(active_calendar, group, current)
        next_reason = "holiday" if holiday else "weekly"
        holiday_name = holiday.name if holiday else None
    return {
        "open": current_window is not None,
        "nextTransition": next_kind,
        "nextTransitionAt": next_at,
        "nextTransitionReason": next_reason,
        "holidayName": holiday_name,
        "openedAt": opened_at,
        "closureReason": ("holiday" if holiday else "weekend") if current_window is None else None,
    }


def instrument_schedule(instrument: str, now: datetime | None = None) -> dict[str, Any] | None:
    """Exact (not smoothed) schedule for one instrument, or None when unknown."""
    group = instrument_group(instrument)
    if group is None:
        return None
    return group_schedule(group, now, merge_short_breaks=False)


def weekly_label(rule: WeeklyRule) -> str:
    first_day = _DAY_NAMES[rule.days[0]]
    last_start = rule.days[-1]
    ends_next_day = rule.close <= rule.open
    close_day = _DAY_NAMES[(last_start + (1 if ends_next_day else 0)) % 7]
    return f"{first_day} {rule.open:%H:%M} - {close_day} {rule.close:%H:%M}"


# ---------------------------------------------------------------- storage


def calendar_to_dict(calendar: MarketCalendar) -> dict[str, Any]:
    """Serialise a calendar in the same JSON format that is accepted on upload."""
    def local(moment: datetime) -> str:
        zone = pytz.timezone(DEFAULT_CLOSURE_TIMEZONE)
        return moment.astimezone(zone).strftime("%Y-%m-%dT%H:%M")

    return {
        "schemaVersion": CALENDAR_SCHEMA_VERSION,
        "source": calendar.source,
        "generatedAt": calendar.generated_at,
        "validFrom": calendar.valid_from.isoformat() if calendar.valid_from else None,
        "validUntil": calendar.valid_until.isoformat() if calendar.valid_until else None,
        "closuresTimezone": DEFAULT_CLOSURE_TIMEZONE,
        "weekly": {
            group: {
                "timezone": rule.timezone,
                "days": [_DAY_NAMES[day][:3] for day in rule.days],
                "open": f"{rule.open:%H:%M}",
                "close": f"{rule.close:%H:%M}",
            }
            for group, rule in calendar.weekly.items()
        },
        "closures": [
            {
                "group": item.group,
                "name": item.name,
                "start": local(item.start),
                "end": local(item.end),
            }
            for item in calendar.closures
        ],
    }


def calendar_summary(calendar: MarketCalendar | None, *, now: datetime | None = None) -> dict[str, Any]:
    """Status block shown in the UI, including how fresh the calendar is."""
    today = (now or datetime.now(UTC)).astimezone(UTC).date()
    if calendar is None or not calendar.custom:
        return {
            "status": "built_in",
            "message": (
                "No OANDA calendar uploaded. Only the weekly Sunday-to-Friday session is "
                "enforced; holidays are detected by OANDA's live tradeable flag."
            ),
            "source": "built-in",
            "validFrom": None,
            "validUntil": None,
            "daysRemaining": None,
            "uploadedAt": None,
            "closureCount": 0,
            "warnings": [],
            "calendar": None,
        }
    assert calendar.valid_until is not None
    days_remaining = (calendar.valid_until - today).days
    if days_remaining < 0:
        status = "expired"
        message = f"The calendar expired on {calendar.valid_until.isoformat()}. Upload a new one."
    elif days_remaining <= EXPIRY_WARNING_DAYS:
        status = "expiring"
        message = f"The calendar ends in {days_remaining} days. Upload next year's calendar soon."
    else:
        status = "active"
        message = f"The calendar is valid for another {days_remaining} days."
    return {
        "status": status,
        "message": message,
        "source": calendar.source,
        "validFrom": calendar.valid_from.isoformat() if calendar.valid_from else None,
        "validUntil": calendar.valid_until.isoformat(),
        "daysRemaining": days_remaining,
        "uploadedAt": calendar.uploaded_at,
        "closureCount": len(calendar.closures),
        "warnings": list(calendar.warnings),
        "calendar": calendar_to_dict(calendar),
    }


def load_market_calendar(path: Path) -> MarketCalendar | None:
    if not path.exists():
        return None
    try:
        stored = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise MarketCalendarError([f"The stored calendar could not be read: {exc}"]) from exc
    calendar = build_calendar(stored)
    uploaded_at = stored.get("uploadedAt") if isinstance(stored, Mapping) else None
    return MarketCalendar(
        weekly=calendar.weekly,
        closures=calendar.closures,
        source=calendar.source,
        generated_at=calendar.generated_at,
        valid_from=calendar.valid_from,
        valid_until=calendar.valid_until,
        uploaded_at=str(uploaded_at) if uploaded_at else None,
        custom=True,
        warnings=calendar.warnings,
    )


def save_market_calendar(path: Path, calendar: MarketCalendar) -> MarketCalendar:
    uploaded_at = datetime.now(UTC).isoformat()
    document = {**calendar_to_dict(calendar), "uploadedAt": uploaded_at}
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = path.with_suffix(".tmp")
    temporary_path.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
    temporary_path.replace(path)
    return MarketCalendar(
        weekly=calendar.weekly,
        closures=calendar.closures,
        source=calendar.source,
        generated_at=calendar.generated_at,
        valid_from=calendar.valid_from,
        valid_until=calendar.valid_until,
        uploaded_at=uploaded_at,
        custom=True,
        warnings=calendar.warnings,
    )


def delete_market_calendar(path: Path) -> None:
    path.unlink(missing_ok=True)
