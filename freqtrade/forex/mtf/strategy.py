"""Higher-timeframe EMA9 momentum filter applied to strategy entries without lookahead.

For every selected timeframe the EMA9 of that timeframe's own closes is compared with its
own value 1, 2 and/or 3 candles earlier. Longs need ``ema9 < ema9.shift(n)`` and shorts need
``ema9 > ema9.shift(n)`` for every selected ``n`` of every selected timeframe.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

import pandas as pd

from freqtrade.forex.mtf.timeframes import FILTER_MINUTES, FILTER_TIMEFRAMES, timeframe_minutes


EMA_PERIOD = 9
SHIFTS: tuple[int, ...] = (1, 2, 3)
REQUIRED_COLUMNS = ("date", "open", "high", "low", "close")
MTF_COLUMNS = ("mtf_allow_long", "mtf_allow_short")
_PERIOD_WARMUP = EMA_PERIOD * 3 + max(SHIFTS) + 1


@dataclass(frozen=True)
class MtfConfig:
    """``conditions`` maps a timeframe (``M30``/``H1``/``H4``) to the selected shifts."""

    enabled: bool = False
    conditions: Mapping[str, tuple[int, ...]] | None = None

    @property
    def active(self) -> dict[str, tuple[int, ...]]:
        return dict(self.conditions or {}) if self.enabled else {}


def normalize_mtf_filter(settings: object | None, entry_timeframe: str) -> dict[str, object]:
    """Validate the API settings against ``entry_timeframe``.

    ``None`` means "not configured" and yields a disabled filter, which keeps older approvals
    and API clients behaving exactly as before.
    """
    if settings is None:
        return {"enabled": False, "conditions": {}}
    if not isinstance(settings, Mapping):
        raise ValueError("mtfFilter must be an object")
    enabled = settings.get("enabled", False)
    if not isinstance(enabled, bool):
        raise ValueError("mtfFilter.enabled must be a boolean")
    raw = settings.get("conditions") or {}
    if not isinstance(raw, Mapping):
        raise ValueError("mtfFilter.conditions must be an object")
    unknown = set(raw) - set(FILTER_TIMEFRAMES)
    if unknown:
        raise ValueError(f"Unsupported mtfFilter timeframes: {', '.join(sorted(map(str, unknown)))}")
    conditions: dict[str, list[int]] = {}
    for name in FILTER_TIMEFRAMES:
        shifts = raw.get(name)
        if shifts is None:
            continue
        if not isinstance(shifts, (list, tuple)) or any(
            isinstance(item, bool) or item not in SHIFTS for item in shifts
        ):
            raise ValueError(f"mtfFilter.conditions.{name} must list shifts from {list(SHIFTS)}")
        if shifts:
            conditions[name] = sorted(set(shifts))
    if enabled:
        if not conditions:
            raise ValueError("mtfFilter needs at least one timeframe condition when enabled")
        entry_minutes = timeframe_minutes(entry_timeframe)
        for name in conditions:
            if FILTER_MINUTES[name] <= entry_minutes:
                raise ValueError(
                    f"mtfFilter timeframe {name} must be larger than the entry timeframe "
                    f"{entry_timeframe}"
                )
    return {"enabled": enabled, "conditions": conditions}


def config_from_settings(settings: Mapping[str, object]) -> MtfConfig:
    conditions = settings.get("conditions") or {}
    return MtfConfig(
        enabled=bool(settings.get("enabled")),
        conditions={name: tuple(shifts) for name, shifts in dict(conditions).items()},  # type: ignore[call-overload]
    )


def mtf_warmup_candles(entry_timeframe: str, config: MtfConfig) -> int:
    """Entry candles needed before the slowest selected timeframe's EMA9 is stable."""
    active = config.active
    if not active:
        return 0
    entry_minutes = timeframe_minutes(entry_timeframe)
    slowest = max(FILTER_MINUTES[name] for name in active)
    return -(-slowest // entry_minutes) * _PERIOD_WARMUP


def _resample_close(candles: pd.DataFrame, minutes: int) -> pd.Series:
    index = pd.DatetimeIndex(pd.to_datetime(candles["date"], utc=True)).as_unit("ns")
    close = pd.Series(candles["close"].to_numpy(dtype=float), index=index)
    return close.resample(f"{minutes}min", label="left", closed="left").last().dropna()


def compute_mtf_frame(
    candles: pd.DataFrame, config: MtfConfig, entry_timeframe: str
) -> pd.DataFrame:
    """Per-candle long/short permissions indexed by candle open time (UTC).

    Higher-timeframe candles are resampled from ``candles`` and shifted by one closed candle,
    so the result for a candle never depends on later data.
    """
    missing = [column for column in REQUIRED_COLUMNS if column not in candles.columns]
    if missing:
        raise ValueError(f"MTF candles missing columns: {', '.join(missing)}")
    index = pd.DatetimeIndex(pd.to_datetime(candles["date"], utc=True)).as_unit("ns")
    allow_long = pd.Series(True, index=index)
    allow_short = pd.Series(True, index=index)
    for name, shifts in config.active.items():
        ema = _resample_close(candles, FILTER_MINUTES[name]).ewm(
            span=EMA_PERIOD, adjust=False, min_periods=EMA_PERIOD
        ).mean()
        rising = pd.DataFrame({n: (ema < ema.shift(n)) & ema.shift(n).notna() for n in shifts})
        falling = pd.DataFrame({n: (ema > ema.shift(n)) & ema.shift(n).notna() for n in shifts})
        long_ok = rising.all(axis=1).astype(float).shift(1)
        short_ok = falling.all(axis=1).astype(float).shift(1)
        allow_long &= long_ok.reindex(index, method="ffill").fillna(0.0).astype(bool)
        allow_short &= short_ok.reindex(index, method="ffill").fillna(0.0).astype(bool)
    return pd.DataFrame(
        {"mtf_allow_long": allow_long.astype(bool), "mtf_allow_short": allow_short.astype(bool)},
        index=index,
    )


def align_mtf_frame(frame: pd.DataFrame, dataframe: pd.DataFrame) -> pd.DataFrame:
    """Select the rows of a (possibly longer) MTF frame matching ``dataframe``'s candles."""
    dates = pd.DatetimeIndex(pd.to_datetime(dataframe["date"], utc=True)).as_unit("ns")
    selected = frame.reindex(dates)
    if selected["mtf_allow_long"].isna().any():
        raise ValueError("MTF frame does not cover every candle")
    selected.index = dataframe.index
    return selected


def apply_mtf_filter(
    dataframe: pd.DataFrame,
    config: MtfConfig,
    entry_timeframe: str,
    *,
    mtf_frame: pd.DataFrame | None = None,
) -> pd.DataFrame:
    """Keep ``enter_long`` / ``enter_short`` only where the EMA9 conditions hold."""
    if not config.active:
        return dataframe
    permissions = (
        compute_mtf_frame(dataframe, config, entry_timeframe).set_axis(dataframe.index)
        if mtf_frame is None
        else align_mtf_frame(mtf_frame, dataframe)
    )
    result = dataframe.copy()
    for column in MTF_COLUMNS:
        result[column] = permissions[column]
    if "enter_long" in result:
        result["enter_long"] = result["enter_long"].fillna(False).astype(bool) & permissions[
            "mtf_allow_long"
        ].astype(bool)
    if "enter_short" in result:
        result["enter_short"] = result["enter_short"].fillna(False).astype(bool) & permissions[
            "mtf_allow_short"
        ].astype(bool)
    return result


__all__ = [
    "MTF_COLUMNS",
    "MtfConfig",
    "align_mtf_frame",
    "apply_mtf_filter",
    "compute_mtf_frame",
    "config_from_settings",
    "mtf_warmup_candles",
    "normalize_mtf_filter",
]
