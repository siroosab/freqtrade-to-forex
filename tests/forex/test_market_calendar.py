import json
from datetime import UTC, datetime

import pytest
import pytz

from freqtrade.forex.market_calendar import (
    MarketCalendarError,
    build_calendar,
    calendar_summary,
    group_schedule,
    instrument_group,
    instrument_schedule,
    is_market_closed_reason,
    load_market_calendar,
    parse_calendar_text,
    save_market_calendar,
    set_active_calendar,
)

NEW_YORK = pytz.timezone("America/New_York")


def _document(**overrides):
    document = {
        "schemaVersion": 1,
        "source": "OANDA UK",
        "generatedAt": "2025-12-01",
        "validFrom": "2025-01-01",
        "validUntil": "2026-12-31",
        "closuresTimezone": "America/New_York",
        "weekly": {
            "forex": {
                "timezone": "America/New_York",
                "days": ["Sun", "Mon", "Tue", "Wed", "Thu"],
                "open": "17:05",
                "close": "16:59",
            },
            "forex_try": {
                "timezone": "Europe/Berlin",
                "days": ["Mon", "Tue", "Wed", "Thu", "Fri"],
                "open": "08:00",
                "close": "17:00",
            },
        },
        "closures": [
            {
                "group": "forex",
                "name": "Christmas Day",
                "start": "2025-12-24T16:59",
                "end": "2025-12-25T17:05",
            }
        ],
    }
    document.update(overrides)
    return document


def _ny(year, month, day, hour, minute=0):
    return NEW_YORK.localize(datetime(year, month, day, hour, minute)).astimezone(UTC)


@pytest.fixture(autouse=True)
def _reset_calendar():
    set_active_calendar(None)
    yield
    set_active_calendar(None)


def test_holiday_closure_and_reopen():
    calendar = build_calendar(_document(), now=datetime(2025, 12, 1, tzinfo=UTC))

    closed = group_schedule("forex", _ny(2025, 12, 25, 12), calendar=calendar)
    assert closed["open"] is False
    assert closed["closureReason"] == "holiday"
    assert closed["holidayName"] == "Christmas Day"
    assert closed["nextTransitionAt"] == _ny(2025, 12, 25, 17, 5)

    reopened = group_schedule("forex", _ny(2025, 12, 25, 18), calendar=calendar)
    assert reopened["open"] is True


def test_regular_day_is_open_and_weekend_is_closed():
    calendar = build_calendar(_document(), now=datetime(2025, 12, 1, tzinfo=UTC))

    assert group_schedule("forex", _ny(2025, 12, 3, 10), calendar=calendar)["open"] is True
    weekend = group_schedule("forex", _ny(2025, 12, 6, 12), calendar=calendar)
    assert weekend["open"] is False
    assert weekend["closureReason"] == "weekend"


def test_daily_break_is_merged_for_market_status_but_exact_per_instrument():
    calendar = build_calendar(_document(), now=datetime(2025, 12, 1, tzinfo=UTC))
    during_break = _ny(2025, 12, 3, 17, 1)

    assert group_schedule("forex", during_break, calendar=calendar)["open"] is True
    exact = group_schedule(
        "forex", during_break, calendar=calendar, merge_short_breaks=False
    )
    assert exact["open"] is False


def test_try_pairs_follow_their_own_hours():
    set_active_calendar(build_calendar(_document(), now=datetime(2025, 12, 1, tzinfo=UTC)))
    assert instrument_group("USD_TRY") == "forex_try"
    assert instrument_group("EUR_USD") == "forex"
    assert instrument_group("XAU_USD") == "metals"

    berlin = pytz.timezone("Europe/Berlin")
    morning = berlin.localize(datetime(2025, 12, 3, 7)).astimezone(UTC)
    midday = berlin.localize(datetime(2025, 12, 3, 12)).astimezone(UTC)
    assert instrument_schedule("USD_TRY", morning)["open"] is False
    assert instrument_schedule("USD_TRY", midday)["open"] is True


@pytest.mark.parametrize(
    ("mutation", "fragment"),
    [
        ({"schemaVersion": 2}, "schemaVersion"),
        ({"weekly": {}}, "weekly.forex"),
        ({"validUntil": "not-a-date"}, "validUntil"),
        ({"closures": "nope"}, "closures"),
        (
            {
                "closures": [
                    {"group": "forex", "start": "2025-12-25T10:00", "end": "2025-12-24T10:00"}
                ]
            },
            "end must be after start",
        ),
        (
            {"closures": [{"group": "bonds", "start": "2025-12-24T10:00", "end": "2025-12-25T10:00"}]},
            "group",
        ),
    ],
)
def test_invalid_documents_are_rejected_with_useful_issues(mutation, fragment):
    with pytest.raises(MarketCalendarError) as error:
        build_calendar(_document(**mutation))
    assert any(fragment in issue for issue in error.value.issues)


def test_parse_tolerates_markdown_fences_and_reports_bad_json():
    text = "Here you go:\n```json\n" + json.dumps(_document()) + "\n```\n"
    assert parse_calendar_text(text)["schemaVersion"] == 1

    with pytest.raises(MarketCalendarError) as error:
        parse_calendar_text('{"schemaVersion": 1,}')
    assert "not valid JSON" in str(error.value)

    with pytest.raises(MarketCalendarError):
        parse_calendar_text("   ")


def test_save_load_roundtrip_and_summary(tmp_path):
    calendar = build_calendar(_document(), now=datetime(2025, 12, 1, tzinfo=UTC))
    path = tmp_path / "calendar.json"
    save_market_calendar(path, calendar)

    loaded = load_market_calendar(path)
    assert loaded is not None
    assert loaded.closures == calendar.closures
    summary = calendar_summary(loaded, now=datetime(2026, 12, 1, tzinfo=UTC))
    assert summary["status"] == "expiring"
    expired = calendar_summary(loaded, now=datetime(2027, 2, 1, tzinfo=UTC))
    assert expired["status"] == "expired"
    assert calendar_summary(None)["status"] == "built_in"
    assert load_market_calendar(tmp_path / "missing.json") is None


def test_is_market_closed_reason_matches_broker_messages():
    assert is_market_closed_reason("EUR_USD is not currently tradeable")
    assert not is_market_closed_reason("Insufficient margin")
