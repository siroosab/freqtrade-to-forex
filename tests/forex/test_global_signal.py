from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from freqtrade.forex.global_signal import (
    advance_global_signal_entry_tracking,
    global_signal_active_transition,
    global_signal_ema_band_positions,
    global_signal_ema_band_series,
    global_signal_ema_gate_points,
    global_signal_history,
    global_signal_regime_allows_side,
    global_signal_transition_allowed_by_regime,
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


def test_regime_gate_rejects_countertrend_entries_but_keeps_signal_exits() -> None:
    points = _points("SHORT", "SHORT", "LONG", "LONG", "SHORT", "SHORT")
    regime_points = _points("SHORT", "SHORT", "SHORT", "SHORT", "SHORT", "SHORT")
    transitions = global_signal_transitions(points, min_zone_candles=2)

    assert not global_signal_transition_allowed_by_regime(
        transitions[0],
        regime_points,
    )
    assert global_signal_transition_allowed_by_regime(
        transitions[1],
        regime_points,
    )
    assert global_signal_regime_allows_side(regime_points, "SHORT")
    assert not global_signal_regime_allows_side(regime_points, "LONG")
    assert not global_signal_regime_allows_side([], "SHORT")

    markers = global_signal_history(
        points,
        [1.0] * len(points),
        2,
        regime_points,
    )
    assert [marker["signalType"] for marker in markers] == ["entry_short"]
    assert markers[0]["index"] == 5


def test_counter_regime_signal_exit_does_not_queue_a_new_entry() -> None:
    points = _points("SHORT", "SHORT", "LONG", "LONG", "SHORT", "SHORT")
    regime_points = _points("LONG", "LONG", "LONG", "LONG", "LONG", "LONG")

    markers = global_signal_history(
        points,
        [1.0, 1.0, 1.0, 1.1, 1.2, 1.3],
        2,
        regime_points,
    )

    assert [marker["signalType"] for marker in markers] == [
        "entry_long",
        "exit_long",
    ]
    assert markers[1]["index"] == 4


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
        ({"globalSignalLongThresholdPercent": True}, "number between 0 and 100"),
        ({"globalSignalLongThresholdPercent": 100.1}, "number between 0 and 100"),
        ({"globalSignalShortThresholdPercent": float("nan")}, "number between 0 and 100"),
        (
            {
                "globalSignalLongThresholdPercent": 45,
                "globalSignalShortThresholdPercent": 55,
            },
            "long threshold must be greater",
        ),
        ({"globalSignalExitMode": "unknown"}, "must be normal or signal"),
        ({"globalSignalMinZoneCandles": True}, "integer between 1 and 1000"),
        ({"globalSignalMinZoneCandles": 1001}, "integer between 1 and 1000"),
        ({"globalSignalEntryMode": "unknown"}, "must be immediate or trailing"),
        ({"globalSignalEntryTrackingSeconds": 14}, "integer between 15 and 3600"),
        ({"globalSignalEntryTrackingSeconds": True}, "integer between 15 and 3600"),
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
        "long_threshold_percent": 55.0,
        "short_threshold_percent": 45.0,
        "exit_mode": "normal",
        "min_zone_candles": 15,
        "entry_mode": "trailing",
        "entry_tracking_seconds": 900,
    }


@pytest.mark.parametrize(
    ("primary", "auxiliary"),
    [("M5", "M5"), ("M5", "M15"), ("5m", "15m")],
)
def test_global_signal_supports_five_minute_primary_timeframe(
    primary: str,
    auxiliary: str,
) -> None:
    settings = validate_global_signal_settings(
        {
            "globalSignalPrimaryTimeframe": primary,
            "globalSignalAuxiliaryTimeframe": auxiliary,
        }
    )

    assert settings["primary_timeframe"] == "M5"


def test_global_signal_ema_band_position_uses_completed_daily_ema_and_clamps() -> None:
    daily = [
        {
            "date": (datetime(2026, 1, 1, tzinfo=UTC) + timedelta(days=index)).isoformat(),
            "high": 110,
            "low": 90,
        }
        for index in range(7)
    ]
    daily.append({
        "date": "2026-01-08T00:00:00+00:00",
        "high": 1000,
        "low": 1,
        "complete": False,
    })
    positions = global_signal_ema_band_positions(
        [100, 101, 99, 120, 80],
        ["2026-01-08T00:00:00Z"] * 5,
        daily,
    )

    assert positions == [50, 55, 45, 100, 0]
    assert [
        point["side"]
        for point in global_signal_ema_gate_points(positions, 55, 45)
    ] == ["NEUTRAL", "NEUTRAL", "NEUTRAL", "LONG", "SHORT"]


def test_global_signal_ema_band_series_tracks_completed_band_at_each_close() -> None:
    daily = [
        {
            "date": (datetime(2026, 1, 1, tzinfo=UTC) + timedelta(days=index)).isoformat(),
            "high": 120 if index == 7 else 110,
            "low": 80 if index == 7 else 90,
        }
        for index in range(8)
    ]
    daily.append({
        "date": "2026-01-09T00:00:00+00:00",
        "high": 1000,
        "low": 1,
        "complete": False,
    })

    assert global_signal_ema_band_series(
        [
            "2026-01-01T00:00:00Z",
            "2026-01-07T00:00:00Z",
            "2026-01-08T00:00:00Z",
        ],
        "D",
        daily,
    ) == [
        None,
        (Decimal(110), Decimal(90)),
        (Decimal("112.5"), Decimal("87.5")),
    ]


def test_global_signal_ema_band_requires_seven_completed_daily_candles() -> None:
    with pytest.raises(ValueError, match="seven completed daily candles"):
        global_signal_ema_band_positions(
            [100],
            ["2026-01-08T00:00:00Z"],
            [
                {
                    "date": (datetime(2026, 1, 1, tzinfo=UTC) + timedelta(days=index)).isoformat(),
                    "high": 110,
                    "low": 90,
                }
                for index in range(6)
            ],
        )


def _minute_history(start: str = "2026-10-13T11:40:00Z") -> list[dict[str, str]]:
    start_time = datetime.fromisoformat(start.replace("Z", "+00:00"))
    return [
        {
            "date": (start_time + timedelta(minutes=index)).isoformat(),
            "open": "1.1000",
            "high": "1.1002",
            "low": "1.0998",
            "close": "1.1000",
        }
        for index in range(20)
    ]


def test_short_trailing_requires_full_retracement_and_a_later_m1_low_break() -> None:
    now = datetime(2026, 10, 13, 12, 0, tzinfo=UTC)
    history = _minute_history()
    tracking, triggered = advance_global_signal_entry_tracking(
        None,
        side="SHORT",
        signal_time="2026-10-13T11:45:00Z",
        bid="1.1000",
        ask="1.1001",
        pip_size="0.0001",
        minute_candles=history,
        tracking_seconds=300,
        settings_key="M15|H1|normal|10|trailing|300|minute-candle-v1",
        now=now,
        quote_time="2026-10-13T12:00:00Z",
        display_precision=5,
    )
    assert not triggered

    tracking, triggered = advance_global_signal_entry_tracking(
        tracking,
        side="SHORT",
        signal_time="2026-10-13T11:45:00Z",
        bid="1.1020",
        ask="1.1021",
        pip_size=None,
        minute_candles=[
            *history,
            {
                "date": "2026-10-13T12:00:00Z",
                "high": "1.1018",
                "low": "1.1017",
                "close": "1.1018",
            },
        ],
        tracking_seconds=300,
        settings_key="M15|H1|normal|10|trailing|300|minute-candle-v1",
        now=now + timedelta(minutes=1, seconds=15),
        quote_time="2026-10-13T12:01:15Z",
        display_precision=5,
    )
    assert not triggered

    tracking, triggered = advance_global_signal_entry_tracking(
        tracking,
        side="SHORT",
        signal_time="2026-10-13T11:45:00Z",
        bid="1.1015",
        ask="1.1016",
        pip_size=None,
        minute_candles=[
            *history,
            {
                "date": "2026-10-13T12:00:00Z",
                "high": "1.1018",
                "low": "1.1018",
                "close": "1.1018",
            },
            {
                "date": "2026-10-13T12:01:00Z",
                "high": "1.1020",
                "low": "1.1019",
                "close": "1.1019",
            },
        ],
        tracking_seconds=300,
        settings_key="M15|H1|normal|10|trailing|300|minute-candle-v1",
        now=now + timedelta(minutes=2, seconds=15),
        quote_time="2026-10-13T12:02:15Z",
        display_precision=5,
    )
    assert not triggered
    assert tracking["adaptiveDistance"] == "0.0004"

    tracking, triggered = advance_global_signal_entry_tracking(
        tracking,
        side="SHORT",
        signal_time="2026-10-13T11:45:00Z",
        bid="1.1015",
        ask="1.1016",
        pip_size=None,
        minute_candles=[
            *history,
            {
                "date": "2026-10-13T12:00:00Z",
                "high": "1.1018",
                "low": "1.1018",
                "close": "1.1018",
            },
            {
                "date": "2026-10-13T12:01:00Z",
                "high": "1.1020",
                "low": "1.1019",
                "close": "1.1019",
            },
            {
                "date": "2026-10-13T12:02:00Z",
                "high": "1.1018",
                "low": "1.1014",
                "close": "1.1015",
            },
        ],
        tracking_seconds=300,
        settings_key="M15|H1|normal|10|trailing|300|minute-candle-v1",
        now=now + timedelta(minutes=3, seconds=15),
        quote_time="2026-10-13T12:03:15Z",
        display_precision=5,
    )

    assert triggered
    assert tracking["bestPrice"] == "1.1020"
    assert tracking["adaptiveDistance"] == "0.0004"


def test_long_trailing_requires_full_retracement_and_a_later_m1_high_break() -> None:
    now = datetime(2026, 10, 13, 12, 0, tzinfo=UTC)
    history = _minute_history()
    tracking, triggered = advance_global_signal_entry_tracking(
        None,
        side="LONG",
        signal_time="2026-10-13T11:45:00Z",
        bid="1.1001",
        ask="1.1002",
        pip_size="0.0001",
        minute_candles=history,
        tracking_seconds=300,
        settings_key="M15|H1|normal|10|trailing|300|minute-candle-v1",
        now=now,
        quote_time="2026-10-13T12:00:00Z",
        display_precision=5,
    )
    assert not triggered

    tracking, triggered = advance_global_signal_entry_tracking(
        tracking,
        side="LONG",
        signal_time="2026-10-13T11:45:00Z",
        bid="1.0989",
        ask="1.0990",
        pip_size=None,
        minute_candles=[
            *history,
            {
                "date": "2026-10-13T12:00:00Z",
                "high": "1.1002",
                "low": "1.0995",
                "close": "1.0997",
            },
        ],
        tracking_seconds=300,
        settings_key="M15|H1|normal|10|trailing|300|minute-candle-v1",
        now=now + timedelta(minutes=1, seconds=15),
        quote_time="2026-10-13T12:01:15Z",
        display_precision=5,
    )
    assert not triggered

    tracking, triggered = advance_global_signal_entry_tracking(
        tracking,
        side="LONG",
        signal_time="2026-10-13T11:45:00Z",
        bid="1.0994",
        ask="1.0995",
        pip_size=None,
        minute_candles=[
            *history,
            {
                "date": "2026-10-13T12:00:00Z",
                "high": "1.1002",
                "low": "1.0995",
                "close": "1.0997",
            },
            {
                "date": "2026-10-13T12:01:00Z",
                "high": "1.1000",
                "low": "1.0992",
                "close": "1.0999",
            },
        ],
        tracking_seconds=300,
        settings_key="M15|H1|normal|10|trailing|300|minute-candle-v1",
        now=now + timedelta(minutes=2, seconds=15),
        quote_time="2026-10-13T12:02:15Z",
        display_precision=5,
    )
    assert not triggered

    tracking, triggered = advance_global_signal_entry_tracking(
        tracking,
        side="LONG",
        signal_time="2026-10-13T11:45:00Z",
        bid="1.0993",
        ask="1.0994",
        pip_size=None,
        minute_candles=[
            *history,
            {
                "date": "2026-10-13T12:00:00Z",
                "high": "1.1002",
                "low": "1.0995",
                "close": "1.0997",
            },
            {
                "date": "2026-10-13T12:01:00Z",
                "high": "1.1000",
                "low": "1.0992",
                "close": "1.0999",
            },
            {
                "date": "2026-10-13T12:02:00Z",
                "high": "1.1003",
                "low": "1.0991",
                "close": "1.1003",
            },
        ],
        tracking_seconds=300,
        settings_key="M15|H1|normal|10|trailing|300|minute-candle-v1",
        now=now + timedelta(minutes=3, seconds=15),
        quote_time="2026-10-13T12:03:15Z",
        display_precision=5,
    )

    assert triggered
    assert tracking["bestPrice"] == "1.0990"
    assert tracking["adaptiveDistance"] == "0.0004"


def test_long_trailing_entry_waits_for_confirmed_upward_reversal() -> None:
    now = datetime(2026, 10, 13, 12, 0, tzinfo=UTC)
    tracking, triggered = advance_global_signal_entry_tracking(
        None,
        side="LONG",
        signal_time="2026-10-13T11:45:00Z",
        bid="1.1001",
        ask="1.1002",
        pip_size="0.0001",
        minute_candles=_minute_history(),
        tracking_seconds=180,
        settings_key="M15|H1|signal|10|trailing|180|minute-candle-v1",
        now=now,
        quote_time="2026-10-13T12:00:00Z",
        display_precision=5,
    )
    assert not triggered
    assert tracking["bestPrice"] == "1.1002"
    assert tracking["triggerPrice"] == "1.1006"
    assert tracking["adaptiveDistance"] == "0.0004"

    tracking, triggered = advance_global_signal_entry_tracking(
        tracking,
        side="LONG",
        signal_time="2026-10-13T11:45:00Z",
        bid="1.1002",
        ask="1.1003",
        pip_size=None,
        minute_candles=_minute_history(),
        tracking_seconds=180,
        settings_key="M15|H1|signal|10|trailing|180|minute-candle-v1",
        now=now + timedelta(seconds=15),
        quote_time="2026-10-13T12:00:15Z",
        display_precision=5,
    )

    assert not triggered
    assert tracking["status"] == "tracking"
    assert tracking["currentPrice"] == "1.1003"


def test_short_trailing_entry_ignores_a_shallow_pullback() -> None:
    now = datetime(2026, 10, 13, 12, 0, tzinfo=UTC)
    tracking, triggered = advance_global_signal_entry_tracking(
        None,
        side="SHORT",
        signal_time="2026-10-13T11:45:00Z",
        bid="1.1000",
        ask="1.1001",
        pip_size=Decimal("0.0001"),
        minute_candles=_minute_history(),
        tracking_seconds=180,
        settings_key="M15|H1|normal|10|trailing|180|minute-candle-v1",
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
        ask="1.1000",
        pip_size=None,
        minute_candles=_minute_history(),
        tracking_seconds=180,
        settings_key="M15|H1|normal|10|trailing|180|minute-candle-v1",
        now=now + timedelta(seconds=15),
        quote_time="2026-10-13T12:00:15Z",
        display_precision=5,
    )

    assert not triggered
    assert tracking["bestPrice"] == "1.1000"
    assert tracking["triggerPrice"] == "1.0996"
    assert tracking["adaptiveDistance"] == "0.0004"


def test_trailing_entry_uses_completed_minute_extreme_and_robust_distance() -> None:
    now = datetime(2026, 10, 13, 12, 0, tzinfo=UTC)
    tracking, _ = advance_global_signal_entry_tracking(
        None,
        side="LONG",
        signal_time="2026-10-13T11:45:00Z",
        bid="1.1001",
        ask="1.1002",
        pip_size="0.0001",
        minute_candles=_minute_history(),
        tracking_seconds=180,
        settings_key="M15|H1|normal|10|trailing|180|minute-candle-v1",
        now=now,
        quote_time="2026-10-13T12:00:00Z",
        display_precision=5,
    )
    minute_candles = [
        *_minute_history(),
        {
            "date": "2026-10-13T12:01:00Z",
            "high": "1.1005",
            "low": "1.0990",
        },
    ]

    tracking, triggered = advance_global_signal_entry_tracking(
        tracking,
        side="LONG",
        signal_time="2026-10-13T11:45:00Z",
        bid="1.1001",
        ask="1.1002",
        pip_size=None,
        minute_candles=minute_candles,
        tracking_seconds=180,
        settings_key="M15|H1|normal|10|trailing|180|minute-candle-v1",
        now=now + timedelta(minutes=2),
        quote_time="2026-10-13T12:02:00Z",
        display_precision=5,
    )

    assert not triggered
    assert tracking["bestPrice"] == "1.0990"
    assert tracking["adaptiveDistance"] == "0.0004"
    assert tracking["samples"][-1]["adaptiveDistance"] == "0.0004"


def test_global_signal_ema_band_does_not_use_an_uncompleted_daily_close_early() -> None:
    daily = [
        {
            "date": (datetime(2026, 1, 1, tzinfo=UTC) + timedelta(days=index)).isoformat(),
            "high": 110,
            "low": 90,
        }
        for index in range(7)
    ]
    daily.append({
        "date": "2026-01-08T00:00:00+00:00",
        "high": 130,
        "low": 110,
    })

    positions = global_signal_ema_band_positions(
        [100, 100],
        ["2026-01-08T12:00:00Z", "2026-01-09T00:00:00Z"],
        daily,
    )

    assert positions == [50, 25]


@pytest.mark.parametrize(
    ("side", "last_close", "bid", "ask", "expected_trigger"),
    [
        ("LONG", "1.1006", "1.1007", "1.1008", True),
        ("LONG", "1.1005", "1.1005", "1.1006", False),
        ("SHORT", "1.0994", "1.0992", "1.0993", True),
        ("SHORT", "1.0995", "1.0994", "1.0995", False),
    ],
)
def test_sharp_move_uses_the_three_candle_threshold(
    side: str,
    last_close: str,
    bid: str,
    ask: str,
    expected_trigger: bool,
) -> None:
    now = datetime(2026, 10, 13, 12, 3, tzinfo=UTC)
    history = _minute_history()
    recent = [
        ("1.1000", "1.1002"),
        ("1.1002", "1.1004"),
        ("1.1004", last_close),
    ]
    for index, (opening, close) in enumerate(recent, start=20):
        candle_open = datetime(2026, 10, 13, 12, 0, tzinfo=UTC) + timedelta(
            minutes=index - 20
        )
        history.append({
            "date": candle_open.isoformat(),
            "open": opening,
            "high": max(opening, close),
            "low": min(opening, close),
            "close": close,
        })

    tracking, triggered = advance_global_signal_entry_tracking(
        None,
        side=side,
        signal_time="2026-10-13T11:45:00Z",
        bid=bid,
        ask=ask,
        pip_size="0.0001",
        minute_candles=history,
        tracking_seconds=1,
        settings_key="M15|H1|H4|normal|10|trailing|minute-candle-v3",
        now=now,
        quote_time=now.isoformat(),
        display_precision=5,
    )

    assert triggered is expected_trigger
    assert tracking["status"] == ("triggered" if expected_trigger else "tracking")
    assert tracking.get("entryTrigger") == (
        "sharp_momentum" if expected_trigger else None
    )


def test_trailing_entry_keeps_tracking_after_the_old_timeout() -> None:
    now = datetime(2026, 10, 13, 12, 0, tzinfo=UTC)
    tracking, _ = advance_global_signal_entry_tracking(
        None,
        side="LONG",
        signal_time="2026-10-13T11:45:00Z",
        bid="1.1000",
        ask="1.1002",
        pip_size="0.0001",
        minute_candles=_minute_history(),
        tracking_seconds=180,
        settings_key="M15|H1|normal|10|trailing|180|minute-candle-v1",
        now=now,
        quote_time="2026-10-13T12:00:00Z",
        display_precision=5,
    )

    still_tracking, triggered = advance_global_signal_entry_tracking(
        tracking,
        side="LONG",
        signal_time="2026-10-13T11:45:00Z",
        bid="1.1000",
        ask="1.1002",
        pip_size=None,
        minute_candles=_minute_history(),
        tracking_seconds=180,
        settings_key="M15|H1|normal|10|trailing|180|minute-candle-v1",
        now=now + timedelta(days=2),
        quote_time="2026-10-15T12:00:00Z",
        display_precision=5,
    )
    assert not triggered
    assert still_tracking["status"] == "tracking"
    assert still_tracking["startedAt"] == tracking["startedAt"]
    assert "expiresAt" not in still_tracking

    cancelled, triggered = advance_global_signal_entry_tracking(
        tracking,
        side="LONG",
        signal_time="2026-10-13T11:45:00Z",
        bid="1.1000",
        ask="1.1002",
        pip_size=None,
        minute_candles=_minute_history(),
        tracking_seconds=180,
        settings_key="M15|H1|normal|10|trailing|180|minute-candle-v1|changed",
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
        minute_candles=_minute_history(),
        tracking_seconds=180,
        settings_key="M30|H1|normal|10|trailing|180|minute-candle-v1",
        now=now + timedelta(seconds=15),
        quote_time="2026-10-13T12:00:15Z",
        display_precision=5,
    )
    assert not triggered
    assert changed_filter["status"] == "cancelled"
    assert changed_filter["cancelReason"] == "settings_changed"
