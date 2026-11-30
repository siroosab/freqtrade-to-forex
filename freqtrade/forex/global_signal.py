"""Global, strategy-independent Supertrend signal rules."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import TypedDict

from freqtrade.forex.strategy_execution import freqtrade_timeframe
from freqtrade.forex.supertrend_filter import validate_supertrend_timeframe
from freqtrade.timeframe import timeframe_to_seconds


GLOBAL_SIGNAL_DEFAULTS = {
    "globalSignalEnabled": False,
    "globalSignalPrimaryTimeframe": "M15",
    "globalSignalAuxiliaryTimeframe": "H1",
    "globalSignalExitMode": "normal",
    "globalSignalMinZoneCandles": 10,
}
GLOBAL_SIGNAL_MIN_ZONE_CANDLES = 1000


class GlobalSignalSettings(TypedDict):
    enabled: bool
    primary_timeframe: str
    auxiliary_timeframe: str
    exit_mode: str
    min_zone_candles: int


class GlobalSignalTransition(TypedDict):
    index: int
    side: str
    previous_side: str


def _timeframe_seconds(timeframe: str) -> int:
    try:
        return int(timeframe_to_seconds(freqtrade_timeframe(timeframe)))
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"Unsupported Global Signal timeframe: {timeframe}") from exc


def validate_global_signal_settings(
    config: Mapping[str, object],
) -> GlobalSignalSettings:
    enabled = config.get("globalSignalEnabled", GLOBAL_SIGNAL_DEFAULTS["globalSignalEnabled"])
    if not isinstance(enabled, bool):
        raise ValueError("globalSignalEnabled must be a boolean")

    try:
        primary_timeframe = validate_supertrend_timeframe(
            config.get(
                "globalSignalPrimaryTimeframe",
                GLOBAL_SIGNAL_DEFAULTS["globalSignalPrimaryTimeframe"],
            )
        )
        auxiliary_timeframe = validate_supertrend_timeframe(
            config.get(
                "globalSignalAuxiliaryTimeframe",
                GLOBAL_SIGNAL_DEFAULTS["globalSignalAuxiliaryTimeframe"],
            )
        )
    except ValueError as exc:
        raise ValueError(f"Global Signal {exc}") from exc
    if _timeframe_seconds(auxiliary_timeframe) < _timeframe_seconds(primary_timeframe):
        raise ValueError(
            "Global Signal auxiliary timeframe must be equal to or higher than "
            "the primary timeframe"
        )

    exit_mode = config.get(
        "globalSignalExitMode", GLOBAL_SIGNAL_DEFAULTS["globalSignalExitMode"]
    )
    if not isinstance(exit_mode, str) or exit_mode not in {"normal", "signal"}:
        raise ValueError("globalSignalExitMode must be normal or signal")

    min_zone_candles = config.get(
        "globalSignalMinZoneCandles",
        GLOBAL_SIGNAL_DEFAULTS["globalSignalMinZoneCandles"],
    )
    if (
        isinstance(min_zone_candles, bool)
        or not isinstance(min_zone_candles, int)
        or not 1 <= min_zone_candles <= GLOBAL_SIGNAL_MIN_ZONE_CANDLES
    ):
        raise ValueError(
            "globalSignalMinZoneCandles must be an integer between 1 and 1000"
        )

    return {
        "enabled": enabled,
        "primary_timeframe": primary_timeframe,
        "auxiliary_timeframe": auxiliary_timeframe,
        "exit_mode": exit_mode,
        "min_zone_candles": min_zone_candles,
    }


def global_signal_transitions(
    points: Sequence[Mapping[str, object]],
    min_zone_candles: int,
) -> list[GlobalSignalTransition]:
    """Return causal transitions whose preceding non-neutral zone met its duration."""
    transitions: list[GlobalSignalTransition] = []
    previous_side: str | None = None
    previous_duration = 0

    for index, point in enumerate(points):
        side = point.get("side")
        if not isinstance(side, str) or side not in {"LONG", "SHORT"}:
            previous_side = None
            previous_duration = 0
            continue
        if side == previous_side:
            previous_duration += 1
            continue
        if previous_side is not None and previous_duration >= min_zone_candles:
            transitions.append({
                "index": index,
                "side": str(side),
                "previous_side": previous_side,
            })
        previous_side = str(side)
        previous_duration = 1

    return transitions


def global_signal_active_transition(
    points: Sequence[Mapping[str, object]],
    min_zone_candles: int,
) -> GlobalSignalTransition | None:
    if not points:
        return None
    current_side = points[-1].get("side")
    if not isinstance(current_side, str) or current_side not in {"LONG", "SHORT"}:
        return None
    transitions = global_signal_transitions(points, min_zone_candles)
    if not transitions or transitions[-1]["side"] != current_side:
        return None
    zone_start = len(points) - 1
    while zone_start > 0 and points[zone_start - 1].get("side") == current_side:
        zone_start -= 1
    return transitions[-1] if transitions[-1]["index"] == zone_start else None


def _advance_pending_entry(
    index: int,
    current_side: object,
    pending_side: str | None,
    pending_index: int | None,
    open_side: str | None,
    transition: GlobalSignalTransition | None,
) -> tuple[str | None, int | None, str | None]:
    if pending_side is None or pending_index is None:
        return pending_side, pending_index, None
    if not isinstance(current_side, str) or current_side not in {"LONG", "SHORT"}:
        return None, None, None
    if index >= pending_index:
        entry_side = pending_side if current_side == pending_side and open_side is None else None
        return None, None, entry_side
    if current_side != pending_side:
        if transition is None:
            return None, None, None
        return transition["side"], pending_index, None
    return pending_side, pending_index, None


def _profitable_return(open_side: str, entry_price: float, price: float) -> float:
    if open_side == "LONG":
        return (price - entry_price) / entry_price * 100
    return (entry_price - price) / entry_price * 100


def _signal_exit_return(
    open_side: str,
    entry_price: float,
    price: float,
    transition_side: str | None,
) -> float | None:
    if transition_side is None or transition_side == open_side:
        return None
    return _profitable_return(open_side, entry_price, price)


def _positive_finite_price(value: object) -> float | None:
    try:
        price = float(value)
    except (TypeError, ValueError):
        return None
    return price if math.isfinite(price) and price > 0 else None


def _history_price(close_prices: Sequence[float], index: int) -> float | None:
    if index >= len(close_prices):
        return None
    return _positive_finite_price(close_prices[index])


def _active_transition_side(
    current_side: object,
    transition: GlobalSignalTransition | None,
    active_side: str | None,
) -> str | None:
    if transition is not None:
        active_side = transition["side"]
    if not isinstance(current_side, str) or current_side not in {"LONG", "SHORT"}:
        return None
    return active_side if current_side == active_side else None


def _apply_reverse_profit_calculation(markers: list[dict[str, object]]) -> None:
    pending_exits: dict[str, dict[str, object]] = {}
    for marker in reversed(markers):
        signal_type = marker.get("signalType")
        if signal_type not in {"exit_long", "exit_short"}:
            if marker.get("blockedReason") == "open_position":
                continue
            if signal_type not in {"entry_long", "entry_short"}:
                continue
            entry_side = "LONG" if signal_type == "entry_long" else "SHORT"
            exit_marker = pending_exits.pop(entry_side, None)
            if exit_marker is None:
                continue
            entry_price = _positive_finite_price(marker.get("price"))
            exit_price = _positive_finite_price(exit_marker.get("price"))
            if entry_price is None or exit_price is None:
                continue
            exit_marker["profitPercent"] = _profitable_return(
                entry_side,
                entry_price,
                exit_price,
            )
            continue

        exit_side = "LONG" if signal_type == "exit_long" else "SHORT"
        pending_exits[exit_side] = marker


def global_signal_history(
    points: Sequence[Mapping[str, object]],
    close_prices: Sequence[float],
    min_zone_candles: int,
) -> list[dict[str, object]]:
    """Simulate signal exits and calculate chart returns by matching trades backward."""
    transitions = global_signal_transitions(points, min_zone_candles)
    transition_by_index = {event["index"]: event for event in transitions}
    markers: list[dict[str, object]] = []
    open_side: str | None = None
    entry_price: float | None = None
    pending_side: str | None = None
    pending_index: int | None = None
    active_transition_side: str | None = None

    def add_marker(index: int, side: str, signal_type: str, price: float, **extra: object) -> None:
        point = points[index]
        markers.append({
            "index": index,
            "side": "BUY" if side == "LONG" else "SELL",
            "signalType": signal_type,
            "price": price,
            "signalTime": point.get("endTime"),
            **extra,
        })

    for index, point in enumerate(points):
        price = _history_price(close_prices, index)
        if price is None:
            if index >= len(close_prices):
                break
            continue

        transition = transition_by_index.get(index)
        current_side = point.get("side")
        pending_side, pending_index, pending_entry = _advance_pending_entry(
            index,
            current_side,
            pending_side,
            pending_index,
            open_side,
            transition,
        )
        opened_this_candle = pending_entry is not None
        if pending_entry is not None:
            add_marker(index, pending_entry, f"entry_{pending_entry.lower()}", price)
            open_side = pending_entry
            entry_price = price

        active_transition_side = _active_transition_side(
            current_side,
            transition,
            active_transition_side,
        )

        if transition is not None and open_side is None:
            if pending_side is not None:
                pending_side = transition["side"]
                continue
            pending_side = transition["side"]
            pending_index = index + 1
            continue

        if open_side is None or entry_price is None:
            continue

        profit_percent = _signal_exit_return(
            open_side,
            entry_price,
            price,
            active_transition_side,
        )
        if profit_percent is not None and profit_percent > 0:
            add_marker(
                index,
                open_side,
                f"exit_{open_side.lower()}",
                price,
            )
            open_side = None
            entry_price = None
            pending_side = active_transition_side
            pending_index = index + 1
            active_transition_side = None
            continue
        if transition is not None and not opened_this_candle:
            add_marker(
                index,
                transition["side"],
                f"entry_{transition['side'].lower()}",
                price,
                blockedReason="open_position",
            )

    _apply_reverse_profit_calculation(markers)
    return markers
