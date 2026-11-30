from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from freqtrade.forex.global_signal import (
    advance_global_signal_entry_tracking,
    global_signal_active_transition,
    global_signal_history,
    global_signal_transitions,
    validate_global_signal_settings,
)


def _points(*sides: str) -> list[dict[str, str]]:
    return [
        {"side": side, "endTime": f"2026-01-01T00:{index:02}:00Z"}
        for index, side in enumerate(sides)
    ]


def test_global_signal_requires_minimum_prior_zone_duration() -> None:
    points = _points(*(["LONG"] * 9), "SHORT", *(["SHORT"] * 3))

    assert global_signal_transitions(points, min_zone_candles=10) == []

    points = _points(*(["LONG"] * 10), "SHORT")
    assert global_signal_transitions(points, min_zone_candles=10) == [
        {"index": 10, "side": "SHORT", "previous_side": "LONG"}
    ]


def test_neutral_zone_resets_duration_and_does_not_create_transition() -> None:
    points = _points(*(["LONG"] * 10), "NEUTRAL", *(["SHORT"] * 12))

    assert global_signal_transitions(points, min_zone_candles=10) == []


def test_active_transition_does_not_survive_an_unqualified_zone_change() -> None:
    points = _points(
        *(["SHORT"] * 10),
        *(["LONG"] * 10),
        *(["SHORT"] * 3),
        *(["LONG"] * 4),
    )

    assert global_signal_active_transition(points, 10) is None


def test_signal_exit_waits_for_profit_and_enters_on_following_candle() -> None:
    sides = ["SHORT"] * 10 + ["LONG"] * 10 + ["SHORT"] * 10 + ["LONG"] * 5
    points = _points(*sides)
    losing_markers = global_signal_history(points, [1.0] * len(points), 10)
    assert [marker["signalType"] for marker in losing_markers] == [
        "entry_long",
        "entry_short",
        "entry_long",
    ]
    assert losing_markers[0]["index"] == 11
    assert losing_markers[1]["blockedReason"] == "open_position"
    assert losing_markers[2]["blockedReason"] == "open_position"

    prices = [1.0] * len(points)
    prices[20] = 0.9
    prices[21:] = [1.1] * (len(points) - 21)
    profitable_markers = global_signal_history(points, prices, 10)
    assert [marker["signalType"] for marker in profitable_markers] == [
        "entry_long",
        "entry_short",
        "exit_long",
        "entry_short",
        "entry_long",
    ]
    assert profitable_markers[1]["blockedReason"] == "open_position"
    assert profitable_markers[2]["profitPercent"] > 0
    assert profitable_markers[3]["index"] == profitable_markers[2]["index"] + 1
    assert profitable_markers[4]["blockedReason"] == "open_position"


def test_signal_history_matches_each_exit_to_its_entry_from_the_chart_end() -> None:
    points = _points(
        *(["SHORT"] * 10),
        *(["LONG"] * 10),
        *(["SHORT"] * 10),
        *(["LONG"] * 5),
    )
    prices = [1.0] * len(points)
    prices[20] = 1.1
    prices[21] = 1.2
    prices[30] = 1.1

    markers = global_signal_history(points, prices, 10)

    assert [marker["signalType"] for marker in markers] == [
        "entry_long",
        "exit_long",
        "entry_short",
        "exit_short",
        "entry_long",
    ]
    assert [marker["index"] for marker in markers] == [11, 20, 21, 30, 31]
    assert markers[1]["profitPercent"] == pytest.approx(10)
    assert markers[3]["profitPercent"] == pytest.approx(100 / 12)


@pytest.mark.parametrize(
    ("override", "message"),
    [
        ({"globalSignalEnabled": 1}, "must be a boolean"),
        ({"globalSignalExitMode": []}, "must be normal or signal"),
        ({"globalSignalPrimaryTimeframe": "invalid"}, "timeframe"),
        (
            {
                "globalSignalPrimaryTimeframe": "H1",
                "globalSignalAuxiliaryTimeframe": "M15",
            },
            "equal to or higher",
        ),
        ({"globalSignalExitMode": "unknown"}, "must be normal or signal"),
        ({"globalSignalMinZoneCandles": True}, "integer between 1 and 1000"),
        ({"globalSignalMinZoneCandles": 1001}, "integer between 1 and 1000"),
        ({"globalSignalEntryMode": "unknown"}, "must be immediate or trailing"),
        ({"globalSignalEntryTrackingSeconds": 14}, "integer between 15 and 3600"),
        ({"globalSignalEntryTrackingSeconds": True}, "integer between 15 and 3600"),
        ({"globalSignalEntryRetracementPips": "NaN"}, "positive number"),
        ({"globalSignalEntryRetracementPips": "1001"}, "positive number"),
    ],
)
def test_global_signal_settings_reject_invalid_values(override, message) -> None:
    with pytest.raises(ValueError, match=message):
        validate_global_signal_settings(override)


def test_global_signal_settings_have_safe_defaults() -> None:
    assert validate_global_signal_settings({}) == {
        "enabled": False,
        "primary_timeframe": "M15",
        "auxiliary_timeframe": "H1",
        "exit_mode": "normal",
        "min_zone_candles": 10,
        "entry_mode": "immediate",
        "entry_tracking_seconds": 180,
        "entry_retracement_pips": "10",
    }


def test_long_trailing_entry_tracks_lowest_ask_then_triggers_upward() -> None:
    now = datetime(2026, 10, 13, 12, 0, tzinfo=UTC)
    tracking, triggered = advance_global_signal_entry_tracking(
        None,
        side="LONG",
        signal_time="2026-10-13T11:45:00Z",
        bid="1.1000",
        ask="1.1002",
        pip_size="0.0001",
        tracking_seconds=180,
        retracement_distance_pips="1",
        settings_key="M15|H1|signal|10|trailing|180|1",
        now=now,
        quote_time="2026-10-13T12:00:00Z",
        display_precision=5,
    )
    assert not triggered
    assert tracking["bestPrice"] == "1.1002"
    assert tracking["triggerPrice"] == "1.1003"

    tracking, triggered = advance_global_signal_entry_tracking(
        tracking,
        side="LONG",
        signal_time="2026-10-13T11:45:00Z",
        bid="1.1001",
        ask="1.1003",
        pip_size=None,
        tracking_seconds=180,
        retracement_distance_pips="1",
        settings_key="M15|H1|signal|10|trailing|180|1",
        now=now + timedelta(seconds=15),
        quote_time="2026-10-13T12:00:15Z",
        display_precision=5,
    )

    assert triggered
    assert tracking["status"] == "triggered"
    assert tracking["currentPrice"] == "1.1003"


def test_short_trailing_entry_tracks_highest_bid_then_triggers_downward() -> None:
    now = datetime(2026, 10, 13, 12, 0, tzinfo=UTC)
    tracking, triggered = advance_global_signal_entry_tracking(
        None,
        side="SHORT",
        signal_time="2026-10-13T11:45:00Z",
        bid="1.1000",
        ask="1.1002",
        pip_size=Decimal("0.0001"),
        tracking_seconds=180,
        retracement_distance_pips="1",
        settings_key="M15|H1|normal|10|trailing|180|1",
        now=now,
        quote_time="2026-10-13T12:00:00Z",
        display_precision=5,
    )
    assert not triggered

    tracking, triggered = advance_global_signal_entry_tracking(
        tracking,
        side="SHORT",
        signal_time="2026-10-13T11:45:00Z",
        bid="1.0999",
        ask="1.1001",
        pip_size=None,
        tracking_seconds=180,
        retracement_distance_pips="1",
        settings_key="M15|H1|normal|10|trailing|180|1",
        now=now + timedelta(seconds=15),
        quote_time="2026-10-13T12:00:15Z",
        display_precision=5,
    )

    assert triggered
    assert tracking["bestPrice"] == "1.1000"
    assert tracking["triggerPrice"] == "1.0999"


def test_trailing_entry_expires_and_cancels_when_settings_change() -> None:
    now = datetime(2026, 10, 13, 12, 0, tzinfo=UTC)
    tracking, _ = advance_global_signal_entry_tracking(
        None,
        side="LONG",
        signal_time="2026-10-13T11:45:00Z",
        bid="1.1000",
        ask="1.1002",
        pip_size="0.0001",
        tracking_seconds=180,
        retracement_distance_pips="1",
        settings_key="M15|H1|normal|10|trailing|180|1",
        now=now,
        quote_time="2026-10-13T12:00:00Z",
        display_precision=5,
    )

    expired, triggered = advance_global_signal_entry_tracking(
        tracking,
        side="LONG",
        signal_time="2026-10-13T11:45:00Z",
        bid="1.1000",
        ask="1.1002",
        pip_size=None,
        tracking_seconds=180,
        retracement_distance_pips="1",
        settings_key="M15|H1|normal|10|trailing|180|1",
        now=now + timedelta(seconds=180),
        quote_time="2026-10-13T12:03:00Z",
        display_precision=5,
    )
    assert not triggered
    assert expired["status"] == "expired"

    cancelled, triggered = advance_global_signal_entry_tracking(
        tracking,
        side="LONG",
        signal_time="2026-10-13T11:45:00Z",
        bid="1.1000",
        ask="1.1002",
        pip_size=None,
        tracking_seconds=180,
        retracement_distance_pips="2",
        settings_key="M15|H1|normal|10|trailing|180|2",
        now=now + timedelta(seconds=15),
        quote_time="2026-10-13T12:00:15Z",
        display_precision=5,
    )
    assert not triggered
    assert cancelled["status"] == "cancelled"
    assert cancelled["cancelReason"] == "settings_changed"

    changed_filter, triggered = advance_global_signal_entry_tracking(
        tracking,
        side="LONG",
        signal_time="2026-10-13T11:45:00Z",
        bid="1.1000",
        ask="1.1002",
        pip_size=None,
        tracking_seconds=180,
        retracement_distance_pips="1",
        settings_key="M30|H1|normal|10|trailing|180|1",
        now=now + timedelta(seconds=15),
        quote_time="2026-10-13T12:00:15Z",
        display_precision=5,
    )
    assert not triggered
    assert changed_filter["status"] == "cancelled"
    assert changed_filter["cancelReason"] == "settings_changed"
