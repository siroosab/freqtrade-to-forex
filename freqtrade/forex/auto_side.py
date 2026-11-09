"""EMA pivot analysis used to approve automatic long and short entries."""

from __future__ import annotations

from typing import TypedDict

import pandas as pd


class EmaPivot(TypedDict):
    side: str
    timeframe: str
    time: str
    confirmedAt: str
    emaValue: float


class TimeframePivots(TypedDict):
    timeframe: str
    length: int
    latest: EmaPivot | None
    pivots: list[EmaPivot]


class PermissionZone(TypedDict):
    side: str
    startTime: str
    endTime: str


class AutoSideAnalysis(TypedDict):
    approvedSide: str | None
    selectedTimeframe: str
    timeframes: dict[str, TimeframePivots]
    pivots: list[EmaPivot]
    permissionZones: list[PermissionZone]


def validate_pivot_length(value: object) -> int:
    if isinstance(value, bool):
        raise ValueError("Auto side pivot length must be an integer from 1 to 250")
    try:
        length = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("Auto side pivot length must be an integer from 1 to 250") from exc
    if str(value).strip() not in {str(length), f"{length}.0"} or not 1 <= length <= 250:
        raise ValueError("Auto side pivot length must be an integer from 1 to 250")
    return length


def validate_pivot_timeframe(value: object) -> str:
    if not isinstance(value, str) or value.strip().upper() not in {"H1", "H4"}:
        raise ValueError("Auto side confirmation timeframe must be H1 or H4")
    return value.strip().upper()


def analyze_ema_pivots(
    candles: pd.DataFrame,
    timeframe: str,
    length: object = 21,
) -> TimeframePivots:
    pivot_length = validate_pivot_length(length)
    if candles.empty or len(candles) < pivot_length * 2 + 1:
        return {"timeframe": timeframe, "length": pivot_length, "latest": None, "pivots": []}

    candles = candles.sort_values("date").reset_index(drop=True)
    closes = pd.to_numeric(candles["close"], errors="coerce")
    if closes.isna().any():
        raise ValueError(f"{timeframe} candles contain invalid close prices")
    ema_values = closes.ewm(span=5, adjust=False).mean().to_numpy()
    dates = pd.to_datetime(candles["date"], utc=True)
    pivots: list[EmaPivot] = []

    for pivot_index in range(pivot_length, len(candles) - pivot_length):
        value = ema_values[pivot_index]
        left = ema_values[pivot_index - pivot_length:pivot_index]
        right = ema_values[pivot_index + 1:pivot_index + pivot_length + 1]
        side: str | None = None
        if value >= left.max() and value > right.max():
            side = "SHORT"
        elif value <= left.min() and value < right.min():
            side = "LONG"
        if side is None:
            continue
        pivots.append({
            "side": side,
            "timeframe": timeframe,
            "time": dates.iloc[pivot_index].isoformat(),
            "confirmedAt": dates.iloc[pivot_index + pivot_length].isoformat(),
            "emaValue": float(value),
        })

    return {
        "timeframe": timeframe,
        "length": pivot_length,
        "latest": pivots[-1] if pivots else None,
        "pivots": pivots,
    }


def analyze_auto_side(
    h1_candles: pd.DataFrame,
    h4_candles: pd.DataFrame,
    h1_length: object = 21,
    h4_length: object = 21,
    selected_timeframe: str = "BOTH",
) -> AutoSideAnalysis:
    if selected_timeframe != "BOTH":
        selected_timeframe = validate_pivot_timeframe(selected_timeframe)
    h1 = analyze_ema_pivots(h1_candles, "H1", h1_length)
    h4 = analyze_ema_pivots(h4_candles, "H4", h4_length)
    h1_latest = h1["latest"]
    h4_latest = h4["latest"]
    timeframes = {"H1": h1, "H4": h4}
    if selected_timeframe == "BOTH":
        approved_side = (
            h1_latest["side"]
            if h1_latest is not None
            and h4_latest is not None
            and h1_latest["side"] == h4_latest["side"]
            else None
        )
        pivots = [*h1["pivots"], *h4["pivots"]]
    else:
        selected = timeframes[selected_timeframe]
        approved_side = selected["latest"]["side"] if selected["latest"] else None
        pivots = selected["pivots"]

    events_by_time: dict[str, list[EmaPivot]] = {}
    for pivot in pivots:
        events_by_time.setdefault(pivot["confirmedAt"], []).append(pivot)

    permission_zones: list[PermissionZone] = []
    active_side: str | None = None
    active_start: str | None = None
    latest_by_timeframe: dict[str, str | None] = {"H1": None, "H4": None}
    for confirmed_at in sorted(events_by_time):
        if selected_timeframe == "BOTH":
            for pivot in events_by_time[confirmed_at]:
                latest_by_timeframe[pivot["timeframe"]] = pivot["side"]
            current_side = (
                latest_by_timeframe["H1"]
                if latest_by_timeframe["H1"] == latest_by_timeframe["H4"]
                else None
            )
        else:
            current_side = events_by_time[confirmed_at][-1]["side"]
        if current_side == active_side:
            continue
        if active_side is not None and active_start is not None:
            permission_zones.append({
                "side": active_side,
                "startTime": active_start,
                "endTime": confirmed_at,
            })
        active_side = current_side
        active_start = confirmed_at if current_side is not None else None

    if active_side is not None and active_start is not None:
        if selected_timeframe == "BOTH":
            end_time = min(
                pd.to_datetime(h1_candles["date"], utc=True).iloc[-1] + pd.Timedelta(hours=1),
                pd.to_datetime(h4_candles["date"], utc=True).iloc[-1] + pd.Timedelta(hours=4),
            )
        else:
            selected_candles = h1_candles if selected_timeframe == "H1" else h4_candles
            hours = 1 if selected_timeframe == "H1" else 4
            end_time = (
                pd.to_datetime(selected_candles["date"], utc=True).iloc[-1]
                + pd.Timedelta(hours=hours)
            )
        if end_time >= pd.Timestamp(active_start):
            permission_zones.append({
                "side": active_side,
                "startTime": active_start,
                "endTime": end_time.isoformat(),
            })

    return {
        "approvedSide": approved_side,
        "selectedTimeframe": selected_timeframe,
        "timeframes": timeframes,
        "pivots": pivots,
        "permissionZones": permission_zones,
    }
