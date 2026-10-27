"""Bounded parameter optimization for native forex strategies."""

from __future__ import annotations

import math
import random
from collections import defaultdict
from collections.abc import Callable
from concurrent.futures import FIRST_COMPLETED, Future, ProcessPoolExecutor, wait
from copy import deepcopy
from dataclasses import dataclass
from decimal import ROUND_UP, Decimal

import pandas as pd
from joblib import cpu_count

from freqtrade.forex.backtest import BacktestResult, ForexBacktester
from freqtrade.forex.conditions import (
    EMA_TREND_TIMEPERIODS,
    normalize_ema_trend_condition,
)
from freqtrade.forex.models import OandaInstrument
from freqtrade.forex.strategy_execution import (
    FreqtradeStrategyAdapter,
    load_strategy,
    strategy_required_informative_timeframes,
)
from freqtrade.strategy.parameters import BaseParameter
from freqtrade.timeframe import timeframe_to_minutes


# Mirrors freqtrade's --hyperopt-loss / --hyperoptloss NAME options; every
# value below is computed from the actual validation BacktestResult, not a
# placeholder.
HYPEROPT_LOSS_FUNCTIONS: tuple[str, ...] = (
    "ShortTradeDurHyperOptLoss",
    "OnlyProfitHyperOptLoss",
    "SharpeHyperOptLoss",
    "SharpeHyperOptLossDaily",
    "SortinoHyperOptLoss",
    "SortinoHyperOptLossDaily",
    "CalmarHyperOptLoss",
    "MaxDrawDownHyperOptLoss",
    "MaxDrawDownRelativeHyperOptLoss",
    "MaxDrawDownPerPairHyperOptLoss",
    "ProfitDrawDownHyperOptLoss",
    "MultiMetricHyperOptLoss",
    "ForexWinRateProfitHyperOptLoss",
)
DEFAULT_HYPEROPT_LOSS = "ForexWinRateProfitHyperOptLoss"
_REFERENCE_ROI_VOLATILITY_PER_5M = 0.0002
_MIN_ROI_PROFIT_RATE = 0.00001
_MAX_ROI_PROFIT_INCREMENT = 0.05


@dataclass(frozen=True)
class _HyperoptWorkerContext:
    parameters: dict[str, BaseParameter]
    strategy_class: str
    timeframe: str
    pair: str
    informative_candles: dict[str, pd.DataFrame]
    ema_trend_condition: dict[str, object]
    instrument: OandaInstrument
    starting_balance: Decimal
    risk_fraction: Decimal
    optimize_stop_distance: bool
    optimize_roi: bool
    analyze_per_epoch: bool
    use_exit_signal: bool
    stop_loss_mode: str
    stop_loss_value: Decimal
    trailing_stop_loss: bool
    spread: Decimal
    slippage: Decimal
    financing_rate_per_day: Decimal
    commission_rate: Decimal
    position_size_mode: str
    position_size: Decimal
    quote_to_account_rate: Decimal
    train: pd.DataFrame
    validation: pd.DataFrame
    candles: pd.DataFrame
    roi_volatility_per_5m: float
    hyperopt_loss: str


_HYPEROPT_WORKER_CONTEXT: _HyperoptWorkerContext | None = None
_HyperoptTask = tuple[
    int,
    dict[str, object],
    dict[str, int | float],
    dict[str, float],
    Decimal,
    int,
]


def hyperopt_worker_limit() -> int:
    """Leave one available CPU for the trading/API process when possible."""
    return max(1, cpu_count() - 1)


def hyperopt_max_workers() -> int:
    """Return the full number of CPUs available for manual Hyperopt runs."""
    return max(1, cpu_count())


def _initialize_hyperopt_worker(context: _HyperoptWorkerContext) -> None:
    global _HYPEROPT_WORKER_CONTEXT
    _HYPEROPT_WORKER_CONTEXT = context


def _evaluate_hyperopt_candidate(
    task: _HyperoptTask,
    context: _HyperoptWorkerContext | None = None,
) -> tuple[int, dict[str, object]]:
    if context is None:
        context = _HYPEROPT_WORKER_CONTEXT
    if context is None:
        raise RuntimeError("Hyperopt worker context was not initialized")
    (
        attempt,
        values,
        roi_parameters,
        minimal_roi,
        candidate_stop_pips,
        candidate_ema_timeperiod,
    ) = task
    evaluate = _create_candidate_evaluator(
        candidate_values=values,
        candidate_minimal_roi=minimal_roi,
        parameters=context.parameters,
        strategy_class=context.strategy_class,
        timeframe=context.timeframe,
        pair=context.pair,
        informative_candles=context.informative_candles,
        ema_trend_condition={
            **context.ema_trend_condition,
            "timeperiod": candidate_ema_timeperiod,
        },
        instrument=context.instrument,
        starting_balance=context.starting_balance,
        risk_fraction=context.risk_fraction,
        stop_pips=candidate_stop_pips,
        stop_loss_mode="pips" if context.optimize_stop_distance else context.stop_loss_mode,
        stop_loss_value=(
            candidate_stop_pips if context.optimize_stop_distance else context.stop_loss_value
        ),
        trailing_stop_loss=context.trailing_stop_loss,
        optimize_roi=context.optimize_roi,
        analyze_per_epoch=context.analyze_per_epoch,
        use_exit_signal=context.use_exit_signal,
        spread=context.spread,
        slippage=context.slippage,
        financing_rate_per_day=context.financing_rate_per_day,
        commission_rate=context.commission_rate,
        position_size_mode=context.position_size_mode,
        position_size=context.position_size,
        quote_to_account_rate=context.quote_to_account_rate,
    )
    train_result = evaluate(context.train)
    validation_result = evaluate(
        context.validation,
        indicator_context=context.candles,
    )
    objective = compute_hyperopt_objective(validation_result, context.hyperopt_loss)
    if not validation_result.trades:
        objective = Decimal("-Infinity")
    return attempt, {
        "parameters": values,
        "trailingStopLoss": context.trailing_stop_loss,
        "optimizeRoi": context.optimize_roi,
        "useExitSignal": context.use_exit_signal,
        "emaTrendCondition": {
            **context.ema_trend_condition,
            "timeperiod": candidate_ema_timeperiod,
        },
        "stopLoss": {
            "mode": "pips" if context.optimize_stop_distance else context.stop_loss_mode,
            "value": str(
                candidate_stop_pips if context.optimize_stop_distance else context.stop_loss_value
            ),
            "optimized": context.optimize_stop_distance,
        },
        "minimal_roi": minimal_roi,
        "roi_parameters": roi_parameters,
        "roi_volatility_per_5m": context.roi_volatility_per_5m,
        "roi_volatility_regime": _roi_regime(context.roi_volatility_per_5m),
        "objective": format(objective, ".2f"),
        "trainNetPl": format(train_result.net_pl, ".2f"),
        "validationNetPl": format(validation_result.net_pl, ".2f"),
        "validationDrawdown": format(validation_result.max_drawdown, ".2f"),
        "validationTrades": len(validation_result.trades),
        "validationWinRate": format(validation_result.win_rate * Decimal("100"), ".2f"),
        "validationProfitPercent": format(
            validation_result.net_pl / context.starting_balance * Decimal("100"), ".2f"
        ),
        "coverage": 2,
        "trainTrades": len(train_result.trades),
    }


def _evaluate_hyperopt_batch(
    executor: ProcessPoolExecutor,
    tasks: list[_HyperoptTask],
    *,
    workers: int,
    record_result: Callable[[int, dict[str, object]], None],
    should_stop: Callable[[], bool] | None,
) -> bool:
    pending: set[Future[tuple[int, dict[str, object]]]] = set()
    task_iterator = iter(tasks)

    def submit_next() -> bool:
        try:
            task = next(task_iterator)
        except StopIteration:
            return False
        pending.add(executor.submit(_evaluate_hyperopt_candidate, task))
        return True

    for _ in range(workers):
        if not submit_next():
            break
    while pending:
        completed_futures, pending = wait(
            pending,
            timeout=0.25,
            return_when=FIRST_COMPLETED,
        )
        for future in completed_futures:
            attempt, row = future.result()
            record_result(attempt, row)
        if should_stop is not None and should_stop():
            for future in pending:
                future.cancel()
            terminate_workers = getattr(executor, "terminate_workers", None)
            if callable(terminate_workers):
                terminate_workers()
            return True
        for _ in completed_futures:
            if not submit_next():
                break
    return False


def _evaluate_hyperopt_tasks(
    tasks: list[_HyperoptTask],
    context: _HyperoptWorkerContext,
    *,
    workers: int,
    total_attempts: int,
    on_attempt: Callable[[int, int], None] | None,
    on_candidate: Callable[[int, int, dict[str, object]], None] | None,
    should_stop: Callable[[], bool] | None,
) -> list[dict[str, object]]:
    indexed_rows: list[tuple[int, dict[str, object]]] = []

    def record_result(attempt: int, row: dict[str, object]) -> None:
        indexed_rows.append((attempt, row))
        completed = len(indexed_rows)
        if on_candidate is not None:
            on_candidate(completed, total_attempts, row)
        if on_attempt is not None:
            on_attempt(completed, total_attempts)

    if workers == 1 and should_stop is None:
        for task in tasks:
            attempt, row = _evaluate_hyperopt_candidate(task, context)
            record_result(attempt, row)
    else:
        with ProcessPoolExecutor(
            max_workers=workers,
            initializer=_initialize_hyperopt_worker,
            initargs=(context,),
        ) as executor:
            _evaluate_hyperopt_batch(
                executor,
                tasks,
                workers=workers,
                record_result=record_result,
                should_stop=should_stop,
            )
    indexed_rows.sort(key=lambda item: item[0])
    return [row for _, row in indexed_rows]


def _estimate_roi_volatility_per_5m(candles: pd.DataFrame, timeframe: str) -> float:
    """Estimate typical true-range volatility and normalize it to a five-minute bar."""
    required = {"high", "low", "close"}
    if not required.issubset(candles.columns) or candles.empty:
        return _REFERENCE_ROI_VOLATILITY_PER_5M
    high = pd.to_numeric(candles["high"], errors="coerce")
    low = pd.to_numeric(candles["low"], errors="coerce")
    close = pd.to_numeric(candles["close"], errors="coerce")
    previous_close = close.shift(1)
    true_range = pd.concat(
        (
            high - low,
            (high - previous_close).abs(),
            (low - previous_close).abs(),
        ),
        axis=1,
    ).max(axis=1)
    volatility = (
        (true_range / close.where(close > 0))
        .replace([float("inf"), float("-inf")], float("nan"))
        .dropna()
    )
    if volatility.empty:
        return _REFERENCE_ROI_VOLATILITY_PER_5M

    timeframe_minutes = timeframe_to_minutes(timeframe)
    volatility_per_5m = float(volatility.median()) / math.sqrt(max(timeframe_minutes, 1) / 5)
    return min(max(volatility_per_5m, 0.00001), 0.002)


def _roi_regime(volatility_per_5m: float) -> str:
    relative_volatility = volatility_per_5m / _REFERENCE_ROI_VOLATILITY_PER_5M
    if relative_volatility < 0.75:
        return "low"
    if relative_volatility > 1.5:
        return "high"
    return "medium"


def _validate_hyperopt_boolean_options(
    *,
    optimize_roi: bool,
    analyze_per_epoch: bool,
    use_exit_signal: bool,
    optimize_ema_trend_timeperiod: bool,
) -> None:
    if not all(
        isinstance(value, bool)
        for value in (
            optimize_roi,
            analyze_per_epoch,
            use_exit_signal,
            optimize_ema_trend_timeperiod,
        )
    ):
        raise ValueError(
            "optimize_roi, analyze_per_epoch, use_exit_signal, and "
            "optimize_ema_trend_timeperiod must be booleans"
        )


def _roi_profit_bounds(duration_minutes: int, volatility_per_5m: float) -> tuple[float, float]:
    expected_move = volatility_per_5m * math.sqrt(max(duration_minutes, 5) / 5)
    lower = max(_MIN_ROI_PROFIT_RATE, expected_move * 0.5)
    upper = max(lower, min(_MAX_ROI_PROFIT_INCREMENT, expected_move * 2.5))
    return lower, upper


def _roi_space(
    timeframe: str,
    volatility_per_5m: float = _REFERENCE_ROI_VOLATILITY_PER_5M,
) -> dict[str, tuple[int, int] | tuple[float, float]]:
    timeframe_minutes = timeframe_to_minutes(timeframe)
    relative_volatility = volatility_per_5m / _REFERENCE_ROI_VOLATILITY_PER_5M
    time_volatility_scale = min(max(math.sqrt(1 / relative_volatility), 0.5), 2.0)
    time_scale = (timeframe_minutes / 5) * time_volatility_scale
    time_bounds = {
        "roi_t1": (int(10 * time_scale), int(120 * time_scale)),
        "roi_t2": (int(10 * time_scale), int(60 * time_scale)),
        "roi_t3": (int(10 * time_scale), int(40 * time_scale)),
    }
    bounds: dict[str, tuple[int, int] | tuple[float, float]] = dict(time_bounds)
    for profit_name, time_name in (
        ("roi_p1", "roi_t1"),
        ("roi_p2", "roi_t2"),
        ("roi_p3", "roi_t3"),
    ):
        low_time, high_time = time_bounds[time_name]
        bounds[profit_name] = _roi_profit_bounds(
            max((low_time + high_time) // 2, timeframe_minutes),
            volatility_per_5m,
        )
    return bounds


def _sample_roi_parameters(
    rng: random.Random,
    timeframe: str,
    volatility_per_5m: float = _REFERENCE_ROI_VOLATILITY_PER_5M,
) -> dict[str, int | float]:
    space = _roi_space(timeframe, volatility_per_5m)
    sampled: dict[str, int | float] = {}
    for name in ("roi_t1", "roi_t2", "roi_t3"):
        bounds = space[name]
        low, high = bounds
        sampled[name] = rng.randint(int(low), int(high))
    for profit_name, time_name in (
        ("roi_p1", "roi_t1"),
        ("roi_p2", "roi_t2"),
        ("roi_p3", "roi_t3"),
    ):
        low, high = _roi_profit_bounds(int(sampled[time_name]), volatility_per_5m)
        sampled[profit_name] = round(rng.uniform(low, high), 6)
    return sampled


def _sample_stop_distance_pips(
    candles: pd.DataFrame,
    instrument: OandaInstrument,
    rng: random.Random,
    *,
    spread: Decimal = Decimal(0),
    slippage: Decimal = Decimal(0),
) -> Decimal:
    required = {"high", "low", "close"}
    if not required.issubset(candles.columns) or candles.empty:
        raise ValueError("automatic stop distance requires high, low, and close candles")
    high = pd.to_numeric(candles["high"], errors="coerce")
    low = pd.to_numeric(candles["low"], errors="coerce")
    close = pd.to_numeric(candles["close"], errors="coerce")
    previous_close = close.shift(1)
    true_range = pd.concat(
        (
            high - low,
            (high - previous_close).abs(),
            (low - previous_close).abs(),
        ),
        axis=1,
    ).max(axis=1)
    median_range = true_range.replace([float("inf"), float("-inf")], float("nan")).dropna().median()
    if pd.isna(median_range) or median_range <= 0:
        raise ValueError("automatic stop distance could not be derived from candle volatility")
    median_pips = Decimal(str(median_range)) / instrument.pip_size
    if (
        not spread.is_finite()
        or spread < 0
        or not slippage.is_finite()
        or slippage < 0
    ):
        raise ValueError("automatic stop-distance costs must be finite and non-negative")
    market_cost_clearance = (
        (spread + slippage * Decimal(2)) / instrument.pip_size + Decimal(1)
    )
    lower = max(Decimal(1), market_cost_clearance, median_pips * Decimal("0.5"))
    upper = max(lower, median_pips * Decimal(3))
    sampled = rng.uniform(float(lower), float(upper))
    return Decimal(str(sampled)).quantize(Decimal("0.01"), rounding=ROUND_UP)


def _generate_roi_table(parameters: dict[str, int | float]) -> dict[str, float]:
    roi_p1 = float(parameters["roi_p1"])
    roi_p2 = float(parameters["roi_p2"])
    roi_p3 = float(parameters["roi_p3"])
    roi_t1 = int(parameters["roi_t1"])
    roi_t2 = int(parameters["roi_t2"])
    roi_t3 = int(parameters["roi_t3"])
    return {
        "0": round(roi_p1 + roi_p2 + roi_p3, 6),
        str(roi_t3): round(roi_p1 + roi_p2, 6),
        str(roi_t3 + roi_t2): round(roi_p1, 6),
        str(roi_t3 + roi_t2 + roi_t1): 0.0,
    }


def _average_trade_duration_minutes(result: BacktestResult) -> Decimal:
    total_seconds = Decimal(0)
    counted = 0
    for trade in result.trades:
        try:
            delta = trade.exit_time - trade.entry_time
            total_seconds += Decimal(str(delta.total_seconds()))
            counted += 1
        except (TypeError, AttributeError):
            continue
    if counted == 0:
        return Decimal(0)
    return (total_seconds / Decimal(counted)) / Decimal(60)


def _daily_returns(result: BacktestResult) -> list[Decimal]:
    buckets: dict[object, Decimal] = defaultdict(lambda: Decimal(0))
    for trade in result.trades:
        try:
            day = pd.Timestamp(trade.exit_time).date()
        except (TypeError, ValueError):
            day = None
        buckets[day] += trade.net_pl
    return list(buckets.values())


def _sharpe_like(returns: list[Decimal], *, downside_only: bool) -> Decimal:
    if len(returns) < 2:
        return Decimal(0)
    values = [float(value) for value in returns]
    mean = sum(values) / len(values)
    if downside_only:
        spread = (sum(min(0.0, value) ** 2 for value in values) / len(values)) ** 0.5
    else:
        variance = sum((value - mean) ** 2 for value in values) / (len(values) - 1)
        spread = variance**0.5
    if spread == 0:
        return Decimal(0)
    return Decimal(str((mean / spread) * (len(values) ** 0.5)))


def compute_hyperopt_objective(result: BacktestResult, loss_name: str) -> Decimal:
    """Objective is always higher-is-better, computed from the real BacktestResult."""
    if loss_name not in HYPEROPT_LOSS_FUNCTIONS:
        raise ValueError(f"Unsupported hyperopt loss function: {loss_name!r}")
    net_pl = result.net_pl
    drawdown = result.max_drawdown
    drawdown_rate = result.max_drawdown_rate
    if loss_name == "OnlyProfitHyperOptLoss":
        return net_pl
    if loss_name == "ShortTradeDurHyperOptLoss":
        return net_pl - (_average_trade_duration_minutes(result) / Decimal(60))
    if loss_name == "SharpeHyperOptLoss":
        return _sharpe_like([trade.net_pl for trade in result.trades], downside_only=False)
    if loss_name == "SharpeHyperOptLossDaily":
        return _sharpe_like(_daily_returns(result), downside_only=False)
    if loss_name == "SortinoHyperOptLoss":
        return _sharpe_like([trade.net_pl for trade in result.trades], downside_only=True)
    if loss_name == "SortinoHyperOptLossDaily":
        return _sharpe_like(_daily_returns(result), downside_only=True)
    if loss_name == "CalmarHyperOptLoss":
        return net_pl / drawdown if drawdown > 0 else net_pl
    if loss_name == "MaxDrawDownHyperOptLoss":
        return -drawdown
    if loss_name in ("MaxDrawDownRelativeHyperOptLoss", "MaxDrawDownPerPairHyperOptLoss"):
        return -drawdown_rate
    if loss_name == "MultiMetricHyperOptLoss":
        return net_pl - drawdown + (result.win_rate * Decimal(100))
    if loss_name == "ForexWinRateProfitHyperOptLoss":
        if not result.trades:
            return Decimal("-Infinity")
        if result.starting_balance <= 0:
            raise ValueError("starting balance must be positive for Forex Hyperopt scoring")
        profit_percent = net_pl / result.starting_balance * Decimal(100)
        drawdown_percent = drawdown_rate * Decimal(100)
        trade_count_penalty = Decimal(max(0, 10 - len(result.trades))) / Decimal(2)
        return (
            result.win_rate * Decimal(100) * Decimal("0.6")
            + profit_percent * Decimal(8)
            - drawdown_percent * Decimal("1.5")
            - trade_count_penalty
        )
    return net_pl - drawdown - result.total_costs  # ProfitDrawDownHyperOptLoss


def _sample_parameter_value(
    parameter: BaseParameter,
    rng: random.Random,
    bounds: tuple[int | float, int | float] | None = None,
) -> object:
    if hasattr(parameter, "low") and hasattr(parameter, "high"):
        low, high = bounds if bounds is not None else (parameter.low, parameter.high)
        if low > high:
            raise ValueError(f"Invalid Hyperopt bounds: {low} > {high}")
        if isinstance(low, int) and isinstance(high, int):
            return rng.randint(low, high)
        decimals = int(getattr(parameter, "decimals", 6))
        return round(rng.uniform(float(low), float(high)), decimals)
    if bounds is not None:
        raise ValueError("Custom Hyperopt bounds are only supported for numeric parameters")
    categories = getattr(parameter, "opt_range", None)
    if categories:
        return rng.choice(list(categories))
    raise ValueError(f"Unsupported optimization range for parameter {parameter.name}")


_ORDERED_PARAMETER_PAIRS = (
    ("ema_fast_period", "ema_slow_period"),
    ("adx_fast_ema_length", "adx_slow_ema_length"),
    ("rsi_entry_low", "rsi_entry_high"),
    ("rsi_low", "rsi_high"),
)


def _sample_strategy_parameters(
    parameters: dict[str, BaseParameter],
    rng: random.Random,
    search_bounds: dict[str, tuple[int | float, int | float]] | None = None,
) -> dict[str, object]:
    search_bounds = search_bounds or {}
    sampled: dict[str, object] = {}
    paired_names: set[str] = set()
    for lower_name, upper_name in _ORDERED_PARAMETER_PAIRS:
        lower_parameter = parameters.get(lower_name)
        upper_parameter = parameters.get(upper_name)
        if lower_parameter is None or upper_parameter is None:
            continue
        if not all(
            hasattr(parameter, "low") and hasattr(parameter, "high")
            for parameter in (lower_parameter, upper_parameter)
        ):
            raise ValueError(
                f"Ordered Hyperopt parameters must be numeric: {lower_name}, {upper_name}"
            )
        lower_bounds = search_bounds.get(
            lower_name,
            (lower_parameter.low, lower_parameter.high),
        )
        upper_bounds = search_bounds.get(
            upper_name,
            (upper_parameter.low, upper_parameter.high),
        )
        if not all(isinstance(value, int) for value in (*lower_bounds, *upper_bounds)):
            raise ValueError(f"Ordered Hyperopt bounds must be integers: {lower_name}, {upper_name}")
        lower_limit, lower_high = lower_bounds
        upper_low, upper_high = upper_bounds
        lower_maximum = min(lower_high, upper_high - 1)
        if lower_limit > lower_maximum:
            raise ValueError(f"Hyperopt parameter ranges cannot satisfy {lower_name} < {upper_name}")
        lower_value = rng.randint(lower_limit, lower_maximum)
        upper_limit = max(upper_low, lower_value + 1)
        upper_value = rng.randint(upper_limit, upper_high)
        sampled[lower_name] = lower_value
        sampled[upper_name] = upper_value
        paired_names.update((lower_name, upper_name))
    sampled.update(
        {
            name: _sample_parameter_value(parameter, rng, search_bounds.get(name))
            for name, parameter in parameters.items()
            if name not in paired_names
        }
    )
    return sampled


def _create_candidate_evaluator(
    *,
    candidate_values: dict[str, object],
    candidate_minimal_roi: dict[str, float] | None,
    parameters: dict[str, BaseParameter],
    strategy_class: str,
    timeframe: str,
    pair: str,
    informative_candles: dict[str, pd.DataFrame],
    ema_trend_condition: dict[str, object],
    instrument: OandaInstrument,
    starting_balance: Decimal,
    risk_fraction: Decimal,
    stop_pips: Decimal,
    stop_loss_mode: str,
    stop_loss_value: Decimal,
    trailing_stop_loss: bool,
    optimize_roi: bool,
    analyze_per_epoch: bool,
    use_exit_signal: bool,
    spread: Decimal,
    slippage: Decimal,
    financing_rate_per_day: Decimal,
    commission_rate: Decimal,
    position_size_mode: str,
    position_size: Decimal,
    quote_to_account_rate: Decimal,
) -> Callable[..., BacktestResult]:
    def evaluate(
        data: pd.DataFrame,
        *,
        indicator_context: pd.DataFrame | None = None,
    ) -> BacktestResult:
        candidate_strategy = load_strategy(
            strategy_class,
            timeframe,
            pair,
            use_roi=optimize_roi,
            use_exit_signal=use_exit_signal,
        )
        for name, value in candidate_values.items():
            parameter = deepcopy(parameters[name])
            parameter.value = value
            setattr(candidate_strategy, name, parameter)
        if candidate_minimal_roi is not None:
            candidate_strategy.minimal_roi = candidate_minimal_roi
        if analyze_per_epoch:
            candidate_strategy.precompute_backtest_indicators = True
        if data.empty:
            return BacktestResult(starting_balance, starting_balance, ())
        adapter = FreqtradeStrategyAdapter(
            candidate_strategy,
            pair,
            informative_candles,
            ema_trend_condition=ema_trend_condition,
        )
        context = indicator_context if indicator_context is not None else data
        if "date" not in context.columns:
            raise ValueError("indicator context candles must include a date column")
        context = context.loc[context["date"] <= data["date"].iloc[-1]]
        if context.empty or context["date"].iloc[-1] < data["date"].iloc[-1]:
            raise ValueError("indicator context must cover all evaluated candles")
        adapter.prepare_backtest(context)
        return ForexBacktester(
            adapter,
            instrument,
            starting_balance=starting_balance,
            risk_fraction=risk_fraction,
            stop_pips=stop_pips,
            stop_loss_mode=stop_loss_mode,
            stop_loss_value=stop_loss_value,
            trailing_stop_loss=trailing_stop_loss,
            spread=spread,
            slippage=slippage,
            financing_rate_per_day=financing_rate_per_day,
            commission_rate=commission_rate,
            position_size_mode=position_size_mode,
            position_size=position_size,
            quote_to_account_rate=quote_to_account_rate,
        ).run(data, detail_candles=data)

    return evaluate


def run_strategy_hyperopt(
    candles: pd.DataFrame,
    informative_candles: dict[str, pd.DataFrame],
    instrument: OandaInstrument,
    *,
    pair: str,
    strategy_class: str,
    timeframe: str,
    starting_balance: Decimal,
    risk_fraction: Decimal,
    spread: Decimal,
    stop_pips: Decimal = Decimal("0.5"),
    stop_loss_mode: str = "pips",
    stop_loss_value: Decimal = Decimal("0.5"),
    optimize_stop_distance: bool = False,
    optimize_roi: bool = True,
    analyze_per_epoch: bool = False,
    use_exit_signal: bool = True,
    optimize_ema_trend_timeperiod: bool = False,
    trailing_stop_loss: bool = False,
    slippage: Decimal = Decimal(0),
    financing_rate_per_day: Decimal = Decimal(0),
    commission_rate: Decimal = Decimal(0),
    position_size_mode: str = "risk",
    position_size: Decimal = Decimal("1000"),
    quote_to_account_rate: Decimal = Decimal(1),
    max_attempts: int,
    hyperopt_loss: str,
    on_attempt: Callable[[int, int], None] | None = None,
    on_candidate: Callable[[int, int, dict[str, object]], None] | None = None,
    indicator_context: pd.DataFrame | None = None,
    should_stop: Callable[[], bool] | None = None,
    workers: int = 1,
    ema_trend_condition: dict[str, object] | None = None,
) -> list[dict[str, object]]:
    """Optimize strategy parameters and selected ROI/exit behavior on held-out candles."""
    if len(candles) < 40:
        raise ValueError("strategy hyperopt requires at least 40 candles")
    available_workers = hyperopt_max_workers()
    if (
        isinstance(workers, bool)
        or not isinstance(workers, int)
        or not 1 <= workers <= available_workers
    ):
        raise ValueError(
            f"workers must be an integer between 1 and the {available_workers} available CPUs"
        )
    _validate_hyperopt_boolean_options(
        optimize_roi=optimize_roi,
        analyze_per_epoch=analyze_per_epoch,
        use_exit_signal=use_exit_signal,
        optimize_ema_trend_timeperiod=optimize_ema_trend_timeperiod,
    )
    condition_settings = (
        normalize_ema_trend_condition(ema_trend_condition)
        if ema_trend_condition is not None
        else {"enabled": False, "timeframe": "1h", "timeperiod": 7}
    )
    optimize_ema_trend_timeperiod = (
        optimize_ema_trend_timeperiod and condition_settings["enabled"] is True
    )
    strategy = load_strategy(strategy_class, timeframe, pair)
    class_attributes: dict[str, object] = {}
    for strategy_type in reversed(type(strategy).__mro__):
        class_attributes.update(vars(strategy_type))
    parameters = {
        name: value
        for name, value in class_attributes.items()
        if isinstance(value, BaseParameter) and value.optimize
    }
    search_bounds = getattr(strategy, "hyperopt_search_bounds", {})
    if not isinstance(search_bounds, dict):
        raise ValueError("strategy hyperopt_search_bounds must be a mapping")
    unknown_search_bounds = set(search_bounds) - set(parameters)
    if unknown_search_bounds:
        raise ValueError(
            "Hyperopt bounds reference parameters that are not optimized: "
            + ", ".join(sorted(unknown_search_bounds))
        )
    original_minimal_roi = getattr(strategy, "minimal_roi", {})
    if not isinstance(original_minimal_roi, dict):
        raise ValueError("strategy minimal_roi must be a mapping of minutes to returns")
    informative_timeframes = strategy_required_informative_timeframes(
        strategy, pair, condition_settings
    )
    missing_timeframes = set(informative_timeframes) - set(informative_candles)
    if missing_timeframes:
        raise ValueError(
            f"Missing informative candles for: {', '.join(sorted(missing_timeframes))}"
        )
    split_index = max(20, min(len(candles) - 20, len(candles) // 2))
    roi_volatility_per_5m = _estimate_roi_volatility_per_5m(candles.iloc[:split_index], timeframe)
    train = candles.iloc[:split_index]
    validation = candles.iloc[split_index:]
    rng = random.Random()  # noqa: S311
    ema_timeperiods = list(EMA_TREND_TIMEPERIODS) if optimize_ema_trend_timeperiod else []
    if ema_timeperiods:
        rng.shuffle(ema_timeperiods)
    worker_context = _HyperoptWorkerContext(
        parameters=parameters,
        strategy_class=strategy_class,
        timeframe=timeframe,
        pair=pair,
        informative_candles=informative_candles,
        ema_trend_condition=condition_settings,
        instrument=instrument,
        starting_balance=starting_balance,
        risk_fraction=risk_fraction,
        optimize_stop_distance=optimize_stop_distance,
        optimize_roi=optimize_roi,
        analyze_per_epoch=analyze_per_epoch,
        use_exit_signal=use_exit_signal,
        stop_loss_mode=stop_loss_mode,
        stop_loss_value=stop_loss_value,
        trailing_stop_loss=trailing_stop_loss,
        spread=spread,
        slippage=slippage,
        financing_rate_per_day=financing_rate_per_day,
        commission_rate=commission_rate,
        position_size_mode=position_size_mode,
        position_size=position_size,
        quote_to_account_rate=quote_to_account_rate,
        train=train,
        validation=validation,
        candles=indicator_context if indicator_context is not None else candles,
        roi_volatility_per_5m=roi_volatility_per_5m,
        hyperopt_loss=hyperopt_loss,
    )

    total_attempts = max(1, min(max_attempts, 900))
    tasks: list[_HyperoptTask] = []
    for attempt in range(1, total_attempts + 1):
        if should_stop is not None and should_stop():
            break
        candidate_stop_pips = (
            _sample_stop_distance_pips(
                train,
                instrument,
                rng,
                spread=spread,
                slippage=slippage,
            )
            if optimize_stop_distance
            else stop_pips
        )
        values = _sample_strategy_parameters(parameters, rng, search_bounds)
        roi_parameters = (
            _sample_roi_parameters(rng, timeframe, roi_volatility_per_5m)
            if optimize_roi
            else {}
        )
        minimal_roi = _generate_roi_table(roi_parameters) if optimize_roi else {}
        candidate_ema_timeperiod = (
            ema_timeperiods[(attempt - 1) % len(ema_timeperiods)]
            if optimize_ema_trend_timeperiod
            else int(condition_settings["timeperiod"])
        )
        tasks.append(
            (
                attempt,
                values,
                roi_parameters,
                minimal_roi,
                candidate_stop_pips,
                candidate_ema_timeperiod,
            )
        )

    rows = _evaluate_hyperopt_tasks(
        tasks,
        worker_context,
        workers=workers,
        total_attempts=total_attempts,
        on_attempt=on_attempt,
        on_candidate=on_candidate,
        should_stop=should_stop,
    )
    rows.sort(key=lambda row: Decimal(str(row["objective"])), reverse=True)
    if not rows:
        raise ValueError("strategy hyperopt was stopped before completing any attempt")
    return rows
