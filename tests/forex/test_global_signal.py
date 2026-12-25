from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from freqtrade.forex.global_signal import (
    advance_global_signal_entry_tracking,
    estimate_global_signal_entry_breakeven,
    global_signal_active_transition,
    global_signal_ema7_allows_side,
    global_signal_ema7_position,
    global_signal_ema_band_series,
    global_signal_ema_close_series,
    global_signal_entry_momentum_allows_side,
    global_signal_extrema_analysis,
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

    assert [marker["signalType"] for marker in markers] == ["entry_long"]


def test_signal_exit_and_profit_require_the_reversal_ema_gate() -> None:
    points = _points("SHORT", "SHORT", "LONG", "LONG", "SHORT", "SHORT")
    prices = [1.0, 1.0, 1.0, 1.0, 1.1, 1.2]

    markers = global_signal_history(points, prices, 2, points)

    assert [marker["signalType"] for marker in markers] == [
        "entry_long",
        "exit_long",
        "entry_short",
    ]
    assert markers[1]["index"] == 4
    assert markers[1]["profitPercent"] == pytest.approx(10)


def test_signal_trailing_exit_marks_activation_without_closing_or_profit() -> None:
    points = _points("SHORT", "SHORT", "LONG", "LONG", "SHORT", "SHORT")

    markers = global_signal_history(
        points,
        [1.0, 1.0, 1.0, 1.0, 0.9, 0.8],
        2,
        points,
        exit_mode="signal_trailing",
    )

    assert [marker["signalType"] for marker in markers] == [
        "entry_long",
        "trailing_exit_long",
    ]
    assert markers[1]["index"] == 4
    assert "profitPercent" not in markers[1]


@pytest.mark.parametrize(
    ("override", "message"),
    [
        ({"globalSignalEnabled": 1}, "must be a boolean"),
        ({"globalSignalEma7FilterEnabled": 1}, "must be a boolean"),
        ({"globalSignalEntryMomentumFilterEnabled": 1}, "must be a boolean"),
        ({"globalSignalLossTrailingEnabled": 1}, "must be a boolean"),
        ({"globalSignalExtremaOrder": 0}, "integer between 1 and 100"),
        ({"globalSignalExtremaOrder": 101}, "integer between 1 and 100"),
        ({"globalSignalExtremaOrder": True}, "integer between 1 and 100"),
        (
            {"globalSignalExitMode": []},
            "must be normal, signal, or signal_trailing",
        ),
        ({"globalSignalPrimaryTimeframe": "invalid"}, "timeframe"),
        (
            {"globalSignalExitMode": "unknown"},
            "must be normal, signal, or signal_trailing",
        ),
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
        "ema7_filter_enabled": True,
        "entry_momentum_filter_enabled": False,
        "loss_trailing_enabled": False,
        "primary_timeframe": "M15",
        "extrema_order": 15,
        "exit_mode": "normal",
        "entry_mode": "trailing",
        "entry_tracking_seconds": 900,
    }
    assert validate_global_signal_settings(
        {"globalSignalExtremaOrder": 10}
    )["extrema_order"] == 10
    assert validate_global_signal_settings(
        {"globalSignalEma7FilterEnabled": False}
    )["ema7_filter_enabled"] is False
    assert validate_global_signal_settings(
        {"globalSignalEntryMomentumFilterEnabled": True}
    )["entry_momentum_filter_enabled"] is True
    assert validate_global_signal_settings(
        {"globalSignalLossTrailingEnabled": True}
    )["loss_trailing_enabled"] is True


@pytest.mark.parametrize(
    ("closes", "side", "allowed"),
    [
        (["1.0", "1.1", "1.2", "1.3"], "LONG", True),
        (["1.3", "1.2", "1.1", "1.0"], "SHORT", True),
        (["1.0", "1.1", "1.0", "1.2"], "LONG", False),
        (["1.3", "1.2", "1.2", "1.0"], "SHORT", False),
        (["1.0", "1.1", "1.2"], "LONG", False),
    ],
)
def test_global_signal_entry_momentum_requires_three_strict_advances(
    closes,
    side,
    allowed,
) -> None:
    assert global_signal_entry_momentum_allows_side(closes, side) is allowed


def test_global_signal_supports_five_minute_primary_timeframe() -> None:
    settings = validate_global_signal_settings(
        {"globalSignalPrimaryTimeframe": "5m"}
    )

    assert settings["primary_timeframe"] == "M5"


def test_daily_ema7_filter_allows_only_matching_side() -> None:
    assert global_signal_ema7_position("1.2", "1.1") == "LONG"
    assert global_signal_ema7_position("1.0", "1.1") == "SHORT"
    assert global_signal_ema7_position("1.1", "1.1") == "NEUTRAL"
    assert global_signal_ema7_allows_side("1.2", "1.1", "LONG")
    assert not global_signal_ema7_allows_side("1.2", "1.1", "SHORT")
    assert global_signal_ema7_allows_side("1.0", "1.1", "SHORT")
    assert not global_signal_ema7_allows_side("1.1", "1.1", "LONG")


def test_daily_ema7_filter_does_not_suppress_protective_reversal_exit() -> None:
    start = datetime(2026, 1, 1, tzinfo=UTC)
    closes = [110] * 10 + [90] + [110] * 10 + [120] + [100] * 10
    times = [
        (start + timedelta(hours=index)).isoformat()
        for index in range(len(closes))
    ]
    analysis = global_signal_extrema_analysis(closes, times, "H1", order=10)
    filter_points = [{"side": "LONG"} for _ in analysis["points"]]

    markers = global_signal_history(
        analysis["points"],
        [float(close) for close in closes],
        1,
        exit_mode="signal_trailing",
        entry_filter_points=filter_points,
    )

    assert [marker["signalType"] for marker in markers] == [
        "entry_long",
        "trailing_exit_long",
    ]
    assert markers[0]["pivotTime"] == times[10]
    assert markers[0]["confirmationTime"] == analysis["points"][13]["endTime"]


def test_global_signal_extrema_use_minimum_for_long_and_maximum_for_short() -> None:
    start = datetime(2026, 1, 1, tzinfo=UTC)
    order = 10
    closes = [100] * order + [90] + [100] * order + [110] + [100] * order
    times = [
        (start + timedelta(hours=index)).isoformat()
        for index in range(len(closes))
    ]

    analysis = global_signal_extrema_analysis(closes, times, "H1", order=order)

    assert analysis["points"][12]["extremumSide"] is None
    assert analysis["points"][13]["extremumSide"] == "LONG"
    assert analysis["points"][13]["pivotTime"] == times[10]
    assert analysis["points"][13]["pivotPrice"] == "90"
    assert analysis["points"][13]["confirmedAt"] == analysis["points"][13]["endTime"]
    assert analysis["points"][23]["extremumSide"] is None
    assert analysis["points"][24]["extremumSide"] == "SHORT"
    assert analysis["points"][24]["pivotTime"] == times[21]
    assert analysis["points"][24]["pivotPrice"] == "110"
    assert analysis["currentSide"] == "SHORT"


def test_global_signal_order_ten_confirms_after_three_candles() -> None:
    start = datetime(2026, 1, 1, tzinfo=UTC)
    order = 10
    closes = [100] * order + [90] + [100] * 3
    times = [
        (start + timedelta(hours=index)).isoformat()
        for index in range(len(closes))
    ]

    analysis = global_signal_extrema_analysis(closes, times, "H1", order=order)

    assert analysis["points"][12]["extremumSide"] is None
    assert analysis["points"][13]["extremumSide"] == "LONG"


def test_odd_extrema_order_rounds_quarter_confirmation_candles_up() -> None:
    start = datetime(2026, 1, 1, tzinfo=UTC)
    closes = [100] * 15 + [90] + [100] * 4
    times = [
        (start + timedelta(hours=index)).isoformat()
        for index in range(len(closes))
    ]

    analysis = global_signal_extrema_analysis(closes, times, "H1", order=15)

    assert analysis["points"][18]["extremumSide"] is None
    assert analysis["points"][19]["extremumSide"] == "LONG"


def test_order_twenty_confirms_after_five_candles() -> None:
    start = datetime(2026, 1, 1, tzinfo=UTC)
    closes = [100] * 20 + [90] + [100] * 5
    times = [
        (start + timedelta(hours=index)).isoformat()
        for index in range(len(closes))
    ]

    analysis = global_signal_extrema_analysis(closes, times, "H1", order=20)

    assert analysis["points"][24]["extremumSide"] is None
    assert analysis["points"][25]["extremumSide"] == "LONG"


def test_larger_extrema_order_only_keeps_or_removes_confirmed_pivots() -> None:
    start = datetime(2026, 1, 1, tzinfo=UTC)
    closes = [100 + (index * 17) % 47 for index in range(250)]
    times = [
        (start + timedelta(hours=index)).isoformat()
        for index in range(len(closes))
    ]

    order_ten = global_signal_extrema_analysis(closes, times, "H1", order=10)
    order_fifteen = global_signal_extrema_analysis(closes, times, "H1", order=15)
    order_ten_pivots = {
        point["pivotTime"]
        for point in order_ten["points"]
        if point["extremumSide"] is not None
    }
    order_fifteen_pivots = {
        point["pivotTime"]
        for point in order_fifteen["points"]
        if point["extremumSide"] is not None
    }

    assert order_fifteen_pivots < order_ten_pivots


def test_entry_breakeven_uses_full_candles_and_spread_plus_one_pip() -> None:
    entry_time = datetime(2026, 12, 1, 12, 0, 30, tzinfo=UTC)
    tracking = {
        "side": "LONG",
        "completedAt": entry_time.isoformat(),
        "currentPrice": "1.1002",
        "entrySpread": "0.0002",
        "pipSize": "0.0001",
    }

    estimate = estimate_global_signal_entry_breakeven(
        tracking,
        [
            {"time": "2026-12-01T12:00:00Z", "high": "1.1010", "low": "1.1000"},
            {"time": "2026-12-01T12:01:00Z", "high": "1.1003", "low": "1.1000"},
            {"time": "2026-12-01T12:02:00Z", "high": "1.1004", "low": "1.1001"},
        ],
    )

    assert estimate["status"] == "reached"
    assert estimate["targetPrice"] == "1.1004"
    assert estimate["reachedAt"] == "2026-12-01T12:03:00+00:00"
    assert estimate["elapsedSeconds"] == 150


def test_entry_breakeven_excludes_trackers_that_never_cover_costs() -> None:
    tracking = {
        "side": "SHORT",
        "completedAt": "2026-12-01T12:00:00Z",
        "currentPrice": "1.1000",
        "entrySpread": "0.0002",
        "pipSize": "0.0001",
    }

    estimate = estimate_global_signal_entry_breakeven(
        tracking,
        [
            {"time": "2026-12-01T12:00:00Z", "high": "1.1000", "low": "1.0999"},
            {"time": "2026-12-01T12:01:00Z", "high": "1.1000", "low": "1.0999"},
        ],
        observation_seconds=120,
    )

    assert estimate["status"] == "not_reached"
    assert estimate["elapsedSeconds"] is None


def test_short_entry_breakeven_uses_favorable_low() -> None:
    tracking = {
        "side": "SHORT",
        "completedAt": "2026-12-01T12:00:00Z",
        "currentPrice": "1.1000",
        "entrySpread": "0.0002",
        "pipSize": "0.0001",
    }

    estimate = estimate_global_signal_entry_breakeven(
        tracking,
        [
            {"time": "2026-12-01T12:00:00Z", "high": "1.1000", "low": "1.0998"},
        ],
        observation_seconds=60,
    )

    assert estimate["status"] == "reached"
    assert estimate["targetPrice"] == "1.0998"


def test_global_signal_records_repeated_same_direction_extrema() -> None:
    start = datetime(2026, 1, 1, tzinfo=UTC)
    closes = [110] * 10 + [90] + [110] * 10 + [80] + [100] * 10
    times = [
        (start + timedelta(hours=index)).isoformat()
        for index in range(len(closes))
    ]
    analysis = global_signal_extrema_analysis(closes, times, "H1", order=10)

    transitions = global_signal_transitions(analysis["points"], 1)

    assert [transition["side"] for transition in transitions] == ["LONG", "LONG"]
    assert [transition["index"] for transition in transitions] == [13, 24]


def test_global_signal_extrema_are_strict_and_do_not_confirm_equal_plateaus() -> None:
    start = datetime(2026, 1, 1, tzinfo=UTC)
    closes = [100] * 10 + [90, 90] + [100] * 10
    times = [
        (start + timedelta(hours=index)).isoformat()
        for index in range(len(closes))
    ]

    analysis = global_signal_extrema_analysis(closes, times, "H1", order=10)

    assert not any(point["extremumSide"] for point in analysis["points"])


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


def test_global_signal_ema_close_series_uses_completed_daily_closes() -> None:
    daily = [
        {
            "date": (datetime(2026, 1, 1, tzinfo=UTC) + timedelta(days=index)).isoformat(),
            "close": 108 if index == 7 else 100,
        }
        for index in range(8)
    ]
    daily.append({
        "date": "2026-01-09T00:00:00+00:00",
        "close": 1000,
        "complete": False,
    })

    assert global_signal_ema_close_series(
        [
            "2026-01-01T00:00:00Z",
            "2026-01-07T00:00:00Z",
            "2026-01-08T00:00:00Z",
        ],
        "D",
        daily,
    ) == [None, Decimal(100), Decimal(102)]


def test_global_signal_cross_requires_seven_completed_daily_candles() -> None:
    with pytest.raises(ValueError, match="seven completed daily candles"):
        global_signal_ema_close_series(
            ["2026-01-08T00:00:00Z"],
            "D",
            [
                {
                    "date": (datetime(2026, 1, 1, tzinfo=UTC) + timedelta(days=index)).isoformat(),
                    "close": 100,
                }
                for index in range(6)
            ],
        )


def _minute_history(count: int = 220) -> list[dict[str, object]]:
    start = datetime(2026, 10, 13, 8, 0, tzinfo=UTC)
    return [
        {
            "date": (start + timedelta(minutes=index)).isoformat(),
            "open": "1.1000",
            "high": "1.1002",
            "low": "1.0998",
            "close": "1.1000",
            "complete": True,
        }
        for index in range(count)
    ]


def test_inverse_entry_waits_for_matching_completed_one_minute_supertrend(monkeypatch) -> None:
    direction = -1

    def set_supertrend(candles, atr_period, multiplier):
        assert atr_period == 10
        assert multiplier == 3.2
        candles["supertrend"] = 1.0995
        candles["st_dir"] = direction
        return candles

    monkeypatch.setattr("freqtrade.forex.global_signal.add_supertrend", set_supertrend)
    now = datetime(2026, 10, 13, 12, 0, tzinfo=UTC)
    tracking, triggered = advance_global_signal_entry_tracking(
        None,
        side="LONG",
        signal_time="2026-10-13T11:45:00Z",
        bid="1.1000",
        ask="1.1002",
        pip_size="0.0001",
        minute_candles=_minute_history(),
        tracking_seconds=900,
        settings_key="global|15|minute-supertrend-v2",
        now=now,
        quote_time=now.isoformat(),
        display_precision=5,
    )

    assert not triggered
    assert tracking["status"] == "tracking"
    assert tracking["supertrendSide"] == "SHORT"
    assert tracking["supertrendCandlesConfirmed"] == 0
    assert tracking["supertrendCandlesRemaining"] == 10
    assert tracking["trackingSeconds"] == 900
    assert tracking["expiresAt"] == "2026-10-13T12:15:00+00:00"
    assert tracking["samples"][-1]["supertrend"] == "1.0995"

    direction = 1
    tracking, triggered = advance_global_signal_entry_tracking(
        tracking,
        side="LONG",
        signal_time="2026-10-13T11:45:00Z",
        bid="1.1001",
        ask="1.1003",
        pip_size=None,
        minute_candles=_minute_history(),
        tracking_seconds=900,
        settings_key="global|15|minute-supertrend-v2",
        now=now + timedelta(minutes=1),
        quote_time="2026-10-13T12:01:00Z",
        display_precision=5,
    )

    assert triggered
    assert tracking["status"] == "triggered"
    assert tracking["entryTrigger"] == "supertrend_1m"
    assert tracking["supertrendSide"] == "LONG"
    assert tracking["supertrendCandlesConfirmed"] == 10
    assert tracking["supertrendCandlesRemaining"] == 0


def test_inverse_entry_counts_existing_valid_streak_and_waits_for_ten_candles(
    monkeypatch,
) -> None:
    def set_supertrend(candles, atr_period, multiplier):
        assert atr_period == 10
        assert multiplier == 3.2
        candles["supertrend"] = 1.0995
        candles["st_dir"] = candles["close"].map(
            lambda close: 1 if Decimal(str(close)) > Decimal("1.1000") else -1
        )
        return candles

    monkeypatch.setattr("freqtrade.forex.global_signal.add_supertrend", set_supertrend)
    now = datetime(2026, 10, 13, 12, 0, tzinfo=UTC)
    candles = _minute_history()
    for candle in candles[-9:]:
        candle["close"] = "1.1001"

    tracking, triggered = advance_global_signal_entry_tracking(
        None,
        side="LONG",
        signal_time="2026-10-13T11:45:00Z",
        bid="1.1000",
        ask="1.1002",
        pip_size="0.0001",
        minute_candles=candles,
        tracking_seconds=900,
        settings_key="global|15|minute-supertrend-v2",
        now=now,
        quote_time=now.isoformat(),
        display_precision=5,
    )

    assert not triggered
    assert tracking["status"] == "tracking"
    assert tracking["supertrendCandlesConfirmed"] == 9
    assert tracking["supertrendCandlesRemaining"] == 1

    for candle in candles[-10:]:
        candle["close"] = "1.1001"
    tracking, triggered = advance_global_signal_entry_tracking(
        tracking,
        side="LONG",
        signal_time="2026-10-13T11:45:00Z",
        bid="1.1000",
        ask="1.1002",
        pip_size=None,
        minute_candles=candles,
        tracking_seconds=900,
        settings_key="global|15|minute-supertrend-v2",
        now=now + timedelta(minutes=1),
        quote_time="2026-10-13T12:01:00Z",
        display_precision=5,
    )

    assert triggered
    assert tracking["status"] == "triggered"
    assert tracking["supertrendCandlesConfirmed"] == 10
    assert tracking["supertrendCandlesRemaining"] == 0


def test_inverse_entry_wait_ends_without_supertrend_confirmation(monkeypatch) -> None:
    def set_supertrend(candles, atr_period, multiplier):
        del atr_period, multiplier
        candles["supertrend"] = 1.0995
        candles["st_dir"] = -1
        return candles

    monkeypatch.setattr("freqtrade.forex.global_signal.add_supertrend", set_supertrend)
    now = datetime(2026, 10, 13, 12, 0, tzinfo=UTC)
    tracking, triggered = advance_global_signal_entry_tracking(
        None,
        side="LONG",
        signal_time="2026-10-13T11:45:00Z",
        bid="1.1000",
        ask="1.1002",
        pip_size="0.0001",
        minute_candles=_minute_history(),
        tracking_seconds=900,
        settings_key="global|15|minute-supertrend-v2",
        now=now,
        quote_time=now.isoformat(),
        display_precision=5,
    )
    assert not triggered

    ended, triggered = advance_global_signal_entry_tracking(
        tracking,
        side="LONG",
        signal_time="2026-10-13T11:45:00Z",
        bid="1.1000",
        ask="1.1002",
        pip_size=None,
        minute_candles=_minute_history(),
        tracking_seconds=900,
        settings_key="global|15|minute-supertrend-v2",
        now=now + timedelta(minutes=15),
        quote_time="2026-10-13T12:15:00Z",
        display_precision=5,
    )

    assert not triggered
    assert ended["status"] == "expired"
    assert ended["completedAt"] == "2026-10-13T12:15:00+00:00"


def test_inverse_entry_settings_change_rejects_the_active_tracker(monkeypatch) -> None:
    def set_supertrend(candles, atr_period, multiplier):
        del atr_period, multiplier
        candles["supertrend"] = 1.0995
        candles["st_dir"] = -1
        return candles

    monkeypatch.setattr("freqtrade.forex.global_signal.add_supertrend", set_supertrend)
    now = datetime(2026, 10, 13, 12, 0, tzinfo=UTC)
    tracking, _ = advance_global_signal_entry_tracking(
        None,
        side="LONG",
        signal_time="2026-10-13T11:45:00Z",
        bid="1.1000",
        ask="1.1002",
        pip_size="0.0001",
        minute_candles=_minute_history(),
        tracking_seconds=900,
        settings_key="global|15|minute-supertrend-v2",
        now=now,
        quote_time=now.isoformat(),
        display_precision=5,
    )

    rejected, triggered = advance_global_signal_entry_tracking(
        tracking,
        side="LONG",
        signal_time="2026-10-13T11:45:00Z",
        bid="1.1000",
        ask="1.1002",
        pip_size=None,
        minute_candles=_minute_history(),
        tracking_seconds=1800,
        settings_key="global|30|minute-supertrend-v2",
        now=now + timedelta(minutes=1),
        quote_time="2026-10-13T12:01:00Z",
        display_precision=5,
    )

    assert not triggered
    assert rejected["status"] == "cancelled"
    assert rejected["cancelReason"] == "settings_changed"


def test_global_signal_ema_close_uses_only_completed_daily_closes() -> None:
    daily = [
        {
            "date": (datetime(2026, 1, 1, tzinfo=UTC) + timedelta(days=index)).isoformat(),
            "close": 100,
        }
        for index in range(7)
    ]
    daily.append({
        "date": "2026-01-08T00:00:00+00:00",
        "close": 200,
    })

    values = global_signal_ema_close_series(
        ["2026-01-08T12:00:00Z", "2026-01-09T00:00:00Z"],
        "H1",
        daily,
    )

    assert values == [Decimal(100), Decimal(125)]
