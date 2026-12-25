"""Execute approved strategy signals against the selected OANDA account."""

from __future__ import annotations

import logging
import math
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from decimal import ROUND_DOWN, ROUND_UP, Decimal, InvalidOperation
from typing import Any

import pandas as pd

from freqtrade.forex.config import OandaSettings
from freqtrade.forex.global_signal import (
    GLOBAL_SIGNAL_HISTORY_CANDLES,
    INVERSE_ENTRY_TRACKING_ALGORITHM,
    GlobalSignalAnalysis,
    GlobalSignalSettings,
    GlobalSignalTransition,
    advance_global_signal_entry_tracking,
    estimate_global_signal_entry_breakeven,
    global_signal_active_transition,
    global_signal_ema7_allows_side,
    global_signal_ema_close_series,
    global_signal_entry_momentum_allows_side,
    global_signal_extrema_analysis,
    global_signal_transitions,
    validate_global_signal_settings,
)
from freqtrade.forex.market_calendar import instrument_schedule
from freqtrade.forex.market_hours import market_schedule
from freqtrade.forex.models import OandaHomeConversion, OandaInstrument, OandaPrice
from freqtrade.forex.oanda import OandaAPIError, OandaClient, OandaMarketNotTradeableError
from freqtrade.forex.portfolio_risk_filter import (
    CandidateStopRisk,
    RiskFilterRejected,
    calculate_live_aggregate_stop_risk,
)
from freqtrade.forex.risk import units_for_fixed_risk
from freqtrade.forex.risk_preview import (
    calculate_daily_ema_band,
    calculate_percent_stop_price,
)
from freqtrade.forex.strategy_execution import (
    FreqtradeStrategyAdapter,
    approved_stop_distance_pips,
    freqtrade_timeframe,
    load_strategy,
    oanda_granularity,
    strategy_informative_candle_count,
    strategy_required_informative_timeframes,
)
from freqtrade.forex.strategy_loop import Signal
from freqtrade.forex.trailing_manager import (
    emergency_stop_price,
    virtual_stop_order_comment,
)
from freqtrade.timeframe import timeframe_to_seconds


_AUTO_TRADE_TAG = "auto"
_LOGGER = logging.getLogger(__name__)
_GLOBAL_ENTRY_BREAKEVEN_OBSERVATION_SECONDS = 24 * 60 * 60
_GLOBAL_ENTRY_BREAKEVEN_EXTRA_COST_PIPS = Decimal("1")


class AutoExecutionError(ValueError):
    """Raised when a signal cannot safely be converted into an OANDA order."""


def _risk_with_approved_stop_loss(
    risk: dict[str, object],
    approved_stop_loss: object,
    *,
    use_approved_setting: bool = False,
) -> dict[str, object]:
    if use_approved_setting and isinstance(approved_stop_loss, dict):
        mode = approved_stop_loss.get("mode")
        if mode in {"pips", "percent"}:
            try:
                value = Decimal(str(approved_stop_loss.get("value", "")))
            except (InvalidOperation, TypeError, ValueError) as exc:
                raise AutoExecutionError("Approved Hyperopt stop loss is invalid") from exc
            if not value.is_finite() or value <= 0:
                raise AutoExecutionError("Approved Hyperopt stop loss must be positive")
            return {**risk, "stopLoss": str(value), "stopLossMode": str(mode)}
        raise AutoExecutionError(
            "Approved Hyperopt stop loss must use a positive pips or percent value"
        )
    try:
        stop_pips = approved_stop_distance_pips(approved_stop_loss)
    except ValueError as exc:
        raise AutoExecutionError(str(exc)) from exc
    if stop_pips is None:
        return risk
    return {**risk, "stopLoss": str(stop_pips), "stopLossMode": "pips"}


def _market_closed_result(
    pair: str,
    timeframe: str,
    reason: str,
    *,
    reopens_at: str | None = None,
    **details: object,
) -> dict[str, object]:
    """A closed instrument is an expected state, not an error, so it is never emailed."""
    result: dict[str, object] = {
        "pair": pair,
        "timeframe": timeframe,
        "status": "market_closed",
        "reason": reason,
        **details,
    }
    if reopens_at:
        result["nextMarketOpenAt"] = reopens_at
    return result


def _calendar_closure(instrument: str, now: datetime) -> tuple[str, str] | None:
    """Return (reason, reopening time) when the calendar says this instrument is closed."""
    schedule = instrument_schedule(instrument, now)
    if schedule is None or schedule["open"]:
        return None
    holiday = schedule["holidayName"]
    reopens_at = schedule["nextTransitionAt"].isoformat()
    reason = (
        f"{instrument.replace('_', '/')} is closed for {holiday}; it reopens at {reopens_at}."
        if holiday
        else f"{instrument.replace('_', '/')} is outside its scheduled trading hours; "
        f"it reopens at {reopens_at}."
    )
    return reason, reopens_at


def _is_pre_close_window(now: datetime) -> bool:
    schedule = market_schedule(now)
    if schedule["scheduledOpen"] is not True or schedule["nextTransition"] != "close":
        return False
    transition_at = datetime.fromisoformat(str(schedule["nextTransitionAt"]))
    remaining = transition_at.astimezone(UTC) - now.astimezone(UTC)
    return timedelta(0) <= remaining <= timedelta(hours=3)


def _automated_origin(order: dict[str, Any]) -> bool:
    for key in ("tradeClientExtensions", "clientExtensions"):
        extensions = order.get(key)
        if not isinstance(extensions, dict):
            continue
        client_id = str(extensions.get("id", "") or "")
        if extensions.get("tag") == _AUTO_TRADE_TAG and client_id.startswith("auto-"):
            return True
    return False


async def _cancel_pending_orders(client: OandaClient) -> tuple[list[str], list[str]]:
    cancelled_order_ids: list[str] = []
    errors: list[str] = []
    for order in await client.get_pending_orders():
        if not _automated_origin(order):
            continue
        order_id = str(order.get("id", ""))
        try:
            await client.cancel_order(order_id)
        except (OandaAPIError, OSError, InvalidOperation, ValueError) as exc:
            errors.append(f"Could not cancel pending order {order_id}: {exc}")
        else:
            cancelled_order_ids.append(order_id)
    return cancelled_order_ids, errors


async def _profitable_open_trades(client: OandaClient) -> list[dict[str, Any]]:
    profitable_trades: list[dict[str, Any]] = []
    for trade in await client.get_open_trades():
        if not _automated_origin(trade):
            continue
        try:
            unrealized_pl = Decimal(str(trade.get("unrealizedPL", "0")))
        except (InvalidOperation, TypeError, ValueError) as exc:
            raise AutoExecutionError("OANDA returned an invalid open-trade profit value") from exc
        if not unrealized_pl.is_finite():
            raise AutoExecutionError("OANDA returned a non-finite open-trade profit value")
        if unrealized_pl.is_finite() and unrealized_pl > 0:
            profitable_trades.append(trade)
    return profitable_trades


async def _tighten_profitable_trade(
    client: OandaClient,
    trade: dict[str, Any],
    metadata_by_instrument: dict[str, OandaInstrument],
) -> tuple[str | None, str | None]:
    instrument_name = str(trade.get("instrument", ""))
    trade_id = str(trade.get("id", ""))
    try:
        instrument = metadata_by_instrument.get(instrument_name)
        if instrument is None:
            instruments = await client.get_instruments((instrument_name,))
            if not instruments:
                raise OandaAPIError(
                    f"OANDA instrument metadata is unavailable for {instrument_name}"
                )
            instrument = instruments[0]
            metadata_by_instrument[instrument_name] = instrument

        target_distance = instrument.round_trailing_stop_distance(instrument.pip_size * Decimal(2))
        existing_trailing = trade.get("trailingStopLossOrder")
        if existing_trailing is not None:
            if not isinstance(existing_trailing, dict):
                raise AutoExecutionError(
                    f"OANDA returned invalid trailing-stop data for trade {trade_id}"
                )
            existing_distance = Decimal(str(existing_trailing.get("distance", "")))
            if not existing_distance.is_finite() or existing_distance <= 0:
                raise AutoExecutionError(
                    f"OANDA returned an invalid trailing-stop distance for trade {trade_id}"
                )
            if existing_distance <= target_distance:
                return None, None

        await client.modify_trade_orders(
            trade_id,
            trailing_stop_loss_distance=format(target_distance.normalize(), "f"),
            instrument=instrument_name,
        )
    except (OandaAPIError, OSError, InvalidOperation, ValueError) as exc:
        return None, f"Could not tighten profitable trade {trade_id}: {exc}"
    return trade_id, None


async def prepare_for_market_close(
    client: OandaClient,
    *,
    now: datetime | None = None,
) -> dict[str, object] | None:
    """Cancel pending orders and tighten profitable trades during the final three hours."""
    current = now or datetime.now(UTC)
    if current.tzinfo is None:
        current = current.replace(tzinfo=UTC)
    current_utc = current.astimezone(UTC)
    schedule = market_schedule(current_utc)
    if schedule["scheduledOpen"] is not True or schedule["nextTransition"] != "close":
        return None

    transition_at = datetime.fromisoformat(str(schedule["nextTransitionAt"]))
    remaining = transition_at.astimezone(UTC) - current_utc
    if remaining < timedelta(0) or remaining > timedelta(hours=3):
        return None

    cancelled_order_ids, errors = await _cancel_pending_orders(client)
    profitable_trades = await _profitable_open_trades(client)
    metadata_by_instrument: dict[str, OandaInstrument] = {}
    tightened_trade_ids: list[str] = []
    for trade in profitable_trades:
        trade_id, error = await _tighten_profitable_trade(
            client,
            trade,
            metadata_by_instrument,
        )
        if trade_id is not None:
            tightened_trade_ids.append(trade_id)
        if error is not None:
            errors.append(error)

    return {
        "nextMarketCloseAt": str(schedule["nextTransitionAt"]),
        "cancelledOrderIds": cancelled_order_ids,
        "tightenedTradeIds": tightened_trade_ids,
        "profitableTradeCount": len(profitable_trades),
        "errors": errors,
    }


FAST_TRADE_DELAY = timedelta(hours=1)
FAST_TRADE_BREAKEVEN_BUFFER_PIPS = Decimal(1)
ORDER_BOOK_RETRY_INTERVAL = timedelta(minutes=10)


def fast_trade_due_at(opened_at: object) -> datetime | None:
    """Return when Fast Trade starts managing a trade opened at ``opened_at``."""
    if not isinstance(opened_at, str) or not opened_at:
        return None
    try:
        opened = datetime.fromisoformat(opened_at.replace("Z", "+00:00"))
    except ValueError:
        return None
    if opened.tzinfo is None:
        opened = opened.replace(tzinfo=UTC)
    return opened.astimezone(UTC) + FAST_TRADE_DELAY


def _fast_trade_breakeven_price(
    trade: dict[str, Any], instrument: OandaInstrument
) -> Decimal:
    entry = Decimal(str(trade.get("price", "")))
    units = Decimal(str(trade.get("currentUnits", "0")))
    if not entry.is_finite() or entry <= 0 or not units.is_finite() or units == 0:
        raise AutoExecutionError("OANDA returned invalid open-trade price or units")
    buffer = instrument.pip_size * FAST_TRADE_BREAKEVEN_BUFFER_PIPS
    precision = Decimal(1).scaleb(-instrument.display_precision)
    if units > 0:
        return (entry + buffer).quantize(precision, rounding=ROUND_UP)
    return (entry - buffer).quantize(precision, rounding=ROUND_DOWN)


async def apply_fast_trade(
    client: OandaClient,
    *,
    now: datetime | None = None,
) -> dict[str, object]:
    """Close profitable trades older than an hour; park a near-breakeven limit on the rest."""
    current = (now or datetime.now(UTC)).astimezone(UTC)
    closed_trade_ids: list[str] = []
    limit_orders: dict[str, str] = {}
    errors: list[str] = []
    metadata_by_instrument: dict[str, OandaInstrument] = {}
    for trade in await client.get_open_trades():
        if not _automated_origin(trade):
            continue
        trade_id = str(trade.get("id", ""))
        due_at = fast_trade_due_at(trade.get("openTime"))
        if due_at is None or current < due_at:
            continue
        try:
            unrealized_pl = Decimal(str(trade.get("unrealizedPL", "0")))
            if not unrealized_pl.is_finite():
                raise AutoExecutionError("OANDA returned a non-finite open-trade profit value")
            if unrealized_pl > 0:
                await client.close_trade(trade_id)
                closed_trade_ids.append(trade_id)
                continue
            instrument_name = str(trade.get("instrument", ""))
            instrument = metadata_by_instrument.get(instrument_name)
            if instrument is None:
                instruments = await client.get_instruments((instrument_name,))
                if not instruments:
                    raise OandaAPIError(
                        f"OANDA instrument metadata is unavailable for {instrument_name}"
                    )
                instrument = instruments[0]
                metadata_by_instrument[instrument_name] = instrument
            target = _fast_trade_breakeven_price(trade, instrument)
            is_long = Decimal(str(trade.get("currentUnits", "0"))) > 0
            existing = trade.get("takeProfitOrder")
            if isinstance(existing, dict) and existing.get("price") is not None:
                existing_price = Decimal(str(existing["price"]))
                if (existing_price <= target) if is_long else (existing_price >= target):
                    continue
            await client.modify_trade_orders(
                trade_id, take_profit_price=format(target, "f")
            )
            limit_orders[trade_id] = format(target, "f")
        except (OandaAPIError, OSError, InvalidOperation, ValueError) as exc:
            errors.append(f"Fast Trade could not manage trade {trade_id}: {exc}")
    return {
        "closedTradeIds": closed_trade_ids,
        "limitOrders": limit_orders,
        "errors": errors,
    }


class OandaAutoStrategyExecutor:
    """Evaluate approved strategies and submit protected, risk-sized OANDA orders."""

    def __init__(
        self,
        client: OandaClient,
        settings: OandaSettings,
        setup: dict[str, Any],
        risk_configs: dict[str, dict[str, object]],
        *,
        last_processed: dict[str, str] | None = None,
        global_signal_last_processed: dict[str, str] | None = None,
        global_signal_pending_entries: dict[str, dict[str, object]] | None = None,
        global_signal_entry_tracking: dict[str, dict[str, object]] | None = None,
        global_signal_entry_tracking_history: list[dict[str, object]] | None = None,
        global_signal_entry_breakeven_pending: list[dict[str, object]] | None = None,
        global_signal_entry_breakeven: dict[str, object] | None = None,
        entry_retries: dict[str, dict[str, object]] | None = None,
        trailing_trade_states: dict[str, dict[str, object]] | None = None,
        persist_trailing_trade_states: Callable[[], None] | None = None,
        checkpoint: Callable[[], None] | None = None,
        pre_close_protection_enabled: bool = False,
        entry_price_source: str = "order_book",
        order_book_level: int = 1,
        inverse_trailing_entry_enabled: bool = True,
        inverse_trailing_entry_wait_minutes: int = 15,
    ) -> None:
        if settings.environment.value not in {"practice", "live"}:
            raise AutoExecutionError(
                "Automatic orders require the configured Practice or Live account"
            )
        if not isinstance(inverse_trailing_entry_enabled, bool):
            raise AutoExecutionError(
                "The account-wide inverse trailing entry setting must be a boolean"
            )
        if (
            isinstance(inverse_trailing_entry_wait_minutes, bool)
            or not isinstance(inverse_trailing_entry_wait_minutes, int)
            or not 1 <= inverse_trailing_entry_wait_minutes <= 60
        ):
            raise AutoExecutionError(
                "The account-wide inverse entry wait must be between 1 and 60 minutes"
            )
        if settings.execution_mode not in {"practice", "live"}:
            raise AutoExecutionError(
                "Automatic orders require the configured Practice or Live mode"
            )
        if settings.environment.value != settings.execution_mode:
            raise AutoExecutionError("Configured OANDA environment and execution mode do not match")
        self.client = client
        self.settings = settings
        self.setup = setup
        self.risk_configs = risk_configs
        self.last_processed = last_processed if last_processed is not None else {}
        self.global_signal_last_processed = (
            global_signal_last_processed if global_signal_last_processed is not None else {}
        )
        self.global_signal_pending_entries = (
            global_signal_pending_entries
            if global_signal_pending_entries is not None
            else {}
        )
        self.global_signal_entry_tracking = (
            global_signal_entry_tracking
            if global_signal_entry_tracking is not None
            else {}
        )
        self.global_signal_entry_tracking_history = (
            global_signal_entry_tracking_history
            if global_signal_entry_tracking_history is not None
            else []
        )
        self.global_signal_entry_breakeven_pending = (
            global_signal_entry_breakeven_pending
            if global_signal_entry_breakeven_pending is not None
            else []
        )
        self.global_signal_entry_breakeven = (
            global_signal_entry_breakeven
            if global_signal_entry_breakeven is not None
            else {
                "sampleCount": 0,
                "totalElapsedSeconds": 0,
                "averageElapsedSeconds": 0,
                "updatedAt": None,
            }
        )
        self.entry_retries = entry_retries if entry_retries is not None else {}
        self.trailing_trade_states = (
            trailing_trade_states if trailing_trade_states is not None else {}
        )
        self.persist_trailing_trade_states = persist_trailing_trade_states
        self.checkpoint = checkpoint
        self.pre_close_protection_enabled = pre_close_protection_enabled
        self.entry_price_source = entry_price_source
        self.order_book_level = order_book_level
        self.inverse_trailing_entry_enabled = inverse_trailing_entry_enabled
        self.inverse_trailing_entry_wait_minutes = inverse_trailing_entry_wait_minutes
        self._conversion_cache: dict[str, OandaHomeConversion] = {}
        self._available_instruments: list[OandaInstrument] | None = None

    async def run_cycle(self) -> list[dict[str, object]]:
        self._conversion_cache.clear()
        instruments = tuple(self.settings.instruments)
        if not instruments:
            raise AutoExecutionError("Setup must contain at least one instrument")

        configured_timeframes = self.setup.get("pair_timeframes", {})
        closed_results: dict[str, dict[str, object]] = {}
        now = datetime.now(UTC)
        for instrument in instruments:
            closure = _calendar_closure(instrument, now)
            if closure is None:
                continue
            pair = instrument.replace("_", "/").upper()
            timeframe = (
                str(configured_timeframes.get(instrument, ""))
                if isinstance(configured_timeframes, dict)
                else ""
            )
            closed_results[instrument] = _market_closed_result(
                pair, timeframe, closure[0], reopens_at=closure[1]
            )
        if len(closed_results) == len(instruments):
            return [closed_results[instrument] for instrument in instruments]

        account = await self.client.get_account_summary()
        open_trades = await self.client.get_open_trades()
        pending_orders = await self.client.get_pending_orders() if self.entry_retries else []
        results: list[dict[str, object]] = []
        for instrument in instruments:
            pair = instrument.replace("_", "/").upper()
            timeframe = str(self.setup.get("pair_timeframes", {}).get(instrument, ""))
            if instrument in closed_results:
                result = closed_results[instrument]
            else:
                try:
                    revision = self._approved_revision(instrument, pair)
                    timeframe = str(revision["timeframe"])
                    result = await self._run_pair(
                        instrument,
                        pair,
                        timeframe,
                        revision,
                        account,
                        open_trades,
                        pending_orders,
                    )
                except OandaMarketNotTradeableError as exc:
                    result = _market_closed_result(pair, timeframe, str(exc))
                except (
                    AutoExecutionError,
                    OandaAPIError,
                    OSError,
                    InvalidOperation,
                    ValueError,
                ) as exc:
                    result = {
                        "pair": pair,
                        "timeframe": timeframe,
                        "status": "blocked",
                        "reason": str(exc),
                    }
            if result.get("signal") in {"long", "short"}:
                result["generatedAt"] = datetime.now(UTC).isoformat()
            results.append(result)
        return results

    def _approved_revision(self, instrument: str, pair: str) -> dict[str, Any]:
        pair_key = instrument.upper().replace("/", "_")
        revisions = self.setup.get("pair_approved_revisions", {})
        revision = revisions.get(pair_key) if isinstance(revisions, dict) else None
        configured_strategies = self.setup.get("pair_strategies", {})
        configured_timeframes = self.setup.get("pair_timeframes", {})
        configured_strategy = (
            configured_strategies.get(pair_key) if isinstance(configured_strategies, dict) else None
        )
        configured_timeframe = (
            configured_timeframes.get(pair_key) if isinstance(configured_timeframes, dict) else None
        )
        if not isinstance(revision, dict):
            raise AutoExecutionError(f"{pair} has no approved strategy revision")
        strategy_name = str(revision.get("strategyClass", ""))
        timeframe = str(revision.get("timeframe", ""))
        if (
            revision.get("pair") != pair
            or strategy_name != configured_strategy
            or not timeframe
            or freqtrade_timeframe(timeframe)
            != freqtrade_timeframe(str(configured_timeframe or ""))
        ):
            raise AutoExecutionError(f"{pair} strategy configuration is not the approved revision")
        return revision

    async def find_recent_signal(self, pair: str) -> dict[str, object]:
        normalized_pair = pair.replace("_", "/").upper()
        instrument = normalized_pair.replace("/", "_")
        if instrument not in self.settings.instruments:
            raise AutoExecutionError(f"{normalized_pair} is not configured for this account")
        revision = self._approved_revision(instrument, normalized_pair)
        timeframe = str(revision["timeframe"])
        raw_candles = await self.client.get_candles(
            instrument,
            oanda_granularity(freqtrade_timeframe(timeframe)),
            count=500,
        )
        candles = _candle_frame(raw_candles)
        if candles.empty:
            raise AutoExecutionError(f"No completed candles returned for {normalized_pair}")

        adapter = await self._strategy_adapter(
            instrument,
            normalized_pair,
            timeframe,
            revision,
            candles,
        )
        first_index = max(0, len(candles) - 200)
        for index in range(len(candles) - 1, first_index - 1, -1):
            signal = adapter.signal(candles.iloc[: index + 1])
            if signal not in {Signal.LONG, Signal.SHORT}:
                continue
            candle = candles.iloc[index]
            return {
                "pair": normalized_pair,
                "timeframe": timeframe,
                "signal": signal.value,
                "candleTime": pd.Timestamp(candle["date"]).isoformat(),
                "signalPrice": str(candle["close"]),
                "candlesBack": len(candles) - 1 - index,
            }
        return {
            "pair": normalized_pair,
            "timeframe": timeframe,
            "signal": Signal.FLAT.value,
            "searchedCandles": min(200, len(candles)),
        }

    async def _strategy_adapter(
        self,
        instrument: str,
        pair: str,
        timeframe: str,
        revision: dict[str, Any],
        candles: pd.DataFrame,
    ) -> FreqtradeStrategyAdapter:
        parameters = revision.get("hyperopt")
        parameters = parameters if isinstance(parameters, dict) else {}
        parameter_values = parameters.get("parameters", parameters.get("bestParameters", {}))
        minimal_roi = parameters.get("minimal_roi", parameters.get("bestMinimalRoi"))
        run_settings = parameters.get("runSettings")
        run_settings = run_settings if isinstance(run_settings, dict) else {}
        mtf_filter = parameters.get("mtfFilter", run_settings.get("mtfFilter"))
        strategy = load_strategy(
            str(revision["strategyClass"]),
            freqtrade_timeframe(timeframe),
            pair,
            parameter_values=parameter_values if isinstance(parameter_values, dict) else None,
            minimal_roi=minimal_roi if isinstance(minimal_roi, dict) else None,
            use_roi=(
                parameters.get("optimizeRoi")
                if isinstance(parameters.get("optimizeRoi"), bool)
                else None
            ),
        )
        informative_candles: dict[str, pd.DataFrame] = {}
        for informative_timeframe in strategy_required_informative_timeframes(strategy, pair):
            count = strategy_informative_candle_count(
                strategy,
                informative_timeframe,
                len(candles),
            )
            raw_informative = await self.client.get_candles(
                instrument,
                oanda_granularity(informative_timeframe),
                count=min(count, 5000),
            )
            informative_candles[informative_timeframe] = _candle_frame(raw_informative)
        return FreqtradeStrategyAdapter(
            strategy,
            pair,
            informative_candles,
            mtf_filter=mtf_filter if isinstance(mtf_filter, dict) else None,
        )

    async def _run_pair(
        self,
        instrument: str,
        pair: str,
        timeframe: str,
        revision: dict[str, Any],
        account: Any,
        open_trades: list[dict[str, Any]],
        pending_orders: list[dict[str, Any]],
    ) -> dict[str, object]:
        granularity = oanda_granularity(freqtrade_timeframe(timeframe))
        raw_candles = await self.client.get_candles(
            instrument,
            granularity,
            count=500,
        )
        candles = _candle_frame(raw_candles)
        if candles.empty:
            raise AutoExecutionError(f"No completed candles returned for {pair}")

        risk = self.risk_configs.get(pair, {})
        try:
            global_settings = validate_global_signal_settings(risk)
        except ValueError as exc:
            raise AutoExecutionError(str(exc)) from exc
        global_settings["entry_mode"] = (
            "trailing" if self.inverse_trailing_entry_enabled else "immediate"
        )
        global_settings["entry_tracking_seconds"] = (
            self.inverse_trailing_entry_wait_minutes * 60
        )
        if not global_settings["enabled"]:
            pending_was_cleared = (
                self.global_signal_pending_entries.pop(instrument, None) is not None
            )
            tracking_was_cancelled = False
            if self.global_signal_entry_tracking.get(instrument, {}).get("status") == "tracking":
                self._cancel_global_signal_entry_tracking(
                    instrument,
                    "global_signal_disabled",
                )
                tracking_was_cancelled = True
            if (pending_was_cleared or tracking_was_cancelled) and self.checkpoint:
                self.checkpoint()

        adapter = await self._strategy_adapter(
            instrument,
            pair,
            timeframe,
            revision,
            candles,
        )
        parameters = revision.get("hyperopt")
        parameters = parameters if isinstance(parameters, dict) else {}
        strategy_signal = (
            adapter.signal(candles) if not global_settings["enabled"] else Signal.FLAT
        )
        last_candle = candles.iloc[-1]
        strategy_candle_time = pd.Timestamp(last_candle["date"]).isoformat()
        signal = strategy_signal
        entry_timeframe = timeframe
        candle_time = strategy_candle_time
        entry_candles = candles
        entry_candle = last_candle
        global_analysis: GlobalSignalAnalysis | None = None
        global_transition: GlobalSignalTransition | None = None
        recoverable_global_transition: GlobalSignalTransition | None = None
        active_global_transition: GlobalSignalTransition | None = None
        active_entry_transition: GlobalSignalTransition | None = None
        global_signal_entry_triggered = False
        entry_momentum_blocked = False

        def transition_pivot_time(
            transition: GlobalSignalTransition | None,
        ) -> str | None:
            if transition is None or global_analysis is None:
                return None
            pivot_time = global_analysis["points"][transition["index"]]["pivotTime"]
            return pivot_time if isinstance(pivot_time, str) else None

        if global_settings["enabled"]:
            entry_timeframe = global_settings["primary_timeframe"]
            primary_raw = await self.client.get_candles(
                instrument,
                oanda_granularity(freqtrade_timeframe(entry_timeframe)),
                count=GLOBAL_SIGNAL_HISTORY_CANDLES,
            )
            entry_candles = _candle_frame(primary_raw).sort_values(
                "date"
            ).reset_index(drop=True)
            if entry_candles.empty:
                raise AutoExecutionError(
                    f"No completed Global Signal candles returned for {pair}"
                )
            try:
                global_analysis = global_signal_extrema_analysis(
                    entry_candles["close"].tolist(),
                    entry_candles["date"].tolist(),
                    entry_timeframe,
                    order=global_settings["extrema_order"],
                )
            except ValueError as exc:
                raise AutoExecutionError(
                    f"Global Signal extrema analysis is unavailable for {pair}: {exc}"
                ) from exc
            entry_candle = entry_candles.iloc[-1]
            candle_time = pd.Timestamp(entry_candle["date"]).isoformat()
            points = global_analysis["points"]
            transitions = global_signal_transitions(
                points, 1
            )
            active_global_transition = global_signal_active_transition(
                points, 1
            )
            signal = Signal.FLAT
        panel_stop_loss = risk.get("stopLoss")
        if (
            risk.get("stopLossSource") != "portfolio-automatic-ema"
            and (
                panel_stop_loss is None
                or not str(panel_stop_loss).strip()
                or (
                    risk.get("stopLossOverride") is not True
                    and risk.get("stopLossSource")
                    in {"approved-hyperopt", "default-policy"}
                )
            )
        ):
            risk = _risk_with_approved_stop_loss(
                risk,
                parameters.get("stopLoss"),
                use_approved_setting=True,
            )
        closure = _calendar_closure(instrument, datetime.now(UTC))
        if closure is not None:
            self._mark_processed(instrument, strategy_candle_time)
            if global_settings["enabled"]:
                self._mark_global_processed(instrument, candle_time)
            return _market_closed_result(
                pair,
                entry_timeframe,
                closure[0],
                reopens_at=closure[1],
                candleTime=candle_time,
            )
        price_values = await self.client.get_prices((instrument,))
        if not price_values:
            raise AutoExecutionError(f"OANDA returned no current quote for {pair}")
        price = price_values[0]
        if not price.tradeable:
            self._mark_processed(instrument, strategy_candle_time)
            if global_settings["enabled"]:
                self._mark_global_processed(instrument, candle_time)
            return _market_closed_result(
                pair,
                entry_timeframe,
                f"{pair} is not currently tradeable (market closed or halted at OANDA).",
                candleTime=candle_time,
            )
        if global_analysis is not None:
            quote_time = pd.Timestamp(price.time)
            quote_time = (
                quote_time.tz_localize("UTC")
                if quote_time.tzinfo is None
                else quote_time.tz_convert("UTC")
            )
            last_processed_time = self.global_signal_last_processed.get(instrument)
            points = global_analysis["points"]
            transitions = global_signal_transitions(points, 1)
            if global_settings["ema7_filter_enabled"]:
                primary_times = entry_candles["date"].tolist()
                daily_span_seconds = (
                    (primary_times[-1] - primary_times[0]).total_seconds()
                    if len(primary_times) > 1
                    else 0
                )
                daily_count = min(
                    max(60, math.ceil(daily_span_seconds / 86400) + 60),
                    5000,
                )
                daily_frame = _candle_frame(
                    await self.client.get_candles(
                        instrument,
                        "D",
                        count=daily_count,
                    )
                )
                try:
                    daily_ema_values = global_signal_ema_close_series(
                        primary_times,
                        entry_timeframe,
                        daily_frame[["date", "close"]].to_dict("records"),
                    )
                except ValueError as exc:
                    raise AutoExecutionError(
                        "Global Signal Daily EMA(7) filter is unavailable "
                        f"for {pair}: {exc}"
                    ) from exc
            for transition in transitions:
                transition_point = points[transition["index"]]
                transition_start = pd.Timestamp(transition_point["time"])
                transition_end = pd.Timestamp(transition_point["endTime"])
                age_seconds = (
                    quote_time - transition_end.tz_convert("UTC")
                ).total_seconds()
                if (
                    transition["side"] != global_analysis["currentSide"]
                    or age_seconds < 0
                    or age_seconds > global_settings["entry_tracking_seconds"]
                ):
                    continue
                if (
                    global_settings["entry_momentum_filter_enabled"]
                    and not global_signal_entry_momentum_allows_side(
                        entry_candles["close"].tolist(),
                        str(transition["side"]),
                    )
                ):
                    entry_momentum_blocked = True
                    continue
                if global_settings["ema7_filter_enabled"]:
                    try:
                        ema_allows_transition = global_signal_ema7_allows_side(
                            transition_point["close"],
                            daily_ema_values[transition["index"]],
                            str(transition["side"]),
                        )
                    except ValueError as exc:
                        raise AutoExecutionError(
                            "Global Signal Daily EMA(7) filter is unavailable "
                            f"for {pair}: {exc}"
                        ) from exc
                    if not ema_allows_transition:
                        continue
                if (
                    active_global_transition is not None
                    and transition["index"] == active_global_transition["index"]
                ):
                    active_entry_transition = transition
                if (
                    last_processed_time is not None
                    and transition_start <= pd.Timestamp(last_processed_time)
                ):
                    continue
                recoverable_global_transition = transition
            if (
                transitions
                and transitions[-1]["index"] == len(points) - 1
                and recoverable_global_transition == transitions[-1]
            ):
                global_transition = transitions[-1]
                signal = (
                    Signal.LONG
                    if global_transition["side"] == "LONG"
                    else Signal.SHORT
                )
        strategy_trades = [trade for trade in open_trades if trade.get("instrument") == instrument]
        automated_trades = [trade for trade in strategy_trades if _is_automated_trade(trade)]
        take_profit_configured = bool(str(risk.get("takeProfit") or "").strip())
        existing_retry = self.entry_retries.get(instrument)
        if (
            global_settings["enabled"]
            and global_analysis is not None
            and existing_retry is not None
            and existing_retry.get("signalSource") == "global"
            and not strategy_trades
        ):
            retry_side = str(
                existing_retry.get("side", existing_retry.get("signal", ""))
            ).upper()
            if (
                retry_side in {"LONG", "SHORT"}
                and global_analysis["currentSide"] != retry_side
            ):
                order_id = str(existing_retry.get("orderId", ""))
                if any(str(order.get("id", "")) == order_id for order in pending_orders):
                    await self.client.cancel_order(order_id)
                self._clear_entry_retry(instrument)
                tracking_state = self.global_signal_entry_tracking.get(instrument)
                if (
                    tracking_state is not None
                    and tracking_state.get("status") == "triggered"
                ):
                    cancelled_tracking = dict(tracking_state)
                    cancelled_tracking.update({
                        "status": "cancelled",
                        "replacementRequested": False,
                        "completedAt": datetime.now(UTC).isoformat(),
                        "cancelReason": "regime_changed",
                    })
                    self.global_signal_entry_tracking[instrument] = cancelled_tracking
                    self._archive_global_signal_entry_tracking(cancelled_tracking)
                    if self.checkpoint:
                        self.checkpoint()
                self._mark_global_processed(instrument, candle_time)
                return {
                    "pair": pair,
                    "timeframe": entry_timeframe,
                    "signal": str(existing_retry.get("signal", "")).upper(),
                    "candleTime": candle_time,
                    "status": "entry_cancelled",
                    "orderId": order_id,
                    "signalSource": "global",
                    "reason": (
                        "A newer confirmed close extremum reversed against the "
                        "pending Global Signal entry."
                    ),
                }
        retry_result = await self._process_existing_order_book_entry(
            instrument,
            pair,
            timeframe,
            price,
            risk,
            account,
            strategy_trades,
            pending_orders,
        )
        if retry_result is not None:
            if existing_retry is not None:
                retry_result["signalSource"] = existing_retry.get(
                    "signalSource", "strategy"
                )
                retry_result["signalTimeframe"] = existing_retry.get(
                    "signalTimeframe", timeframe
                )
            return retry_result

        close_result = None
        if self.last_processed.get(instrument) != strategy_candle_time and (
            not global_settings["enabled"]
            or global_settings["exit_mode"] == "normal"
        ):
            close_result = await self._close_on_strategy_exit(
                pair,
                timeframe,
                strategy_candle_time,
                candles,
                adapter,
                Signal.FLAT if global_settings["enabled"] else strategy_signal,
                price,
                automated_trades,
                open_trades,
                ignore_strategy_exits=take_profit_configured,
                instrument=instrument,
            )
        if close_result:
            close_result["signalPrice"] = str(last_candle["close"])
            if (
                global_settings["enabled"]
                and close_result.get("status") == "closed"
                and global_analysis is not None
                and automated_trades
            ):
                closed_side = _trade_side(automated_trades[0]).upper()
                if (
                    active_entry_transition is not None
                    and active_entry_transition["side"] != closed_side
                ):
                    if global_settings["entry_mode"] == "trailing":
                        transition_time = str(
                            global_analysis["points"][
                                active_entry_transition["index"]
                            ]["endTime"]
                        )
                        tracker, triggered = await self._advance_global_signal_entry_tracking(
                            instrument,
                            pair,
                            str(active_entry_transition["side"]),
                            transition_time,
                            price,
                            global_settings,
                            pivot_time=transition_pivot_time(active_entry_transition),
                        )
                        if triggered:
                            tracker["replacementRequested"] = True
                            tracker["entryOrderStatus"] = "queued"
                            if self.checkpoint:
                                self.checkpoint()
                        close_result["entryTracking"] = tracker
                    else:
                        self._queue_global_gap_entry(
                            instrument,
                            active_entry_transition["side"],
                            candle_time,
                            entry_timeframe,
                        )
                self._mark_global_processed(instrument, candle_time)
            return close_result

        if (
            not global_settings["enabled"]
            and self.last_processed.get(instrument) == strategy_candle_time
        ):
            return {
                "pair": pair,
                "timeframe": timeframe,
                "signal": strategy_signal.value,
                "candleTime": strategy_candle_time,
                "signalPrice": str(last_candle["close"]),
                "status": "already_processed",
            }

        if global_settings["enabled"]:
            if global_analysis is None:
                raise AutoExecutionError(
                    f"Global Signal analysis is unavailable for {pair}"
                )
            tracking_state = self.global_signal_entry_tracking.get(instrument)
            tracking_active = (
                isinstance(tracking_state, dict)
                and (
                    tracking_state.get("status") == "tracking"
                    or tracking_state.get("replacementRequested") is True
                )
            )
            if (
                self.global_signal_last_processed.get(instrument) == candle_time
                and not tracking_active
            ):
                return {
                    "pair": pair,
                    "timeframe": entry_timeframe,
                    "signal": signal.value,
                    "candleTime": candle_time,
                    "signalPrice": str(entry_candle["close"]),
                    "status": "already_processed",
                }
            current_side = global_analysis["currentSide"]
            if global_settings["entry_mode"] == "trailing":
                self.global_signal_pending_entries.pop(instrument, None)
            else:
                existing_tracker = self.global_signal_entry_tracking.get(instrument)
                if (
                    existing_tracker is not None
                    and existing_tracker.get("status") == "tracking"
                ):
                    self._cancel_global_signal_entry_tracking(
                        instrument,
                        "entry_mode_changed",
                    )
                pending_entry = self.global_signal_pending_entries.get(instrument)
                if pending_entry is not None:
                    if pending_entry.get("timeframe") != entry_timeframe:
                        self.global_signal_pending_entries.pop(instrument, None)
                        pending_entry = None
                if pending_entry is not None:
                    pending_side = str(pending_entry.get("side", "")).upper()
                    eligible_after = str(pending_entry.get("eligibleAfter", ""))
                    if current_side not in {"LONG", "SHORT"}:
                        self.global_signal_pending_entries.pop(instrument, None)
                        signal = Signal.FLAT
                    elif pending_side != current_side:
                        pending_entry["side"] = current_side
                        signal = Signal.FLAT
                    elif eligible_after and pd.Timestamp(
                        global_analysis["points"][-1]["endTime"]
                    ) >= pd.Timestamp(eligible_after):
                        momentum_allows_entry = (
                            not global_settings["entry_momentum_filter_enabled"]
                            or global_signal_entry_momentum_allows_side(
                                entry_candles["close"].tolist(),
                                pending_side,
                            )
                        )
                        if not momentum_allows_entry:
                            entry_momentum_blocked = True
                        signal = (
                            Signal.LONG
                            if pending_side == "LONG" and momentum_allows_entry
                            else Signal.SHORT
                            if pending_side == "SHORT" and momentum_allows_entry
                            else Signal.FLAT
                        )
                        self.global_signal_pending_entries.pop(instrument, None)
                    else:
                        signal = Signal.FLAT
                elif global_transition is None:
                    signal = Signal.FLAT

            if (
                global_settings["exit_mode"] in {"signal", "signal_trailing"}
                and active_global_transition is not None
                and automated_trades
            ):
                automated_side = _trade_side(automated_trades[0])
                reversed_side = str(active_global_transition["side"]).lower()
                reversed_trades = [
                    trade
                    for trade in automated_trades
                    if _trade_side(trade) != reversed_side
                ]
                should_process_reversal = (
                    bool(reversed_trades)
                    if global_settings["exit_mode"] == "signal_trailing"
                    else automated_side != reversed_side
                )
                if should_process_reversal:
                    if global_settings["exit_mode"] == "signal_trailing":
                        transition_index = int(active_global_transition["index"])
                        reversal_time = str(
                            global_analysis["points"][transition_index]["endTime"]
                        )
                        eligible_reversed_trades: list[dict[str, Any]] = []
                        for trade in reversed_trades:
                            try:
                                unrealized_pl = Decimal(
                                    str(trade.get("unrealizedPL", ""))
                                )
                            except (InvalidOperation, TypeError, ValueError) as exc:
                                raise AutoExecutionError(
                                    f"Open trade profit is invalid for {pair}"
                                ) from exc
                            if not unrealized_pl.is_finite():
                                raise AutoExecutionError(
                                    f"Open trade profit is not finite for {pair}"
                                )
                            if unrealized_pl >= 0:
                                eligible_reversed_trades.append(trade)
                        if not eligible_reversed_trades:
                            self._mark_global_processed(instrument, candle_time)
                            return {
                                "pair": pair,
                                "timeframe": entry_timeframe,
                                "signal": signal.value,
                                "candleTime": candle_time,
                                "status": "loss_exit_suppressed",
                                "reason": (
                                    "Global Signal reversal trailing does not manage "
                                    "losing trades; the configured loss-stop policy remains active."
                                ),
                                "reversalSide": active_global_transition["side"],
                            }
                        requested_trade_ids: list[str] = []
                        newly_requested = False
                        for trade in eligible_reversed_trades:
                            trade_id = str(trade.get("id", "")).strip()
                            if not trade_id:
                                raise AutoExecutionError(
                                    f"Automated Global Signal trade has no identifier for {pair}"
                                )
                            trade_state = self.trailing_trade_states.get(trade_id)
                            if trade_state is None:
                                trade_state = {}
                                self.trailing_trade_states[trade_id] = trade_state
                            if not isinstance(trade_state, dict):
                                raise AutoExecutionError(
                                    f"Trailing state is invalid for trade {trade_id}"
                                )
                            if trade_state.get("globalSignalExitTrailing") is not True:
                                newly_requested = True
                                trade_state.update({
                                    "globalSignalExitTrailing": True,
                                    "globalSignalExitSignalSide": str(
                                        active_global_transition["side"]
                                    ),
                                    "globalSignalExitSignalTime": reversal_time,
                                })
                            requested_trade_ids.append(trade_id)
                        if newly_requested and self.persist_trailing_trade_states:
                            self.persist_trailing_trade_states()
                        self._mark_global_processed(instrument, candle_time)
                        return {
                            "pair": pair,
                            "timeframe": entry_timeframe,
                            "signal": signal.value,
                            "candleTime": candle_time,
                            "status": (
                                "trailing_exit_requested"
                                if newly_requested
                                else "trailing_exit_pending"
                            ),
                            "reason": (
                                "Global Signal reversal requested the account-wide "
                                "trailing stop; the position remains open until the "
                                "trailing stop is reached."
                            ),
                            "reversalSide": active_global_transition["side"],
                            "tradeIds": requested_trade_ids,
                        }

                    try:
                        unrealized_pl = Decimal(
                            str(automated_trades[0].get("unrealizedPL", "0"))
                        )
                    except (InvalidOperation, TypeError, ValueError) as exc:
                        raise AutoExecutionError(
                            f"Open trade profit is invalid for {pair}"
                        ) from exc
                    if not unrealized_pl.is_finite():
                        raise AutoExecutionError(
                            f"Open trade profit is not finite for {pair}"
                        )
                    if unrealized_pl > 0:
                        closed = await self._close_automated_trades(automated_trades)
                        open_trades[:] = [
                            trade for trade in open_trades if trade not in automated_trades
                        ]
                        self._mark_global_processed(instrument, candle_time)
                        if not _filled_close(closed):
                            return {
                                "pair": pair,
                                "timeframe": entry_timeframe,
                                "signal": signal.value,
                                "candleTime": candle_time,
                                "status": "close_not_filled",
                                "reason": (
                                    "OANDA did not confirm a fill while closing the "
                                    "profitable Global Signal trade"
                                ),
                            }
                        close_result = {
                            "pair": pair,
                            "timeframe": entry_timeframe,
                            "signal": signal.value,
                            "candleTime": candle_time,
                            "status": "closed",
                            "reason": "Profitable Global Signal reversal",
                            "transactionId": closed.get("orderFillTransaction", {}).get("id"),
                        }
                        if (
                            global_settings["entry_mode"] == "trailing"
                            and active_entry_transition is not None
                            and active_entry_transition["side"]
                            == active_global_transition["side"]
                        ):
                            transition_time = str(
                                global_analysis["points"][
                                    active_entry_transition["index"]
                                ]["endTime"]
                            )
                            tracker, triggered = await self._advance_global_signal_entry_tracking(
                                instrument,
                                pair,
                                str(active_entry_transition["side"]),
                                transition_time,
                                price,
                                global_settings,
                                pivot_time=transition_pivot_time(active_entry_transition),
                            )
                            if triggered:
                                tracker["replacementRequested"] = True
                                tracker["entryOrderStatus"] = "queued"
                                if self.checkpoint:
                                    self.checkpoint()
                            close_result["entryTracking"] = tracker
                        elif (
                            global_settings["entry_mode"] != "trailing"
                            and active_entry_transition is not None
                            and active_entry_transition["side"]
                            == active_global_transition["side"]
                        ):
                            self._queue_global_gap_entry(
                                instrument,
                                str(active_entry_transition["side"]),
                                candle_time,
                                entry_timeframe,
                            )
                        return close_result
                    signal = Signal.FLAT

            if global_settings["entry_mode"] == "trailing":
                tracking_state = self.global_signal_entry_tracking.get(instrument)
                active_transition_time: str | None = None
                if (
                    active_entry_transition is not None
                    and global_analysis is not None
                ):
                    active_transition_time = str(
                        global_analysis["points"][
                            active_entry_transition["index"]
                        ]["endTime"]
                    )

                if any(trade.get("instrument") == instrument for trade in strategy_trades):
                    if (
                        tracking_state is not None
                        and tracking_state.get("status") == "tracking"
                    ):
                        tracking_state = self._cancel_global_signal_entry_tracking(
                            instrument,
                            "position_open",
                        )
                    signal = Signal.FLAT
                elif active_entry_transition is None or active_transition_time is None:
                    if (
                        tracking_state is not None
                        and tracking_state.get("status") == "tracking"
                    ):
                        cross_reversed = (
                            active_global_transition is not None
                            and active_global_transition["side"]
                            != tracking_state.get("side")
                        )
                        tracking_state = self._cancel_global_signal_entry_tracking(
                            instrument,
                            "cross_reversed"
                            if cross_reversed
                            else "signal_no_longer_qualified",
                        )
                    elif (
                        tracking_state is not None
                        and tracking_state.get("status") == "triggered"
                        and tracking_state.get("replacementRequested") is True
                    ):
                        tracking_state = dict(tracking_state)
                        tracking_state.update({
                            "status": "cancelled",
                            "replacementRequested": False,
                            "completedAt": datetime.now(UTC).isoformat(),
                            "cancelReason": "cross_reversed",
                        })
                        self.global_signal_entry_tracking[instrument] = tracking_state
                        if self.checkpoint:
                            self.checkpoint()
                    signal = Signal.FLAT
                    if (
                        tracking_state is not None
                        and tracking_state.get("status") == "cancelled"
                    ):
                        self._mark_global_processed(instrument, candle_time)
                        cancel_reason = tracking_state.get("cancelReason")
                        return {
                            "pair": pair,
                            "timeframe": entry_timeframe,
                            "signal": Signal.FLAT.value,
                            "candleTime": candle_time,
                            "status": "entry_tracking_cancelled",
                            "entryTracking": tracking_state,
                            "reason": (
                                "A newer confirmed Global Signal extremum reversed "
                                "against the pending entry."
                                if cancel_reason == "cross_reversed"
                                else "The Global Signal entry is no longer qualified."
                            ),
                        }
                elif tracking_state is None:
                    entry_transition = (
                        global_transition or recoverable_global_transition
                    )
                    if entry_transition is not None:
                        signal = (
                            Signal.LONG
                            if entry_transition["side"] == "LONG"
                            else Signal.SHORT
                        )
                        transition_time = str(
                            global_analysis["points"][
                                entry_transition["index"]
                            ]["endTime"]
                        )
                        tracking_state, triggered = await self._advance_global_signal_entry_tracking(
                            instrument,
                            pair,
                            str(entry_transition["side"]),
                            transition_time,
                            price,
                            global_settings,
                            pivot_time=transition_pivot_time(entry_transition),
                        )
                        if triggered:
                            signal = (
                                Signal.LONG
                                if entry_transition["side"] == "LONG"
                                else Signal.SHORT
                            )
                            global_signal_entry_triggered = True
                        else:
                            signal = Signal.FLAT
                            self._mark_global_processed(instrument, candle_time)
                            return {
                                "pair": pair,
                                "timeframe": entry_timeframe,
                                "signal": Signal.FLAT.value,
                                "candleTime": candle_time,
                                "status": "entry_tracking",
                                "entryTracking": tracking_state,
                            }
                elif tracking_state.get("signalTime") != active_transition_time:
                    transition_time = str(
                        global_analysis["points"][
                            active_entry_transition["index"]
                        ]["endTime"]
                    )
                    tracking_state, triggered = await self._advance_global_signal_entry_tracking(
                        instrument,
                        pair,
                        str(active_entry_transition["side"]),
                        transition_time,
                        price,
                        global_settings,
                        pivot_time=transition_pivot_time(active_entry_transition),
                    )
                    if triggered:
                        signal = (
                            Signal.LONG
                            if active_entry_transition["side"] == "LONG"
                            else Signal.SHORT
                        )
                        global_signal_entry_triggered = True
                    else:
                        signal = Signal.FLAT
                        self._mark_global_processed(instrument, candle_time)
                        return {
                            "pair": pair,
                            "timeframe": entry_timeframe,
                            "signal": Signal.FLAT.value,
                            "candleTime": candle_time,
                            "status": "entry_tracking",
                            "entryTracking": tracking_state,
                        }
                elif (
                    tracking_state.get("status") == "triggered"
                    and tracking_state.get("replacementRequested") is True
                ):
                    raw_replacement_count = tracking_state.get("replacementCount", 0)
                    if (
                        isinstance(raw_replacement_count, bool)
                        or not isinstance(raw_replacement_count, int)
                        or raw_replacement_count < 0
                    ):
                        raise AutoExecutionError(
                            f"Global Signal replacement count is invalid for {pair}"
                        )
                    if (
                        raw_replacement_count >= 1
                        or active_entry_transition["side"] != tracking_state.get("side")
                        or tracking_state.get("algorithmVersion")
                        != INVERSE_ENTRY_TRACKING_ALGORITHM
                    ):
                        self._mark_global_processed(instrument, candle_time)
                        if tracking_state.get("algorithmVersion") != (
                            INVERSE_ENTRY_TRACKING_ALGORITHM
                        ):
                            reason = (
                                "The saved entry tracking rules are outdated; "
                                "no replacement was sent."
                            )
                        elif raw_replacement_count >= 1:
                            reason = (
                                "The one permitted replacement entry has already "
                                "been attempted."
                            )
                        else:
                            reason = (
                                "The qualified Global Signal direction changed; "
                                "no replacement was sent."
                            )
                        return {
                            "pair": pair,
                            "timeframe": entry_timeframe,
                            "signal": Signal.FLAT.value,
                            "candleTime": candle_time,
                            "status": "no_entry",
                            "entryTracking": tracking_state,
                            "reason": reason,
                        }
                    tracking_state["replacementRequested"] = False
                    tracking_state["replacementCount"] = 1
                    self._mark_global_processed(instrument, candle_time)
                    signal = (
                        Signal.LONG
                        if tracking_state["side"] == "LONG"
                        else Signal.SHORT
                    )
                    global_signal_entry_triggered = (
                        tracking_state["status"] == "triggered"
                    )
                    if self.checkpoint:
                        self.checkpoint()
                elif tracking_state.get("status") == "expired":
                    self._mark_global_processed(instrument, candle_time)
                    return {
                        "pair": pair,
                        "timeframe": entry_timeframe,
                        "signal": Signal.FLAT.value,
                        "candleTime": candle_time,
                        "status": "entry_tracking_expired",
                        "entryTracking": tracking_state,
                        "reason": (
                            "This saved tracking record expired under the older "
                            "fixed-timeout rules; the entry was skipped."
                        ),
                    }
                elif tracking_state.get("status") != "tracking":
                    self._mark_global_processed(instrument, candle_time)
                    return {
                        "pair": pair,
                        "timeframe": entry_timeframe,
                        "signal": Signal.FLAT.value,
                        "candleTime": candle_time,
                        "status": "no_entry",
                        "reason": "This Global Signal entry has already expired or been consumed.",
                    }
                else:
                    tracking_state, triggered = await self._advance_global_signal_entry_tracking(
                        instrument,
                        pair,
                        str(active_entry_transition["side"]),
                        active_transition_time,
                        price,
                        global_settings,
                        pivot_time=transition_pivot_time(active_entry_transition),
                    )
                    if triggered:
                        signal = (
                            Signal.LONG
                            if active_entry_transition["side"] == "LONG"
                            else Signal.SHORT
                        )
                        global_signal_entry_triggered = True
                    elif tracking_state.get("status") == "expired":
                        self._mark_global_processed(instrument, candle_time)
                        return {
                            "pair": pair,
                            "timeframe": entry_timeframe,
                            "signal": Signal.FLAT.value,
                            "candleTime": candle_time,
                            "status": "entry_tracking_expired",
                            "entryTracking": tracking_state,
                            "reason": (
                                "This saved tracking record expired under the older "
                                "fixed-timeout rules; the entry was skipped."
                            ),
                        }
                    elif tracking_state.get("status") == "cancelled":
                        self._mark_global_processed(instrument, candle_time)
                        return {
                            "pair": pair,
                            "timeframe": entry_timeframe,
                            "signal": Signal.FLAT.value,
                            "candleTime": candle_time,
                            "status": "entry_tracking_cancelled",
                            "entryTracking": tracking_state,
                            "reason": "The Global Signal entry settings changed during tracking.",
                        }
                    else:
                        self._mark_global_processed(instrument, candle_time)
                        return {
                            "pair": pair,
                            "timeframe": entry_timeframe,
                            "signal": Signal.FLAT.value,
                            "candleTime": candle_time,
                            "status": "entry_tracking",
                            "entryTracking": tracking_state,
                        }

            if signal is Signal.FLAT:
                self._mark_global_processed(instrument, candle_time)
                no_entry_result = {
                    "pair": pair,
                    "timeframe": entry_timeframe,
                    "signal": signal.value,
                    "candleTime": candle_time,
                    "signalPrice": str(entry_candle["close"]),
                    "status": "no_entry",
                }
                if entry_momentum_blocked:
                    no_entry_result["reason"] = (
                        "The latest three completed primary-timeframe closes do not "
                        "advance in the proposed Global Signal direction."
                    )
                return no_entry_result

        if (
            global_settings["enabled"]
            and global_settings["entry_momentum_filter_enabled"]
            and not global_signal_entry_momentum_allows_side(
                entry_candles["close"].tolist(),
                "LONG" if signal is Signal.LONG else "SHORT",
            )
        ):
            tracking_state = self.global_signal_entry_tracking.get(instrument)
            if tracking_state is not None and tracking_state.get("status") in {
                "tracking",
                "triggered",
            }:
                self._cancel_global_signal_entry_tracking(
                    instrument,
                    "entry_momentum_not_confirmed",
                )
            self._mark_global_processed(instrument, candle_time)
            return {
                "pair": pair,
                "timeframe": entry_timeframe,
                "signal": Signal.FLAT.value,
                "candleTime": candle_time,
                "signalPrice": str(entry_candle["close"]),
                "status": "no_entry",
                "reason": (
                    "The latest three completed primary-timeframe closes do not "
                    "advance in the proposed Global Signal direction."
                ),
            }

        entry_candle_time = (
            price.time
            if global_signal_entry_triggered
            else candle_time
        )
        entry_signal_price = (
            str(price.ask if signal is Signal.LONG else price.bid)
            if global_signal_entry_triggered
            else str(entry_candle["close"])
        )
        entry_gate_result = self._entry_signal_gate(
            instrument,
            pair,
            entry_timeframe,
            entry_candle_time,
            signal,
            entry_signal_price,
            open_trades,
        )
        if entry_gate_result is not None:
            if global_settings["enabled"] and global_signal_entry_triggered:
                self._record_global_signal_entry_result(
                    instrument,
                    entry_gate_result,
                )
            if global_settings["enabled"]:
                self._mark_global_processed(instrument, candle_time)
            return entry_gate_result

        side = "long" if signal is Signal.LONG else "short"
        entry_risk = risk
        if global_settings["enabled"] and str(risk.get("side", "")).upper() == "AUTO":
            entry_risk = {**risk, "side": "BOTH"}
        side_rejection = self._entry_side_rejection(pair, side, entry_risk)
        if side_rejection is not None:
            if global_settings["enabled"] and global_signal_entry_triggered:
                self._record_global_signal_entry_result(
                    instrument,
                    side_rejection,
                )
            if global_settings["enabled"]:
                self._mark_global_processed(instrument, candle_time)
            else:
                self._mark_processed(instrument, candle_time)
            return side_rejection

        result = await self._execute_signal_entry(
            pair,
            entry_timeframe,
            instrument,
            entry_candle_time,
            signal,
            side,
            risk,
            account,
            price,
            signal_price=entry_signal_price,
            signal_source="global" if global_settings["enabled"] else "strategy",
        )
        if global_settings["enabled"] and global_signal_entry_triggered:
            self._record_global_signal_entry_result(instrument, result)
        result["signalSource"] = (
            "global" if global_settings["enabled"] else "strategy"
        )
        result["signalTimeframe"] = oanda_granularity(
            freqtrade_timeframe(entry_timeframe)
        )
        if global_settings["enabled"]:
            self._mark_processed(instrument, strategy_candle_time)
            self._mark_global_processed(instrument, candle_time)
        return result

    def _record_global_signal_entry_result(
        self,
        instrument: str,
        result: Mapping[str, object],
    ) -> None:
        tracking = self.global_signal_entry_tracking.get(instrument)
        if tracking is None or tracking.get("status") != "triggered":
            return
        order_status = str(result.get("status", "blocked"))
        tracking["entryOrderStatus"] = order_status
        if order_status not in {"filled", "entry_pending"}:
            tracking["status"] = "cancelled"
            tracking["cancelReason"] = str(
                result.get("reason") or f"entry_{order_status}"
            )
        tracking["completedAt"] = datetime.now(UTC).isoformat()
        if self.checkpoint:
            self.checkpoint()

    async def _process_existing_order_book_entry(
        self,
        instrument: str,
        pair: str,
        timeframe: str,
        price: OandaPrice,
        risk: dict[str, Any],
        account: Any,
        strategy_trades: list[dict[str, Any]],
        pending_orders: list[dict[str, Any]],
    ) -> dict[str, object] | None:
        retry = self.entry_retries.get(instrument)
        if retry is None:
            return None
        order_id = str(retry.get("orderId", ""))
        order_is_pending = any(
            str(order.get("id", "")) == order_id for order in pending_orders
        )
        if strategy_trades:
            if order_is_pending:
                await self.client.cancel_order(order_id)
            self._clear_entry_retry(instrument)
            automated_trade = next(
                (trade for trade in strategy_trades if _is_automated_trade(trade)),
                None,
            )
            if automated_trade is not None:
                return {
                    "pair": pair,
                    "timeframe": timeframe,
                    "signal": retry.get("signal"),
                    "candleTime": retry.get("candleTime"),
                    "status": "filled",
                    "orderId": order_id,
                    "tradeId": str(automated_trade.get("id", "")),
                    "fillPrice": str(automated_trade["price"])
                    if automated_trade.get("price") is not None
                    else None,
                    "units": str(automated_trade.get("currentUnits", "")),
                    "clientOrderId": retry.get("clientOrderId"),
                }
            return {
                "pair": pair,
                "timeframe": timeframe,
                "signal": retry.get("signal"),
                "candleTime": retry.get("candleTime"),
                "status": "blocked",
                "orderId": order_id,
                "reason": (
                    "An OANDA position already exists; the pending entry was cancelled "
                    "to prevent a duplicate."
                ),
            }
        if self.entry_price_source != "order_book_level":
            if order_is_pending:
                await self.client.cancel_order(order_id)
            self._clear_entry_retry(instrument)
            return {
                "pair": pair,
                "timeframe": timeframe,
                "signal": retry.get("signal"),
                "candleTime": retry.get("candleTime"),
                "status": "entry_cancelled",
                "orderId": order_id,
                "reason": (
                    "The account-wide entry pricing mode changed; "
                    "the pending limit was cancelled."
                ),
            }
        return await self._advance_order_book_entry(
            instrument,
            pair,
            timeframe,
            price,
            risk,
            account,
            pending_orders,
            retry,
        )

    def _entry_signal_gate(
        self,
        instrument: str,
        pair: str,
        timeframe: str,
        candle_time: str,
        signal: Signal,
        signal_price: str,
        open_trades: list[dict[str, Any]],
    ) -> dict[str, object] | None:
        if signal not in {Signal.LONG, Signal.SHORT}:
            self._mark_processed(instrument, candle_time)
            return {
                "pair": pair,
                "timeframe": timeframe,
                "signal": signal.value,
                "candleTime": candle_time,
                "signalPrice": signal_price,
                "status": "no_entry",
            }
        if any(trade.get("instrument") == instrument for trade in open_trades):
            self._mark_processed(instrument, candle_time)
            return {
                "pair": pair,
                "timeframe": timeframe,
                "signal": signal.value,
                "candleTime": candle_time,
                "signalPrice": signal_price,
                "status": "blocked",
                "reason": "An existing non-automated OANDA trade is open for this instrument",
            }
        return None

    def _entry_side_rejection(
        self,
        pair: str,
        side: str,
        risk: dict[str, Any],
    ) -> dict[str, object] | None:
        allowed_side = str(risk.get("side", "NONE")).upper()
        if allowed_side not in {"AUTO", "BOTH", side.upper()}:
            raise AutoExecutionError(f"{pair} risk policy does not allow {side} entries")
        return None

    async def _execute_signal_entry(
        self,
        pair: str,
        timeframe: str,
        instrument: str,
        candle_time: str,
        signal: Signal,
        side: str,
        risk: dict[str, Any],
        account: Any,
        price: OandaPrice,
        *,
        signal_price: str,
        signal_source: str = "strategy",
    ) -> dict[str, object]:
        entry_signal_timeframe = oanda_granularity(freqtrade_timeframe(timeframe))
        entry_signal_comment = f"entry-signal:{signal_source}:{entry_signal_timeframe}"
        if self.entry_price_source == "order_book_level":
            return await self._start_order_book_entry(
                pair,
                timeframe,
                instrument,
                candle_time,
                signal,
                side,
                risk,
                account,
                price,
                signal_price=signal_price,
                signal_source=signal_source,
                entry_signal_timeframe=entry_signal_timeframe,
                entry_signal_comment=entry_signal_comment,
            )
        try:
            stop_price, take_profit, units, entry_price, metadata = await self._protected_order_size(
                pair,
                side,
                risk,
                account,
                price,
            )
        except (AutoExecutionError, OandaAPIError, OSError, InvalidOperation, ValueError) as exc:
            return {
                "pair": pair,
                "timeframe": timeframe,
                "signal": signal.value,
                "candleTime": candle_time,
                "signalPrice": signal_price,
                "status": "blocked",
                "reason": str(exc),
                "riskFilterRejected": isinstance(exc, RiskFilterRejected),
            }
        if self.pre_close_protection_enabled and _is_pre_close_window(datetime.now(UTC)):
            return {
                "pair": pair,
                "timeframe": timeframe,
                "signal": signal.value,
                "candleTime": candle_time,
                "signalPrice": signal_price,
                "status": "blocked",
                "reason": (
                    "New strategy entries are paused for the final three hours "
                    "before market close."
                ),
            }
        signed_units = units if side == "long" else -units
        client_order_id = _client_order_id(instrument, candle_time, side)
        broker_stop = emergency_stop_price(
            entry_price,
            stop_price,
            "BUY" if side == "long" else "SELL",
            metadata.display_precision,
        )
        broker_comment = virtual_stop_order_comment(
            entry_signal_comment,
            stop_price,
            refresh_daily_volatility=False,
        )
        self._mark_processed(instrument, candle_time)
        try:
            result = await self.client.create_market_order(
                instrument,
                signed_units,
                stop_loss_price=str(broker_stop),
                trailing_stop_loss_distance=None,
                take_profit_price=str(take_profit) if take_profit is not None else None,
                client_order_id=client_order_id,
                trade_client_extensions={
                    "id": client_order_id,
                    "tag": _AUTO_TRADE_TAG,
                    "comment": broker_comment,
                },
            )
        except OandaMarketNotTradeableError as exc:
            return _market_closed_result(
                pair,
                timeframe,
                str(exc),
                signal=signal.value,
                candleTime=candle_time,
                signalPrice=signal_price,
            )
        except (OandaAPIError, OSError, InvalidOperation, ValueError) as exc:
            return {
                "pair": pair,
                "timeframe": timeframe,
                "signal": signal.value,
                "candleTime": candle_time,
                "signalPrice": signal_price,
                "status": "blocked",
                "reason": str(exc),
                "riskFilterRejected": isinstance(exc, RiskFilterRejected),
            }
        if result.fill_price is None:
            return {
                "pair": pair,
                "timeframe": timeframe,
                "signal": signal.value,
                "candleTime": candle_time,
                "signalPrice": signal_price,
                "status": "not_filled",
                "orderId": result.order_id,
                "transactionId": result.transaction_id,
                "reason": result.cancel_reason or "OANDA did not confirm a fill",
            }
        return {
            "pair": pair,
            "timeframe": timeframe,
            "signal": signal.value,
            "candleTime": candle_time,
            "signalPrice": signal_price,
            "status": "filled",
            "orderId": result.order_id,
            "transactionId": result.transaction_id,
            "tradeId": result.trade_id,
            "fillPrice": str(result.fill_price),
            "units": _reported_units(result.units),
            "clientOrderId": client_order_id,
        }

    async def _start_order_book_entry(
        self,
        pair: str,
        timeframe: str,
        instrument: str,
        candle_time: str,
        signal: Signal,
        side: str,
        risk: dict[str, Any],
        account: Any,
        price: OandaPrice,
        *,
        signal_price: str,
        signal_source: str = "strategy",
        entry_signal_timeframe: str | None = None,
        entry_signal_comment: str | None = None,
    ) -> dict[str, object]:
        entry_signal_timeframe = entry_signal_timeframe or oanda_granularity(
            freqtrade_timeframe(timeframe)
        )
        entry_signal_comment = entry_signal_comment or (
            f"entry-signal:{signal_source}:{entry_signal_timeframe}"
        )
        try:
            metadata_values = await self.client.get_instruments((instrument,))
            if not metadata_values:
                raise AutoExecutionError(
                    f"OANDA instrument metadata is unavailable for {pair}"
                )
            limit_price, fallback_used = _order_book_limit_price(
                price,
                side,
                self.order_book_level,
                metadata_values[0].pip_size,
            )
            stop_price, take_profit, units, _entry_price, _metadata = await self._protected_order_size(
                pair,
                side,
                risk,
                account,
                price,
                entry_price_override=limit_price,
                include_depth_cap=_has_order_depth_capacity(price, side),
            )
            if self.pre_close_protection_enabled and _is_pre_close_window(datetime.now(UTC)):
                return {
                    "pair": pair,
                    "timeframe": timeframe,
                    "signal": signal.value,
                    "candleTime": candle_time,
                    "signalPrice": signal_price,
                    "status": "blocked",
                    "reason": (
                        "New strategy entries are paused for the final three hours "
                        "before market close."
                    ),
                }
            signed_units = units if side == "long" else -units
            client_order_id = (
                f"{_client_order_id(instrument, candle_time, side)}-R{self.order_book_level}"
            )
            broker_stop = emergency_stop_price(
                limit_price,
                stop_price,
                "BUY" if side == "long" else "SELL",
                metadata_values[0].display_precision,
            )
            broker_comment = virtual_stop_order_comment(
                entry_signal_comment,
                stop_price,
                refresh_daily_volatility=False,
            )
            self._mark_processed(instrument, candle_time)
            result = await self.client.create_limit_order(
                instrument,
                signed_units,
                _format_order_price(limit_price, metadata_values[0]),
                stop_loss_price=str(broker_stop),
                take_profit_price=str(take_profit) if take_profit is not None else None,
                client_order_id=client_order_id,
                trade_client_extensions={
                    "id": client_order_id,
                    "tag": _AUTO_TRADE_TAG,
                    "comment": broker_comment,
                },
            )
        except OandaMarketNotTradeableError as exc:
            return _market_closed_result(
                pair,
                timeframe,
                str(exc),
                signal=signal.value,
                candleTime=candle_time,
                signalPrice=signal_price,
            )
        except (AutoExecutionError, OandaAPIError, OSError, InvalidOperation, ValueError) as exc:
            if (
                isinstance(exc, AutoExecutionError)
                and "selected order-book row" in str(exc).lower()
            ):
                self._mark_processed(instrument, candle_time)
            return {
                "pair": pair,
                "timeframe": timeframe,
                "signal": signal.value,
                "candleTime": candle_time,
                "signalPrice": signal_price,
                "status": "blocked",
                "reason": str(exc),
                "riskFilterRejected": isinstance(exc, RiskFilterRejected),
            }
        if result.fill_price is not None:
            return {
                "pair": pair,
                "timeframe": timeframe,
                "signal": signal.value,
                "candleTime": candle_time,
                "signalPrice": signal_price,
                "status": "filled",
                "orderId": result.order_id,
                "transactionId": result.transaction_id,
                "tradeId": result.trade_id,
                "fillPrice": str(result.fill_price),
                "units": _reported_units(result.units),
                "clientOrderId": client_order_id,
            }
        if result.cancel_reason is not None:
            return {
                "pair": pair,
                "timeframe": timeframe,
                "signal": signal.value,
                "candleTime": candle_time,
                "signalPrice": signal_price,
                "status": "not_filled",
                "orderId": result.order_id,
                "transactionId": result.transaction_id,
                "reason": result.cancel_reason,
            }
        retry: dict[str, object] = {
            "orderId": result.order_id,
            "clientOrderId": client_order_id,
            "side": side,
            "signal": signal.value,
            "candleTime": candle_time,
            "signalPrice": signal_price,
            "timeframe": timeframe,
            "signalSource": signal_source,
            "signalTimeframe": entry_signal_timeframe,
            "entrySignalComment": entry_signal_comment,
            "row": self.order_book_level,
            "nextAttemptAt": (datetime.now(UTC) + ORDER_BOOK_RETRY_INTERVAL).isoformat(),
        }
        self.entry_retries[instrument] = retry
        if self.checkpoint:
            self.checkpoint()
        return {
            "pair": pair,
            "timeframe": timeframe,
            "signal": signal.value,
            "candleTime": candle_time,
            "signalPrice": signal_price,
            "status": "entry_pending",
            "orderId": result.order_id,
            "entryPrice": _format_order_price(limit_price, metadata_values[0]),
            "row": self.order_book_level,
            "fallbackPrice": fallback_used,
            "nextAttemptAt": retry["nextAttemptAt"],
        }

    async def _advance_order_book_entry(
        self,
        instrument: str,
        pair: str,
        timeframe: str,
        price: OandaPrice,
        risk: dict[str, Any],
        account: Any,
        pending_orders: list[dict[str, Any]],
        retry: dict[str, object],
    ) -> dict[str, object] | None:
        order_id = str(retry.get("orderId", ""))
        row = retry.get("row")
        side = retry.get("side")
        signal_value = retry.get("signal")
        candle_time = retry.get("candleTime")
        if (
            not order_id
            or isinstance(row, bool)
            or not isinstance(row, int)
            or not 1 <= row <= 10
            or side not in {"long", "short"}
            or signal_value not in {"long", "short"}
            or not isinstance(candle_time, str)
            or not isinstance(retry.get("clientOrderId"), str)
        ):
            raise AutoExecutionError(f"Saved order-book retry state for {pair} is invalid")
        existing_order = next(
            (order for order in pending_orders if str(order.get("id", "")) == order_id),
            None,
        )
        if existing_order is None:
            tracking = self.global_signal_entry_tracking.get(instrument)
            replacement_count = tracking.get("replacementCount", 0) if tracking else 0
            transactions = await self.client.get_order_transactions(count=100)
            resolved_transaction = next(
                (
                    transaction
                    for transaction in reversed(transactions)
                    if str(transaction.get("orderID", "")) == order_id
                ),
                None,
            )
            if (
                tracking is not None
                and tracking.get("status") == "triggered"
                and tracking.get("algorithmVersion")
                == INVERSE_ENTRY_TRACKING_ALGORITHM
                and isinstance(replacement_count, int)
                and not isinstance(replacement_count, bool)
                and replacement_count < 1
                and resolved_transaction is not None
                and resolved_transaction.get("type") == "ORDER_CANCEL"
            ):
                tracking["replacementRequested"] = True
                if self.checkpoint:
                    self.checkpoint()
                self._clear_entry_retry(instrument)
                return None
            self._clear_entry_retry(instrument)
            reason = (
                "The OANDA entry order was filled, but its position is not yet visible; "
                "replacement was suppressed to prevent a duplicate."
                if resolved_transaction is not None
                and resolved_transaction.get("type") == "ORDER_FILL"
                else (
                    "The OANDA entry order is no longer pending, and its cancellation "
                    "could not be confirmed; replacement was suppressed."
                )
            )
            return {
                "pair": pair,
                "timeframe": timeframe,
                "signal": signal_value,
                "candleTime": candle_time,
                "status": "blocked",
                "orderId": order_id,
                "reason": reason,
            }

        try:
            next_attempt_at = datetime.fromisoformat(str(retry.get("nextAttemptAt", "")))
        except (TypeError, ValueError) as exc:
            raise AutoExecutionError(f"Saved order-book retry time for {pair} is invalid") from exc
        if next_attempt_at.tzinfo is None:
            next_attempt_at = next_attempt_at.replace(tzinfo=UTC)
        now = datetime.now(UTC)
        if now < next_attempt_at.astimezone(UTC):
            return {
                "pair": pair,
                "timeframe": timeframe,
                "signal": signal_value,
                "candleTime": candle_time,
                "status": "entry_pending",
                "orderId": order_id,
                "row": row,
                "nextAttemptAt": next_attempt_at.isoformat(),
            }

        if row > 1:
            return await self._reprice_order_book_entry(
                instrument,
                pair,
                timeframe,
                price,
                risk,
                account,
                retry,
                order_id,
                existing_order,
                row - 1,
                side,
                signal_value,
                candle_time,
                now,
            )
        return await self._submit_final_market_entry(
            instrument,
            pair,
            timeframe,
            price,
            risk,
            account,
            retry,
            order_id,
            side,
            signal_value,
            candle_time,
        )

    async def _reprice_order_book_entry(
        self,
        instrument: str,
        pair: str,
        timeframe: str,
        price: OandaPrice,
        risk: dict[str, Any],
        account: Any,
        retry: dict[str, object],
        order_id: str,
        existing_order: dict[str, Any],
        next_row: int,
        side: object,
        signal_value: object,
        candle_time: str,
        now: datetime,
    ) -> dict[str, object]:
        try:
            metadata_values = await self.client.get_instruments((instrument,))
            if not metadata_values:
                raise AutoExecutionError(
                    f"OANDA instrument metadata is unavailable for {pair}"
                )
            metadata = metadata_values[0]
            limit_price, fallback_used = _order_book_limit_price(
                price,
                str(side),
                next_row,
                metadata.pip_size,
            )
            stop_price, take_profit, units, _entry_price, _metadata = await self._protected_order_size(
                pair,
                str(side),
                risk,
                account,
                price,
                entry_price_override=limit_price,
                include_depth_cap=_has_order_depth_capacity(price, str(side)),
                exclude_pending_order_id=order_id,
            )
            broker_stop = emergency_stop_price(
                limit_price,
                stop_price,
                "BUY" if side == "long" else "SELL",
                metadata.display_precision,
            )
            broker_comment = virtual_stop_order_comment(
                str(retry.get("entrySignalComment", "entry-signal:unknown:unknown")),
                stop_price,
                refresh_daily_volatility=False,
            )
            existing_extensions = existing_order.get("tradeClientExtensions") or {}
            trade_client_extensions = {
                "id": str(
                    existing_extensions.get("id")
                    or retry.get("clientOrderId")
                    or order_id
                ),
                "tag": str(existing_extensions.get("tag") or _AUTO_TRADE_TAG),
                "comment": broker_comment,
            }
            result = await self.client.modify_order(
                order_id,
                existing_order=existing_order,
                price=_format_order_price(limit_price, metadata),
                units=units if side == "long" else -units,
                stop_loss_price=str(broker_stop),
                take_profit_price=str(take_profit) if take_profit is not None else None,
                trade_client_extensions=trade_client_extensions,
            )
        except (AutoExecutionError, RiskFilterRejected) as exc:
            if isinstance(exc, RiskFilterRejected):
                await self.client.cancel_order(order_id)
                self._clear_entry_retry(instrument)
                return {
                    "pair": pair,
                    "timeframe": timeframe,
                    "signal": signal_value,
                    "candleTime": candle_time,
                    "status": "blocked",
                    "orderId": order_id,
                    "reason": str(exc),
                    "riskFilterRejected": True,
                }
            if "order-book row" not in str(exc).lower():
                raise
            await self.client.cancel_order(order_id)
            self._clear_entry_retry(instrument)
            return {
                "pair": pair,
                "timeframe": timeframe,
                "signal": signal_value,
                "candleTime": candle_time,
                "status": "blocked",
                "orderId": order_id,
                "reason": str(exc),
                "riskFilterRejected": isinstance(exc, RiskFilterRejected),
            }
        retry["orderId"] = result.order_id
        retry["row"] = next_row
        retry["nextAttemptAt"] = (now + ORDER_BOOK_RETRY_INTERVAL).isoformat()
        if self.checkpoint:
            self.checkpoint()
        return {
            "pair": pair,
            "timeframe": timeframe,
            "signal": signal_value,
            "candleTime": candle_time,
            "status": "entry_repriced",
            "orderId": result.order_id,
            "row": next_row,
            "entryPrice": _format_order_price(limit_price, metadata),
            "fallbackPrice": fallback_used,
            "nextAttemptAt": retry["nextAttemptAt"],
        }

    async def _submit_final_market_entry(
        self,
        instrument: str,
        pair: str,
        timeframe: str,
        price: OandaPrice,
        risk: dict[str, Any],
        account: Any,
        retry: dict[str, object],
        order_id: str,
        side: object,
        signal_value: object,
        candle_time: str,
    ) -> dict[str, object]:
        try:
            await self.client.cancel_order(order_id)
            open_trades = await self.client.get_open_trades()
            if any(
                str(trade.get("instrument", "")).upper() == instrument.upper()
                for trade in open_trades
            ):
                self._clear_entry_retry(instrument)
                return {
                    "pair": pair,
                    "timeframe": timeframe,
                    "signal": signal_value,
                    "candleTime": candle_time,
                    "status": "blocked",
                    "orderId": order_id,
                    "reason": (
                        "An OANDA position opened while the pending limit was being cancelled; "
                        "the final market order was skipped."
                    ),
                }
            stop_price, take_profit, units, _entry_price, _metadata = await self._protected_order_size(
                pair,
                str(side),
                risk,
                account,
                price,
                entry_price_override=price.price_for_side(str(side)),
                include_depth_cap=_has_order_depth_capacity(price, str(side)),
            )
            signed_units = units if side == "long" else -units
            market_order_id = f"{retry['clientOrderId']}-M"
            metadata_values = await self.client.get_instruments((instrument,))
            if not metadata_values:
                raise AutoExecutionError(
                    f"OANDA instrument metadata is unavailable for {pair}"
                )
            entry_price = price.price_for_side(str(side))
            broker_stop = emergency_stop_price(
                entry_price,
                stop_price,
                "BUY" if side == "long" else "SELL",
                metadata_values[0].display_precision,
            )
            original_comment = str(
                retry.get("entrySignalComment", "entry-signal:unknown:unknown")
            )
            result = await self.client.create_market_order(
                instrument,
                signed_units,
                stop_loss_price=str(broker_stop),
                trailing_stop_loss_distance=None,
                take_profit_price=str(take_profit) if take_profit is not None else None,
                client_order_id=market_order_id,
                trade_client_extensions={
                    "id": market_order_id,
                    "tag": _AUTO_TRADE_TAG,
                    "comment": virtual_stop_order_comment(
                        original_comment,
                        stop_price,
                        refresh_daily_volatility=False,
                    ),
                },
            )
        except (AutoExecutionError, OandaAPIError, OSError, InvalidOperation, ValueError) as exc:
            return {
                "pair": pair,
                "timeframe": timeframe,
                "signal": signal_value,
                "candleTime": candle_time,
                "status": "blocked",
                "orderId": order_id,
                "reason": str(exc),
                "riskFilterRejected": isinstance(exc, RiskFilterRejected),
            }
        self._clear_entry_retry(instrument)
        if result.fill_price is None:
            return {
                "pair": pair,
                "timeframe": timeframe,
                "signal": signal_value,
                "candleTime": candle_time,
                "status": "not_filled",
                "orderId": result.order_id,
                "transactionId": result.transaction_id,
                "reason": result.cancel_reason
                or "OANDA did not confirm the final market-order fill",
                "finalMarketOrder": True,
            }
        return {
            "pair": pair,
            "timeframe": timeframe,
            "signal": signal_value,
            "candleTime": candle_time,
            "status": "filled",
            "orderId": result.order_id,
            "transactionId": result.transaction_id,
            "tradeId": result.trade_id,
            "fillPrice": str(result.fill_price),
            "units": _reported_units(result.units),
            "clientOrderId": market_order_id,
            "finalMarketOrder": True,
        }

    def _clear_entry_retry(self, instrument: str) -> None:
        self.entry_retries.pop(instrument, None)
        if self.checkpoint:
            self.checkpoint()

    def _mark_processed(self, instrument: str, candle_time: str) -> None:
        self.last_processed[instrument] = candle_time
        if self.checkpoint:
            self.checkpoint()

    def _mark_global_processed(self, instrument: str, candle_time: str) -> None:
        self.global_signal_last_processed[instrument] = candle_time
        if self.checkpoint:
            self.checkpoint()

    def _queue_global_gap_entry(
        self,
        instrument: str,
        side: str,
        candle_time: str,
        timeframe: str,
    ) -> None:
        duration = timeframe_to_seconds(freqtrade_timeframe(timeframe))
        eligible_after = (
            pd.Timestamp(candle_time) + pd.Timedelta(seconds=duration * 2)
        ).isoformat()
        self.global_signal_pending_entries[instrument] = {
            "side": side,
            "eligibleAfter": eligible_after,
            "timeframe": timeframe,
        }
        if self.checkpoint:
            self.checkpoint()

    async def _advance_global_signal_entry_tracking(
        self,
        instrument: str,
        pair: str,
        side: str,
        signal_time: str,
        price: OandaPrice,
        settings: GlobalSignalSettings,
        *,
        pivot_time: str | None = None,
    ) -> tuple[dict[str, object], bool]:
        existing = self.global_signal_entry_tracking.get(instrument)
        if existing is not None and (
            existing.get("signalTime") != signal_time
            or existing.get("algorithmVersion") != INVERSE_ENTRY_TRACKING_ALGORITHM
        ):
            if existing.get("status") == "tracking":
                existing = self._cancel_global_signal_entry_tracking(
                    instrument,
                    (
                        "signal_changed"
                        if existing.get("signalTime") != signal_time
                        else "tracking_algorithm_changed"
                    ),
                )
            self._archive_global_signal_entry_tracking(existing)
            existing = None

        pip_size: Decimal | None = None
        if existing is None or existing.get("signalTime") != signal_time:
            metadata = await self.client.get_instruments((instrument,))
            if not metadata:
                raise AutoExecutionError(
                    f"OANDA instrument metadata is unavailable for {pair}"
                )
            pip_size = metadata[0].pip_size
            display_precision = metadata[0].display_precision
        else:
            raw_display_precision = existing.get("displayPrecision")
            if (
                isinstance(raw_display_precision, bool)
                or not isinstance(raw_display_precision, int)
            ):
                raise AutoExecutionError(
                    f"Persisted Global Signal entry precision is invalid for {pair}"
                )
            display_precision = raw_display_precision

        minute_raw = await self.client.get_candles(instrument, "M1", count=220)
        minute_candles = _candle_frame(minute_raw)
        try:
            tracking, triggered = advance_global_signal_entry_tracking(
                existing,
                side=side,
                signal_time=signal_time,
                bid=price.bid,
                ask=price.ask,
                pip_size=pip_size,
                minute_candles=minute_candles.to_dict("records"),
                tracking_seconds=settings["entry_tracking_seconds"],
                settings_key="|".join((
                    settings["primary_timeframe"],
                    settings["exit_mode"],
                    settings["entry_mode"],
                    str(settings["entry_tracking_seconds"]),
                    f"extrema-order-{settings['extrema_order']}",
                    INVERSE_ENTRY_TRACKING_ALGORITHM,
                )),
                pivot_time=pivot_time,
                now=datetime.now(UTC),
                quote_time=price.time,
                display_precision=display_precision,
            )
        except ValueError as exc:
            raise AutoExecutionError(
                f"Global Signal entry tracking failed for {pair}: {exc}"
            ) from exc

        tracking["pair"] = pair
        tracking["instrument"] = instrument
        self.global_signal_entry_tracking[instrument] = tracking
        if self.checkpoint:
            self.checkpoint()
        return tracking, triggered

    def _archive_global_signal_entry_tracking(
        self,
        tracking: dict[str, object],
    ) -> None:
        key = (tracking.get("instrument"), tracking.get("signalTime"))
        if any(
            (item.get("instrument"), item.get("signalTime")) == key
            for item in self.global_signal_entry_tracking_history
        ):
            return
        self.global_signal_entry_tracking_history.append(dict(tracking))
        del self.global_signal_entry_tracking_history[:-50]
        if self.checkpoint:
            self.checkpoint()

    async def update_global_signal_entry_breakeven(self) -> None:
        """Queue finished trackers and persist their 24-hour breakeven estimates."""
        records: dict[tuple[object, object], dict[str, object]] = {}
        for tracking in (
            *self.global_signal_entry_tracking_history,
            *self.global_signal_entry_tracking.values(),
        ):
            key = (tracking.get("instrument"), tracking.get("signalTime"))
            records[key] = tracking

        pending_keys = {
            (item.get("instrument"), item.get("signalTime"))
            for item in self.global_signal_entry_breakeven_pending
        }
        queued_new = False
        for key, tracking in records.items():
            if (
                tracking.get("status") == "tracking"
                or tracking.get("breakevenEstimate") is not None
                or key in pending_keys
            ):
                continue
            if not isinstance(tracking.get("completedAt"), str):
                _LOGGER.error(
                    "Finished Global Signal tracker %s has no completion timestamp",
                    key,
                )
                continue
            self.global_signal_entry_breakeven_pending.append(
                {
                    field: tracking[field]
                    for field in (
                        "pair",
                        "instrument",
                        "side",
                        "signalTime",
                        "status",
                        "completedAt",
                        "currentPrice",
                        "entrySpread",
                        "pipSize",
                    )
                    if field in tracking
                }
            )
            pending_keys.add(key)
            queued_new = True
        if queued_new and self.checkpoint:
            self.checkpoint()

        now = datetime.now(UTC)
        for candidate in tuple(self.global_signal_entry_breakeven_pending):
            instrument = candidate.get("instrument")
            pair = candidate.get("pair")
            try:
                completed_at = datetime.fromisoformat(
                    str(candidate["completedAt"]).replace("Z", "+00:00")
                )
            except (KeyError, TypeError, ValueError) as exc:
                raise AutoExecutionError(
                    f"Finished Global Signal tracker for {pair} has an invalid completion time"
                ) from exc
            if completed_at.tzinfo is None:
                raise AutoExecutionError(
                    f"Finished Global Signal tracker for {pair} has no timezone"
                )
            completed_at = completed_at.astimezone(UTC)
            observation_ends_at = completed_at + timedelta(
                seconds=_GLOBAL_ENTRY_BREAKEVEN_OBSERVATION_SECONDS
            )
            if now < observation_ends_at:
                continue
            if not isinstance(instrument, str) or not instrument:
                raise AutoExecutionError("Finished Global Signal tracker has an invalid instrument")

            try:
                candles = await self.client.get_candles(
                    instrument,
                    "M1",
                    from_time=completed_at.isoformat(),
                    to_time=observation_ends_at.isoformat(),
                    price="M",
                )
            except OandaAPIError as exc:
                _LOGGER.warning(
                    "Could not estimate Global Signal breakeven for %s; it will be retried: %s",
                    pair,
                    exc,
                )
                continue

            try:
                estimate = estimate_global_signal_entry_breakeven(
                    candidate,
                    [
                        {
                            "time": candle.time,
                            "high": str(candle.high),
                            "low": str(candle.low),
                            "complete": candle.complete,
                        }
                        for candle in candles
                    ],
                    observation_seconds=_GLOBAL_ENTRY_BREAKEVEN_OBSERVATION_SECONDS,
                    extra_cost_pips=_GLOBAL_ENTRY_BREAKEVEN_EXTRA_COST_PIPS,
                )
            except ValueError as exc:
                _LOGGER.error(
                    "Could not estimate Global Signal breakeven for %s: %s",
                    pair,
                    exc,
                )
                estimate = {
                    "status": "unavailable",
                    "reason": str(exc),
                    "reachedAt": None,
                    "elapsedSeconds": None,
                }
            candidate["breakevenEstimate"] = estimate
            for tracking in records.values():
                if tracking.get("instrument") == instrument and tracking.get(
                    "signalTime"
                ) == candidate.get("signalTime"):
                    tracking["breakevenEstimate"] = estimate

            if estimate["status"] == "reached":
                elapsed = estimate["elapsedSeconds"]
                if isinstance(elapsed, bool) or not isinstance(elapsed, int):
                    raise AutoExecutionError(
                        f"Global Signal breakeven estimate for {pair} is invalid"
                    )
                sample_count = self.global_signal_entry_breakeven.get("sampleCount")
                total_elapsed = self.global_signal_entry_breakeven.get("totalElapsedSeconds")
                if (
                    isinstance(sample_count, bool)
                    or not isinstance(sample_count, int)
                    or sample_count < 0
                    or isinstance(total_elapsed, bool)
                    or not isinstance(total_elapsed, int)
                    or total_elapsed < 0
                ):
                    raise AutoExecutionError("Persisted Global Signal breakeven summary is invalid")
                sample_count += 1
                total_elapsed += elapsed
                self.global_signal_entry_breakeven.update(
                    {
                        "sampleCount": sample_count,
                        "totalElapsedSeconds": total_elapsed,
                        "averageElapsedSeconds": round(total_elapsed / sample_count),
                        "updatedAt": now.isoformat(),
                    }
                )

            self.global_signal_entry_breakeven_pending.remove(candidate)
            if self.checkpoint:
                self.checkpoint()

    def _cancel_global_signal_entry_tracking(
        self,
        instrument: str,
        reason: str,
    ) -> dict[str, object]:
        tracking = self.global_signal_entry_tracking.get(instrument)
        if tracking is None:
            return {}
        if tracking.get("status") != "tracking":
            return tracking
        cancelled = dict(tracking)
        cancelled["status"] = "cancelled"
        cancelled["completedAt"] = datetime.now(UTC).isoformat()
        cancelled["cancelReason"] = reason
        self.global_signal_entry_tracking[instrument] = cancelled
        if self.checkpoint:
            self.checkpoint()
        return cancelled

    async def _protected_order_size(
        self,
        pair: str,
        side: str,
        risk: dict[str, object],
        account: Any,
        price: OandaPrice,
        *,
        entry_price_override: Decimal | None = None,
        include_depth_cap: bool = True,
        exclude_pending_order_id: str | None = None,
    ) -> tuple[Decimal, Decimal | None, int, Decimal, OandaInstrument]:
        instrument_metadata = await self.client.get_instruments((price.instrument,))
        if not instrument_metadata:
            raise AutoExecutionError(f"OANDA instrument metadata is unavailable for {pair}")
        metadata = instrument_metadata[0]
        maximum_order_units = metadata.maximum_order_units
        if maximum_order_units is not None and maximum_order_units <= 0:
            maximum_order_units = None
        maximum_position_size = metadata.maximum_position_size
        if maximum_position_size is not None and maximum_position_size <= 0:
            maximum_position_size = None
        position_side_units = Decimal(0)
        if maximum_position_size is not None:
            positions = await self.client.get_open_positions()
            position = next(
                (
                    item
                    for item in positions
                    if item.instrument.upper() == price.instrument.upper()
                ),
                None,
            )
            if position is not None:
                position_side_units = (
                    position.long_units
                    if side == "long"
                    else abs(position.short_units)
                )
        remaining_position_units = (
            maximum_position_size - position_side_units
            if maximum_position_size is not None
            else None
        )
        entry_price = entry_price_override or _configured_entry_price(
            price,
            side,
            self.entry_price_source,
            self.order_book_level,
            pip_size=metadata.pip_size,
        )
        async def stop_for_entry(entry: Decimal) -> Decimal:
            if risk.get("stopLossSource") == "portfolio-automatic-ema":
                try:
                    candles = await self.client.get_candles(
                        price.instrument,
                        "D",
                        count=31,
                    )
                    band = calculate_daily_ema_band(candles)
                    stop_percent = band.range_percent * Decimal(
                        str(risk["globalStopLossScale"])
                    )
                    return calculate_percent_stop_price(
                        instrument=metadata,
                        side="BUY" if side == "long" else "SELL",
                        entry_price=entry,
                        stop_percent=stop_percent,
                    )
                except (OandaAPIError, OSError, ValueError) as exc:
                    message = f"Daily EMA(5) stop is unavailable for {pair}: {exc}"
                    if risk.get("highRiskFilterEnabled") is True:
                        raise RiskFilterRejected(message) from exc
                    raise AutoExecutionError(message) from exc
            stop_loss = risk.get("stopLoss")
            if risk.get("highRiskFilterEnabled") is True and (
                stop_loss is None or not str(stop_loss).strip()
            ):
                raise RiskFilterRejected(
                    f"Aggregate stop-risk filter requires a protective stop for {pair}."
                )
            result = _protection_price(
                stop_loss,
                str(risk.get("stopLossMode", "price")),
                entry,
                metadata,
                side,
                is_stop=True,
            )
            if result is None:
                raise AutoExecutionError(f"Configure a stop loss for {pair}")
            return result

        depth_units = (
            _depth_available_units(price, side, metadata.trade_units_precision)
            if include_depth_cap
            else None
        )
        stop_price = await stop_for_entry(entry_price)
        emergency_price = emergency_stop_price(
            entry_price,
            stop_price,
            "BUY" if side == "long" else "SELL",
            metadata.display_precision,
        )
        take_profit = _protection_price(
            risk.get("takeProfit"),
            str(risk.get("takeProfitMode", "price")),
            entry_price,
            metadata,
            side,
            is_stop=False,
        )
        risk_fraction = _configured_risk_fraction(self.settings.risk_fraction)
        conversion = await self._quote_to_account_conversion(
            metadata.quote_currency,
            account.currency,
            preferred_instrument=metadata.name,
        )
        risk_units = units_for_fixed_risk(
            account_equity=account.nav,
            risk_fraction=risk_fraction,
            entry_price=entry_price,
            stop_price=emergency_price,
            instrument=metadata,
            quote_to_account_rate=conversion.account_loss,
        )
        gbp_to_account_rate = None
        if str(risk.get("maxExposureMode", "margin_percent")) == "margin_gbp":
            gbp_conversion = await self._quote_to_account_conversion(
                "GBP",
                account.currency,
            )
            gbp_to_account_rate = gbp_conversion.position_value
        unit_limits = [
            risk_units,
            _max_exposure_units(
                risk.get("maxExposure"),
                str(risk.get("maxExposureMode", "margin_percent")),
                entry_price,
                conversion.position_value,
                metadata.trade_units_precision,
                account.nav,
                margin_available=account.margin_available,
                margin_rate=metadata.margin_rate,
                gbp_to_account_rate=gbp_to_account_rate,
            ),
        ]
        if depth_units is not None:
            unit_limits.append(depth_units)
        if maximum_order_units is not None:
            unit_limits.append(maximum_order_units)
        if remaining_position_units is not None:
            unit_limits.append(remaining_position_units)
        units = min(unit_limits)
        units = int(units)
        if units < int(metadata.minimum_trade_size):
            raise AutoExecutionError(
                f"{pair} risk size, available market depth, or OANDA instrument limits "
                "are below the minimum trade size"
            )
        if self.entry_price_source == "order_book":
            depth_levels = price.asks if side == "long" else price.bids
            if depth_levels:
                entry_price = _depth_execution_price(price, side, units)
                stop_price = await stop_for_entry(entry_price)
                emergency_price = emergency_stop_price(
                    entry_price,
                    stop_price,
                    "BUY" if side == "long" else "SELL",
                    metadata.display_precision,
                )
                take_profit = _protection_price(
                    risk.get("takeProfit"),
                    str(risk.get("takeProfitMode", "price")),
                    entry_price,
                    metadata,
                    side,
                    is_stop=False,
                )
                risk_units = units_for_fixed_risk(
                    account_equity=account.nav,
                    risk_fraction=risk_fraction,
                    entry_price=entry_price,
                    stop_price=emergency_price,
                    instrument=metadata,
                    quote_to_account_rate=conversion.account_loss,
                )
                unit_limits = [
                    units,
                    risk_units,
                    depth_units,
                    _max_exposure_units(
                        risk.get("maxExposure"),
                        str(risk.get("maxExposureMode", "margin_percent")),
                        entry_price,
                        conversion.position_value,
                        metadata.trade_units_precision,
                        account.nav,
                        margin_available=account.margin_available,
                        margin_rate=metadata.margin_rate,
                        gbp_to_account_rate=gbp_to_account_rate,
                    ),
                ]
                if maximum_order_units is not None:
                    unit_limits.append(maximum_order_units)
                if remaining_position_units is not None:
                    unit_limits.append(remaining_position_units)
                units = int(min(unit_limits))
        if units < int(metadata.minimum_trade_size):
            raise AutoExecutionError(
                f"{pair} risk size, available market depth, or OANDA instrument limits "
                "are below the minimum trade size"
            )
        if risk.get("highRiskFilterEnabled") is True:
            try:
                assessment = await calculate_live_aggregate_stop_risk(
                    self.client,
                    account_nav=account.nav,
                    account_currency=account.currency,
                    max_risk_percent=Decimal(
                        str(risk.get("maxAggregateStopRiskPercent", "5"))
                    ),
                    candidate=CandidateStopRisk(
                        instrument=price.instrument,
                        side="BUY" if side == "long" else "SELL",
                        units=units,
                        entry_price=entry_price,
                        stop_price=emergency_price,
                        exclude_pending_order_id=exclude_pending_order_id,
                    ),
                )
            except (OandaAPIError, OSError, InvalidOperation, ValueError) as exc:
                raise RiskFilterRejected(
                    f"Aggregate stop risk could not be verified for {pair}: {exc}"
                ) from exc
            if assessment.blocked:
                raise RiskFilterRejected(
                    assessment.reason
                    or f"Aggregate stop risk exceeds the configured NAV limit for {pair}."
                )
        return stop_price, take_profit, units, entry_price, metadata

    async def _close_on_strategy_exit(
        self,
        pair: str,
        timeframe: str,
        candle_time: str,
        candles: pd.DataFrame,
        adapter: FreqtradeStrategyAdapter,
        signal: Signal,
        price: OandaPrice,
        automated_trades: list[dict[str, Any]],
        open_trades: list[dict[str, Any]],
        *,
        ignore_strategy_exits: bool = False,
        instrument: str,
    ) -> dict[str, object] | None:
        if not automated_trades:
            return None
        automated_side = _trade_side(automated_trades[0])
        should_exit = (
            not ignore_strategy_exits
            and adapter.use_exit_signal
            and adapter.exit_signal(
                candles,
                Signal.LONG if automated_side == "long" else Signal.SHORT,
            )
        )
        opposite = (
            adapter.use_exit_signal
            and (
                (signal is Signal.SHORT and automated_side == "long")
                or (signal is Signal.LONG and automated_side == "short")
            )
        )
        roi_exit = (
            _roi_exit_due(automated_trades[0], adapter.minimal_roi, price, automated_side)
            if not should_exit and not opposite and not ignore_strategy_exits
            else False
        )
        if not should_exit and not opposite and not roi_exit:
            return None

        try:
            unrealized_pl = Decimal(
                str(automated_trades[0].get("unrealizedPL", ""))
            )
        except (InvalidOperation, TypeError, ValueError) as exc:
            raise AutoExecutionError(
                f"Open trade profit is invalid while evaluating exits for {pair}"
            ) from exc
        if not unrealized_pl.is_finite():
            raise AutoExecutionError(
                f"Open trade profit is not finite while evaluating exits for {pair}"
            )
        if unrealized_pl < 0:
            self._mark_processed(instrument, candle_time)
            return {
                "pair": pair,
                "timeframe": timeframe,
                "signal": signal.value,
                "candleTime": candle_time,
                "status": "loss_exit_suppressed",
                "reason": (
                    "Strategy, opposite-signal, and ROI exits are suppressed while "
                    "the automated trade is losing; the configured stop policy remains active."
                ),
            }

        closed = await self._close_automated_trades(automated_trades)
        open_trades[:] = [trade for trade in open_trades if trade not in automated_trades]
        if not _filled_close(closed):
            self._mark_processed(instrument, candle_time)
            return {
                "pair": pair,
                "timeframe": timeframe,
                "signal": signal.value,
                "candleTime": candle_time,
                "status": "close_not_filled",
                "reason": "OANDA did not confirm a fill while closing the automated trade",
            }
        same_direction_signal = (signal is Signal.LONG and automated_side == "long") or (
            signal is Signal.SHORT and automated_side == "short"
        )
        if signal in {Signal.LONG, Signal.SHORT} and not same_direction_signal:
            return None
        self._mark_processed(instrument, candle_time)
        if signal not in {Signal.LONG, Signal.SHORT} or same_direction_signal:
            return {
                "pair": pair,
                "timeframe": timeframe,
                "signal": signal.value,
                "candleTime": candle_time,
                "status": "closed",
                "transactionId": closed.get("orderFillTransaction", {}).get("id"),
            }
        return None

    async def _close_automated_trades(
        self,
        trades: list[dict[str, Any]],
    ) -> dict[str, Any]:
        fills: list[dict[str, Any]] = []
        for trade in trades:
            result = await self.client.close_trade(str(trade.get("id", "")))
            fills.append(result)
        return (
            fills[0]
            if len(fills) == 1
            else {
                "orderFillTransaction": (
                    fills[0].get("orderFillTransaction")
                    if fills and all(_filled_close(item) for item in fills)
                    else None
                )
            }
        )

    async def _quote_to_account_conversion(
        self,
        quote_currency: str | None,
        account_currency: str,
        *,
        preferred_instrument: str | None = None,
    ) -> OandaHomeConversion:
        if not quote_currency:
            raise AutoExecutionError("OANDA instrument has no quote currency")
        currency = quote_currency.upper()
        account_home = account_currency.upper()
        cached = self._conversion_cache.get(currency)
        if cached is not None:
            return cached
        if currency == account_home:
            conversion = OandaHomeConversion(
                currency=currency,
                account_gain=Decimal(1),
                account_loss=Decimal(1),
                position_value=Decimal(1),
            )
            self._conversion_cache[currency] = conversion
            return conversion

        instrument_name = preferred_instrument
        if instrument_name is None:
            if self._available_instruments is None:
                try:
                    self._available_instruments = await self.client.get_instruments()
                except OandaAPIError as exc:
                    raise AutoExecutionError(
                        f"Could not discover OANDA instruments for {currency} conversion: {exc}"
                    ) from exc
            candidate = next(
                (
                    item
                    for item in self._available_instruments
                    if item.base_currency == currency or item.quote_currency == currency
                ),
                None,
            )
            if candidate is None:
                raise AutoExecutionError(
                    f"OANDA account has no available instrument containing {currency}; "
                    "cannot obtain its home-currency conversion"
                )
            instrument_name = candidate.name

        try:
            pricing = await self.client.get_pricing(
                (instrument_name,),
                include_home_conversions=True,
            )
        except OandaAPIError as exc:
            raise AutoExecutionError(
                f"OANDA home-currency conversion request failed for {currency} "
                f"using {instrument_name}: {exc}"
            ) from exc
        conversion = pricing.home_conversions.get(currency)
        if conversion is None:
            raise AutoExecutionError(
                f"OANDA returned no home-currency conversion for {currency} "
                f"using {instrument_name}"
            )
        factors = (
            conversion.account_gain,
            conversion.account_loss,
            conversion.position_value,
        )
        if any(not factor.is_finite() or factor <= 0 for factor in factors):
            raise AutoExecutionError(
                f"OANDA returned invalid home-currency conversion factors for {currency}"
            )
        self._conversion_cache[currency] = conversion
        return conversion


def _candle_frame(candles: list[Any]) -> pd.DataFrame:
    completed = [candle for candle in candles if getattr(candle, "complete", False)]
    return pd.DataFrame(
        [
            {
                "date": pd.Timestamp(candle.time).tz_convert("UTC"),
                "open": float(candle.open),
                "high": float(candle.high),
                "low": float(candle.low),
                "close": float(candle.close),
                "volume": int(candle.volume),
            }
            for candle in completed
        ],
        columns=["date", "open", "high", "low", "close", "volume"],
    )


def _is_automated_trade(trade: dict[str, Any]) -> bool:
    extensions = trade.get("tradeClientExtensions") or trade.get("clientExtensions") or {}
    return isinstance(extensions, dict) and extensions.get("tag") == _AUTO_TRADE_TAG


def _trade_side(trade: dict[str, Any]) -> str:
    units = Decimal(str(trade.get("currentUnits") or trade.get("initialUnits") or "0"))
    return "long" if units > 0 else "short"


def _roi_exit_due(
    trade: dict[str, Any],
    minimal_roi: dict[str, float],
    price: OandaPrice,
    side: str,
) -> bool:
    if not minimal_roi:
        return False
    try:
        opened_at = datetime.fromisoformat(str(trade["openTime"]))
        if opened_at.tzinfo is None:
            opened_at = opened_at.replace(tzinfo=UTC)
        observed_at = datetime.fromisoformat(price.time)
        if observed_at.tzinfo is None:
            observed_at = observed_at.replace(tzinfo=UTC)
        entry = Decimal(str(trade["price"]))
        if not entry.is_finite() or entry <= 0:
            raise ValueError
        elapsed_minutes = (observed_at - opened_at).total_seconds() / 60
        if elapsed_minutes < 0:
            raise ValueError
        thresholds = sorted(
            (int(minute), Decimal(str(rate))) for minute, rate in minimal_roi.items()
        )
    except (KeyError, TypeError, ValueError, ArithmeticError) as exc:
        raise AutoExecutionError(
            "Cannot evaluate approved minimal ROI: open trade or ROI schedule is invalid"
        ) from exc
    active_thresholds = [rate for minute, rate in thresholds if minute <= elapsed_minutes]
    if not active_thresholds:
        return False
    current = price.bid if side == "long" else price.ask
    profit_ratio = (current - entry) / entry if side == "long" else (entry - current) / entry
    return profit_ratio >= active_thresholds[-1]


def _filled_close(result: dict[str, Any]) -> bool:
    return bool(result.get("orderFillTransaction"))


def _configured_risk_fraction(value: object) -> Decimal:
    fraction = _positive_decimal(value, "configured risk fraction")
    if fraction >= Decimal(1):
        raise AutoExecutionError("Configured risk fraction must be less than 1")
    return fraction


def _protection_price(
    raw_value: object,
    mode: str,
    entry_price: Decimal,
    instrument: OandaInstrument,
    side: str,
    *,
    is_stop: bool,
) -> Decimal | None:
    if raw_value is None or not str(raw_value).strip():
        if is_stop:
            raise AutoExecutionError(
                "Configure a stop loss for this pair before enabling automatic orders"
            )
        return None
    value = _positive_decimal(raw_value, "stop loss" if is_stop else "take profit")
    if mode == "price":
        price = value
    elif mode == "pips":
        distance = value * instrument.pip_size
        price = entry_price - distance if (side == "long") == is_stop else entry_price + distance
    elif mode == "percent":
        distance = entry_price * value / Decimal(100)
        price = entry_price - distance if (side == "long") == is_stop else entry_price + distance
    else:
        raise AutoExecutionError("Protection mode must be price, pips, or percent")
    if price <= 0:
        raise AutoExecutionError("Calculated protection price must be positive")
    if (side == "long" and is_stop and price >= entry_price) or (
        side == "short" and is_stop and price <= entry_price
    ):
        raise AutoExecutionError("Stop loss is on the wrong side of the entry price")
    if (side == "long" and not is_stop and price <= entry_price) or (
        side == "short" and not is_stop and price >= entry_price
    ):
        raise AutoExecutionError("Take profit is on the wrong side of the entry price")
    price_precision = min(
        instrument.display_precision,
        max(0, -price.as_tuple().exponent),
    )
    price_step = Decimal(1).scaleb(-price_precision)
    rounding = (
        ROUND_UP
        if (side == "long" and is_stop) or (side == "short" and not is_stop)
        else ROUND_DOWN
    )
    price = price.quantize(price_step, rounding=rounding)
    if (side == "long" and is_stop and price >= entry_price) or (
        side == "short" and is_stop and price <= entry_price
    ):
        raise AutoExecutionError("Stop loss is on the wrong side of the entry price")
    if (side == "long" and not is_stop and price <= entry_price) or (
        side == "short" and not is_stop and price >= entry_price
    ):
        raise AutoExecutionError("Take profit is on the wrong side of the entry price")
    return price


def _has_order_depth_capacity(price: OandaPrice, side: str) -> bool:
    levels = price.asks if side == "long" else price.bids
    available = (
        price.units_available.get("default", {}).get(side)
        if price.units_available is not None
        else None
    )
    return bool(levels) or available is not None


def _depth_available_units(
    price: OandaPrice,
    side: str,
    units_precision: int,
) -> int:
    levels = price.asks if side == "long" else price.bids
    side_available = (
        price.units_available.get("default", {}).get(side)
        if price.units_available is not None
        else None
    )
    has_unit_limit = side_available is not None
    if not levels and not has_unit_limit:
        raise AutoExecutionError(
            f"OANDA returned neither {side} quote liquidity nor available-unit limits"
        )
    try:
        visible = sum((liquidity for _, liquidity in levels), Decimal(0))
        available = Decimal(str(side_available)) if side_available is not None else None
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise AutoExecutionError("OANDA returned invalid depth data") from exc
    if available is not None and (not available.is_finite() or available <= 0):
        raise AutoExecutionError(f"OANDA reports no available {side} units")
    if levels and (not visible.is_finite() or visible <= 0):
        raise AutoExecutionError(f"OANDA reports no visible {side} quote liquidity")
    caps = [cap for cap in (available, visible if levels else None) if cap is not None]
    step = Decimal(1).scaleb(-units_precision)
    return int(min(caps).quantize(step, rounding=ROUND_DOWN))


def _configured_entry_price(
    price: OandaPrice,
    side: str,
    source: str,
    order_book_level: int,
    *,
    pip_size: Decimal,
) -> Decimal:
    if source == "market":
        return price.price_for_side(side)
    if source == "order_book":
        return price.price_for_side(side)
    if source != "order_book_level":
        raise AutoExecutionError(f"Unsupported account-wide entry price source: {source}")
    if (
        isinstance(order_book_level, bool)
        or not isinstance(order_book_level, int)
        or not 1 <= order_book_level <= 10
    ):
        raise AutoExecutionError("Order-book row must be between 1 and 10")
    levels = price.bids if side == "long" else price.asks
    if order_book_level > len(levels):
        raise AutoExecutionError(f"Selected order-book row {order_book_level} is unavailable")
    selected_price = levels[order_book_level - 1][0]
    if not selected_price.is_finite() or selected_price <= 0:
        raise AutoExecutionError("OANDA returned an invalid configured order-book price")
    return selected_price


def _order_book_limit_price(
    price: OandaPrice,
    side: str,
    order_book_level: int,
    pip_size: Decimal,
) -> tuple[Decimal, bool]:
    levels = price.bids if side == "long" else price.asks
    if levels:
        return (
            _configured_entry_price(
                price,
                side,
                "order_book_level",
                order_book_level,
                pip_size=pip_size,
            ),
            False,
        )
    if (
        not pip_size.is_finite()
        or pip_size <= 0
        or not price.bid.is_finite()
        or not price.ask.is_finite()
        or price.bid <= 0
        or price.ask < price.bid
    ):
        raise AutoExecutionError(
            "Cannot place a fallback limit without a valid OANDA quote and pip size"
        )
    fallback_price = (
        price.ask - pip_size if side == "long" else price.bid + pip_size
    )
    if not fallback_price.is_finite() or fallback_price <= 0:
        raise AutoExecutionError("OANDA fallback limit price is invalid")
    _LOGGER.warning(
        "OANDA order-book depth is unavailable for %s; using a one-pip-better %s limit price %s",
        price.instrument,
        side,
        fallback_price,
    )
    return fallback_price, True


def _format_order_price(price: Decimal, instrument: OandaInstrument) -> str:
    return format(
        price.quantize(Decimal(1).scaleb(-instrument.display_precision)),
        f".{instrument.display_precision}f",
    )


def _depth_execution_price(price: OandaPrice, side: str, units: int) -> Decimal:
    levels = price.asks if side == "long" else price.bids
    if not levels:
        return price.price_for_side(side)
    ordered_levels = sorted(levels, key=lambda level: level[0], reverse=side == "short")
    remaining = Decimal(units)
    notional = Decimal(0)
    for level_price, liquidity in ordered_levels:
        if (
            not level_price.is_finite()
            or level_price <= 0
            or not liquidity.is_finite()
            or liquidity <= 0
        ):
            raise AutoExecutionError("OANDA returned invalid order-book levels")
        filled_at_level = min(remaining, liquidity)
        notional += level_price * filled_at_level
        remaining -= filled_at_level
        if remaining <= 0:
            break
    if remaining > 0:
        raise AutoExecutionError("OANDA order-book depth is below the calculated order size")
    return notional / Decimal(units)


def _reported_units(units: Decimal) -> int | str:
    if units == units.to_integral_value():
        return int(units)
    return format(units, "f")


def _max_exposure_units(
    raw_value: object,
    mode: str,
    entry_price: Decimal,
    quote_to_account_rate: Decimal,
    units_precision: int,
    account_equity: Decimal,
    *,
    margin_available: Decimal,
    margin_rate: Decimal | None,
    gbp_to_account_rate: Decimal | None,
) -> int:
    exposure = _positive_decimal(raw_value, "maximum exposure")
    if mode == "units":
        maximum_units = exposure
    elif mode in {"margin_gbp", "margin_percent"}:
        if margin_rate is None or not margin_rate.is_finite() or margin_rate <= 0:
            raise AutoExecutionError("OANDA did not report a valid margin rate for this instrument")
        if mode == "margin_gbp":
            if (
                gbp_to_account_rate is None
                or not gbp_to_account_rate.is_finite()
                or gbp_to_account_rate <= 0
            ):
                raise AutoExecutionError("Cannot convert the GBP margin limit to account currency")
            margin_cap = exposure * gbp_to_account_rate
        else:
            if exposure > 100:
                raise AutoExecutionError("Maximum margin percent cannot exceed 100%")
            if not margin_available.is_finite() or margin_available <= 0:
                raise AutoExecutionError("OANDA account has no available margin")
            margin_cap = margin_available * exposure / Decimal(100)
        maximum_units = margin_cap / (
            entry_price * quote_to_account_rate * margin_rate
        )
    elif mode in {"absolute", "percent"}:
        # Preserve existing saved notional limits until an operator selects a live margin mode.
        maximum_notional = (
            exposure
            if mode == "absolute"
            else account_equity * exposure / Decimal(100)
        )
        maximum_units = maximum_notional / (entry_price * quote_to_account_rate)
    else:
        raise AutoExecutionError("Maximum exposure mode is unsupported")
    step = Decimal(1).scaleb(-units_precision)
    return int(
        maximum_units.quantize(step, rounding=ROUND_DOWN)
    )


def _positive_decimal(value: object, name: str) -> Decimal:
    try:
        parsed = Decimal(str(value).replace("$", "").replace(",", "").replace("%", "").strip())
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise AutoExecutionError(f"{name} must be a positive number") from exc
    if not parsed.is_finite() or parsed <= 0:
        raise AutoExecutionError(f"{name} must be a positive number")
    return parsed


def _client_order_id(instrument: str, candle_time: str, side: str) -> str:
    timestamp = pd.Timestamp(candle_time).tz_convert(UTC).strftime("%Y%m%dT%H%M%SZ")
    suffix = "L" if side == "long" else "S"
    return f"auto-{instrument.replace('_', '')}-{timestamp}-{suffix}"
