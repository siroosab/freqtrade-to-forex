"""Higher-timeframe breakout filter applied to strategy entries without lookahead.

The entry-timeframe close is compared with the high/low of the last CLOSED candle of every
selected higher timeframe. Longs need ``close > high_htf`` and shorts need
``close < low_htf`` for all selected timeframes.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

import pandas as pd

from freqtrade.forex.mtf.timeframes import FILTER_MINUTES, FILTER_TIMEFRAMES, timeframe_minutes


REQUIRED_COLUMNS = ("date", "high", "low", "close")
MTF_COLUMNS = ("mtf_allow_long", "mtf_allow_short")


@dataclass(frozen=True)
class MtfConfig:
    enabled: bool = False
    timeframes: tuple[str, ...] = ()

    @property
    def active(self) -> tuple[str, ...]:
        return self.timeframes if self.enabled else ()


def normalize_mtf_filter(settings: object | None, entry_timeframe: str) -> dict[str, object]:
    """Validate the API settings against ``entry_timeframe``.

    ``None`` means "not configured" and yields a disabled filter, which keeps older approvals
    and API clients behaving exactly as before.
    """
    if settings is None:
        return {"enabled": False, "timeframes": []}
    if not isinstance(settings, Mapping):
        raise ValueError("mtfFilter must be an object")
    enabled = settings.get("enabled", False)
    if not isinstance(enabled, bool):
        raise ValueError("mtfFilter.enabled must be a boolean")
    raw = settings.get("timeframes")
    if raw is None:
        legacy = settings.get("conditions")
        raw = list(legacy) if isinstance(legacy, Mapping) else []
    if not isinstance(raw, (list, tuple)):
        raise ValueError("mtfFilter.timeframes must be a list")
    unknown = [item for item in raw if item not in FILTER_TIMEFRAMES]
    if unknown:
        raise ValueError(f"Unsupported mtfFilter timeframes: {', '.join(map(str, unknown))}")
    timeframes = [name for name in FILTER_TIMEFRAMES if name in raw]
    if enabled:
        if not timeframes:
            raise ValueError("mtfFilter needs at least one higher timeframe when enabled")
        entry_minutes = timeframe_minutes(entry_timeframe)
        for name in timeframes:
            if FILTER_MINUTES[name] <= entry_minutes:
                raise ValueError(
                    f"mtfFilter timeframe {name} must be larger than the entry timeframe "
                    f"{entry_timeframe}"
                )
    return {"enabled": enabled, "timeframes": timeframes}


def config_from_settings(settings: Mapping[str, object]) -> MtfConfig:
    return MtfConfig(
        enabled=bool(settings.get("enabled")),
        timeframes=tuple(settings.get("timeframes") or ()),  # type: ignore[call-overload]
    )


def mtf_warmup_candles(entry_timeframe: str, config: MtfConfig) -> int:
    """Entry candles needed before the slowest selected timeframe has a closed candle."""
    active = config.active
    if not active:
        return 0
    entry_minutes = timeframe_minutes(entry_timeframe)
    slowest = max(FILTER_MINUTES[name] for name in active)
    return -(-slowest // entry_minutes) * 2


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
    frame = pd.DataFrame(
        {column: candles[column].to_numpy(dtype=float) for column in ("high", "low", "close")},
        index=index,
    )
    close = frame["close"]
    allow_long = pd.Series(True, index=index)
    allow_short = pd.Series(True, index=index)
    for name in config.active:
        higher = (
            frame.resample(f"{FILTER_MINUTES[name]}min", label="left", closed="left")
            .agg({"high": "max", "low": "min", "close": "last"})
            .dropna(subset=["close"])
            .shift(1)
        )
        reference = higher.reindex(index, method="ffill")
        allow_long &= (close > reference["high"]).fillna(False)
        allow_short &= (close < reference["low"]).fillna(False)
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
    """Keep ``enter_long`` / ``enter_short`` only where the close comparison holds."""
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
