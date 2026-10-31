"""Forex strategy that trades parallel regression channels (up, down, range, undefined)."""

import numpy as np
import talib.abstract as ta
from numpy.lib.stride_tricks import sliding_window_view
from pandas import DataFrame, Series

from freqtrade.forex.features import apply_entry_signals, copy_strategy_parameters
from freqtrade.strategy import DecimalParameter, IntParameter, IStrategy

CHANNEL_UNDEFINED = 0
CHANNEL_UP = 1
CHANNEL_DOWN = -1
CHANNEL_RANGE = 2
_CHUNK = 20000


def rolling_channel_fit(
    close: np.ndarray, high: np.ndarray, low: np.ndarray, length: int
) -> tuple[np.ndarray, ...]:
    """Regression of close over a trailing window, widened to contain every high and low.

    Returns arrays of (slope, line value on the last window bar, upper offset, lower
    offset, r2). Only data up to each bar is used, so there is no lookahead.
    """
    size = len(close)
    slope = np.full(size, np.nan)
    end_value = np.full(size, np.nan)
    up_offset = np.full(size, np.nan)
    dn_offset = np.full(size, np.nan)
    r2 = np.full(size, np.nan)
    if size < length:
        return slope, end_value, up_offset, dn_offset, r2

    x = np.arange(length, dtype=float)
    x_centered = x - x.mean()
    sxx = float((x_centered**2).sum())
    windows = size - length + 1
    for start in range(0, windows, _CHUNK):
        stop = min(start + _CHUNK, windows)
        sl = slice(start, stop + length - 1)
        c = sliding_window_view(close[sl], length)
        h = sliding_window_view(high[sl], length)
        lo = sliding_window_view(low[sl], length)
        y_mean = c.mean(axis=1)
        y_centered = c - y_mean[:, None]
        b = (y_centered * x_centered).sum(axis=1) / sxx
        fitted = y_mean[:, None] + b[:, None] * x_centered
        ss_res = ((c - fitted) ** 2).sum(axis=1)
        ss_tot = (y_centered**2).sum(axis=1)
        out = slice(start + length - 1, stop + length - 1)
        slope[out] = b
        end_value[out] = fitted[:, -1]
        up_offset[out] = np.maximum((h - fitted).max(axis=1), 0.0)
        dn_offset[out] = np.maximum((fitted - lo).max(axis=1), 0.0)
        with np.errstate(divide="ignore", invalid="ignore"):
            r2[out] = np.where(ss_tot > 0, 1.0 - ss_res / ss_tot, 0.0)
    return slope, end_value, up_offset, dn_offset, r2


def classify_candidates(
    slope: np.ndarray,
    r2: np.ndarray,
    atr: np.ndarray,
    length: int,
    trend_drift: float,
    range_drift: float,
    min_r2: float,
) -> np.ndarray:
    """Per-bar candidate channel type from window drift measured in ATR units."""
    with np.errstate(divide="ignore", invalid="ignore"):
        drift = slope * (length - 1) / atr
    types = np.full(len(slope), CHANNEL_UNDEFINED, dtype=int)
    types[(drift >= trend_drift) & (r2 >= min_r2)] = CHANNEL_UP
    types[(drift <= -trend_drift) & (r2 >= min_r2)] = CHANNEL_DOWN
    types[np.abs(drift) <= range_drift] = CHANNEL_RANGE
    return types


def build_channels(
    close: np.ndarray,
    cand_type: np.ndarray,
    slope: np.ndarray,
    end_value: np.ndarray,
    up_offset: np.ndarray,
    dn_offset: np.ndarray,
    confirm_bars: int,
    break_tolerance: float,
) -> dict[str, np.ndarray]:
    """Run the channel state machine.

    A channel is anchored when a new candidate type persists for ``confirm_bars`` bars,
    then extended as two parallel lines. Same-type breakouts re-anchor the lines; a
    different type must persist before it replaces the channel. Until then the market
    stays ``undefined`` (no channel drawn).
    """
    size = len(close)
    ch_type = np.zeros(size, dtype=int)
    ch_slope = np.full(size, np.nan)
    mid = np.full(size, np.nan)
    upper = np.full(size, np.nan)
    lower = np.full(size, np.nan)
    changed = np.zeros(size, dtype=bool)

    active = CHANNEL_UNDEFINED
    anchor_index = 0
    anchor_mid = anchor_slope = anchor_up = anchor_dn = 0.0
    pending_type = CHANNEL_UNDEFINED
    pending_count = 0

    def anchor(index: int) -> None:
        nonlocal anchor_index, anchor_mid, anchor_slope, anchor_up, anchor_dn
        anchor_index = index
        anchor_mid = end_value[index]
        anchor_slope = slope[index]
        anchor_up = up_offset[index]
        anchor_dn = dn_offset[index]

    for i in range(size):
        cand = cand_type[i]
        if np.isnan(slope[i]):
            continue
        if active == cand:
            pending_count = 0
            if active != CHANNEL_UNDEFINED:
                line = anchor_mid + anchor_slope * (i - anchor_index)
                width = anchor_up + anchor_dn
                tol = break_tolerance * width
                if close[i] > line + anchor_up + tol or close[i] < line - anchor_dn - tol:
                    anchor(i)
        else:
            if cand == pending_type:
                pending_count += 1
            else:
                pending_type = cand
                pending_count = 1
            if pending_count >= confirm_bars:
                active = cand
                pending_count = 0
                if active != CHANNEL_UNDEFINED:
                    anchor(i)
                    changed[i] = True
        ch_type[i] = active
        if active != CHANNEL_UNDEFINED:
            line = anchor_mid + anchor_slope * (i - anchor_index)
            ch_slope[i] = anchor_slope
            mid[i] = line
            upper[i] = line + anchor_up
            lower[i] = line - anchor_dn

    return {
        "channel_type": ch_type,
        "channel_slope": ch_slope,
        "channel_mid": mid,
        "channel_upper": upper,
        "channel_lower": lower,
        "channel_change": changed,
    }


class ForexChannelStrategy(IStrategy):
    """Trade channel changes, plus pivot pullbacks inside up and down channels."""

    INTERFACE_VERSION = 3
    can_short = True
    timeframe = "15m"
    startup_candle_count = 900
    precompute_backtest_indicators = True
    minimal_roi = {
        "0": 0.0005,
        "60": 0.0004,
        "180": 0.0003,
        "360": 0.0002,
        "720": 0.0,
    }
    stoploss = -0.50
    process_only_new_candles = True
    use_exit_signal = True

    channel_length = IntParameter(30, 150, default=60, space="buy")
    trend_drift = DecimalParameter(1.0, 6.0, default=2.5, decimals=1, space="buy")
    range_drift = DecimalParameter(0.2, 2.0, default=1.0, decimals=1, space="buy")
    min_r2 = DecimalParameter(0.2, 0.9, default=0.5, decimals=2, space="buy")
    confirm_bars = IntParameter(1, 10, default=3, space="buy")
    pivot_len = IntParameter(2, 10, default=4, space="buy")
    touch_frac = DecimalParameter(0.1, 0.5, default=0.25, decimals=2, space="buy")
    use_pullback_entries = IntParameter(0, 1, default=1, space="buy")
    hyperopt_search_bounds = {
        "channel_length": (30, 150),
        "trend_drift": (1.0, 6.0),
        "range_drift": (0.2, 2.0),
        "min_r2": (0.2, 0.9),
        "confirm_bars": (1, 10),
        "pivot_len": (2, 10),
        "touch_frac": (0.1, 0.5),
        "use_pullback_entries": (0, 1),
    }

    plot_config = {
        "main_plot": {
            "channel_upper": {"color": "green"},
            "channel_mid": {"color": "gray"},
            "channel_lower": {"color": "red"},
        },
        "subplots": {
            "Channel type (1 up, -1 down, 2 range, 0 undefined)": {
                "channel_type": {"color": "blue"},
            },
        },
    }

    def __init__(self, config: dict | None = None) -> None:
        super().__init__(config or {})
        copy_strategy_parameters(self)

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        length = int(self.channel_length.value)
        pivot = int(self.pivot_len.value)
        close = dataframe["close"].to_numpy(dtype=float)
        high = dataframe["high"].to_numpy(dtype=float)
        low = dataframe["low"].to_numpy(dtype=float)
        atr = ta.ATR(dataframe, timeperiod=14).to_numpy(dtype=float)

        slope, end_value, up_off, dn_off, r2 = rolling_channel_fit(close, high, low, length)
        cand = classify_candidates(
            slope,
            r2,
            atr,
            length,
            float(self.trend_drift.value),
            float(self.range_drift.value),
            float(self.min_r2.value),
        )
        channels = build_channels(
            close,
            cand,
            slope,
            end_value,
            up_off,
            dn_off,
            int(self.confirm_bars.value),
            break_tolerance=0.1,
        )
        for name, values in channels.items():
            dataframe[name] = values

        # Swing points are confirmed `pivot` bars late, so they never look ahead.
        window = 2 * pivot + 1
        pivot_low = dataframe["low"].shift(pivot).eq(dataframe["low"].rolling(window).min())
        pivot_high = dataframe["high"].shift(pivot).eq(dataframe["high"].rolling(window).max())
        dataframe["pivot_low_price"] = dataframe["low"].shift(pivot).where(pivot_low)
        dataframe["pivot_high_price"] = dataframe["high"].shift(pivot).where(pivot_high)
        return dataframe

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        pivot = int(self.pivot_len.value)
        channel_type = dataframe["channel_type"]
        changed = dataframe["channel_change"].astype(bool)
        long_signal = changed & channel_type.eq(CHANNEL_UP)
        short_signal = changed & channel_type.eq(CHANNEL_DOWN)

        if int(self.use_pullback_entries.value):
            width = dataframe["channel_upper"] - dataframe["channel_lower"]
            drift_back = dataframe["channel_slope"] * pivot
            zone = float(self.touch_frac.value) * width
            lower_at_pivot = dataframe["channel_lower"] - drift_back
            upper_at_pivot = dataframe["channel_upper"] - drift_back
            low_touch = dataframe["pivot_low_price"] <= lower_at_pivot + zone
            high_touch = dataframe["pivot_high_price"] >= upper_at_pivot - zone
            pivot_low_seen = dataframe["pivot_low_price"].notna()
            pivot_high_seen = dataframe["pivot_high_price"].notna()
            long_signal |= channel_type.eq(CHANNEL_UP) & pivot_low_seen & low_touch
            short_signal |= channel_type.eq(CHANNEL_DOWN) & pivot_high_seen & high_touch

        return apply_entry_signals(
            dataframe, Series(long_signal), Series(short_signal), self.timeframe
        )

    def populate_exit_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        changed = dataframe["channel_change"].astype(bool)
        dataframe["exit_long"] = changed & dataframe["channel_type"].eq(CHANNEL_DOWN)
        dataframe["exit_short"] = changed & dataframe["channel_type"].eq(CHANNEL_UP)
        return dataframe
