"""Rolling Candle Profile strategy translated from the attached Pine indicator."""

import math
from datetime import datetime

import numpy as np
import pandas as pd
from numpy.lib.stride_tricks import sliding_window_view
from pandas import DataFrame, Series

from freqtrade.forex.features import copy_strategy_parameters
from freqtrade.persistence import Trade
from freqtrade.strategy import (
    CategoricalParameter,
    DecimalParameter,
    IntParameter,
    IStrategy,
    stoploss_from_absolute,
)


_PROFILE_LOOKBACK = 60
_BAND_COUNT = 12
_AGE_WEIGHTS = np.power(0.5, np.arange(_PROFILE_LOOKBACK, dtype=float) / 3.0)


def _clamp(values: np.ndarray, low: float, high: float) -> np.ndarray:
    return np.clip(values, low, high)


def _kernel(here: np.ndarray, center: np.ndarray, inverse_width: np.ndarray) -> np.ndarray:
    q = 1.0 - np.abs(here - center) * inverse_width
    positive = np.maximum(q, 0.0)
    return positive * positive * (3.0 - 2.0 * positive)


def _edge_signals(signals: Series, minimum_gap: int) -> Series:
    """Keep rising edges separated by the Pine signal-spacing rule."""
    values = signals.fillna(False).to_numpy(dtype=bool)
    result: np.ndarray = np.zeros(len(values), dtype=bool)
    previous_active = False
    last_signal = -minimum_gap
    for index, active in enumerate(values):
        rising = active and not previous_active
        if rising and index - last_signal >= minimum_gap:
            result[index] = True
            last_signal = index
        previous_active = active
    return Series(result, index=signals.index, dtype=bool)


class ForexRollingProfileStrategy(IStrategy):
    """Follow rolling candle-pressure imbalance aligned with a rising/falling anchor."""

    INTERFACE_VERSION = 3
    can_short = True
    timeframe = "15m"
    startup_candle_count = 250
    precompute_backtest_indicators = True
    process_only_new_candles = True
    use_exit_signal = True
    minimal_roi: dict[str, float] = {}
    stoploss = -0.10
    use_custom_stoploss = True

    anchor_type = CategoricalParameter(
        ["EMA", "SMA", "VWMA", "VWAP", "Donchian Mid"],
        default="EMA",
        space="buy",
    )
    anchor_length = IntParameter(10, 60, default=21, space="buy")
    pressure_mode = CategoricalParameter(
        ["Price Pressure", "Volume Delta", "Hybrid"],
        default="Price Pressure",
        space="buy",
    )
    price_width = DecimalParameter(0.01, 0.50, default=0.10, decimals=2, space="buy")
    wick_weight = DecimalParameter(0.0, 1.5, default=0.85, decimals=2, space="buy")
    dominance_threshold = DecimalParameter(0.10, 0.55, default=0.25, decimals=2, space="buy")
    minimum_bands = IntParameter(4, 10, default=7, space="buy")
    signal_gap = IntParameter(2, 15, default=6, space="buy")
    stoploss_pct = DecimalParameter(0.5, 4.0, default=2.0, decimals=2, space="sell")

    hyperopt_search_bounds = {
        "anchor_length": (10, 60),
        "price_width": (0.01, 0.50),
        "wick_weight": (0.0, 1.5),
        "dominance_threshold": (0.10, 0.55),
        "minimum_bands": (4, 10),
        "signal_gap": (2, 15),
        "stoploss_pct": (0.5, 4.0),
    }

    risk_per_trade_pct = 0.5
    max_leverage = 3.0
    profile_brightness = 3.0

    def __init__(self, config: dict | None = None) -> None:
        super().__init__(config or {})
        copy_strategy_parameters(self)

    def _anchor(self, dataframe: DataFrame, length: int) -> Series:
        close = pd.to_numeric(dataframe["close"], errors="coerce")
        kind = self.anchor_type.value
        if kind == "EMA":
            return close.ewm(span=length, adjust=False, min_periods=length).mean()
        if kind == "SMA":
            return close.rolling(length, min_periods=length).mean()
        if kind == "VWMA":
            volume = pd.to_numeric(dataframe["volume"], errors="coerce").clip(lower=0)
            numerator = (close * volume).rolling(length, min_periods=length).sum()
            denominator = volume.rolling(length, min_periods=length).sum()
            return numerator.div(denominator.where(denominator > 0)).fillna(
                close.ewm(span=length, adjust=False, min_periods=length).mean()
            )
        if kind == "VWAP":
            typical = (dataframe["high"] + dataframe["low"] + dataframe["close"]) / 3.0
            volume = pd.to_numeric(dataframe["volume"], errors="coerce").clip(lower=0)
            weight = volume.where(volume > 0, 1.0)
            if "date" in dataframe:
                session = pd.to_datetime(dataframe["date"], utc=True).dt.floor("D")
                numerator = (typical * weight).groupby(session, sort=False).cumsum()
                denominator = weight.groupby(session, sort=False).cumsum()
                return numerator / denominator
            return (typical * weight).cumsum() / weight.cumsum()
        if kind == "Donchian Mid":
            upper = dataframe["high"].rolling(length, min_periods=length).max().shift(1)
            lower = dataframe["low"].rolling(length, min_periods=length).min().shift(1)
            return (upper + lower) / 2.0
        raise ValueError(f"Unsupported anchor_type: {kind}")

    def _candle_pressure(self, dataframe: DataFrame) -> DataFrame:
        """Approximate candle response/volume pressure without claiming true bid/ask delta."""
        open_price = pd.to_numeric(dataframe["open"], errors="coerce")
        high = pd.to_numeric(dataframe["high"], errors="coerce")
        low = pd.to_numeric(dataframe["low"], errors="coerce")
        close = pd.to_numeric(dataframe["close"], errors="coerce")
        volume = pd.to_numeric(dataframe["volume"], errors="coerce").fillna(0.0)
        price_range = (high - low).clip(lower=np.finfo(float).eps)
        directional = _clamp(((close - open_price) / price_range).to_numpy(), -1.0, 1.0)
        travel = _clamp(
            ((close - close.shift(1).fillna(open_price)) / price_range).to_numpy(),
            -1.5,
            1.5,
        )
        close_location = _clamp(((2.0 * close - high - low) / price_range).to_numpy(), -1.0, 1.0)
        response = _clamp(
            0.55 * travel + 0.25 * directional + 0.20 * close_location,
            -1.5,
            1.5,
        )
        force = np.abs(response)
        prior_travel = (close.shift(1) - close.shift(2)).fillna(0.0).to_numpy()
        continuation = np.where(
            prior_travel * response > 0.0,
            1.45,
            np.where(prior_travel * response < 0.0, 0.55, 1.0),
        )
        raw_volume = np.where(volume.to_numpy() > 0.0, volume.to_numpy(), 1.0)
        is_price = self.pressure_mode.value == "Price Pressure"
        is_hybrid = self.pressure_mode.value == "Hybrid"
        weighted_volume = raw_volume * (0.65 + force * 0.70) if is_hybrid else raw_volume
        flow_direction = (
            _clamp(0.45 * directional + 0.55 * response, -1.0, 1.0) if is_hybrid else directional
        )
        buy = (
            np.maximum(response, 0.0) * (1.0 + force * 1.25) * continuation * 2.0
            if is_price
            else weighted_volume * (1.0 + flow_direction) * 0.5
        )
        sell = (
            np.maximum(-response, 0.0) * (1.0 + force * 1.25) * continuation * 2.0
            if is_price
            else weighted_volume * (1.0 - flow_direction) * 0.5
        )
        lower_wick = (np.maximum(0.0, np.minimum(open_price, close) - low) / price_range).to_numpy()
        upper_wick = (
            np.maximum(0.0, high - np.maximum(open_price, close)) / price_range
        ).to_numpy()
        buy_rejection = (
            lower_wick * (0.35 + 1.20 * np.maximum(response, 0.0))
            if is_price
            else weighted_volume * lower_wick
        )
        sell_rejection = (
            upper_wick * (0.35 + 1.20 * np.maximum(-response, 0.0))
            if is_price
            else weighted_volume * upper_wick
        )
        stalled = (
            (1.0 - np.clip(force, 0.0, 1.0)) * 0.20
            if is_price
            else weighted_volume * (1.0 - np.abs(directional))
        )
        typical = (high + low + close).to_numpy() / 3.0
        if is_price:
            buy_center = close.to_numpy() * 0.70 + high.to_numpy() * 0.30
            sell_center = close.to_numpy() * 0.70 + low.to_numpy() * 0.30
        elif is_hybrid:
            buy_center = typical * 0.75 + high.to_numpy() * 0.25
            sell_center = typical * 0.75 + low.to_numpy() * 0.25
        else:
            buy_center = sell_center = typical
        low_center = (low.to_numpy() + np.minimum(open_price, close).to_numpy()) * 0.5
        high_center = (high.to_numpy() + np.maximum(open_price, close).to_numpy()) * 0.5
        total = (
            buy + sell + buy_rejection + sell_rejection + stalled if is_price else weighted_volume
        )
        baseline = (
            pd.Series(total, index=dataframe.index).ewm(span=55, adjust=False, min_periods=1).mean()
        )
        scale = np.minimum(
            1.0,
            np.maximum(baseline.to_numpy(), 1e-6) * 20.0 / np.maximum(total, 1e-12),
        )
        dataframe["buy_flow"] = buy * scale
        dataframe["sell_flow"] = sell * scale
        dataframe["buy_center"] = buy_center
        dataframe["sell_center"] = sell_center
        dataframe["buy_rejection"] = buy_rejection * scale
        dataframe["sell_rejection"] = sell_rejection * scale
        dataframe["low_center"] = low_center
        dataframe["high_center"] = high_center
        dataframe["pressure_baseline"] = baseline
        dataframe["candle_range"] = price_range
        return dataframe

    def _rolling_profile(self, dataframe: DataFrame) -> tuple[Series, Series, Series]:
        """Project the previous 60 candles' pressure onto the current 12-band corridor."""
        length = len(dataframe)
        anchor = dataframe["anchor"].to_numpy(dtype=float)
        open_price = dataframe["open"].to_numpy(dtype=float)
        close = dataframe["close"].to_numpy(dtype=float)
        edge = np.where(
            anchor < np.minimum(open_price, close),
            np.minimum(open_price, close),
            np.where(anchor > np.maximum(open_price, close), np.maximum(open_price, close), np.nan),
        )
        distance = (edge - anchor) / _BAND_COUNT
        ready = (
            np.isfinite(anchor)
            & np.isfinite(edge)
            & (np.abs(edge - anchor) > 2.0 * np.maximum(np.abs(close), 1.0) * 1e-12)
        )
        ready[: min(length, 62)] = False

        visible_bands: np.ndarray = np.zeros(length, dtype=np.int64)
        buy_bands: np.ndarray = np.zeros(length, dtype=np.int64)
        sell_bands: np.ndarray = np.zeros(length, dtype=np.int64)
        profile_buy: np.ndarray = np.zeros(length, dtype=float)
        profile_sell: np.ndarray = np.zeros(length, dtype=float)
        arrays = {
            name: dataframe[name].to_numpy(dtype=float)
            for name in (
                "buy_flow",
                "sell_flow",
                "buy_center",
                "sell_center",
                "buy_rejection",
                "sell_rejection",
                "low_center",
                "high_center",
                "pressure_baseline",
                "candle_range",
            )
        }
        if length < _PROFILE_LOOKBACK:
            return (
                Series(profile_buy, index=dataframe.index),
                Series(profile_sell, index=dataframe.index),
                Series(visible_bands, index=dataframe.index),
            )

        windows = {
            name: sliding_window_view(values, _PROFILE_LOOKBACK)[:, ::-1]
            for name, values in arrays.items()
        }
        row_start = _PROFILE_LOOKBACK - 1
        chunk_size = 512
        is_price = self.pressure_mode.value == "Price Pressure"
        wick_weight = float(self.wick_weight.value)
        width = float(self.price_width.value)
        for chunk_start in range(row_start, length, chunk_size):
            chunk_end = min(length, chunk_start + chunk_size)
            window_start = chunk_start - row_start
            window_end = chunk_end - row_start
            current_anchor = anchor[chunk_start:chunk_end]
            current_distance = distance[chunk_start:chunk_end]
            current_ready = ready[chunk_start:chunk_end]
            local_width = windows["candle_range"][window_start:window_end] * width
            current_buy: np.ndarray = np.zeros(chunk_end - chunk_start, dtype=float)
            current_sell: np.ndarray = np.zeros(chunk_end - chunk_start, dtype=float)

            for band in range(_BAND_COUNT):
                here = current_anchor + current_distance * (band + 0.5)
                min_width = np.abs(current_distance) * (1.15 if is_price else 1.8)
                min_wick_width = np.abs(current_distance) * (1.0 if is_price else 1.3)
                inverse_width = 1.0 / np.maximum(
                    np.maximum(local_width, min_width[:, None]),
                    np.maximum(np.abs(close[chunk_start:chunk_end])[:, None] * 1e-12, 1e-12),
                )
                inverse_wick_width = 1.0 / np.maximum(
                    np.maximum(local_width * 0.6, min_wick_width[:, None]),
                    np.maximum(np.abs(close[chunk_start:chunk_end])[:, None] * 1e-12, 1e-12),
                )
                age = _AGE_WEIGHTS[None, :]
                buy_field = np.sum(
                    windows["buy_flow"][window_start:window_end]
                    * _kernel(
                        here[:, None],
                        windows["buy_center"][window_start:window_end],
                        inverse_width,
                    )
                    * age
                    + wick_weight
                    * windows["buy_rejection"][window_start:window_end]
                    * _kernel(
                        here[:, None],
                        windows["low_center"][window_start:window_end],
                        inverse_wick_width,
                    )
                    * age,
                    axis=1,
                )
                sell_field = np.sum(
                    windows["sell_flow"][window_start:window_end]
                    * _kernel(
                        here[:, None],
                        windows["sell_center"][window_start:window_end],
                        inverse_width,
                    )
                    * age
                    + wick_weight
                    * windows["sell_rejection"][window_start:window_end]
                    * _kernel(
                        here[:, None],
                        windows["high_center"][window_start:window_end],
                        inverse_wick_width,
                    )
                    * age,
                    axis=1,
                )
                total = buy_field + sell_field
                imbalance = np.clip(
                    np.divide(
                        (buy_field - sell_field) * 3.0,
                        total,
                        out=np.zeros_like(total),
                        where=total > 0.0,
                    ),
                    -1.0,
                    1.0,
                )
                baseline = np.maximum(
                    windows["pressure_baseline"][window_start:window_end, 0], 1e-6
                )
                activity = np.clip(total / (baseline * (0.8 if is_price else 2.0)), 0.0, 1.0)
                visible = current_ready & (activity >= 0.08)
                if is_price:
                    visible &= np.abs(imbalance) >= 0.14
                elif self.profile_brightness < 2.5:
                    alpha = np.clip(
                        60.0
                        - self.profile_brightness * 21.0
                        - 22.0 * activity
                        - 12.0 * np.abs(imbalance),
                        4.0,
                        76.0,
                    )
                    visible &= alpha < 8.0
                visible_bands[chunk_start:chunk_end] += visible
                buy_bands[chunk_start:chunk_end] += visible & (imbalance > 0.03)
                sell_bands[chunk_start:chunk_end] += visible & (imbalance < -0.03)
                current_buy += np.where(visible, buy_field, 0.0)
                current_sell += np.where(visible, sell_field, 0.0)

            profile_buy[chunk_start:chunk_end] = current_buy
            profile_sell[chunk_start:chunk_end] = current_sell

        dataframe["profile_buy_bands"] = buy_bands
        dataframe["profile_sell_bands"] = sell_bands
        dataframe["profile_total_bands"] = visible_bands
        return (
            Series(profile_buy, index=dataframe.index),
            Series(profile_sell, index=dataframe.index),
            Series(visible_bands, index=dataframe.index),
        )

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        """Calculate the rolling candle-pressure profile and aligned signal states."""
        length = int(self.anchor_length.value)
        dataframe["anchor"] = self._anchor(dataframe, length)
        dataframe = self._candle_pressure(dataframe)
        profile_buy, profile_sell, visible_bands = self._rolling_profile(dataframe)
        profile_total = profile_buy + profile_sell
        dataframe["profile_bias"] = (
            (profile_buy - profile_sell) / profile_total.replace(0.0, np.nan)
        ).fillna(0.0)
        dataframe["visible_bands"] = visible_bands
        has_profile = (visible_bands >= int(self.minimum_bands.value)) & (profile_total > 0.0)
        anchor_rising = dataframe["anchor"] > dataframe["anchor"].shift(1)
        anchor_falling = dataframe["anchor"] < dataframe["anchor"].shift(1)
        bias = dataframe["profile_bias"]
        buy_aligned = (
            has_profile
            & dataframe["anchor"].notna()
            & (dataframe["close"] > dataframe["anchor"])
            & anchor_rising
            & (bias >= float(self.dominance_threshold.value))
            & (dataframe["profile_buy_bands"] > dataframe["profile_sell_bands"])
        )
        sell_aligned = (
            has_profile
            & dataframe["anchor"].notna()
            & (dataframe["close"] < dataframe["anchor"])
            & anchor_falling
            & (bias <= -float(self.dominance_threshold.value))
            & (dataframe["profile_sell_bands"] > dataframe["profile_buy_bands"])
        )
        dataframe["buy_aligned"] = buy_aligned.fillna(False)
        dataframe["sell_aligned"] = sell_aligned.fillna(False)
        return dataframe

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        """Enter on a fresh pressure/anchor alignment after the configured signal gap."""
        gap = int(self.signal_gap.value)
        long_signal = _edge_signals(dataframe["buy_aligned"], gap)
        short_signal = _edge_signals(dataframe["sell_aligned"], gap)
        dataframe["enter_long"] = long_signal
        dataframe["enter_short"] = short_signal
        dataframe.loc[long_signal, "enter_tag"] = "rolling_profile_buy"
        dataframe.loc[short_signal, "enter_tag"] = "rolling_profile_sell"
        return dataframe

    def populate_exit_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        """Close a position on a qualified signal in the opposite direction."""
        dataframe["exit_long"] = dataframe["enter_short"].fillna(False).astype(bool)
        dataframe["exit_short"] = dataframe["enter_long"].fillna(False).astype(bool)
        return dataframe

    def custom_stake_amount(
        self,
        pair: str,
        current_time: datetime,
        current_rate: float,
        proposed_stake: float,
        min_stake: float | None,
        max_stake: float,
        leverage: float,
        entry_tag: str | None,
        side: str,
        **kwargs,
    ) -> float:
        """Size a position so the configured percentage stop risks at most 0.5% equity."""
        if self.wallets is None:
            raise RuntimeError("Wallets are required for rolling-profile risk sizing")
        if not math.isfinite(current_rate) or current_rate <= 0.0 or leverage <= 0.0:
            return 0.0
        equity = float(self.wallets.get_total_stake_amount())
        stop_distance = current_rate * float(self.stoploss_pct.value) / 100.0
        stake = min(
            equity * self.risk_per_trade_pct / 100.0 * current_rate / (stop_distance * leverage),
            max_stake,
        )
        if (
            not math.isfinite(stake)
            or stake <= 0.0
            or (min_stake is not None and stake < min_stake)
        ):
            return 0.0
        return stake

    def custom_stoploss(
        self,
        pair: str,
        trade: Trade,
        current_time: datetime,
        current_rate: float,
        current_profit: float,
        after_fill: bool,
        **kwargs,
    ) -> float:
        """Maintain the configured hard percentage stop from the actual entry price."""
        distance = float(self.stoploss_pct.value) / 100.0
        stop_rate = trade.open_rate * (1.0 + distance if trade.is_short else 1.0 - distance)
        return stoploss_from_absolute(
            stop_rate,
            current_rate,
            is_short=trade.is_short,
            leverage=trade.leverage,
        )

    def leverage(
        self,
        pair: str,
        current_time: datetime,
        current_rate: float,
        proposed_leverage: float,
        max_leverage: float,
        entry_tag: str | None,
        side: str,
        **kwargs,
    ) -> float:
        """Limit leverage to the conservative 3x assumption."""
        return min(self.max_leverage, max_leverage)
