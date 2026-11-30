"""Global, strategy-independent Supertrend signal rules."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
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
    "globalSignalEntryMode": "immediate",
    "globalSignalEntryTrackingSeconds": 180,
    "globalSignalEntryRetracementPips": "10",
}
GLOBAL_SIGNAL_MIN_ZONE_CANDLES = 1000
GLOBAL_SIGNAL_MIN_ENTRY_TRACKING_SECONDS = 15
GLOBAL_SIGNAL_MAX_ENTRY_TRACKING_SECONDS = 3600
GLOBAL_SIGNAL_MAX_ENTRY_RETRACEMENT_PIPS = Decimal(1000)


class GlobalSignalSettings(TypedDict):
    enabled: bool
    primary_timeframe: str
    auxiliary_timeframe: str
    exit_mode: str
    min_zone_candles: int
    entry_mode: str
    entry_tracking_seconds: int
    entry_retracement_pips: str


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

    entry_mode = config.get(
        "globalSignalEntryMode",
        GLOBAL_SIGNAL_DEFAULTS["globalSignalEntryMode"],
    )
    if not isinstance(entry_mode, str) or entry_mode not in {"immediate", "trailing"}:
        raise ValueError("globalSignalEntryMode must be immediate or trailing")

    entry_tracking_seconds = config.get(
        "globalSignalEntryTrackingSeconds",
        GLOBAL_SIGNAL_DEFAULTS["globalSignalEntryTrackingSeconds"],
    )
    if (
        isinstance(entry_tracking_seconds, bool)
        or not isinstance(entry_tracking_seconds, int)
        or not GLOBAL_SIGNAL_MIN_ENTRY_TRACKING_SECONDS
        <= entry_tracking_seconds
        <= GLOBAL_SIGNAL_MAX_ENTRY_TRACKING_SECONDS
    ):
        raise ValueError(
            "globalSignalEntryTrackingSeconds must be an integer between 15 and 3600"
        )

    raw_retracement_pips = config.get(
        "globalSignalEntryRetracementPips",
        GLOBAL_SIGNAL_DEFAULTS["globalSignalEntryRetracementPips"],
    )
    try:
        entry_retracement_pips = Decimal(str(raw_retracement_pips).strip())
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError(
            "globalSignalEntryRetracementPips must be a positive number no greater than 1000"
        ) from exc
    if (
        not entry_retracement_pips.is_finite()
        or entry_retracement_pips <= 0
        or entry_retracement_pips > GLOBAL_SIGNAL_MAX_ENTRY_RETRACEMENT_PIPS
    ):
        raise ValueError(
            "globalSignalEntryRetracementPips must be a positive number no greater than 1000"
        )

    return {
        "enabled": enabled,
        "primary_timeframe": primary_timeframe,
        "auxiliary_timeframe": auxiliary_timeframe,
        "exit_mode": exit_mode,
        "min_zone_candles": min_zone_candles,
        "entry_mode": entry_mode,
        "entry_tracking_seconds": entry_tracking_seconds,
        "entry_retracement_pips": format(entry_retracement_pips.normalize(), "f"),
    }


def _validate_global_signal_tracking_context(
    *,
    side: str,
    signal_time: str,
    tracking_seconds: int,
    settings_key: str,
    now: datetime,
    quote_time: str,
    display_precision: int,
) -> None:
    if side not in {"LONG", "SHORT"}:
        raise ValueError("Global Signal entry side must be LONG or SHORT")
    if not isinstance(signal_time, str) or not signal_time:
        raise ValueError("Global Signal entry signal time is unavailable")
    if now.tzinfo is None:
        raise ValueError("Global Signal tracking time must include a timezone")
    if not isinstance(quote_time, str) or not quote_time:
        raise ValueError("Global Signal quote time is unavailable")
    if not isinstance(settings_key, str) or not settings_key:
        raise ValueError("Global Signal entry settings are invalid")
    if (
        isinstance(tracking_seconds, bool)
        or not isinstance(tracking_seconds, int)
        or not GLOBAL_SIGNAL_MIN_ENTRY_TRACKING_SECONDS
        <= tracking_seconds
        <= GLOBAL_SIGNAL_MAX_ENTRY_TRACKING_SECONDS
    ):
        raise ValueError("Global Signal tracking duration is invalid")
    if (
        isinstance(display_precision, bool)
        or not isinstance(display_precision, int)
        or display_precision < 0
    ):
        raise ValueError("Global Signal instrument precision is invalid")


def _parse_global_signal_quote(
    bid: object,
    ask: object,
    retracement_distance_pips: object,
) -> tuple[Decimal, Decimal, Decimal]:
    try:
        bid_price = Decimal(str(bid))
        ask_price = Decimal(str(ask))
        distance = Decimal(str(retracement_distance_pips))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError("Global Signal quote or entry distance is invalid") from exc
    if (
        not bid_price.is_finite()
        or not ask_price.is_finite()
        or bid_price <= 0
        or ask_price < bid_price
        or not distance.is_finite()
        or distance <= 0
        or distance > GLOBAL_SIGNAL_MAX_ENTRY_RETRACEMENT_PIPS
    ):
        raise ValueError("Global Signal quote or entry distance is invalid")
    return bid_price, ask_price, distance


def _cancel_global_signal_tracking(
    state: dict[str, object],
    now: datetime,
    reason: str,
) -> dict[str, object]:
    state["status"] = "cancelled"
    state["completedAt"] = now.astimezone(UTC).isoformat()
    state["cancelReason"] = reason
    return state


def _parse_global_signal_tracking_state(
    state: dict[str, object],
) -> tuple[Decimal, Decimal, datetime, datetime, list[dict[str, str]]]:
    try:
        best_price = Decimal(str(state["bestPrice"]))
        pip_size = Decimal(str(state["pipSize"]))
        started_at = datetime.fromisoformat(str(state["startedAt"]))
        expires_at = datetime.fromisoformat(str(state["expiresAt"]))
        samples = state["samples"]
    except (KeyError, InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError("Persisted Global Signal entry state is invalid") from exc
    if (
        not best_price.is_finite()
        or best_price <= 0
        or not pip_size.is_finite()
        or pip_size <= 0
        or started_at.tzinfo is None
        or expires_at.tzinfo is None
        or not isinstance(samples, list)
        or len(samples) > 256
        or any(
            not isinstance(sample, dict)
            or any(
                not isinstance(sample.get(key), str)
                for key in ("time", "price", "bestPrice", "triggerPrice")
            )
            for sample in samples
        )
    ):
        raise ValueError("Persisted Global Signal entry state is invalid")
    return best_price, pip_size, started_at, expires_at, samples


def _resume_global_signal_tracking(
    state: dict[str, object],
    *,
    side: str,
    signal_time: str,
    settings_key: str,
    tracking_seconds: int,
    distance: Decimal,
    pip_size: object | None,
    now: datetime,
) -> tuple[
    dict[str, object],
    tuple[Decimal, Decimal, datetime, datetime, list[dict[str, str]]] | None,
    bool,
]:
    state_signal_time = state.get("signalTime")
    status = state.get("status")
    if (
        not isinstance(state_signal_time, str)
        or not state_signal_time
        or not isinstance(state.get("side"), str)
        or state.get("side") not in {"LONG", "SHORT"}
        or not isinstance(status, str)
        or status not in {"tracking", "triggered", "expired", "cancelled"}
    ):
        raise ValueError("Persisted Global Signal entry state is invalid")
    if state_signal_time != signal_time:
        return {}, None, True
    if status != "tracking":
        return state, None, False
    if state.get("side") != side:
        return _cancel_global_signal_tracking(state, now, "signal_changed"), None, False
    if (
        state.get("settingsKey") != settings_key
        or state.get("trackingSeconds") != tracking_seconds
        or str(state.get("retracementDistancePips"))
        != format(distance.normalize(), "f")
    ):
        return _cancel_global_signal_tracking(state, now, "settings_changed"), None, False

    tracking_values = _parse_global_signal_tracking_state(state)
    if pip_size is not None:
        try:
            current_pip_size = Decimal(str(pip_size))
        except (InvalidOperation, TypeError, ValueError) as exc:
            raise ValueError(
                "Persisted Global Signal pip size changed during tracking"
            ) from exc
        if current_pip_size != tracking_values[1]:
            raise ValueError("Persisted Global Signal pip size changed during tracking")
    if now.astimezone(UTC) >= tracking_values[3].astimezone(UTC):
        state["status"] = "expired"
        state["completedAt"] = now.astimezone(UTC).isoformat()
        return state, None, False
    return state, tracking_values, False


def advance_global_signal_entry_tracking(
    tracking: Mapping[str, object] | None,
    *,
    side: str,
    signal_time: str,
    bid: object,
    ask: object,
    pip_size: object | None,
    tracking_seconds: int,
    retracement_distance_pips: object,
    settings_key: str,
    now: datetime,
    quote_time: str,
    display_precision: int,
) -> tuple[dict[str, object], bool]:
    """Track executable quotes and trigger after a price reversal, never from candles."""
    _validate_global_signal_tracking_context(
        side=side,
        signal_time=signal_time,
        tracking_seconds=tracking_seconds,
        settings_key=settings_key,
        now=now,
        quote_time=quote_time,
        display_precision=display_precision,
    )
    bid_price, ask_price, distance = _parse_global_signal_quote(
        bid,
        ask,
        retracement_distance_pips,
    )

    current_price = ask_price if side == "LONG" else bid_price
    state = dict(tracking) if tracking is not None else {}
    should_start = not state
    tracking_values = None
    if state:
        state, tracking_values, should_start = _resume_global_signal_tracking(
            state,
            side=side,
            signal_time=signal_time,
            settings_key=settings_key,
            tracking_seconds=tracking_seconds,
            distance=distance,
            pip_size=pip_size,
            now=now,
        )
        if not should_start and tracking_values is None:
            return state, False

    if should_start:
        if pip_size is None:
            raise ValueError("Global Signal instrument pip size is unavailable")
        try:
            tracker_pip_size = Decimal(str(pip_size))
        except (InvalidOperation, TypeError, ValueError) as exc:
            raise ValueError("Global Signal instrument pip size is invalid") from exc
        if not tracker_pip_size.is_finite() or tracker_pip_size <= 0:
            raise ValueError("Global Signal instrument pip size is invalid")
        best_price = current_price
        started_at = now.astimezone(UTC)
        expires_at = started_at + timedelta(seconds=tracking_seconds)
        samples: list[dict[str, str]] = []
    else:
        if tracking_values is None:
            raise ValueError("Persisted Global Signal entry state is invalid")
        best_price, tracker_pip_size, started_at, expires_at, samples = tracking_values
        started_at = started_at.astimezone(UTC)

    if side == "LONG":
        best_price = min(best_price, current_price)
        trigger_price = best_price + distance * tracker_pip_size
        triggered = current_price >= trigger_price
    else:
        best_price = max(best_price, current_price)
        trigger_price = best_price - distance * tracker_pip_size
        triggered = current_price <= trigger_price

    samples.append({
        "time": quote_time,
        "price": format(current_price, "f"),
        "bestPrice": format(best_price, "f"),
        "triggerPrice": format(trigger_price, "f"),
    })
    state.update({
        "side": side,
        "signalTime": signal_time,
        "status": "triggered" if triggered else "tracking",
        "startedAt": started_at.isoformat(),
        "expiresAt": expires_at.isoformat(),
        "quoteTime": quote_time,
        "currentPrice": format(current_price, "f"),
        "bestPrice": format(best_price, "f"),
        "triggerPrice": format(trigger_price, "f"),
        "pipSize": format(tracker_pip_size, "f"),
        "displayPrecision": display_precision,
        "trackingSeconds": tracking_seconds,
        "retracementDistancePips": format(distance.normalize(), "f"),
        "settingsKey": settings_key,
        "samples": samples[-256:],
    })
    if triggered:
        state["completedAt"] = now.astimezone(UTC).isoformat()
    return state, triggered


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
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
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
