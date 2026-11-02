"""Entry filter that combines the MACRO, MESO and MICRO layers without lookahead."""

from __future__ import annotations

import numpy as np
import pandas as pd

from freqtrade.forex.mtf.config import (
    SESSION_WINDOWS_UTC,
    MacroState,
    MtfConfig,
    config_from_settings,
    settings_from_config,
)
from freqtrade.forex.mtf.layers import (
    TRIGGERS,
    TriggerFn,
    macro_layer,
    meso_layer,
    resample_ohlcv,
    zone_distance,
)
from freqtrade.forex.mtf.timeframes import (
    LADDER_MINUTES,
    get_timeframes,
    normalize_timeframe,
    to_freqtrade_timeframe,
)


REQUIRED_COLUMNS = ("date", "open", "high", "low", "close")
MTF_COLUMNS = (
    "mtf_macro_state",
    "mtf_macro_direction",
    "mtf_macro_score",
    "mtf_in_zone",
    "mtf_risk_multiplier",
    "mtf_allow_long",
    "mtf_allow_short",
)


def normalize_mtf_filter(settings: object | None, entry_timeframe: str) -> dict[str, object]:
    """Validate the API settings and attach the timeframes derived from ``entry_timeframe``.

    ``None`` means "not configured" and yields a disabled filter, which keeps older approvals
    and API clients behaving exactly as before.
    """
    config = config_from_settings({"enabled": False} if settings is None else settings)
    normalized = settings_from_config(config)
    if config.enabled:
        meso, macro = get_timeframes(entry_timeframe, config.timeframe_map)
        normalized.update(
            {
                "entryTimeframe": normalize_timeframe(entry_timeframe),
                "mesoTimeframe": meso,
                "macroTimeframe": macro,
            }
        )
    return normalized


def mtf_warmup_candles(entry_timeframe: str, config: MtfConfig) -> int:
    """Entry candles needed before the MACRO layer's slow EMA is valid."""
    _, macro = get_timeframes(entry_timeframe, config.timeframe_map)
    ratio = LADDER_MINUTES[macro] // LADDER_MINUTES[normalize_timeframe(entry_timeframe)]
    return ratio * (config.ema_slow // 2 + config.slope_lookback + 1)


def _align(frame: pd.DataFrame, index: pd.DatetimeIndex) -> pd.DataFrame:
    """Use only the last CLOSED higher-timeframe candle for every entry candle."""
    return frame.shift(1).reindex(index, method="ffill")


def _session_mask(index: pd.DatetimeIndex, session: str) -> np.ndarray:
    if session == "off":
        return np.ones(len(index), dtype=bool)
    start, end = SESSION_WINDOWS_UTC[session]
    return (index.hour >= start) & (index.hour < end)


def _news_mask(index: pd.DatetimeIndex, blackouts: tuple[tuple[str, str], ...]) -> np.ndarray:
    allowed = np.ones(len(index), dtype=bool)
    for start, end in blackouts:
        begin, finish = pd.Timestamp(start), pd.Timestamp(end)
        begin = begin.tz_localize("UTC") if begin.tzinfo is None else begin.tz_convert("UTC")
        finish = finish.tz_localize("UTC") if finish.tzinfo is None else finish.tz_convert("UTC")
        allowed &= ~((index >= begin) & (index < finish))
    return allowed


def compute_mtf_frame(
    candles: pd.DataFrame, config: MtfConfig, entry_timeframe: str
) -> pd.DataFrame:
    """Compute the per-candle MTF permissions, indexed by candle open time (UTC).

    Higher timeframes are resampled from ``candles`` themselves and shifted by one closed
    candle, so the result for a candle never depends on later data.
    """
    missing = [column for column in REQUIRED_COLUMNS if column not in candles.columns]
    if missing:
        raise ValueError(f"MTF candles missing columns: {', '.join(missing)}")
    meso_tf, macro_tf = get_timeframes(entry_timeframe, config.timeframe_map)
    index = pd.DatetimeIndex(pd.to_datetime(candles["date"], utc=True)).as_unit("ns")
    close = pd.Series(candles["close"].to_numpy(dtype=float), index=index)

    macro = _align(macro_layer(resample_ohlcv(candles, macro_tf), config), index)
    state = macro["macro_state"].fillna(MacroState.TRANSITION).astype(int)
    direction = macro["macro_direction"].fillna(0).astype(int)
    trend_active = (
        (state != MacroState.TRANSITION)
        & (macro["macro_regime_ok"].fillna(0) > 0.5)
        & (macro["macro_risk"].fillna(0) > 0)
    )
    allow_long = trend_active & (direction == 1)
    allow_short = trend_active & (direction == -1)
    risk = macro["macro_risk"].fillna(0.0)
    if not config.use_macro:
        allow_long = pd.Series(True, index=index)
        allow_short = pd.Series(True, index=index)
        risk = pd.Series(1.0, index=index)

    meso = _align(meso_layer(resample_ohlcv(candles, meso_tf), config), index)
    level_columns: dict[str, list[str]] = {
        "ema": ["meso_ema"],
        "swing": ["meso_swing_high", "meso_swing_low"],
    }
    levels = pd.DataFrame(index=index)
    for source in config.zone_sources:
        if source in level_columns:
            for column in level_columns[source]:
                levels[column] = meso[column]
        else:
            period = "D1" if source == "prev_day" else "W1"
            previous = _align(resample_ohlcv(candles, period)[["high", "low"]], index)
            levels[f"{source}_high"] = previous["high"]
            levels[f"{source}_low"] = previous["low"]
    in_zone = zone_distance(close, levels) <= config.zone_atr * meso["meso_atr"]
    if not config.use_meso:
        in_zone = pd.Series(True, index=index)

    permitted = pd.Series(
        _session_mask(index, config.session) & _news_mask(index, config.news_blackouts),
        index=index,
    )
    return pd.DataFrame(
        {
            "mtf_macro_state": state,
            "mtf_macro_direction": direction,
            "mtf_macro_score": macro["macro_score"].fillna(0.0),
            "mtf_in_zone": in_zone.astype(bool),
            "mtf_risk_multiplier": risk,
            "mtf_allow_long": (allow_long & in_zone & permitted).astype(bool),
            "mtf_allow_short": (allow_short & in_zone & permitted).astype(bool),
        },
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
    trigger: TriggerFn | None = None,
) -> pd.DataFrame:
    """Gate strategy entries: trigger == bias and price inside a valid zone.

    By default the strategy's own ``enter_long`` / ``enter_short`` columns are the MICRO
    trigger. A built-in or custom ``trigger`` returning +1 / -1 / 0 replaces them instead.
    """
    if not config.enabled:
        return dataframe
    permissions = (
        compute_mtf_frame(dataframe, config, entry_timeframe).set_axis(dataframe.index)
        if mtf_frame is None
        else align_mtf_frame(mtf_frame, dataframe)
    )
    result = dataframe.copy()
    for column in MTF_COLUMNS:
        result[column] = permissions[column]
    allow_long = permissions["mtf_allow_long"].astype(bool)
    allow_short = permissions["mtf_allow_short"].astype(bool)

    selected = trigger or (
        None if config.micro_trigger == "strategy" else TRIGGERS[config.micro_trigger]
    )
    if selected is None:
        if "enter_long" in result:
            result["enter_long"] = result["enter_long"].fillna(False).astype(bool) & allow_long
        if "enter_short" in result:
            result["enter_short"] = result["enter_short"].fillna(False).astype(bool) & allow_short
    else:
        signal = selected(dataframe, config)
        result["enter_long"] = (signal == 1) & allow_long
        result["enter_short"] = (signal == -1) & allow_short
    return result


__all__ = [
    "MTF_COLUMNS",
    "MacroState",
    "MtfConfig",
    "align_mtf_frame",
    "apply_mtf_filter",
    "compute_mtf_frame",
    "mtf_warmup_candles",
    "normalize_mtf_filter",
    "to_freqtrade_timeframe",
]
