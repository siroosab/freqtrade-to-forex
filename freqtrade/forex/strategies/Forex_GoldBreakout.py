"""Gold overnight-range breakout strategy translated from the attached Pine Script."""

import math
from datetime import datetime

import pandas as pd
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
from freqtrade.timeframe import timeframe_to_minutes


class ForexGoldBreakoutStrategy(IStrategy):
    """Trade the first breakout of the daily overnight range on gold."""

    INTERFACE_VERSION = 3
    can_short = True
    timeframe = "15m"
    startup_candle_count = 540
    precompute_backtest_indicators = True
    process_only_new_candles = True
    use_exit_signal = True
    minimal_roi: dict[str, float] = {}
    stoploss = -0.20
    use_custom_stoploss = True

    range_end_hour = IntParameter(5, 9, default=7, space="buy")
    stop_mode = CategoricalParameter(["percent", "range"], default="percent", space="sell")
    stoploss_pct = DecimalParameter(0.25, 2.0, default=1.0, decimals=2, space="sell")
    hyperopt_search_bounds = {
        "range_end_hour": (5, 9),
        "stoploss_pct": (0.25, 2.0),
    }

    range_start_hour = 0
    close_hour = 20
    broker_time_mode = "fixed"
    broker_utc_offset_hours = 3
    risk_per_trade_pct = 1.0
    max_leverage = 5.0

    def __init__(self, config: dict | None = None) -> None:
        super().__init__(config or {})
        copy_strategy_parameters(self)

    def _broker_local_time(self, dates: Series) -> Series:
        utc_dates = pd.to_datetime(dates, utc=True)
        if self.broker_time_mode == "new_york_plus_7":
            return (
                utc_dates.dt.tz_convert("America/New_York")
                .dt.tz_localize(None)
                .add(pd.Timedelta(hours=7))
            )
        if self.broker_time_mode != "fixed":
            raise ValueError("broker_time_mode must be 'fixed' or 'new_york_plus_7'")
        return utc_dates.dt.tz_localize(None).add(pd.Timedelta(hours=self.broker_utc_offset_hours))

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        """Build each broker-day range and identify the eligible breakout window."""
        candle_minutes = timeframe_to_minutes(self.timeframe)
        if candle_minutes > 60 or 60 % candle_minutes:
            raise ValueError(
                "Gold breakout requires a timeframe from 1 to 60 minutes that divides an hour"
            )

        local_time = self._broker_local_time(dataframe["date"])
        session_date = local_time.dt.normalize()
        broker_hour = local_time.dt.hour
        range_end = int(self.range_end_hour.value)
        in_range = (broker_hour >= self.range_start_hour) & (broker_hour < range_end)

        high = pd.to_numeric(dataframe["high"], errors="coerce")
        low = pd.to_numeric(dataframe["low"], errors="coerce")
        range_high = high.where(in_range).groupby(session_date, sort=False).cummax()
        range_low = low.where(in_range).groupby(session_date, sort=False).cummin()
        range_high = range_high.groupby(session_date, sort=False).ffill()
        range_low = range_low.groupby(session_date, sort=False).ffill()

        bar_close = local_time.add(pd.Timedelta(minutes=candle_minutes))
        entry_window = (local_time >= session_date + pd.Timedelta(hours=range_end)) & (
            bar_close < session_date + pd.Timedelta(hours=self.close_hour)
        )
        range_ready = (broker_hour >= range_end) & (range_high > range_low)
        long_touch = entry_window & range_ready & (high >= range_high)
        short_touch = entry_window & range_ready & (low <= range_low)
        breakout_count = (long_touch | short_touch).groupby(session_date, sort=False).cumsum()

        dataframe["broker_time"] = local_time
        dataframe["session_date"] = session_date
        dataframe["range_high"] = range_high
        dataframe["range_low"] = range_low
        dataframe["range_ready"] = range_ready.fillna(False)
        dataframe["long_breakout"] = (long_touch & ~short_touch & breakout_count.eq(1)).fillna(
            False
        )
        dataframe["short_breakout"] = (short_touch & ~long_touch & breakout_count.eq(1)).fillna(
            False
        )
        dataframe["time_exit"] = bar_close >= session_date + pd.Timedelta(hours=self.close_hour)
        return dataframe

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        """Signal only the first unambiguous range-boundary touch each broker day."""
        dataframe["enter_long"] = dataframe["long_breakout"].fillna(False).astype(bool)
        dataframe["enter_short"] = dataframe["short_breakout"].fillna(False).astype(bool)
        dataframe.loc[dataframe["enter_long"], "enter_tag"] = "gold_range_breakout_long"
        dataframe.loc[dataframe["enter_short"], "enter_tag"] = "gold_range_breakout_short"
        return dataframe

    def populate_exit_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        """Exit all positions when the next candle opens at or after the close hour."""
        time_exit = dataframe["time_exit"].fillna(False).astype(bool)
        dataframe["exit_long"] = time_exit
        dataframe["exit_short"] = time_exit
        dataframe.loc[time_exit, "exit_tag"] = "session_close"
        return dataframe

    def _stop_price(
        self, entry_rate: float, range_high: float, range_low: float, side: str
    ) -> float | None:
        if side not in {"long", "short"}:
            raise ValueError("side must be 'long' or 'short'")
        if self.stop_mode.value == "percent":
            distance = float(self.stoploss_pct.value) / 100.0
            stop_rate = entry_rate * (1.0 - distance if side == "long" else 1.0 + distance)
        elif self.stop_mode.value == "range":
            stop_rate = range_low if side == "long" else range_high
        else:
            raise ValueError("stop_mode must be 'percent' or 'range'")
        if not math.isfinite(stop_rate) or stop_rate <= 0:
            return None
        if (side == "long" and stop_rate >= entry_rate) or (
            side == "short" and stop_rate <= entry_rate
        ):
            return None
        return stop_rate

    def _candle_at_or_before(self, pair: str, timestamp: datetime) -> Series:
        if self.dp is None:
            raise RuntimeError("DataProvider is required for gold breakout risk management")
        dataframe, _ = self.dp.get_analyzed_dataframe(pair, self.timeframe)
        if dataframe.empty or "date" not in dataframe:
            raise RuntimeError(f"No analyzed candles are available for {pair}")

        dates = pd.to_datetime(dataframe["date"], utc=True)
        cutoff = pd.Timestamp(timestamp)
        cutoff = cutoff.tz_localize("UTC") if cutoff.tzinfo is None else cutoff.tz_convert("UTC")
        eligible = dataframe.loc[dates <= cutoff]
        if eligible.empty:
            raise RuntimeError(f"No analyzed candle at or before {cutoff} is available for {pair}")
        return eligible.iloc[-1]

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
        """Size the position so the planned stop risks at most 1% of equity."""
        if self.wallets is None:
            raise RuntimeError("Wallets are required for gold breakout risk sizing")
        if not math.isfinite(current_rate) or current_rate <= 0 or leverage <= 0:
            return 0.0

        candle = self._candle_at_or_before(pair, current_time)
        stop_rate = self._stop_price(
            current_rate,
            float(candle["range_high"]),
            float(candle["range_low"]),
            side,
        )
        if stop_rate is None:
            return 0.0

        equity = float(self.wallets.get_total_stake_amount())
        stop_distance = abs(current_rate - stop_rate)
        risk_amount = equity * self.risk_per_trade_pct / 100.0
        risk_sized_stake = risk_amount * current_rate / (stop_distance * leverage)
        stake = min(risk_sized_stake, max_stake)
        if not math.isfinite(stake) or stake <= 0 or (min_stake is not None and stake < min_stake):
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
        """Place the configured stop relative to the actual filled entry price."""
        candle = self._candle_at_or_before(pair, trade.open_date_utc)
        side = "short" if trade.is_short else "long"
        stop_rate = self._stop_price(
            trade.open_rate,
            float(candle["range_high"]),
            float(candle["range_low"]),
            side,
        )
        if stop_rate is None:
            raise ValueError(f"Unable to calculate a valid {side} stop for {pair}")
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
        """Cap leverage at the source strategy's default maximum of 5x."""
        return min(self.max_leverage, max_leverage)
