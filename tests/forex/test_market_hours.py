from datetime import UTC, datetime, timedelta, timezone

from freqtrade.forex.market_hours import market_open_cooldown, market_schedule


def test_fx_session_is_open_before_friday_close():
    status = market_schedule(datetime(2026, 10, 16, 20, 0, tzinfo=UTC))

    assert status["scheduledOpen"] is True
    assert status["nextTransition"] == "close"
    assert status["nextTransitionAt"] == "2026-10-16T21:00:00+00:00"


def test_fx_session_closes_on_friday_and_reopens_sunday():
    status = market_schedule(datetime(2026, 10, 16, 21, 30, tzinfo=UTC))

    assert status["scheduledOpen"] is False
    assert status["nextTransition"] == "open"
    assert status["nextTransitionAt"] == "2026-10-18T21:00:00+00:00"


def test_fx_schedule_uses_new_york_dst_for_sunday_open():
    status = market_schedule(datetime(2026, 3, 8, 20, 0, tzinfo=UTC))

    assert status["scheduledOpen"] is False
    assert status["nextTransitionAt"] == "2026-03-08T21:00:00+00:00"
    assert status["timezone"] == "Europe/London"
    assert "London time" in status["schedule"]


def test_fx_market_close_is_reported_in_london_local_time():
    status = market_schedule(datetime(2026, 10, 16, 20, 0, tzinfo=UTC))

    assert status["nextTransitionAt"] == "2026-10-16T21:00:00+00:00"
    assert "Friday 22:00 London time" in status["schedule"]


def test_fx_schedule_accounts_for_different_us_and_uk_dst_change_dates():
    status = market_schedule(datetime(2026, 10, 30, 20, 0, tzinfo=UTC))

    assert status["nextTransitionAt"] == "2026-10-30T21:00:00+00:00"
    assert "Friday 21:00 London time" in status["schedule"]


def test_fx_schedule_is_independent_of_input_timezone_and_naive_values_are_utc():
    utc_now = datetime(2026, 10, 16, 20, 0, tzinfo=UTC)
    tokyo_now = datetime(2026, 10, 17, 5, 0, tzinfo=timezone(timedelta(hours=9)))
    naive_utc_now = datetime(2026, 10, 16, 20, 0)

    assert market_schedule(tokyo_now) == market_schedule(utc_now)
    assert market_schedule(naive_utc_now) == market_schedule(utc_now)


def test_market_open_cooldown_is_active_for_first_hour():
    status = market_open_cooldown(datetime(2026, 10, 18, 21, 30, tzinfo=UTC))

    assert status["active"] is True
    assert status["openedAt"] == "2026-10-18T21:00:00+00:00"
    assert status["cooldownUntil"] == "2026-10-18T22:00:00+00:00"


def test_market_open_cooldown_expires_after_first_hour():
    status = market_open_cooldown(datetime(2026, 10, 18, 22, 0, tzinfo=UTC))

    assert status["active"] is False
    assert status["cooldownUntil"] is None
