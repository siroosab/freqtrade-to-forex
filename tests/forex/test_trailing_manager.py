from dataclasses import replace
from decimal import Decimal

import pandas as pd
import pytest

from freqtrade.forex.models import OandaCandle, OandaInstrument, OandaPrice
from freqtrade.forex.trailing_manager import (
    adaptive_trailing_distance,
    analyze_swing_structure,
    automatic_trailing_parameters,
    best_favorable_price,
    emergency_stop_price,
    favorable_profit_pips,
    global_stop_loss_extension_price,
    near_peak_profit_protection,
    position_protection_update,
    reconcile_broker_stop,
    trailing_direction_action,
    trailing_profile,
    trailing_time_multiplier,
    virtual_stop_from_trade_comment,
    virtual_stop_order_comment,
    virtual_stop_triggered,
)


@pytest.fixture
def instrument() -> OandaInstrument:
    return OandaInstrument(
        name="EUR_USD",
        display_name="EUR/USD",
        pip_location=-4,
        display_precision=5,
        trade_units_precision=0,
        minimum_trade_size=Decimal(1),
        minimum_trailing_stop_distance=Decimal("0.0002"),
    )


def _swing_candles(direction: str) -> pd.DataFrame:
    highs = [4.0] * 15
    lows = [2.5] * 15
    if direction == "LONG":
        swing_highs = (5.0, 6.0, 7.0)
        swing_lows = (1.0, 1.5, 2.0)
    else:
        swing_highs = (7.0, 6.0, 5.0)
        swing_lows = (2.0, 1.5, 1.0)
    for index, value in zip((2, 6, 10), swing_highs, strict=True):
        highs[index] = value
    for index, value in zip((4, 8, 12), swing_lows, strict=True):
        lows[index] = value
    return pd.DataFrame({
        "date": pd.date_range("2026-01-01", periods=len(highs), freq="h", tz="UTC"),
        "high": highs,
        "low": lows,
    })


@pytest.mark.parametrize(
    ("side", "trigger", "expected"),
    [
        ("BUY", "1.0950", Decimal("1.08500")),
        ("SELL", "1.1050", Decimal("1.11500")),
    ],
)
def test_emergency_stop_is_three_times_beyond_virtual_trigger(
    side: str,
    trigger: str,
    expected: Decimal,
) -> None:
    assert emergency_stop_price(
        Decimal("1.1000"),
        Decimal(trigger),
        side,
        5,
    ) == expected


@pytest.mark.parametrize(
    ("side", "bid", "ask", "expected"),
    [
        ("BUY", "1.0950", "1.0952", True),
        ("BUY", "1.0951", "1.0953", False),
        ("SELL", "1.1048", "1.1050", True),
        ("SELL", "1.1047", "1.1049", False),
    ],
)
def test_virtual_stop_uses_executable_exit_side(
    side: str,
    bid: str,
    ask: str,
    expected: bool,
) -> None:
    assert virtual_stop_triggered(
        side,
        Decimal(bid),
        Decimal(ask),
        Decimal("1.0950" if side == "BUY" else "1.1050"),
    ) is expected


def test_virtual_stop_marker_round_trips_price_and_daily_refresh_flag() -> None:
    comment = virtual_stop_order_comment(
        "entry-signal:global:M5",
        Decimal("1.09500"),
        refresh_daily_volatility=True,
    )

    assert virtual_stop_from_trade_comment({
        "tradeClientExtensions": {"comment": comment},
    }) == (Decimal("1.09500"), True)


@pytest.mark.parametrize(
    (
        "trade_side",
        "bid",
        "ask",
        "filter_direction",
        "daily_is_neutral",
        "already_extended",
        "expected",
    ),
    [
        ("LONG", "1.0960", "1.0962", "LONG", False, False, "1.09350"),
        ("SHORT", "1.1038", "1.1040", "SHORT", False, False, "1.10650"),
        ("LONG", "1.0960", "1.0962", None, True, False, "1.09350"),
        ("LONG", "1.09601", "1.09621", "LONG", False, False, None),
        ("LONG", "1.0960", "1.0962", "SHORT", False, False, None),
        ("LONG", "1.0960", "1.0962", None, False, False, None),
        ("LONG", "1.0960", "1.0962", "LONG", False, True, None),
    ],
)
def test_global_stop_loss_extension_requires_near_aligned_unextended_position(
    instrument: OandaInstrument,
    trade_side: str,
    bid: str,
    ask: str,
    filter_direction: str | None,
    daily_is_neutral: bool,
    already_extended: bool,
    expected: str | None,
) -> None:
    is_long = trade_side == "LONG"
    trade = {
        "currentUnits": "1000" if is_long else "-1000",
        "price": "1.1000",
        "stopLossOrder": {"price": "1.0950" if is_long else "1.1050"},
    }
    quote = OandaPrice(
        instrument="EUR_USD",
        time="2026-10-13T12:00:00Z",
        bid=Decimal(bid),
        ask=Decimal(ask),
    )

    assert global_stop_loss_extension_price(
        trade,
        quote,
        instrument,
        configured_distance_pips=Decimal(50),
        filter_direction=filter_direction,
        daily_is_neutral=daily_is_neutral,
        already_extended=already_extended,
    ) == expected


@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_swing_structure_requires_daily_and_hourly_confirmation(direction: str) -> None:
    analysis = analyze_swing_structure(
        _swing_candles(direction),
        _swing_candles(direction),
    )

    assert analysis.daily_direction == direction
    assert analysis.hourly_direction == direction
    assert analysis.approved_side == direction


def test_swing_structure_rejects_mixed_timeframe_directions() -> None:
    analysis = analyze_swing_structure(
        _swing_candles("LONG"),
        _swing_candles("SHORT"),
    )

    assert analysis.daily_direction == "LONG"
    assert analysis.hourly_direction == "SHORT"
    assert analysis.approved_side is None


def test_swing_structure_returns_no_direction_without_enough_confirmed_pivots() -> None:
    analysis = analyze_swing_structure(
        _swing_candles("LONG").iloc[:4],
        pd.DataFrame(columns=["date", "high", "low"]),
    )

    assert analysis.daily_direction is None
    assert analysis.hourly_direction is None
    assert analysis.approved_side is None


def test_swing_structure_does_not_use_an_unconfirmed_final_extreme() -> None:
    candles = _swing_candles("LONG")
    candles.loc[candles.index[-1], "high"] = 100

    analysis = analyze_swing_structure(candles, candles)

    assert analysis.approved_side == "LONG"


def test_swing_structure_reports_invalid_candle_prices() -> None:
    candles = _swing_candles("LONG")
    candles.loc[candles.index[0], "low"] = 0

    with pytest.raises(ValueError, match="invalid candle prices"):
        analyze_swing_structure(candles, candles)


@pytest.mark.parametrize(
    "elapsed_seconds",
    [0, 900, 1350, 1800, 2250, 2700, 5400],
)
def test_45_minute_cycle_multiplier_decreases_continuously_to_zero(
    elapsed_seconds: int,
) -> None:
    expected_multiplier = max(
        Decimal(0),
        Decimal(1) - Decimal(elapsed_seconds) / Decimal(2700),
    )

    assert trailing_time_multiplier(elapsed_seconds, 45) == expected_multiplier


def test_cycle_multiplier_rejects_non_positive_duration() -> None:
    with pytest.raises(ValueError, match="must be positive"):
        trailing_time_multiplier(0, 0)


def test_trailing_profile_decays_activation_and_gap_together_to_breakeven() -> None:
    opening = trailing_profile(0, 45, Decimal("6"), Decimal("12"))
    halfway = trailing_profile(1350, 45, Decimal("6"), Decimal("12"))
    cycle_end = trailing_profile(2700, 45, Decimal("6"), Decimal("12"))
    after_cycle = trailing_profile(5400, 45, Decimal("6"), Decimal("12"))

    assert opening.activation_offset_pips == Decimal("6")
    assert opening.gap_pips == Decimal("12")
    assert halfway.activation_offset_pips == Decimal("3")
    assert halfway.gap_pips == Decimal("6")
    assert cycle_end.activation_offset_pips == Decimal(0)
    assert cycle_end.gap_pips == Decimal(0)
    assert after_cycle.activation_offset_pips == Decimal(0)
    assert after_cycle.gap_pips == Decimal(0)


def test_automatic_trailing_parameters_use_completed_candles_and_pair_pip_size(
    instrument: OandaInstrument,
) -> None:
    def candles(range_size: str, complete: bool = True) -> list[OandaCandle]:
        half_range = Decimal(range_size) / Decimal(2)
        return [
            OandaCandle(
                time=f"2026-01-{index + 1:02d}T00:00:00Z",
                complete=complete,
                open=Decimal(1),
                high=Decimal(1) + half_range,
                low=Decimal(1) - half_range,
                close=Decimal(1),
                volume=1,
            )
            for index in range(15)
        ]

    profile = automatic_trailing_parameters(
        candles("0.002"),
        candles("0.010"),
        candles("0.050"),
        candles("0.002"),
        instrument,
        side="BUY",
        reference_price=Decimal(1),
    )

    assert profile.activation_offset_pips == Decimal("100.0")
    assert profile.initial_gap_pips == Decimal("40.0")
    assert profile.cycle_minutes == 300
    assert profile.completed_m5_candles == 15
    assert profile.completed_h1_candles == 15
    assert profile.completed_d1_candles == 15

    jpy_instrument = OandaInstrument(
        name="HKD_JPY",
        display_name="HKD/JPY",
        pip_location=-2,
        display_precision=3,
        trade_units_precision=0,
        minimum_trade_size=Decimal(1),
        minimum_trailing_stop_distance=Decimal("0.02"),
    )
    jpy_profile = automatic_trailing_parameters(
        candles("0.002"),
        candles("0.010"),
        candles("0.050"),
        candles("0.002"),
        jpy_instrument,
        side="BUY",
        reference_price=Decimal(1),
    )
    assert jpy_profile.activation_offset_pips == Decimal("1.0")
    assert jpy_profile.initial_gap_pips == Decimal("2.0")

    capped_profile = automatic_trailing_parameters(
        candles("0.002"),
        candles("0.010"),
        candles("0.050"),
        candles("0.002"),
        replace(instrument, maximum_trailing_stop_distance=Decimal("0.0003")),
        side="BUY",
        reference_price=Decimal(1),
    )
    assert capped_profile.initial_gap_pips == Decimal("3.0")


@pytest.mark.parametrize(
    ("side", "reference_price", "expected_multiplier", "expected_offset", "expected_gap"),
    [
        ("SELL", Decimal("1.01"), Decimal("1.5"), Decimal("150.0"), Decimal("60.0")),
        ("BUY", Decimal("1.01"), Decimal("0.5"), Decimal("50.0"), Decimal("20.0")),
        ("BUY", Decimal("0.99"), Decimal("1.5"), Decimal("150.0"), Decimal("60.0")),
        ("SELL", Decimal("0.99"), Decimal("0.5"), Decimal("50.0"), Decimal("20.0")),
    ],
)
def test_automatic_trailing_scales_profile_by_h4_sma_channel_and_trade_side(
    instrument: OandaInstrument,
    side: str,
    reference_price: Decimal,
    expected_multiplier: Decimal,
    expected_offset: Decimal,
    expected_gap: Decimal,
) -> None:
    def candles(range_size: str) -> list[OandaCandle]:
        half_range = Decimal(range_size) / Decimal(2)
        return [
            OandaCandle(
                time=f"2026-01-{index + 1:02d}T00:00:00Z",
                complete=True,
                open=Decimal(1),
                high=Decimal(1) + half_range,
                low=Decimal(1) - half_range,
                close=Decimal(1),
                volume=1,
            )
            for index in range(15)
        ]

    profile = automatic_trailing_parameters(
        candles("0.002"),
        candles("0.010"),
        candles("0.050"),
        candles("0.020"),
        instrument,
        side=side,
        reference_price=reference_price,
    )

    assert profile.directional_multiplier == expected_multiplier
    assert profile.activation_offset_pips == expected_offset
    assert profile.initial_gap_pips == expected_gap
    assert profile.channel_position_percent == (
        Decimal("100.0") if reference_price == Decimal("1.01") else Decimal("0.0")
    )


def test_automatic_trailing_parameters_require_completed_atr_history(
    instrument: OandaInstrument,
) -> None:
    candle = OandaCandle(
        time="2026-01-01T00:00:00Z",
        complete=True,
        open=Decimal(1),
        high=Decimal("1.01"),
        low=Decimal("0.99"),
        close=Decimal(1),
        volume=1,
    )

    with pytest.raises(ValueError, match="at least 15 completed candles"):
        automatic_trailing_parameters(
            [candle] * 14,
            [candle] * 15,
            [candle] * 15,
            [candle] * 6,
            instrument,
            side="BUY",
            reference_price=Decimal(1),
        )


def test_automatic_trailing_requires_six_completed_h4_candles(
    instrument: OandaInstrument,
) -> None:
    candle = OandaCandle(
        time="2026-01-01T00:00:00Z",
        complete=True,
        open=Decimal(1),
        high=Decimal("1.01"),
        low=Decimal("0.99"),
        close=Decimal(1),
        volume=1,
    )

    with pytest.raises(ValueError, match="at least 6 completed H4 candles"):
        automatic_trailing_parameters(
            [candle] * 15,
            [candle] * 15,
            [candle] * 15,
            [candle] * 5,
            instrument,
            side="BUY",
            reference_price=Decimal(1),
        )


def test_automatic_trailing_uses_last_six_completed_h4_candles(
    instrument: OandaInstrument,
) -> None:
    def candles(range_size: str) -> list[OandaCandle]:
        half_range = Decimal(range_size) / Decimal(2)
        return [
            OandaCandle(
                time=f"2026-01-{index + 1:02d}T00:00:00Z",
                complete=True,
                open=Decimal(1),
                high=Decimal(1) + half_range,
                low=Decimal(1) - half_range,
                close=Decimal(1),
                volume=1,
            )
            for index in range(15)
        ]

    h4_candles = candles("0.020")
    for index in range(8):
        h4_candles[index] = replace(
            h4_candles[index],
            high=Decimal("1.5"),
            low=Decimal("0.5"),
        )
    h4_candles[-1] = replace(
        h4_candles[-1],
        complete=False,
        high=Decimal(2),
        low=Decimal("0.1"),
    )

    profile = automatic_trailing_parameters(
        candles("0.002"),
        candles("0.010"),
        candles("0.050"),
        h4_candles,
        instrument,
        side="BUY",
        reference_price=Decimal(1),
    )

    assert profile.sma_high_h4 == Decimal("1.01")
    assert profile.sma_low_h4 == Decimal("0.99")
    assert profile.completed_h4_candles == 14


def test_automatic_trailing_gap_respects_broker_minimum_after_scaling(
    instrument: OandaInstrument,
) -> None:
    def candles(range_size: str) -> list[OandaCandle]:
        half_range = Decimal(range_size) / Decimal(2)
        return [
            OandaCandle(
                time=f"2026-01-{index + 1:02d}T00:00:00Z",
                complete=True,
                open=Decimal(1),
                high=Decimal(1) + half_range,
                low=Decimal(1) - half_range,
                close=Decimal(1),
                volume=1,
            )
            for index in range(15)
        ]

    profile = automatic_trailing_parameters(
        candles("0.0001"),
        candles("0.010"),
        candles("0.050"),
        candles("0.020"),
        instrument,
        side="BUY",
        reference_price=Decimal("1.01"),
    )

    assert profile.directional_multiplier == Decimal("0.5")
    assert profile.initial_gap_pips == Decimal("2.0")


@pytest.mark.parametrize(
    ("elapsed_seconds", "expected_multiplier"),
    [(900, Decimal(2) / Decimal(3)), (1800, Decimal(1) / Decimal(3))],
)
def test_trailing_activation_and_gap_shrink_between_monitoring_ticks(
    elapsed_seconds: int,
    expected_multiplier: Decimal,
) -> None:
    profile = trailing_profile(
        elapsed_seconds,
        45,
        Decimal(3),
        Decimal(6),
    )

    assert profile.time_multiplier == expected_multiplier
    assert profile.activation_offset_pips == Decimal(3) * expected_multiplier
    assert profile.gap_pips == Decimal(6) * expected_multiplier


def test_zero_cycle_gap_keeps_broker_minimum_trailing_distance(
    instrument: OandaInstrument,
) -> None:
    candles = pd.DataFrame({
        "high": [1.1010, 1.1012],
        "low": [1.1000, 1.1001],
        "close": [1.1005, 1.1008],
    })

    distance = adaptive_trailing_distance(
        candles,
        instrument,
        gap_pips=Decimal(0),
        profit_pips=Decimal(2),
        activation_offset_pips=Decimal(0),
    )

    assert distance == Decimal("0.0002")


@pytest.mark.parametrize(
    ("units", "bid", "ask", "expected_profit_pips"),
    [
        ("1000", "1.1010", "1.1012", "10"),
        ("-1000", "1.0990", "1.0992", "8"),
    ],
)
def test_profit_uses_executable_side_of_quote(
    instrument: OandaInstrument,
    units: str,
    bid: str,
    ask: str,
    expected_profit_pips: str,
) -> None:
    entry = "1.1000" if units == "1000" else "1.1000"
    quote = OandaPrice(
        instrument="EUR_USD",
        time="2026-10-13T12:00:00Z",
        bid=Decimal(bid),
        ask=Decimal(ask),
    )

    assert favorable_profit_pips(
        {"currentUnits": units, "price": entry},
        quote,
        instrument,
    ) == Decimal(expected_profit_pips)


@pytest.mark.parametrize(
    ("side", "current", "extremes", "previous", "expected"),
    [
        ("LONG", "1.1005", ["1.1008", "1.1006"], "1.1007", "1.1008"),
        ("SHORT", "1.0995", ["1.0992", "1.0994"], "1.0993", "1.0992"),
    ],
)
def test_best_favorable_price_tracks_executable_directional_extreme(
    side: str,
    current: str,
    extremes: list[str],
    previous: str,
    expected: str,
) -> None:
    assert best_favorable_price(
        side,
        Decimal(current),
        [Decimal(value) for value in extremes],
        Decimal(previous),
    ) == Decimal(expected)


@pytest.mark.parametrize(
    ("units", "bid", "ask", "best_price", "unrealized_pl", "expected_action"),
    [
        ("1000", "1.1005", "1.1007", "1.1006", "5", "trail"),
        ("-1000", "1.0993", "1.0995", "1.0994", "5", "trail"),
        ("1000", "1.1001", "1.1003", "1.1002", "1", "close"),
        ("1000", "1.1005", "1.1007", "1.1010", "5", None),
        ("1000", "1.1001", "1.1003", "1.1002", "-1", None),
    ],
)
def test_near_peak_profit_rule_uses_minimum_distance_and_positive_pnl(
    instrument: OandaInstrument,
    units: str,
    bid: str,
    ask: str,
    best_price: str,
    unrealized_pl: str,
    expected_action: str | None,
) -> None:
    decision = near_peak_profit_protection(
        {"currentUnits": units, "price": "1.1000"},
        OandaPrice(
            instrument="EUR_USD",
            time="2026-10-13T12:00:00Z",
            bid=Decimal(bid),
            ask=Decimal(ask),
        ),
        instrument,
        Decimal(best_price),
        Decimal(unrealized_pl),
        cycle_complete=True,
    )

    assert (decision.action if decision else None) == expected_action
    if expected_action == "trail":
        assert decision.minimum_distance == instrument.minimum_trailing_stop_distance
        assert decision.stop_price is not None
        locks_profit = (
            decision.stop_price > Decimal("1.1000")
            if units == "1000"
            else decision.stop_price < Decimal("1.1000")
        )
        assert locks_profit


@pytest.mark.parametrize(
    ("units", "bid", "ask", "best_price"),
    [
        ("1000", "1.1001", "1.1003", "1.1002"),
        ("-1000", "1.0997", "1.0999", "1.0998"),
    ],
)
def test_near_peak_waits_before_cycle_end_and_closes_at_cycle_end(
    instrument: OandaInstrument,
    units: str,
    bid: str,
    ask: str,
    best_price: str,
) -> None:
    trade = {"currentUnits": units, "price": "1.1000"}
    quote = OandaPrice(
        instrument="EUR_USD",
        time="2026-10-13T12:00:00Z",
        bid=Decimal(bid),
        ask=Decimal(ask),
    )

    before_cycle_end = near_peak_profit_protection(
        trade,
        quote,
        instrument,
        Decimal(best_price),
        Decimal(1),
        cycle_complete=False,
    )
    at_cycle_end = near_peak_profit_protection(
        trade,
        quote,
        instrument,
        Decimal(best_price),
        Decimal(1),
        cycle_complete=True,
    )

    assert before_cycle_end is not None
    assert before_cycle_end.action == "wait"
    assert at_cycle_end is not None
    assert at_cycle_end.action == "close"


def test_near_peak_keeps_an_existing_stop_that_locks_more_profit(
    instrument: OandaInstrument,
) -> None:
    decision = near_peak_profit_protection(
        {
            "currentUnits": "1000",
            "price": "1.1000",
            "stopLossOrder": {"price": "1.1004"},
        },
        OandaPrice(
            instrument="EUR_USD",
            time="2026-10-13T12:00:00Z",
            bid=Decimal("1.1005"),
            ask=Decimal("1.1007"),
        ),
        instrument,
        Decimal("1.1006"),
        Decimal(5),
        cycle_complete=False,
    )

    assert decision is not None
    assert decision.action == "already_protected"


@pytest.mark.parametrize(
    ("units", "bid", "ask", "expected_stop"),
    [
        ("1000", "1.1000", "1.1002", "1.0994"),
        ("-1000", "1.0998", "1.1000", "1.1006"),
    ],
)
def test_unprotected_trade_gets_emergency_fixed_stop(
    instrument: OandaInstrument,
    units: str,
    bid: str,
    ask: str,
    expected_stop: str,
) -> None:
    update = position_protection_update(
        {"currentUnits": units, "price": "1.1000"},
        OandaPrice(
            instrument="EUR_USD",
            time="2026-10-13T12:00:00Z",
            bid=Decimal(bid),
            ask=Decimal(ask),
        ),
        instrument,
        None,
        profile=trailing_profile(0, 45, Decimal("2"), Decimal("2")),
    )

    assert update is not None
    assert update.kind == "fixed"
    assert Decimal(update.value) == Decimal(expected_stop)


def test_existing_fixed_stop_is_preserved_before_trailing_activation(
    instrument: OandaInstrument,
) -> None:
    update = position_protection_update(
        {
            "currentUnits": "1000",
            "price": "1.1000",
            "stopLossOrder": {"price": "1.0950"},
        },
        OandaPrice(
            instrument="EUR_USD",
            time="2026-10-13T12:00:00Z",
            bid=Decimal("1.1000"),
            ask=Decimal("1.1002"),
        ),
        instrument,
        None,
        profile=trailing_profile(0, 45, Decimal("2"), Decimal("2")),
    )

    assert update is None


@pytest.mark.parametrize(
    ("units", "bid", "ask", "previous_stop", "expect_update"),
    [
        ("1000", "1.1010", "1.1012", "1.1008", False),
        ("1000", "1.1010", "1.1012", "1.1005", True),
        ("-1000", "1.0988", "1.0990", "1.0992", False),
        ("-1000", "1.0988", "1.0990", "1.0995", True),
    ],
)
def test_active_trailing_stop_only_moves_toward_profit(
    instrument: OandaInstrument,
    units: str,
    bid: str,
    ask: str,
    previous_stop: str,
    expect_update: bool,
) -> None:
    candles = pd.DataFrame(
        [
            {"high": 1.1002, "low": 1.1000, "close": 1.1001},
            {"high": 1.1003, "low": 1.1001, "close": 1.1002},
        ]
    )
    quote = OandaPrice(
        instrument="EUR_USD",
        time="2026-10-13T12:00:00Z",
        bid=Decimal(bid),
        ask=Decimal(ask),
    )
    update = position_protection_update(
        {
            "currentUnits": units,
            "price": "1.1000",
            "trailingStopLossOrder": {
                "distance": "0.0002",
                "trailingStopValue": previous_stop,
            },
        },
        quote,
        instrument,
        candles,
        profile=trailing_profile(0, 45, Decimal("2"), Decimal("8")),
        trailing_active=True,
    )

    assert (update is not None) is expect_update


@pytest.mark.parametrize(
    "extensions",
    [
        {"id": "manual-ui-test"},
        {"id": "auto-test", "tag": "auto"},
        {"id": "external-trade"},
    ],
)
def test_trailing_activation_is_independent_of_trade_origin(
    instrument: OandaInstrument,
    extensions: dict[str, str],
) -> None:
    candles = pd.DataFrame(
        [
            {"high": 1.1002, "low": 1.0998, "close": 1.1000},
            {"high": 1.1003, "low": 1.0999, "close": 1.1001},
        ]
    )
    update = position_protection_update(
        {
            "currentUnits": "1000",
            "price": "1.1000",
            "clientExtensions": extensions,
        },
        OandaPrice(
            instrument="EUR_USD",
            time="2026-10-13T12:00:00Z",
            bid=Decimal("1.1003"),
            ask=Decimal("1.1005"),
        ),
        instrument,
        candles,
        profile=trailing_profile(0, 45, Decimal("2"), Decimal("2")),
        trailing_active=True,
    )

    assert update is not None
    assert update.kind == "trailing"
    assert Decimal(update.value) >= instrument.minimum_trailing_stop_distance


@pytest.mark.parametrize(
    ("phase", "previous", "current", "profit", "expected_action"),
    [
        ("waiting", "LONG", "SHORT", "-49.9", "activate"),
        ("waiting", "LONG", "SHORT", "-50", None),
        ("waiting", "SHORT", "SHORT", "3", None),
        ("trailing", "SHORT", "LONG", "-10", "pause"),
        ("paused", "LONG", "SHORT", "-20", "resume"),
        ("paused", "LONG", "SHORT", "-50", None),
        ("trailing", "SHORT", "SHORT", "-10", None),
    ],
)
def test_trailing_starts_pauses_and_resumes_on_direction_reversals(
    phase: str,
    previous: str,
    current: str,
    profit: str,
    expected_action: str | None,
) -> None:
    assert trailing_direction_action(
        "LONG",
        previous,
        current,
        phase,
        Decimal(profit),
    ) == expected_action


def test_unavailable_direction_does_not_change_trailing_state() -> None:
    assert trailing_direction_action(
        "SHORT",
        "LONG",
        None,
        "paused",
        Decimal("4"),
    ) is None


@pytest.mark.parametrize(
    ("trade", "fixed_price", "trailing_distance", "expected_status"),
    [
        ({"stopLossOrder": {"price": "1.09500"}}, Decimal("1.09500"), None, "confirmed"),
        ({}, Decimal("1.09500"), None, "missing"),
        (
            {"stopLossOrder": {"price": "1.09400"}},
            Decimal("1.09500"),
            None,
            "mismatch",
        ),
        (
            {"trailingStopLossOrder": {"distance": "0.00020"}},
            None,
            Decimal("0.00020"),
            "confirmed",
        ),
        ({}, None, Decimal("0.00020"), "missing"),
        (
            {"trailingStopLossOrder": {"distance": "0.00030"}},
            None,
            Decimal("0.00020"),
            "mismatch",
        ),
    ],
)
def test_broker_stop_reconciliation(
    trade: dict,
    fixed_price: Decimal | None,
    trailing_distance: Decimal | None,
    expected_status: str,
) -> None:
    result = reconcile_broker_stop(
        trade,
        fixed_price=fixed_price,
        trailing_distance=trailing_distance,
    )
    assert result.status == expected_status
