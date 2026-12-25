"""HTTP API for OANDA-backed trading controls and paper performance."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import math
import os
import re
import secrets
import shutil
import sqlite3
import subprocess
import sys
import threading
import time as stdlib_time
import uuid
from calendar import monthrange
from contextlib import suppress
from contextvars import ContextVar
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import ROUND_DOWN, ROUND_UP, Decimal, InvalidOperation
from functools import partial
from pathlib import Path

import pandas as pd
import psutil
from fastapi import FastAPI, Header, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, Response

from freqtrade.forex.auto_execution import (
    AutoExecutionError,
    OandaAutoStrategyExecutor,
    _candle_frame,
    apply_fast_trade,
    fast_trade_due_at,
    prepare_for_market_close,
)
from freqtrade.forex.backtest import ForexBacktester
from freqtrade.forex.config import (
    VALID_EXECUTION_MODES,
    OandaSettings,
    load_forex_config,
    save_forex_config,
)
from freqtrade.forex.email_notifications import (
    EMAIL_EVENT_TYPES,
    GMAIL_SMTP_HOST,
    GMAIL_SMTP_PORT,
    EmailNotificationError,
    build_email_notification_html,
    build_email_notification_subject,
    build_email_notification_text,
    default_email_notification_settings,
    is_duplicate_email_notification,
    load_email_notification_settings,
    notification_fingerprint,
    save_email_notification_settings,
    send_gmail_email,
    validate_email_notification_settings,
)
from freqtrade.forex.global_signal import (
    GLOBAL_SIGNAL_DEFAULTS,
    GLOBAL_SIGNAL_HISTORY_CANDLES,
    global_signal_active_transition,
    global_signal_ema7_allows_side,
    global_signal_ema7_position,
    global_signal_ema_band_series,
    global_signal_ema_close_series,
    global_signal_extrema_analysis,
    global_signal_history,
    global_signal_transitions,
    validate_global_signal_settings,
)
from freqtrade.forex.health import OandaHealthCheck
from freqtrade.forex.historical import HistoricalCandleStore
from freqtrade.forex.ledger import PaperLedger
from freqtrade.forex.market_calendar import (
    MarketCalendarError,
    build_calendar,
    calendar_summary,
    delete_market_calendar,
    get_active_calendar,
    is_market_closed_reason,
    load_market_calendar,
    parse_calendar_text,
    save_market_calendar,
    set_active_calendar,
)
from freqtrade.forex.market_hours import market_open_cooldown, market_schedule
from freqtrade.forex.models import OandaCandle, OandaEnvironment, OandaInstrument
from freqtrade.forex.mtf.strategy import normalize_mtf_filter
from freqtrade.forex.oanda import (
    ORDER_REJECTION_TRANSACTION_TYPES,
    ORDER_TRANSACTION_FILTERS,
    OandaAPIError,
    OandaClient,
    discover_oanda_accounts,
)
from freqtrade.forex.portfolio_risk_filter import (
    CandidateStopRisk,
    RiskFilterUnavailable,
    calculate_live_aggregate_stop_risk,
)
from freqtrade.forex.provider import OandaMarketDataProvider
from freqtrade.forex.risk_preview import (
    DailyEmaBand,
    calculate_daily_ema_band,
    calculate_percent_stop_price,
    calculate_risk_stop_preview,
)
from freqtrade.forex.strategy_catalog import discover_strategy_files, validate_strategy_upload
from freqtrade.forex.strategy_execution import (
    FreqtradeStrategyAdapter,
    freqtrade_timeframe,
    load_strategy,
    oanda_granularity,
    strategy_informative_candle_count,
    strategy_required_informative_timeframes,
)
from freqtrade.forex.strategy_hyperopt import (
    DEFAULT_HYPEROPT_LOSS,
    HYPEROPT_LOSS_FUNCTIONS,
    hyperopt_max_workers,
    hyperopt_worker_limit,
    run_strategy_hyperopt,
)
from freqtrade.forex.supertrend_filter import (
    DEFAULT_SUPERTREND_TIMEFRAME,
    analyze_supertrend_filter,
    required_supertrend_candle_count,
    supertrend_filter_settings,
    supertrend_granularity,
    validate_supertrend_timeframe,
)
from freqtrade.forex.trailing_manager import (
    AutomaticTrailingParameters,
    PeakProtectionDecision,
    automatic_trailing_parameters,
    best_favorable_price,
    emergency_stop_price,
    favorable_profit_pips,
    near_peak_profit_protection,
    position_protection_update,
    reconcile_broker_stop,
    trailing_direction_action,
    trailing_profile,
    virtual_stop_from_trade_comment,
    virtual_stop_order_comment,
    virtual_stop_triggered,
)
from freqtrade.timeframe import timeframe_to_seconds


logger = logging.getLogger(__name__)


SYSTEMD_SERVICE_NAME = "freqtrade-forex"
STRATEGY_EXECUTION_PENDING_CHECK_INTERVAL = 15
EMAIL_TRADE_CLOSE_MONITOR_INTERVAL_SECONDS = 15
OPEN_TRADE_TRAILING_INTERVAL_SECONDS = 15
GLOBAL_SIGNAL_LOSS_TRAILING_RETRY_SECONDS = 30
GLOBAL_SIGNAL_LOSS_TRAILING_MAX_ATTEMPTS = 3
AVERAGE_ORDER_CLEANUP_INTERVAL_SECONDS = 5
FAST_TRADE_INTERVAL_SECONDS = 15
CORRELATED_ORDER_GUARD_INTERVAL_SECONDS = 2


def _instrument_currencies(instrument: object) -> frozenset[str]:
    if not isinstance(instrument, str):
        return frozenset()
    currencies = instrument.strip().upper().replace("/", "_").split("_")
    if len(currencies) != 2 or any(
        re.fullmatch(r"[A-Z]{3}", currency) is None for currency in currencies
    ):
        return frozenset()
    return frozenset(currencies)


def correlated_pending_orders(
    open_trades: list[dict[str, object]],
    pending_orders: list[dict[str, object]],
) -> list[dict[str, object]]:
    open_currencies = frozenset().union(
        *(_instrument_currencies(trade.get("instrument")) for trade in open_trades)
    )
    if not open_currencies:
        return []
    related_orders = []
    for order in pending_orders:
        order_id = order.get("id")
        if (
            _instrument_currencies(order.get("instrument")) & open_currencies
            and isinstance(order_id, str)
            and order_id.strip()
        ):
            related_orders.append(order)
    return related_orders


def _trailing_recovery_price_result(
    side: str,
    selection_price: Decimal,
    current_price: Decimal,
    selection_pnl: Decimal,
    current_pnl: Decimal,
) -> dict[str, str | bool | None]:
    price_change = current_price - selection_price
    favorable = (
        None
        if price_change == 0
        else price_change > 0
        if side == "BUY"
        else price_change < 0
    )
    row = {
        "selectionPrice": str(selection_price),
        "currentPrice": str(current_price),
        "priceChange": str(price_change),
        "priceImproved": favorable,
        "pnlChange": str(current_pnl - selection_pnl),
    }
    return row


def _parse_hyperopt_workers(
    value: object, *, available_workers: int | None = None
) -> int:
    if available_workers is None:
        available_workers = hyperopt_max_workers()
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or not 1 <= value <= available_workers
    ):
        raise HTTPException(
            status_code=400,
            detail=(
                "workers must be an integer between 1 and the number of CPUs "
                f"available to Hyperopt ({available_workers})"
            ),
        )
    return value


def _systemd_user_unavailable_reason() -> str | None:
    if sys.platform != "linux":
        return "systemd user-service controls are available only on Linux."
    if shutil.which("systemctl") is None:
        return "systemctl is not installed or is not available on the server PATH."
    return None


def _run_systemd_user_command(*arguments: str, timeout: float = 10) -> str:
    systemctl = shutil.which("systemctl")
    if systemctl is None:
        raise HTTPException(
            status_code=503,
            detail="systemctl is not installed or is not available on the server PATH.",
        )
    try:
        result = subprocess.run(
            [systemctl, "--user", *arguments],
            capture_output=True,
            check=False,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        raise HTTPException(status_code=504, detail="systemctl did not respond in time.") from exc
    except OSError as exc:
        logger.exception("Could not run systemctl user-service command")
        raise HTTPException(status_code=503, detail=f"Could not run systemctl: {exc}") from exc
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        logger.error("systemctl user-service command failed: %s", detail)
        raise HTTPException(
            status_code=502,
            detail=detail[:1000] or f"systemctl exited with status {result.returncode}.",
        )
    return result.stdout


UPDATE_COMMAND_LOCK = threading.Lock()


def _git_update_root() -> Path:
    return Path(os.environ.get("FOREX_REPOSITORY_ROOT", ".")).resolve()


def _run_git_command(root: Path, *arguments: str, timeout: float = 30) -> subprocess.CompletedProcess[str]:
    git = shutil.which("git")
    if git is None:
        raise HTTPException(status_code=503, detail="git is not installed or is not available on the server PATH.")
    environment = os.environ.copy()
    environment["GIT_TERMINAL_PROMPT"] = "0"
    environment["GIT_SSH_COMMAND"] = "ssh -o BatchMode=yes -o StrictHostKeyChecking=accept-new"
    try:
        return subprocess.run(
            [git, *arguments],
            cwd=root,
            capture_output=True,
            check=False,
            text=True,
            timeout=timeout,
            env=environment,
        )
    except subprocess.TimeoutExpired as exc:
        raise HTTPException(status_code=504, detail=f"Git command timed out: git {' '.join(arguments[:2])}") from exc
    except OSError as exc:
        raise HTTPException(status_code=503, detail=f"Could not run git: {exc}") from exc


def _git_result(root: Path, *arguments: str, timeout: float = 30) -> str:
    result = _run_git_command(root, *arguments, timeout=timeout)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        logger.error("Git update command failed: git %s: %s", " ".join(arguments), detail)
        raise HTTPException(status_code=502, detail=detail[:1500] or f"git exited with status {result.returncode}.")
    return result.stdout.strip()


def _read_git_update_status() -> dict[str, object]:
    root = _git_update_root()
    if not (root / ".git").exists():
        return {
            "supported": False,
            "repoRoot": str(root),
            "message": "This installation is not a Git checkout. UI updates are unavailable.",
        }
    branch = _git_result(root, "branch", "--show-current") or "DETACHED"
    current = _git_result(root, "rev-parse", "HEAD")[:12]
    remote_url = _git_result(root, "config", "--get", "remote.origin.url") or "Not configured"
    if "@" in remote_url:
        remote_url = remote_url.split("@", 1)[-1]
    elif "://" in remote_url:
        remote_url = re.sub(r"//[^/@]+@", "//", remote_url)
    dirty_output = _git_result(root, "status", "--porcelain")
    return {
        "supported": True,
        "repoRoot": str(root),
        "branch": branch,
        "currentCommit": current,
        "remoteUrl": remote_url,
        "hasLocalChanges": bool(dirty_output),
        "localChanges": dirty_output.splitlines()[:50],
    }


def _check_git_update_status() -> dict[str, object]:
    status = _read_git_update_status()
    if not status["supported"]:
        return status
    root = _git_update_root()
    branch = str(status["branch"])
    _git_result(root, "fetch", "origin", branch, "--prune", timeout=90)
    current = _git_result(root, "rev-parse", "HEAD")[:12]
    remote_ref = f"origin/{branch}"
    try:
        remote = _git_result(root, "rev-parse", remote_ref)[:12]
    except HTTPException:
        raise HTTPException(status_code=502, detail=f"Remote branch '{branch}' is not available after fetch. Check the repository remote and Deploy Key.")
    ahead = int(_git_result(root, "rev-list", "--count", "HEAD.." + remote_ref) or "0")
    behind = int(_git_result(root, "rev-list", "--count", remote_ref + "..HEAD") or "0")
    status.update({
        "currentCommit": current,
        "remoteCommit": remote,
        "updateAvailable": current != remote and ahead > 0,
        "commitsBehind": ahead,
        "commitsAhead": behind,
    })
    return status


def _run_update_build_step(command: list[str], timeout: float = 900) -> str:
    try:
        result = subprocess.run(command, cwd=_git_update_root(), capture_output=True, check=False, text=True, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise HTTPException(status_code=504, detail=f"Update step timed out: {' '.join(command)}") from exc
    except OSError as exc:
        raise HTTPException(status_code=503, detail=f"Could not start update step: {exc}") from exc
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        raise HTTPException(status_code=502, detail=detail[-1500:] or f"Update step exited with status {result.returncode}.")
    return result.stdout.strip()


def _run_journalctl_user_command() -> str:
    journalctl = shutil.which("journalctl")
    if journalctl is None:
        raise HTTPException(
            status_code=503,
            detail="journalctl is not installed or is not available on the server PATH.",
        )
    try:
        result = subprocess.run(
            [
                journalctl,
                "--user",
                "-u",
                SYSTEMD_SERVICE_NAME,
                "--lines=80",
                "--no-pager",
                "--output=short-iso",
            ],
            capture_output=True,
            check=False,
            text=True,
            timeout=10,
        )
    except subprocess.TimeoutExpired as exc:
        raise HTTPException(status_code=504, detail="journalctl did not respond in time.") from exc
    except OSError as exc:
        logger.exception("Could not read systemd user-service journal")
        raise HTTPException(status_code=503, detail=f"Could not run journalctl: {exc}") from exc
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        logger.error("journalctl user-service query failed: %s", detail)
        raise HTTPException(
            status_code=502,
            detail=detail[:1000] or f"journalctl exited with status {result.returncode}.",
        )
    return result.stdout


def _validated_protection_values(
    payload: dict,
) -> tuple[str | None, str | None, str | None]:
    stop_loss = payload.get("stopLoss")
    take_profit = payload.get("takeProfit")
    trailing_distance = payload.get("trailingStopLossDistance")
    if stop_loss is not None and trailing_distance is not None:
        raise HTTPException(
            status_code=400,
            detail="A fixed stop loss and a trailing stop loss cannot be set simultaneously",
        )
    if stop_loss is None and take_profit is None and trailing_distance is None:
        raise HTTPException(status_code=400, detail="At least one protective order is required")
    for name, value in (("stopLoss", stop_loss), ("takeProfit", take_profit)):
        if value is None:
            continue
        try:
            parsed = Decimal(str(value))
        except (InvalidOperation, TypeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=f"{name} must be a number") from exc
        if not parsed.is_finite() or parsed <= 0:
            raise HTTPException(status_code=400, detail=f"{name} must be a positive number")
    if trailing_distance is not None:
        try:
            parsed_distance = Decimal(str(trailing_distance))
        except (InvalidOperation, TypeError, ValueError) as exc:
            raise HTTPException(
                status_code=400,
                detail="trailingStopLossDistance must be a number",
            ) from exc
        if not parsed_distance.is_finite() or parsed_distance <= 0:
            raise HTTPException(
                status_code=400,
                detail="trailingStopLossDistance must be a positive number",
            )
        trailing_distance = str(parsed_distance)
    return (
        str(stop_loss) if stop_loss is not None else None,
        str(take_profit) if take_profit is not None else None,
        str(trailing_distance) if trailing_distance is not None else None,
    )


def _render_ui_index(ui_index: Path) -> str:
    if not ui_index.exists():
        return ""

    html = ui_index.read_text(encoding="utf-8")
    asset_dir = ui_index.parent / "assets"
    js_assets = sorted(asset_dir.glob("*.js"))
    css_assets = sorted(asset_dir.glob("*.css"))

    if js_assets:
        html = re.sub(r'src="/assets/[^"]+\.js"', f'src="/assets/{js_assets[0].name}"', html)
    if css_assets:
        html = re.sub(r'href="/assets/[^"]+\.css"', f'href="/assets/{css_assets[0].name}"', html)

    return html


def _ui_assets_available(ui_index: Path) -> bool:
    asset_dir = ui_index.parent / "assets"
    return (
        ui_index.is_file()
        and any(asset_dir.glob("*.js"))
        and any(asset_dir.glob("*.css"))
    )


def _ui_build_required_html() -> str:
    return """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Forex UI build required</title>
<style>body{font:16px/1.6 system-ui,sans-serif;max-width:760px;margin:10vh auto;padding:0 24px;color:#18251f}
code{background:#eef1e9;padding:3px 6px;border-radius:4px}a{color:#a44}</style></head>
<body><h1>Forex UI files are missing</h1>
<p>The API is running, but its frontend assets are not built or are incomplete.</p>
<p>From the project directory, run
<code>npm ci --prefix apps/ui &amp;&amp; npm run build --prefix apps/ui</code>,
then restart the API.</p>
<p>To configure OANDA while the UI is unavailable, open <a href="/setup">/setup</a>.</p>
</body></html>"""


def format_hyperopt_report(report: dict) -> str:
    """Format baseline and generic strategy Hyperopt results."""
    best_parameters = report.get("bestParameters") or {}
    best_minimal_roi = report.get("bestMinimalRoi") or {}

    def parameter_text(parameters: dict) -> str:
        return (
            " ".join(
                f"{name}={value}{'%' if name == 'maxSpreadPct' else ''}"
                for name, value in parameters.items()
            )
            or "none"
        )

    coverage_line = (
        f"  {report['candidatesTested']} candidates tested ({report['attemptsRequested']} attempts requested)"
        f" across {report['pairsTested']} pair(s) and {report['periodsTested']} period(s)"
        f" ({report['coverage']} validation slices)."
    )
    lines = [
        f"Hyperopt report - {report['pair']} ({report['timeframe']}) - {report['status']}",
        "",
        coverage_line,
        f"  Strategy: {report.get('strategy', 'ForexMasterStrategy')}",
        f"  Loss function: {report.get('hyperoptLoss', DEFAULT_HYPEROPT_LOSS)}",
        f"  Best parameters: {parameter_text(best_parameters)}",
        f"  Best minimal ROI: {parameter_text(best_minimal_roi)}",
        f"  ROI search parameters: {parameter_text(report.get('roiParameters') or {})}",
        (
            "  ROI optimization: "
            f"{'enabled' if report.get('optimizeRoi', True) else 'disabled'}"
        ),
        (
            "  Strategy exit signals: "
            f"{'enabled' if report.get('useExitSignal', True) else 'disabled'}"
        ),
        (
            "  Cost settings: "
            f"spread={report['costSettings']['spread']}, "
            f"slippage={report['costSettings']['slippage']}, "
            f"financing/day={report['costSettings']['financingRatePerDayPercent']}%, "
            f"commission/side={report['costSettings']['commissionRatePercent']}%"
            if report.get("costSettings")
            else "  Cost settings: not recorded"
        ),
        (
            f"  {'Optimized' if report['stopLoss'].get('optimized') else 'Static'} stop loss: "
            f"{report['stopLoss']['value']} {report['stopLoss']['unit']} "
            + ("(optimized)" if report["stopLoss"].get("optimized") else "(not optimized)")
            if report.get("stopLoss")
            else "  Static stop loss: not recorded"
        ),
        (
            "  Trailing stop loss: enabled "
            f"({report['stopLoss']['value']} {report['stopLoss']['unit']})"
            if report.get("trailingStopLoss") is True and report.get("stopLoss")
            else "  Trailing stop loss: enabled (value unavailable)"
            if report.get("trailingStopLoss") is True
            else "  Trailing stop loss: disabled"
        ),
        (
            "  Position sizing: "
            + (
                f"risk-based at {Decimal(report['positionSizing']['riskFraction']) * 100}% "
                "balance risk"
                if report["positionSizing"]["mode"] == "risk"
                else f"{report['positionSizing']['value']} {report['positionSizing']['unit']}"
            )
            if report.get("positionSizing")
            else "  Position sizing: not recorded"
        ),
        (
            f"  ROI volatility: {report['bestRoiVolatilityRegime']} "
            f"({float(report['bestRoiVolatilityPer5m']) * 100:.4f}% typical range per 5m)"
            if report.get("bestRoiVolatilityRegime") is not None
            and report.get("bestRoiVolatilityPer5m") is not None
            else "  ROI volatility: not available"
        ),
        f"  Objective: {report['objective']}",
        f"  Train:      net P/L {report['train']['netPl']}  drawdown {report['train']['drawdown']}  trades {report['train']['trades']}",
        f"  Validation: net P/L {report['validation']['netPl']}  drawdown {report['validation']['drawdown']}  trades {report['validation']['trades']}",
        "",
        "  Top candidates (validation net P/L):",
    ]
    for candidate in report["candidates"][:5]:
        sign = "+" if float(candidate["validationNetPl"]) >= 0 else ""
        parameters = candidate.get("parameters") or {
            name: candidate[name]
            for name in ("entryThreshold", "maxSpreadPct")
            if name in candidate
        }
        lines.append(
            f"    #{candidate['rank']} {parameter_text(parameters)}"
            f" minimal_roi={parameter_text(candidate.get('minimal_roi') or {})}"
            f" roi_parameters={parameter_text(candidate.get('roi_parameters') or {})}"
            f" objective={candidate['objective']} val P/L={sign}{candidate['validationNetPl']}"
            f" trades={candidate['validationTrades']}"
        )
    return "\n".join(lines)


def _normalize_api_users(
    raw_users: object, *, source_name: str, min_password_length: int
) -> dict[str, dict[str, str]]:
    normalized: dict[str, dict[str, str]] = {}
    sources: list[tuple[str, object]] = []
    if isinstance(raw_users, dict):
        sources.append((source_name, raw_users))
    elif isinstance(raw_users, list):
        sources.append((source_name, raw_users))
    else:
        raise ValueError(f"{source_name} must contain a JSON object or list of user objects")

    for source_label, source_value in sources:
        if isinstance(source_value, dict):
            iterable = source_value.items()
        else:
            iterable = [(None, item) for item in source_value]

        for username, user_config in iterable:
            if isinstance(source_value, list):
                if not isinstance(user_config, dict):
                    raise ValueError(f"{source_label} entries must map usernames to user objects")
                username = str(user_config.get("username", "")).strip()
                resolved_user = user_config
            else:
                if (
                    not isinstance(username, str)
                    or not username.strip()
                    or not isinstance(user_config, dict)
                ):
                    raise ValueError(f"{source_label} entries must map usernames to user objects")
                resolved_user = user_config
            if not isinstance(username, str) or not username.strip():
                raise ValueError(f"{source_label} entries must map usernames to user objects")
            password = resolved_user.get("password")
            role = resolved_user.get("role")
            if not isinstance(password, str) or len(password) < min_password_length:
                raise ValueError(
                    f"configured API user passwords in {source_label} must be at least {min_password_length} characters"
                )
            if not isinstance(role, str) or role not in {"viewer", "operator", "admin"}:
                raise ValueError("configured API user role must be viewer, operator, or admin")
            normalized[username] = {
                "username": username,
                "password": password,
                "role": str(role),
            }
    return normalized


def _load_session_users() -> dict[str, dict[str, str]]:
    configured_users = os.environ.get("FOREX_API_USERS_JSON", "")
    if configured_users:
        try:
            raw_users = json.loads(configured_users)
        except json.JSONDecodeError as exc:
            raise ValueError("FOREX_API_USERS_JSON must contain a JSON object") from exc
        return _normalize_api_users(
            raw_users, source_name="FOREX_API_USERS_JSON", min_password_length=12
        )

    config_path = Path(os.environ.get("OANDA_CONFIG_PATH", "user_data/config.json"))
    if config_path.exists():
        try:
            payload = json.loads(config_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return {}
        if not isinstance(payload, dict):
            return {}
        api_users = payload.get("api_users")
        if api_users is None:
            api_users = payload.get("apiUsers")
        if api_users is None:
            auth_block = payload.get("auth")
            if isinstance(auth_block, dict):
                api_users = auth_block.get("users")
        if api_users is None:
            return {}
        return _normalize_api_users(api_users, source_name=str(config_path), min_password_length=4)

    return {}


def create_app(ledger_path: Path = Path("user_data/oanda/paper.sqlite")) -> FastAPI:
    logging.basicConfig(
        level=logging.INFO,
        format="%(levelname)s: %(message)s",
    )
    app = FastAPI(title="Forex Dry-Run API", version="0.1.0")
    app.state.strategy_execution_task = None
    app.state.trailing_recovery_status = {}
    app.state.trailing_management_status = {}
    app.state.trailing_monitor_status = {
        "state": "starting",
        "reasonCode": "monitor_starting",
        "updatedAt": None,
    }
    app.state.trailing_monitor_epoch = datetime.now(UTC).isoformat()
    app.state.email_notification_tasks = set()
    app.state.email_notification_sent_at = {}
    strategy_execution_state_path = Path(
        os.environ.get(
            "OANDA_AUTO_EXECUTION_STATE_PATH",
            "user_data/oanda/strategy-execution.json",
        )
    )
    fast_trade_state_path = strategy_execution_state_path.with_name("fast-trade.json")

    def read_fast_trade_enabled() -> bool:
        try:
            payload = json.loads(fast_trade_state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return False
        return isinstance(payload, dict) and payload.get("enabled") is True

    def write_fast_trade_enabled(enabled: bool) -> None:
        fast_trade_state_path.parent.mkdir(parents=True, exist_ok=True)
        temporary_path = fast_trade_state_path.with_suffix(".tmp")
        temporary_path.write_text(json.dumps({"enabled": enabled}) + "\n", encoding="utf-8")
        temporary_path.replace(fast_trade_state_path)

    risk_config_state_path = Path(
        os.environ.get(
            "OANDA_RISK_CONFIG_PATH",
            str(ledger_path.parent / "risk-config.json"),
        )
    )
    portfolio_risk_state_path = Path(
        os.environ.get(
            "OANDA_PORTFOLIO_RISK_CONFIG_PATH",
            str(ledger_path.parent / "portfolio-risk.json"),
        )
    )
    trailing_direction_state_path = portfolio_risk_state_path.with_name(
        "trailing-direction-state.json"
    )
    trailing_direction_state: dict[str, object] = {
        "calculations": {},
        "trades": {},
    }
    if trailing_direction_state_path.exists():
        try:
            saved_direction_state = json.loads(
                trailing_direction_state_path.read_text(encoding="utf-8")
            )
        except (OSError, json.JSONDecodeError) as exc:
            logger.exception("Could not read persisted trailing direction state")
            raise RuntimeError("Trailing direction state is unavailable") from exc
        if (
            not isinstance(saved_direction_state, dict)
            or not isinstance(saved_direction_state.get("calculations", {}), dict)
            or not isinstance(saved_direction_state.get("trades", {}), dict)
        ):
            raise RuntimeError("Persisted trailing direction state is invalid")
        trailing_direction_state = {
            "calculations": saved_direction_state.get("calculations", {}),
            "trades": saved_direction_state.get("trades", {}),
        }
    app.state.trailing_direction_state = trailing_direction_state
    app.state.trailing_direction_retry_after = {}

    def persist_trailing_direction_state() -> None:
        trailing_direction_state_path.parent.mkdir(parents=True, exist_ok=True)
        temporary_path = trailing_direction_state_path.with_suffix(".tmp")
        temporary_path.write_text(
            json.dumps(app.state.trailing_direction_state, indent=2, default=str)
            + "\n",
            encoding="utf-8",
        )
        temporary_path.replace(trailing_direction_state_path)

    def set_virtual_stop_state(
        trade_id: str,
        trigger_price: Decimal,
        *,
        refresh_daily_volatility: bool,
        emergency_price: Decimal | None,
        activated: bool = False,
    ) -> None:
        trade_states = app.state.trailing_direction_state.get("trades")
        if not isinstance(trade_states, dict):
            raise RuntimeError("Persisted trailing trade state is invalid")
        trade_state = trade_states.get(trade_id)
        if not isinstance(trade_state, dict):
            trade_state = {}
            trade_states[trade_id] = trade_state
        trade_state.update({
            "virtualStopPrice": format(trigger_price, "f"),
            "virtualStopDynamic": refresh_daily_volatility,
            "virtualStopRefreshed": not refresh_daily_volatility,
            "virtualStopActivated": activated,
            "brokerEmergencyStopPrice": (
                format(emergency_price, "f") if emergency_price is not None else None
            ),
        })
        persist_trailing_direction_state()

    email_notification_settings_path = Path(
        os.environ.get(
            "EMAIL_NOTIFICATION_SETTINGS_PATH",
            str(ledger_path.parent / "email-notifications.json"),
        )
    )
    email_trade_close_monitor_state_path = email_notification_settings_path.with_name(
        "email-trade-close-monitor.json"
    )
    try:
        email_notification_settings = load_email_notification_settings(
            email_notification_settings_path
        )
    except EmailNotificationError:
        logger.exception("Email notification settings could not be loaded")
        email_notification_settings = default_email_notification_settings()
    app.state.email_notification_settings_path = email_notification_settings_path
    market_calendar_path = Path(
        os.environ.get(
            "OANDA_MARKET_CALENDAR_PATH",
            str(ledger_path.parent / "market-calendar.json"),
        )
    )
    try:
        set_active_calendar(load_market_calendar(market_calendar_path))
    except MarketCalendarError:
        logger.exception(
            "Stored OANDA market calendar is invalid; using the built-in weekly schedule"
        )
        set_active_calendar(None)
    app.state.email_trade_close_monitor_task = None
    email_trade_close_monitor_state: dict[str, object] = {
        "initialized": False,
        "trackedTrades": {},
        "notifiedTradeIds": [],
    }
    if email_trade_close_monitor_state_path.exists():
        try:
            saved_close_state = json.loads(
                email_trade_close_monitor_state_path.read_text(encoding="utf-8")
            )
        except (OSError, json.JSONDecodeError):
            logger.exception("Could not read persisted email trade-close monitor state")
        else:
            if isinstance(saved_close_state, dict):
                tracked_trades = saved_close_state.get("trackedTrades", {})
                notified_trade_ids = saved_close_state.get("notifiedTradeIds", [])
                if isinstance(tracked_trades, dict) and isinstance(notified_trade_ids, list):
                    email_trade_close_monitor_state.update(
                        {
                            "initialized": saved_close_state.get("initialized") is True,
                            "trackedTrades": tracked_trades,
                            "notifiedTradeIds": [
                                str(trade_id)
                                for trade_id in notified_trade_ids
                                if isinstance(trade_id, (str, int))
                            ][-1000:],
                        }
                    )
                else:
                    logger.error("Persisted email trade-close monitor state has invalid fields")
            else:
                logger.error("Persisted email trade-close monitor state must be a JSON object")
    app.state.email_trade_close_monitor_state_path = email_trade_close_monitor_state_path
    risk_config_state_loaded = False
    legacy_automatic_trailing_mode_found = False
    portfolio_risk_state_migrated = False
    ui_index = Path(__file__).resolve().parents[2] / "apps" / "ui" / "dist" / "index.html"
    app.state.ui_assets_available = _ui_assets_available(ui_index)
    if ui_index.exists() and not app.state.ui_assets_available:
        logger.warning(
            "Forex UI assets are missing or incomplete. Build them with "
            "'npm ci --prefix apps/ui && npm run build --prefix apps/ui'."
        )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[
            "http://localhost:5173",
            "http://127.0.0.1:5173",
            "http://localhost:3000",
            "http://127.0.0.1:3000",
            "http://localhost:4173",
            "http://127.0.0.1:4173",
        ],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    ledger = PaperLedger(ledger_path)
    SESSION_USERS = _load_session_users()
    ACTIVE_SESSIONS: dict[str, dict[str, str]] = {}
    session_lifetime = timedelta(hours=8)
    AUDIT_LOGS: list[dict] = []
    ORDER_HISTORY: list[dict] = []
    chart_cache: dict[tuple[str, str, int, str], tuple[float, dict]] = {}
    chart_cache_ttl = 45.0
    chart_cache_capacity = 128
    instrument_metadata_cache: dict[tuple[str, str], tuple[datetime, OandaInstrument]] = {}
    instrument_metadata_cache_ttl = timedelta(minutes=5)

    def get_candle_store() -> HistoricalCandleStore:
        return HistoricalCandleStore(
            Path(
                os.environ.get(
                    "OANDA_CANDLE_CACHE_PATH",
                    "user_data/data/oanda/candles.json",
                )
            )
        )

    def redact_value(value: object) -> object:
        if isinstance(value, str):
            return "***REDACTED***" if value else value
        if isinstance(value, (list, tuple, set)):
            return [redact_value(item) for item in value]
        if isinstance(value, dict):
            return {key: redact_value(value[key]) for key in value}
        return value

    def sanitize_for_log(data: dict | None) -> dict:
        if not data:
            return {}
        sanitized: dict[str, object] = {}
        for key, value in data.items():
            lowered = str(key).lower()
            if any(
                token in lowered
                for token in ("token", "secret", "password", "authorization", "cookie", "key")
            ):
                sanitized[key] = "***REDACTED***"
            elif isinstance(value, dict):
                sanitized[key] = sanitize_for_log(value)
            elif isinstance(value, list):
                sanitized[key] = [
                    sanitize_for_log(item) if isinstance(item, dict) else redact_value(item)
                    for item in value
                ]
            else:
                sanitized[key] = redact_value(value)
        return sanitized

    def record_audit_event(
        event: str,
        *,
        details: dict | None = None,
        username: str | None = None,
        role: str | None = None,
        allowed: bool | None = None,
    ) -> None:
        log_entry = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "event": event,
            "username": username,
            "role": role,
            "allowed": allowed,
            "details": sanitize_for_log(details),
        }
        AUDIT_LOGS.append(log_entry)

    def email_notification_settings_response() -> dict[str, object]:
        events = email_notification_settings.get("events", {})
        return {
            "enabled": email_notification_settings.get("enabled") is True,
            "recipientEmail": str(email_notification_settings.get("recipientEmail", "")),
            "smtpUsername": str(email_notification_settings.get("smtpUsername", "")),
            "smtpHost": GMAIL_SMTP_HOST,
            "smtpPort": GMAIL_SMTP_PORT,
            "appPasswordConfigured": bool(email_notification_settings.get("smtpAppPassword")),
            "events": {
                event_type: (
                    isinstance(events, dict) and events.get(event_type) is True
                )
                for event_type in EMAIL_EVENT_TYPES
            },
        }

    async def notify_email_event(
        event_type: str,
        title: str,
        details: dict[str, object],
    ) -> None:
        events = email_notification_settings.get("events", {})
        if (
            email_notification_settings.get("enabled") is not True
            or not isinstance(events, dict)
            or events.get(event_type) is not True
        ):
            return
        smtp_username = email_notification_settings.get("smtpUsername")
        app_password = email_notification_settings.get("smtpAppPassword")
        recipient = email_notification_settings.get("recipientEmail")
        if (
            not isinstance(smtp_username, str)
            or not smtp_username
            or not isinstance(app_password, str)
            or not app_password
            or not isinstance(recipient, str)
            or not recipient
        ):
            logger.error(
                "Email notification %s is enabled but its configuration is incomplete",
                event_type,
            )
            return
        message = build_email_notification_html(
            title,
            details,
            event_type=event_type,
        )
        subject = build_email_notification_subject(
            title,
            details,
            event_type=event_type,
        )
        plain_text = build_email_notification_text(
            title,
            details,
            event_type=event_type,
        )
        try:
            await asyncio.to_thread(
                send_gmail_email,
                smtp_username,
                app_password,
                recipient,
                subject,
                message,
                plain_text,
            )
        except EmailNotificationError as exc:
            logger.error("Could not deliver %s email notification: %s", event_type, exc)
        except Exception:
            logger.exception("Unexpected failure while sending %s email notification", event_type)

    def queue_email_notification(
        event_type: str,
        title: str,
        details: dict[str, object],
    ) -> None:
        events = email_notification_settings.get("events", {})
        if (
            email_notification_settings.get("enabled") is not True
            or not isinstance(events, dict)
            or events.get(event_type) is not True
        ):
            return
        fingerprint = notification_fingerprint(event_type, title, details)
        if is_duplicate_email_notification(
            app.state.email_notification_sent_at,
            fingerprint,
            stdlib_time.time(),
        ):
            logger.info(
                "Suppressing duplicate %s email notification for 30 minutes: %s",
                event_type,
                title,
            )
            return
        task = asyncio.create_task(notify_email_event(event_type, title, details))
        app.state.email_notification_tasks.add(task)
        task.add_done_callback(app.state.email_notification_tasks.discard)

    def persist_email_trade_close_monitor_state() -> None:
        email_trade_close_monitor_state_path.parent.mkdir(parents=True, exist_ok=True)
        temporary_path = email_trade_close_monitor_state_path.with_suffix(".tmp")
        temporary_path.write_text(
            json.dumps(email_trade_close_monitor_state, indent=2, default=str) + "\n",
            encoding="utf-8",
        )
        temporary_path.replace(email_trade_close_monitor_state_path)

    def email_close_event_for_trade(trade: dict[str, object]) -> str | None:
        extensions = trade.get("tradeClientExtensions") or trade.get("clientExtensions") or {}
        if not isinstance(extensions, dict):
            return None
        client_order_id = str(extensions.get("id", ""))
        if extensions.get("tag") == "auto" and client_order_id.startswith("auto-"):
            return "auto_trade_closed"
        if client_order_id.startswith("manual-ui-"):
            return "manual_trade_closed"
        return None

    def track_trade_for_close_notifications(
        trade_id: str | None,
        event_type: str,
        instrument: str,
    ) -> None:
        if not trade_id:
            return
        tracked_trades = email_trade_close_monitor_state["trackedTrades"]
        if not isinstance(tracked_trades, dict):
            raise RuntimeError("Email trade-close monitor state is invalid")
        tracked_trades.setdefault(
            trade_id,
            {"eventType": event_type, "instrument": instrument},
        )
        try:
            persist_email_trade_close_monitor_state()
        except OSError:
            logger.exception("Could not track trade %s for close notifications", trade_id)

    def notify_trade_closed(
        trade_id: str,
        event_type: str,
        title: str,
        details: dict[str, object],
    ) -> None:
        notified_ids = email_trade_close_monitor_state["notifiedTradeIds"]
        tracked_trades = email_trade_close_monitor_state["trackedTrades"]
        if not isinstance(notified_ids, list) or not isinstance(tracked_trades, dict):
            raise RuntimeError("Email trade-close monitor state is invalid")
        if trade_id in notified_ids:
            return
        notified_ids.append(trade_id)
        email_trade_close_monitor_state["notifiedTradeIds"] = notified_ids[-1000:]
        tracked_trades.pop(trade_id, None)
        try:
            persist_email_trade_close_monitor_state()
        except OSError:
            logger.exception("Could not persist email close notification for trade %s", trade_id)
        queue_email_notification(event_type, title, details)

    def create_session_token() -> str:
        return secrets.token_urlsafe(32)

    def resolve_session_user(session_token: str | None) -> dict[str, str] | None:
        if not session_token:
            return None
        session_user = ACTIVE_SESSIONS.get(session_token)
        if session_user is None:
            return None
        try:
            expires_at = float(session_user["expiresAt"])
        except (KeyError, ValueError):
            ACTIVE_SESSIONS.pop(session_token, None)
            return None
        if datetime.now(timezone.utc).timestamp() >= expires_at:
            ACTIVE_SESSIONS.pop(session_token, None)
            return None
        return session_user

    def validate_write_access(
        user_role: str | None,
        csrf_token: str | None,
        session_token: str | None = None,
    ) -> None:
        session_user = resolve_session_user(session_token)
        if session_user is None:
            raise HTTPException(status_code=401, detail="Missing or invalid session token")
        if user_role != session_user["role"]:
            raise HTTPException(
                status_code=403, detail="Forbidden: session role does not match request role"
            )
        if user_role not in {"operator", "admin"}:
            raise HTTPException(status_code=403, detail="Forbidden: invalid role for write actions")
        expected_csrf = session_user.get("csrfToken", "")
        if not csrf_token:
            raise HTTPException(status_code=403, detail="Missing CSRF token")
        if not hmac.compare_digest(csrf_token, expected_csrf):
            raise HTTPException(status_code=403, detail="Invalid CSRF token")

    def validate_read_access(
        user_role: str | None,
        session_token: str | None,
    ) -> dict[str, str]:
        session_user = resolve_session_user(session_token)
        if session_user is None:
            raise HTTPException(status_code=401, detail="Missing or invalid session token")
        if user_role != session_user["role"]:
            raise HTTPException(
                status_code=403, detail="Forbidden: session role does not match request role"
            )
        return session_user

    def validate_service_admin_access(
        user_role: str | None,
        session_token: str | None,
    ) -> dict[str, str]:
        session_user = resolve_session_user(session_token)
        if session_user is None:
            raise HTTPException(status_code=401, detail="Missing or invalid session token")
        if user_role != session_user["role"]:
            raise HTTPException(
                status_code=403, detail="Forbidden: session role does not match request role"
            )
        if user_role != "admin":
            raise HTTPException(
                status_code=403, detail="Administrator role is required for systemd controls"
            )
        return session_user

    def resolve_setup_paths() -> tuple[Path, Path]:
        config_path = Path(os.environ.get("OANDA_CONFIG_PATH", "user_data/config.json"))
        strategy_path = Path(
            os.environ.get("FOREX_STRATEGY_PATH", "user_data/strategies/ForexMasterStrategy.py")
        )
        return config_path, strategy_path

    def fallback_health() -> dict:
        return {
            "healthy": False,
            "account_id": "demo-acc",
            "currency": "USD",
            "balance": "184260.48",
            "nav": "184260.48",
            "margin_available": "126840.00",
            "instruments": ["EUR_USD", "GBP_USD", "USD_JPY", "AUD_USD"],
            "prices": [
                {"instrument": "EUR/USD", "bid": "1.0906", "ask": "1.0908", "spread": "0.0002"},
                {"instrument": "GBP/USD", "bid": "1.2794", "ask": "1.2797", "spread": "0.0003"},
                {"instrument": "USD/JPY", "bid": "148.68", "ask": "148.72", "spread": "0.04"},
                {"instrument": "AUD/USD", "bid": "0.6648", "ask": "0.6651", "spread": "0.0003"},
            ],
        }

    def fallback_account_summary() -> dict:
        return {
            "equity": "$184,260.48",
            "exposure": "$32,420.00",
            "netPnl": "$8,972.18",
            "marginUsed": "31.4%",
            "dailyRisk": "0.72%",
            "drawdown": "4.10%",
        }

    def fallback_market_summary() -> dict:
        return {
            "instruments": [
                {
                    "pair": "EUR/USD",
                    "bid": 1.0906,
                    "ask": 1.0908,
                    "spread": 0.0002,
                    "change": "+0.42%",
                },
                {
                    "pair": "GBP/USD",
                    "bid": 1.2794,
                    "ask": 1.2797,
                    "spread": 0.0003,
                    "change": "+0.18%",
                },
                {
                    "pair": "USD/JPY",
                    "bid": 148.68,
                    "ask": 148.72,
                    "spread": 0.04,
                    "change": "-0.27%",
                },
                {
                    "pair": "AUD/USD",
                    "bid": 0.6648,
                    "ask": 0.6651,
                    "spread": 0.0003,
                    "change": "+0.32%",
                },
            ],
            "strategySignals": [
                {
                    "name": "FX Trend Pulse",
                    "mode": "Practice",
                    "status": "Running",
                    "signal": "Buy bias",
                    "quality": "84%",
                },
                {
                    "name": "Breakout Guard",
                    "mode": "Dry-run",
                    "status": "Watching",
                    "signal": "Neutral",
                    "quality": "76%",
                },
                {
                    "name": "Carry Edge",
                    "mode": "Backtest",
                    "status": "Validated",
                    "signal": "Short bias",
                    "quality": "91%",
                },
            ],
            "alerts": [
                {
                    "title": "Risk check passed",
                    "detail": "Daily loss remains within policy threshold.",
                },
                {
                    "title": "Session rollover",
                    "detail": "London close overlap is active for EUR/USD.",
                },
                {
                    "title": "Order validation",
                    "detail": "Client order ID confirmed and idempotency check passed.",
                },
            ],
        }

    def fallback_risk_summary() -> dict:
        return {
            "dailyLoss": "$1,420.20",
            "maxExposure": "$45,000.00",
            "marginLevel": "130.4%",
            "killSwitch": False,
            "exposureByPair": [
                {"pair": "EUR/USD", "value": "$15.4k"},
                {"pair": "GBP/USD", "value": "$12.9k"},
                {"pair": "USD/JPY", "value": "$8.1k"},
            ],
        }

    def fallback_orders() -> list[dict]:
        return [
            {
                "id": "ORD-1042",
                "symbol": "EUR/USD",
                "side": "BUY",
                "volume": "1200",
                "status": "Filled",
                "createdAt": "2026-09-18T09:14:22Z",
                "risk": "0.75%",
            },
            {
                "id": "ORD-1043",
                "symbol": "GBP/USD",
                "side": "SELL",
                "volume": "900",
                "status": "Pending",
                "createdAt": "2026-09-18T09:17:10Z",
                "risk": "0.62%",
            },
            {
                "id": "ORD-1044",
                "symbol": "USD/JPY",
                "side": "BUY",
                "volume": "800",
                "status": "Cancelled",
                "createdAt": "2026-09-18T09:20:07Z",
                "risk": "0.48%",
            },
        ]

    def fallback_settings() -> dict:
        return {
            "environment": "Practice",
            "broker": "OANDA",
            "database": "SQLite",
            "websocket": "Connected",
        }

    def fallback_strategies() -> list[dict]:
        return [
            {
                "id": "fx-trend-pulse",
                "name": "FX Trend Pulse",
                "mode": "Practice",
                "status": "Running",
                "signal": "Buy bias",
                "confidence": "84%",
                "version": "v2.8.1",
                "warmup": "96 candles",
                "lastCandle": "M5 • 09:35",
                "enabled": True,
            },
            {
                "id": "breakout-guard",
                "name": "Breakout Guard",
                "mode": "Dry-run",
                "status": "Watching",
                "signal": "Neutral",
                "confidence": "76%",
                "version": "v1.4.9",
                "warmup": "72 candles",
                "lastCandle": "M15 • 09:20",
                "enabled": False,
            },
            {
                "id": "carry-edge",
                "name": "Carry Edge",
                "mode": "Backtest",
                "status": "Validated",
                "signal": "Short bias",
                "confidence": "91%",
                "version": "v3.0.2",
                "warmup": "120 candles",
                "lastCandle": "H1 • 08:00",
                "enabled": True,
            },
        ]

    def fallback_backtests() -> list[dict]:
        return [
            {
                "id": "bt-2026-09-18-01",
                "name": "EUR/USD Multi-Session",
                "pair": "EUR/USD",
                "timeframe": "M15",
                "status": "Completed",
                "result": "+4.61%",
                "netProfit": "+$8,420.10",
                "drawdown": "5.20%",
                "trades": 62,
                "updatedAt": "2026-09-18T09:42:00Z",
            },
            {
                "id": "bt-2026-09-18-02",
                "name": "GBP/JPY Volatility",
                "pair": "GBP/JPY",
                "timeframe": "H1",
                "status": "Running",
                "result": "Processing",
                "netProfit": "+$2,960.40",
                "drawdown": "3.10%",
                "trades": 28,
                "updatedAt": "2026-09-18T09:26:00Z",
            },
            {
                "id": "bt-2026-09-18-03",
                "name": "USD/CHF Carry Filter",
                "pair": "USD/CHF",
                "timeframe": "H4",
                "status": "Warning",
                "result": "+1.08%",
                "netProfit": "+$1,640.90",
                "drawdown": "8.40%",
                "trades": 17,
                "updatedAt": "2026-09-18T08:42:00Z",
            },
        ]

    STRATEGY_CONFIG_BY_PAIR: dict[str, dict[str, object]] = {}
    PENDING_HYPEROPT_RESULTS: dict[str, dict[str, object]] = {}
    RISK_CONFIG_BY_PAIR: dict[str, dict[str, object]] = {}
    RISK_CONFIG_RECOVERY_WARNINGS: dict[str, str] = {}
    PORTFOLIO_RISK_STATE: dict[str, object] = {}
    HYPEROPT_JOBS: dict[str, dict[str, object]] = {}
    HYPEROPT_REPORTS: dict[str, dict[str, object]] = {}
    AUTO_HYPEROPT_STATE: dict[str, object] = {
        "enabled": False,
        "weekdays": [],
        "time": "12:00",
        "approvalMode": "automatic",
        "workers": hyperopt_worker_limit(),
        "pairs": [],
        "queue": {"status": "idle"},
        "lastTriggeredDate": None,
        "lastResults": {},
    }
    AUTO_HYPEROPT_SCHEDULER: dict[str, object] = {
        "running": False,
        "lastCheckedAt": None,
        "lastDecision": "Waiting for the API startup event.",
    }
    AUTO_HYPEROPT_CONTEXT: ContextVar[bool] = ContextVar(
        "auto_hyperopt_context", default=False
    )
    AUTO_HYPEROPT_DB_LOCK = threading.Lock()
    MANUAL_HYPEROPT_WORKFLOW_STATE: dict[str, object] = {
        "status": "idle",
        "mode": None,
        "pairs": [],
        "results": [],
        "position": 0,
        "total": 0,
    }
    MANUAL_HYPEROPT_CONTEXT: ContextVar[bool] = ContextVar(
        "manual_hyperopt_workflow_context", default=False
    )
    app.state.auto_hyperopt_state = AUTO_HYPEROPT_STATE

    def strategy_config_for_pair(pair: str) -> dict[str, object]:
        normalized = pair.replace("_", "/").upper()
        if normalized not in STRATEGY_CONFIG_BY_PAIR:
            setup = load_forex_config(
                Path(os.environ.get("OANDA_CONFIG_PATH", "user_data/config.json"))
            )
            pair_strategy = dict(setup.get("pair_strategies", {})).get(normalized.replace("/", "_"))
            pair_timeframe = dict(setup.get("pair_timeframes", {})).get(
                normalized.replace("/", "_")
            )
            timeframe_labels = {
                "1m": "M1",
                "5m": "M5",
                "15m": "M15",
                "30m": "M30",
                "1h": "H1",
                "2h": "H2",
                "4h": "H4",
                "6h": "H6",
                "8h": "H8",
                "12h": "H12",
                "1d": "D1",
                "1w": "W1",
                "1mo": "MN1",
            }
            STRATEGY_CONFIG_BY_PAIR[normalized] = {
                "strategyClass": pair_strategy or "ForexMasterStrategy",
                "timeframe": timeframe_labels.get(pair_timeframe, "M15"),
            }
        return STRATEGY_CONFIG_BY_PAIR[normalized]

    def approved_runtime_revision(pair: str) -> dict[str, object] | None:
        normalized_pair = normalize_pair(pair)
        pair_key = normalized_pair.replace("/", "_")
        setup = load_forex_config(
            Path(os.environ.get("OANDA_CONFIG_PATH", "user_data/config.json"))
        )
        revision = dict(setup.get("pair_approved_revisions", {})).get(pair_key)
        if not isinstance(revision, dict):
            return None
        configured_strategy = dict(setup.get("pair_strategies", {})).get(pair_key)
        configured_timeframe = dict(setup.get("pair_timeframes", {})).get(pair_key)
        approved_strategy = revision.get("strategyClass")
        approved_timeframe = revision.get("timeframe")
        if (
            revision.get("pair") != normalized_pair
            or not configured_strategy
            or not configured_timeframe
            or approved_strategy != configured_strategy
            or freqtrade_timeframe(str(approved_timeframe))
            != freqtrade_timeframe(str(configured_timeframe))
        ):
            return None
        return dict(revision)

    def hyperopt_scope(pair: str, strategy_class: str, timeframe: str) -> str:
        return f"{normalize_pair(pair)}|{strategy_class}|{timeframe.upper()}"

    def risk_config_for_pair(pair: str) -> dict[str, object]:
        nonlocal legacy_automatic_trailing_mode_found, risk_config_state_loaded
        if not risk_config_state_loaded:
            if risk_config_state_path.exists():
                try:
                    saved_configs = json.loads(risk_config_state_path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError) as exc:
                    logger.exception("Could not read persisted risk configuration")
                    raise HTTPException(
                        status_code=500,
                        detail=f"Risk configuration is unavailable: {exc}",
                    ) from exc
                if not isinstance(saved_configs, dict) or any(
                    not isinstance(value, dict) for value in saved_configs.values()
                ):
                    raise HTTPException(
                        status_code=500,
                        detail="Persisted risk configuration must map pairs to objects",
                    )
                for saved_pair, config in saved_configs.items():
                    normalized_saved_pair = str(saved_pair).replace("_", "/").upper()
                    saved_config = dict(config)
                    for obsolete_key in (
                        "globalSignalAuxiliaryTimeframe",
                        "globalSignalLongThresholdPercent",
                        "globalSignalShortThresholdPercent",
                        "globalSignalMinZoneCandles",
                    ):
                        saved_config.pop(obsolete_key, None)
                    if saved_config.get("trailingParameterMode") == "automatic":
                        legacy_automatic_trailing_mode_found = True
                    saved_config.pop("trailingParameterMode", None)
                    saved_config.pop("trailingAutoEnabledAt", None)
                    legacy_cross_source = saved_config.pop(
                        "globalSignalCrossSource", None
                    )
                    if (
                        legacy_cross_source is not None
                        and saved_config.get("globalSignalEnabled") is True
                    ):
                        RISK_CONFIG_RECOVERY_WARNINGS[normalized_saved_pair] = (
                            "Global Signal now uses confirmed close extrema with the configured order; "
                            "the saved EMA cross source is no longer used."
                        )
                        logger.warning(
                            "Removed legacy Global Signal EMA cross source for %s",
                            normalized_saved_pair,
                        )
                    for key in tuple(saved_config):
                        if key.startswith("autoSide") or key in {
                            "smaFilterTimeframe",
                            "smaFilterPeriod",
                        }:
                            saved_config.pop(key)
                    try:
                        saved_config["supertrendTimeframe"] = validate_supertrend_timeframe(
                            saved_config.get(
                                "supertrendTimeframe", DEFAULT_SUPERTREND_TIMEFRAME
                            )
                        )
                    except ValueError as exc:
                        raise HTTPException(
                            status_code=500,
                            detail=f"Persisted Supertrend chart settings are invalid: {exc}",
                        ) from exc
                    try:
                        saved_global_signal = validate_global_signal_settings(saved_config)
                    except ValueError as exc:
                        raise HTTPException(
                            status_code=500,
                            detail=f"Persisted Global Signal settings are invalid: {exc}",
                        ) from exc
                    saved_config.update({
                        "globalSignalEnabled": saved_global_signal["enabled"],
                        "globalSignalEma7FilterEnabled": saved_global_signal[
                            "ema7_filter_enabled"
                        ],
                        "globalSignalEntryMomentumFilterEnabled": (
                            saved_global_signal["entry_momentum_filter_enabled"]
                        ),
                        "globalSignalLossTrailingEnabled": (
                            saved_global_signal["loss_trailing_enabled"]
                        ),
                        "globalSignalPrimaryTimeframe": saved_global_signal["primary_timeframe"],
                        "globalSignalExtremaOrder": saved_global_signal["extrema_order"],
                        "globalSignalExitMode": saved_global_signal["exit_mode"],
                        "globalSignalEntryMode": saved_global_signal["entry_mode"],
                        "globalSignalEntryTrackingSeconds": saved_global_signal[
                            "entry_tracking_seconds"
                        ],
                    })
                    saved_config.pop("globalSignalRegimeTimeframe", None)
                    saved_config.pop("globalSignalEntryRetracementPips", None)
                    if (
                        saved_config.get("source") == "default-policy"
                        and str(saved_config.get("side", "")).upper() == "NONE"
                    ):
                        saved_config["side"] = "BOTH"
                    RISK_CONFIG_BY_PAIR[normalized_saved_pair] = saved_config
            risk_config_state_loaded = True
        normalized = pair.replace("_", "/").upper()
        defaults = {
            "pair": normalized,
            "leverage": "1x",
            "maxExposure": "10",
            "maxExposureMode": "margin_percent",
            "side": "BOTH",
            "supertrendTimeframe": DEFAULT_SUPERTREND_TIMEFRAME,
            **GLOBAL_SIGNAL_DEFAULTS,
            "stopLoss": None,
            "stopLossMode": "price",
            "trailingProfitBufferPips": "3",
            "takeProfit": None,
            "takeProfitMode": "price",
            "averageEntry": None,
            "averageEntryMode": "price",
            "maxAdds": "0",
            "source": "default-policy",
        }
        if normalized not in RISK_CONFIG_BY_PAIR:
            RISK_CONFIG_BY_PAIR[normalized] = defaults
        config = {**defaults, **RISK_CONFIG_BY_PAIR[normalized]}
        config.pop("globalSignalCrossSource", None)
        config.pop("units", None)
        config.pop("riskBudget", None)
        config.pop("riskBudgetMode", None)
        for key in tuple(config):
            if key.startswith("autoSide"):
                config.pop(key)
        for key in (
            "globalSignalAuxiliaryTimeframe",
            "globalSignalLongThresholdPercent",
            "globalSignalShortThresholdPercent",
            "globalSignalMinZoneCandles",
        ):
            config.pop(key, None)
        try:
            global_signal = validate_global_signal_settings(config)
        except ValueError as exc:
            raise HTTPException(
                status_code=500,
                detail=f"Risk Global Signal settings are invalid: {exc}",
            ) from exc
        config.update({
            "globalSignalEnabled": global_signal["enabled"],
            "globalSignalEma7FilterEnabled": global_signal[
                "ema7_filter_enabled"
            ],
            "globalSignalEntryMomentumFilterEnabled": (
                global_signal["entry_momentum_filter_enabled"]
            ),
            "globalSignalLossTrailingEnabled": (
                global_signal["loss_trailing_enabled"]
            ),
            "globalSignalPrimaryTimeframe": global_signal["primary_timeframe"],
            "globalSignalExtremaOrder": global_signal["extrema_order"],
            "globalSignalExitMode": global_signal["exit_mode"],
            "globalSignalEntryMode": global_signal["entry_mode"],
            "globalSignalEntryTrackingSeconds": global_signal[
                "entry_tracking_seconds"
            ],
        })
        config.pop("globalSignalRegimeTimeframe", None)
        config.pop("globalSignalEntryRetracementPips", None)
        if isinstance(config["maxExposure"], str):
            config["maxExposure"] = (
                config["maxExposure"].replace("$", "").replace(",", "").replace("%", "").strip()
            )
        RISK_CONFIG_BY_PAIR[normalized] = config
        return config

    def effective_risk_config_for_pair(pair: str) -> dict[str, object]:
        risk = dict(risk_config_for_pair(pair))
        portfolio_risk = load_portfolio_risk_state()
        risk["trailingActivationOffsetPips"] = portfolio_risk[
            "trailingActivationOffsetPips"
        ]
        risk["trailingGapPips"] = portfolio_risk["trailingGapPips"]
        risk["trailingTimeCycleMinutes"] = portfolio_risk[
            "trailingTimeCycleMinutes"
        ]
        risk["trailingProfitBufferPips"] = portfolio_risk[
            "trailingActivationOffsetPips"
        ]
        risk["trailingTimeCycleHours"] = portfolio_risk["trailingTimeCycleHours"]
        risk["globalStopLossMode"] = portfolio_risk["globalStopLossMode"]
        risk["globalStopLossPercent"] = portfolio_risk["globalStopLossPercent"]
        risk["globalStopLossScale"] = portfolio_risk["globalStopLossScale"]
        risk["highRiskFilterEnabled"] = portfolio_risk["highRiskFilterEnabled"]
        risk["maxAggregateStopRiskPercent"] = portfolio_risk[
            "maxAggregateStopRiskPercent"
        ]
        if portfolio_risk["globalStopLossMode"] == "fixed_percent":
            risk["stopLoss"] = portfolio_risk["globalStopLossPercent"]
            risk["stopLossMode"] = "percent"
            risk["stopLossOverride"] = False
            risk["stopLossSource"] = "portfolio-global-fixed-percent"
            risk.pop("stopLossIssue", None)
            return risk
        if portfolio_risk["globalStopLossMode"] == "automatic_ema":
            risk["stopLoss"] = None
            risk["stopLossMode"] = "price"
            risk["stopLossOverride"] = False
            risk["stopLossSource"] = "portfolio-automatic-ema"
            risk.pop("stopLossIssue", None)
            return risk
        stop_loss_override = risk.get("stopLossOverride")
        if not isinstance(stop_loss_override, bool):
            stop_loss_override = (
                risk.get("source") == "operator-config"
                and bool(str(risk.get("stopLoss") or "").strip())
            )
        risk["stopLossOverride"] = stop_loss_override
        if stop_loss_override:
            risk["stopLossSource"] = "operator-config"
            return risk

        revision = approved_runtime_revision(pair)
        hyperopt = revision.get("hyperopt") if isinstance(revision, dict) else None
        approved_stop_loss = hyperopt.get("stopLoss") if isinstance(hyperopt, dict) else None
        if isinstance(approved_stop_loss, dict):
            mode = approved_stop_loss.get("mode")
            try:
                value = Decimal(str(approved_stop_loss.get("value", "")))
            except (InvalidOperation, TypeError, ValueError):
                value = Decimal(0)
            if mode in {"pips", "percent"} and value.is_finite() and value > 0:
                risk["stopLoss"] = format(value, "f")
                risk["stopLossMode"] = mode
                risk["stopLossSource"] = "approved-hyperopt"
                return risk
            risk["stopLossIssue"] = (
                f"Approved Hyperopt stop loss for {normalize_pair(pair)} cannot be used "
                "automatically; set a positive pips or percent stop loss in Risk controls"
            )
        else:
            risk["stopLossSource"] = "default-policy"
        return risk

    async def account_global_stop_loss_price(
        client: OandaClient,
        instrument: str,
        side: str,
        reference_price: Decimal | None = None,
    ) -> str | None:
        config = load_portfolio_risk_state()
        stop_mode = str(config["globalStopLossMode"])
        instruments = await client.get_instruments((instrument,))
        if not instruments:
            raise HTTPException(
                status_code=503,
                detail=f"OANDA instrument metadata is unavailable for {instrument}",
            )
        metadata = instruments[0]
        if reference_price is None:
            prices = await client.get_prices((instrument,))
            if not prices:
                raise HTTPException(
                    status_code=503,
                    detail=f"OANDA market price is unavailable for {instrument}",
                )
            quote = prices[0]
            reference_price = quote.ask if side == "BUY" else quote.bid
        if not reference_price.is_finite() or reference_price <= 0:
            raise HTTPException(
                status_code=503,
                detail=f"OANDA returned an invalid entry price for {instrument}",
            )
        if stop_mode == "automatic_ema":
            try:
                candles = await client.get_candles(instrument, "D", count=31)
                band = calculate_daily_ema_band(candles)
            except ValueError as exc:
                raise HTTPException(
                    status_code=503,
                    detail=f"Daily EMA(5) stop is unavailable for {instrument}: {exc}",
                ) from exc
            stop_percent = band.range_percent * Decimal(
                str(config["globalStopLossScale"])
            )
        else:
            stop_percent = Decimal(str(config["globalStopLossPercent"]))
        stop_price = calculate_percent_stop_price(
            instrument=metadata,
            side=side,
            entry_price=reference_price,
            stop_percent=stop_percent,
        )
        return format(stop_price, f".{metadata.display_precision}f")

    async def enforce_aggregate_stop_risk_filter(
        client: OandaClient,
        *,
        instrument: str,
        side: str,
        units: int,
        entry_price: Decimal,
        stop_loss: object,
        order_source: str,
        username: str,
        role: str,
    ) -> None:
        config = load_portfolio_risk_state()
        if not config["highRiskFilterEnabled"]:
            return
        try:
            stop_price = (
                Decimal(str(stop_loss))
                if stop_loss is not None and str(stop_loss).strip()
                else None
            )
        except (InvalidOperation, TypeError, ValueError) as exc:
            raise HTTPException(
                status_code=400,
                detail="Protective stop price must be a number",
            ) from exc

        try:
            account = await client.get_account_summary()
            assessment = await calculate_live_aggregate_stop_risk(
                client,
                account_nav=account.nav,
                account_currency=account.currency,
                max_risk_percent=Decimal(
                    str(config["maxAggregateStopRiskPercent"])
                ),
                candidate=CandidateStopRisk(
                    instrument=instrument,
                    side=side,
                    units=units,
                    entry_price=entry_price,
                    stop_price=stop_price,
                ),
            )
        except (OandaAPIError, RiskFilterUnavailable, ValueError) as exc:
            reason = f"Aggregate stop risk could not be verified: {exc}"
            queue_email_notification(
                "risk_filter_rejected",
                "High-risk order rejected",
                {
                    "Pair": instrument.replace("_", "/"),
                    "Side": side,
                    "Units": units,
                    "Order type": order_source,
                    "Reason": reason,
                    "Time": datetime.now(UTC).isoformat(),
                },
            )
            record_audit_event(
                "risk.aggregate_stop_filter",
                details={
                    "instrument": instrument,
                    "side": side,
                    "units": units,
                    "source": order_source,
                    "reason": reason,
                    "status": "rejected",
                },
                username=username,
                role=role,
                allowed=False,
            )
            raise HTTPException(status_code=503, detail=reason) from exc

        if not assessment.blocked:
            return
        reason = assessment.reason or "The aggregate stop-risk limit was exceeded."
        queue_email_notification(
            "risk_filter_rejected",
            "High-risk order rejected",
            {
                "Pair": instrument.replace("_", "/"),
                "Side": side,
                "Units": units,
                "Order type": order_source,
                "Projected risk": (
                    f"{assessment.risk_amount:.2f}"
                    if assessment.risk_amount is not None
                    else "Unbounded"
                ),
                "Risk limit": f"{assessment.limit_amount:.2f}",
                "Reason": reason,
                "Time": datetime.now(UTC).isoformat(),
            },
        )
        record_audit_event(
            "risk.aggregate_stop_filter",
            details={
                "instrument": instrument,
                "side": side,
                "units": units,
                "source": order_source,
                "riskAmount": (
                    str(assessment.risk_amount)
                    if assessment.risk_amount is not None
                    else None
                ),
                "limitAmount": str(assessment.limit_amount),
                "reason": reason,
                "status": "rejected",
            },
            username=username,
            role=role,
            allowed=False,
        )
        raise HTTPException(status_code=403, detail=reason)

    def read_strategy_execution_state() -> dict[str, object]:
        if not strategy_execution_state_path.exists():
            return {
                "enabled": False,
                "lastProcessed": {},
                "globalSignalLastProcessed": {},
                "globalSignalPendingEntries": {},
                "globalSignalEntryTracking": {},
                "globalSignalEntryTrackingHistory": [],
                "globalSignalEntryBreakevenPending": [],
                "globalSignalEntryBreakeven": {
                    "sampleCount": 0,
                    "totalElapsedSeconds": 0,
                    "averageElapsedSeconds": 0,
                    "updatedAt": None,
                },
                "results": [],
            }
        try:
            payload = json.loads(strategy_execution_state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            logger.exception("Could not read automatic strategy execution state")
            raise HTTPException(
                status_code=500,
                detail=f"Automatic strategy execution state is unavailable: {exc}",
            ) from exc
        if not isinstance(payload, dict):
            raise HTTPException(
                status_code=500,
                detail="Automatic strategy execution state must be a JSON object",
            )
        payload.setdefault("enabled", False)
        payload.setdefault("lastProcessed", {})
        payload.setdefault("globalSignalLastProcessed", {})
        payload.setdefault("globalSignalPendingEntries", {})
        payload.setdefault("globalSignalEntryTracking", {})
        payload.setdefault("globalSignalEntryTrackingHistory", [])
        payload.setdefault("globalSignalEntryBreakevenPending", [])
        payload.setdefault("globalSignalEntryBreakeven", {
            "sampleCount": 0,
            "totalElapsedSeconds": 0,
            "averageElapsedSeconds": 0,
            "updatedAt": None,
        })
        payload.setdefault("entryRetries", {})
        payload.setdefault("results", [])
        payload.setdefault("preCloseProtectionEnabled", False)
        payload.setdefault("marketOpenProtectionEnabled", False)
        tracking = payload["globalSignalEntryTracking"]
        tracking_history = payload["globalSignalEntryTrackingHistory"]

        def valid_entry_tracking(value: object) -> bool:
            if not isinstance(value, dict):
                return False
            if (
                value.get("status")
                not in {"tracking", "triggered", "expired", "cancelled"}
                or value.get("side") not in {"LONG", "SHORT"}
                or any(
                    not isinstance(value.get(field), str)
                    for field in (
                        "pair",
                        "instrument",
                        "signalTime",
                        "startedAt",
                        "quoteTime",
                        "currentPrice",
                        "bestPrice",
                        "triggerPrice",
                        "pipSize",
                        "settingsKey",
                    )
                )
                or (
                    "expiresAt" in value
                    and not isinstance(value.get("expiresAt"), str)
                )
                or (
                    "entrySpread" in value
                    and not isinstance(value.get("entrySpread"), str)
                )
                or (
                    "trackingSeconds" in value
                    and (
                        isinstance(value.get("trackingSeconds"), bool)
                        or not isinstance(value.get("trackingSeconds"), int)
                    )
                )
                or isinstance(value.get("displayPrecision"), bool)
                or not isinstance(value.get("displayPrecision"), int)
            ):
                return False
            samples = value.get("samples")
            if (
                not isinstance(samples, list)
                or len(samples) > 256
                or any(
                    not isinstance(sample, dict)
                    or any(
                        not isinstance(sample.get(field), str)
                        for field in ("time", "price", "bestPrice", "triggerPrice")
                    )
                    for sample in samples
                )
            ):
                return False
            for flag in ("replacementRequested", "fallbackEntryAttempted"):
                if flag in value and not isinstance(value[flag], bool):
                    return False
            replacement_count = value.get("replacementCount", 0)
            if (
                isinstance(replacement_count, bool)
                or not isinstance(replacement_count, int)
                or not 0 <= replacement_count <= 1
            ):
                return False
            minute_history = value.get("minuteHistory", [])
            if not isinstance(minute_history, list) or any(
                not isinstance(candle, dict)
                or any(
                    not isinstance(candle.get(field), str)
                    for field in ("time", "high", "low")
                )
                for candle in minute_history
            ):
                return False
            estimate = value.get("breakevenEstimate")
            if estimate is not None:
                if (
                    not isinstance(estimate, dict)
                    or estimate.get("status")
                    not in {"reached", "not_reached", "unavailable"}
                ):
                    return False
                elapsed = estimate.get("elapsedSeconds")
                if elapsed is not None and (
                    isinstance(elapsed, bool)
                    or not isinstance(elapsed, int)
                    or elapsed < 0
                ):
                    return False
                if estimate.get("status") == "reached" and (
                    elapsed is None
                    or not isinstance(estimate.get("reachedAt"), str)
                    or not isinstance(estimate.get("targetPrice"), str)
                    or not isinstance(estimate.get("checkedAt"), str)
                ):
                    return False
            return True

        if (
            not isinstance(tracking, dict)
            or not isinstance(tracking_history, list)
            or len(tracking_history) > 50
            or any(not valid_entry_tracking(item) for item in tracking_history)
            or any(
                not isinstance(key, str) or not valid_entry_tracking(value)
                for key, value in tracking.items()
            )
        ):
            raise HTTPException(
                status_code=500,
                detail="Automatic Global Signal entry-tracking state is invalid",
            )
        breakeven_pending = payload["globalSignalEntryBreakevenPending"]
        breakeven_summary = payload["globalSignalEntryBreakeven"]

        def valid_breakeven_candidate(item: object) -> bool:
            return (
                isinstance(item, dict)
                and item.get("side") in {"LONG", "SHORT"}
                and item.get("status")
                in {"triggered", "expired", "cancelled"}
                and all(
                    isinstance(item.get(field), str)
                    for field in (
                        "pair",
                        "instrument",
                        "signalTime",
                        "completedAt",
                        "currentPrice",
                        "pipSize",
                    )
                )
                and (
                    "entrySpread" not in item
                    or isinstance(item.get("entrySpread"), str)
                )
            )
        if (
            not isinstance(breakeven_pending, list)
            or any(not valid_breakeven_candidate(item) for item in breakeven_pending)
            or not isinstance(breakeven_summary, dict)
            or any(
                isinstance(breakeven_summary.get(field), bool)
                or not isinstance(breakeven_summary.get(field), int)
                or breakeven_summary[field] < 0
                for field in (
                    "sampleCount",
                    "totalElapsedSeconds",
                    "averageElapsedSeconds",
                )
            )
            or (
                breakeven_summary.get("updatedAt") is not None
                and not isinstance(breakeven_summary.get("updatedAt"), str)
            )
        ):
            raise HTTPException(
                status_code=500,
                detail="Automatic Global Signal breakeven state is invalid",
            )
        return payload
    def write_strategy_execution_state(state: dict[str, object]) -> None:
        strategy_execution_state_path.parent.mkdir(parents=True, exist_ok=True)
        temporary_path = strategy_execution_state_path.with_suffix(".tmp")
        temporary_path.write_text(
            json.dumps(state, indent=2, default=str) + "\n",
            encoding="utf-8",
        )
        temporary_path.replace(strategy_execution_state_path)

    def cancel_global_signal_trackers(
        state: dict[str, object],
        reason: str,
    ) -> None:
        tracking = state.get("globalSignalEntryTracking", {})
        if not isinstance(tracking, dict):
            raise ValueError("Automatic Global Signal entry-tracking state is invalid")
        completed_at = datetime.now(timezone.utc).isoformat()
        for tracker in tracking.values():
            if isinstance(tracker, dict) and tracker.get("status") == "tracking":
                tracker["status"] = "cancelled"
                tracker["completedAt"] = completed_at
                tracker["cancelReason"] = reason

    async def cancel_tracked_entry_orders(state: dict[str, object]) -> None:
        entry_retries = state.get("entryRetries", {})
        if not isinstance(entry_retries, dict):
            raise ValueError("Automatic strategy entry retry state must be a JSON object")
        if not entry_retries:
            return
        settings = OandaSettings.from_environment()
        if not settings.token or not settings.account_id:
            raise ValueError("Cannot cancel tracked OANDA entry orders without account credentials")
        async with OandaClient(
            settings.token,
            settings.account_id,
            environment=settings.environment,
        ) as client:
            pending_ids = {
                str(order.get("id", "")) for order in await client.get_pending_orders()
            }
            for retry in entry_retries.values():
                if not isinstance(retry, dict):
                    raise ValueError("Automatic strategy entry retry record is invalid")
                order_id = str(retry.get("orderId", ""))
                if not order_id:
                    raise ValueError("Automatic strategy entry retry has no OANDA order id")
                if order_id in pending_ids:
                    await client.cancel_order(order_id)
        state["entryRetries"] = {}
        write_strategy_execution_state(state)

    async def stop_strategy_execution() -> bool:
        state = read_strategy_execution_state()
        was_enabled = state.get("enabled") is True or state.get("pendingStart") is True
        state["enabled"] = False
        state["pendingStart"] = False
        cancel_global_signal_trackers(state, "automation_stopped")
        write_strategy_execution_state(state)
        current_task = app.state.strategy_execution_task
        if current_task is not None and not current_task.done():
            was_enabled = True
            current_task.cancel()
            try:
                await current_task
            except asyncio.CancelledError:
                pass
            app.state.strategy_execution_task = None
            state = read_strategy_execution_state()
            state["enabled"] = False
            state["pendingStart"] = False
            cancel_global_signal_trackers(state, "automation_stopped")
            write_strategy_execution_state(state)
        await cancel_tracked_entry_orders(state)
        return was_enabled

    async def auto_execution_cycle() -> list[dict[str, object]]:
        settings = OandaSettings.from_environment()
        portfolio_settings = load_portfolio_risk_state()
        setup_path, _ = resolve_setup_paths()
        setup = load_forex_config(setup_path)
        if not settings.token or not settings.account_id:
            raise ValueError("Complete and confirm the OANDA account in Setup first")
        if settings.environment.value not in {"practice", "live"}:
            raise ValueError("Setup must select the Practice or Live account")
        pair_issues = automatic_execution_pair_issues(settings)
        instruments = tuple(
            instrument
            for instrument in settings.instruments
            if not pair_issues.get(instrument.replace("_", "/").upper())
        )
        settings = replace(settings, instruments=instruments)
        state = read_strategy_execution_state()
        risk_configs = {
            instrument.replace("_", "/").upper(): dict(
                effective_risk_config_for_pair(instrument.replace("_", "/"))
            )
            for instrument in instruments
        }
        last_processed = state.get("lastProcessed", {})
        if not isinstance(last_processed, dict):
            last_processed = {}
        global_signal_last_processed = state.get("globalSignalLastProcessed", {})
        if not isinstance(global_signal_last_processed, dict):
            raise ValueError("Automatic Global Signal processing state must be a JSON object")
        global_signal_pending_entries = state.get("globalSignalPendingEntries", {})
        if not isinstance(global_signal_pending_entries, dict) or any(
            not isinstance(value, dict)
            for value in global_signal_pending_entries.values()
        ):
            raise ValueError("Automatic Global Signal pending-entry state is invalid")
        global_signal_entry_tracking = state.get("globalSignalEntryTracking", {})
        if not isinstance(global_signal_entry_tracking, dict) or any(
            not isinstance(value, dict)
            for value in global_signal_entry_tracking.values()
        ):
            raise ValueError("Automatic Global Signal entry-tracking state is invalid")
        global_signal_entry_tracking_history = state.get(
            "globalSignalEntryTrackingHistory",
            [],
        )
        if not isinstance(global_signal_entry_tracking_history, list):
            raise ValueError("Automatic Global Signal entry-tracking history is invalid")
        global_signal_entry_breakeven_pending = state.get(
            "globalSignalEntryBreakevenPending",
            [],
        )
        if (
            not isinstance(global_signal_entry_breakeven_pending, list)
            or any(
                not isinstance(value, dict)
                for value in global_signal_entry_breakeven_pending
            )
        ):
            raise ValueError("Automatic Global Signal breakeven queue is invalid")
        global_signal_entry_breakeven = state.get(
            "globalSignalEntryBreakeven",
            {
                "sampleCount": 0,
                "totalElapsedSeconds": 0,
                "averageElapsedSeconds": 0,
                "updatedAt": None,
            },
        )
        if not isinstance(global_signal_entry_breakeven, dict):
            raise ValueError("Automatic Global Signal breakeven summary is invalid")
        entry_retries = state.get("entryRetries", {})
        if not isinstance(entry_retries, dict):
            raise ValueError("Automatic strategy entry retry state must be a JSON object")

        def checkpoint() -> None:
            state["lastProcessed"] = last_processed
            state["globalSignalLastProcessed"] = global_signal_last_processed
            state["globalSignalPendingEntries"] = global_signal_pending_entries
            state["globalSignalEntryTracking"] = global_signal_entry_tracking
            state["globalSignalEntryTrackingHistory"] = global_signal_entry_tracking_history
            state["globalSignalEntryBreakevenPending"] = (
                global_signal_entry_breakeven_pending
            )
            state["globalSignalEntryBreakeven"] = global_signal_entry_breakeven
            state["entryRetries"] = entry_retries
            write_strategy_execution_state(state)

        async with OandaClient(
            settings.token,
            settings.account_id,
            environment=settings.environment,
        ) as client:
            if state.get("preCloseProtectionEnabled") is True:
                pre_close_result = await prepare_for_market_close(client)
                if pre_close_result is not None:
                    errors = pre_close_result["errors"]
                    result: dict[str, object] = {
                        **pre_close_result,
                        "pair": "ALL",
                        "timeframe": "—",
                        "status": "blocked" if errors else "pre_close_protection",
                        "reason": (
                            "Pre-close protection failed; new strategy entries were blocked. "
                            + "; ".join(str(error) for error in errors)
                            if errors
                            else (
                                "New entries paused until "
                                f"{pre_close_result['nextMarketCloseAt']}; cancelled "
                                f"{len(pre_close_result['cancelledOrderIds'])} pending orders and "
                                f"tightened {len(pre_close_result['tightenedTradeIds'])} profitable trades."
                            )
                        ),
                    }
                    return [result]
            if (
                state.get("marketOpenProtectionEnabled") is True
                and market_open_cooldown()["active"] is True
            ):
                cooldown = market_open_cooldown()
                return [{
                    "pair": "ALL",
                    "timeframe": "—",
                    "status": "market_open_cooldown",
                    "reason": "Automatic entries are paused for the first hour after weekly FX market open to avoid reopening volatility and stale holiday candles.",
                    "cooldownUntil": cooldown["cooldownUntil"],
                }]
            inverse_entry_enabled = portfolio_settings["inverseTrailingEntryEnabled"]
            inverse_entry_wait = portfolio_settings["inverseTrailingEntryWaitMinutes"]
            if not isinstance(inverse_entry_enabled, bool) or (
                isinstance(inverse_entry_wait, bool)
                or not isinstance(inverse_entry_wait, int)
            ):
                raise HTTPException(
                    status_code=500,
                    detail="Saved account-wide inverse trailing entry settings are invalid",
                )
            trailing_trade_states = app.state.trailing_direction_state.get("trades")
            if not isinstance(trailing_trade_states, dict) or any(
                not isinstance(trade_state, dict)
                for trade_state in trailing_trade_states.values()
            ):
                raise HTTPException(
                    status_code=500,
                    detail="Saved trailing trade state is invalid",
                )
            executor = OandaAutoStrategyExecutor(
                client,
                settings,
                setup,
                risk_configs,
                last_processed=last_processed,
                global_signal_last_processed=global_signal_last_processed,
                global_signal_pending_entries=global_signal_pending_entries,
                global_signal_entry_tracking=global_signal_entry_tracking,
                global_signal_entry_tracking_history=global_signal_entry_tracking_history,
                global_signal_entry_breakeven_pending=(
                    global_signal_entry_breakeven_pending
                ),
                global_signal_entry_breakeven=global_signal_entry_breakeven,
                entry_retries=entry_retries,
                trailing_trade_states=trailing_trade_states,
                persist_trailing_trade_states=persist_trailing_direction_state,
                checkpoint=checkpoint,
                pre_close_protection_enabled=state.get("preCloseProtectionEnabled") is True,
                entry_price_source=str(portfolio_settings["entryPriceSource"]),
                order_book_level=int(portfolio_settings["orderBookLevel"]),
                inverse_trailing_entry_enabled=inverse_entry_enabled,
                inverse_trailing_entry_wait_minutes=inverse_entry_wait,
            )
            await executor.update_global_signal_entry_breakeven()
            if not instruments:
                return []
            results = await executor.run_cycle()
            if portfolio_settings["cancelCorrelatedOrdersOnFill"]:
                filled_pairs = [
                    {"instrument": str(result["pair"]).replace("/", "_")}
                    for result in results
                    if result.get("status") == "filled" and result.get("pair")
                ]
                if filled_pairs:
                    try:
                        await cancel_correlated_pending_orders(client, filled_pairs)
                    except (OandaAPIError, ValueError):
                        logger.exception(
                            "Automatic OANDA trade filled, but correlated pending orders could not be checked"
                        )
            return results

    def automatic_execution_pair_issues(
        settings: OandaSettings,
    ) -> dict[str, list[str]]:
        setup_path, _ = resolve_setup_paths()
        setup = load_forex_config(setup_path)
        approved = setup.get("pair_approved_revisions", {})
        strategies = setup.get("pair_strategies", {})
        timeframes = setup.get("pair_timeframes", {})
        pair_issues: dict[str, list[str]] = {}
        available_strategy_classes = {item.name for item in discover_strategy_files()}
        for instrument in settings.instruments:
            pair_key = instrument.upper().replace("/", "_")
            pair = instrument.replace("_", "/").upper()
            issues: list[str] = []
            revision = approved.get(pair_key) if isinstance(approved, dict) else None
            if (
                not isinstance(revision, dict)
                or revision.get("pair") != pair
                or revision.get("strategyClass")
                != (strategies.get(pair_key) if isinstance(strategies, dict) else None)
                or not revision.get("timeframe")
                or freqtrade_timeframe(str(revision.get("timeframe", "")))
                != freqtrade_timeframe(
                    str(timeframes.get(pair_key, "")) if isinstance(timeframes, dict) else ""
                )
            ):
                issues.append(
                    f"{pair} needs a current approved strategy revision"
                )
            else:
                approved_strategy_class = str(revision.get("strategyClass"))
                if approved_strategy_class not in available_strategy_classes:
                    issues.append(
                        f"{pair} approved strategy {approved_strategy_class} is missing "
                        "from the strategies folder; approve an available strategy"
                    )
            risk = effective_risk_config_for_pair(pair)
            automatic_ema_stop = (
                risk.get("stopLossSource") == "portfolio-automatic-ema"
            )
            if not automatic_ema_stop and not risk.get("stopLoss"):
                issues.append(
                    str(
                        risk.get("stopLossIssue")
                        or f"Configure a stop loss for {pair} in Risk controls"
                    )
                )
            elif not automatic_ema_stop:
                try:
                    stop_loss_value = Decimal(str(risk["stopLoss"]))
                except (InvalidOperation, TypeError, ValueError):
                    stop_loss_value = Decimal(0)
                if (
                    not stop_loss_value.is_finite()
                    or stop_loss_value <= 0
                    or risk.get("stopLossMode") not in {"price", "pips", "percent"}
                ):
                    issues.append(
                        f"Configure a valid positive price, pips, or percent stop loss for {pair}"
                    )
            if str(risk.get("side", "NONE")).upper() not in {
                "LONG",
                "SHORT",
                "BOTH",
                "NONE",
                "AUTO",
            }:
                issues.append(
                    f"Configure an allowed entry side for {pair} in Risk controls"
                )
            elif str(risk.get("side", "")).upper() == "AUTO":
                try:
                    supertrend_filter_settings(risk)
                except ValueError:
                    issues.append(
                        f"Configure a valid Supertrend chart timeframe for {pair}"
                    )
            if not risk.get("maxExposure"):
                issues.append(f"Configure maximum exposure for {pair}")
            pair_issues[pair] = issues
        return pair_issues

    def current_execution_results(
        results: object, settings: OandaSettings | None
    ) -> list[object]:
        """Hide blocked results for pairs whose readiness is now reported by pair status."""
        if not isinstance(results, list):
            return []
        if settings is None:
            return results
        pair_issues = automatic_execution_pair_issues(settings)
        return [
            result
            for result in results
            if not (
                isinstance(result, dict)
                and result.get("status") == "blocked"
                and result.get("pair") != "ALL"
                and (
                    result.get("pair") not in pair_issues
                    or pair_issues[str(result.get("pair"))]
                )
            )
        ]

    def automatic_execution_pair_statuses(
        settings: OandaSettings | None,
        *,
        enabled: bool,
        worker_running: bool,
    ) -> list[dict[str, object]]:
        if settings is None:
            return []
        pair_issues = automatic_execution_pair_issues(settings)
        statuses: list[dict[str, object]] = []
        for instrument in settings.instruments:
            pair = instrument.replace("_", "/").upper()
            issues = pair_issues.get(pair, [])
            is_ready = not issues
            is_running = is_ready and enabled and worker_running
            reasons = list(issues)
            if is_ready and not enabled:
                reasons.append("Automatic execution is disabled")
            elif is_ready and enabled and not worker_running:
                reasons.append("Automatic execution worker is not running")
            statuses.append(
                {
                    "pair": pair,
                    "ready": is_ready,
                    "status": "running" if is_running else "stopped",
                    "reasons": reasons,
                }
            )
        return statuses

    def automatic_execution_preflight_issues(
        settings: OandaSettings,
    ) -> list[str]:
        preflight_issues: list[str] = []
        pair_issues = automatic_execution_pair_issues(settings)
        if not settings.instruments:
            preflight_issues.append("Configure at least one trading pair in Setup")
        elif not any(not issues for issues in pair_issues.values()):
            preflight_issues.extend(
                issue for issues in pair_issues.values() for issue in issues
            )

        runtime_state_path = Path("user_data/oanda/runtime-state.json")
        if runtime_state_path.exists():
            try:
                runtime_state = json.loads(runtime_state_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                logger.exception("Could not read runtime state during auto-execution preflight")
                preflight_issues.append(f"Runtime control state is unavailable: {exc}")
            else:
                if runtime_state.get("state") != "running":
                    preflight_issues.append(
                        "Resume runtime controls before enabling strategy execution"
                    )
        return preflight_issues

    async def auto_execution_loop() -> None:
        while True:
            state = read_strategy_execution_state()
            pending_start = state.get("pendingStart") is True
            if state.get("enabled") is not True and not pending_start:
                return
            if pending_start:
                try:
                    settings = OandaSettings.from_environment()
                    issues = automatic_execution_preflight_issues(settings)
                except (ValueError, HTTPException) as exc:
                    issues = [str(getattr(exc, "detail", exc))]
                if issues:
                    state["enabled"] = False
                    state["lastError"] = "Waiting for setup readiness: " + "; ".join(issues)
                    write_strategy_execution_state(state)
                    await asyncio.sleep(STRATEGY_EXECUTION_PENDING_CHECK_INTERVAL)
                    continue
                state["pendingStart"] = False
                state["enabled"] = True
                state["lastError"] = None
                state["startedAt"] = datetime.now(timezone.utc).isoformat()
                write_strategy_execution_state(state)
            runtime_state_path = Path("user_data/oanda/runtime-state.json")
            if runtime_state_path.exists():
                try:
                    runtime_state = json.loads(runtime_state_path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError) as exc:
                    logger.exception("Could not read runtime execution gate")
                    state["lastError"] = f"Runtime gate unavailable: {exc}"
                    write_strategy_execution_state(state)
                    await asyncio.sleep(5)
                    continue
                if runtime_state.get("state") == "stopped":
                    state["enabled"] = False
                    cancel_global_signal_trackers(state, "runtime_stopped")
                    state["lastError"] = "Stopped from runtime controls"
                    write_strategy_execution_state(state)
                    return
                if runtime_state.get("state") == "paused":
                    await asyncio.sleep(1)
                    continue

            try:
                results = await auto_execution_cycle()
                state = read_strategy_execution_state()
                visible_results = [
                    result
                    for result in results
                    if result.get("status") != "already_processed"
                ]
                current_pairs = {result.get("pair") for result in visible_results}
                previous_results = [
                    result
                    for result in state.get("results", [])
                    if isinstance(result, dict)
                    and result.get("status") != "already_processed"
                    and not (
                        result.get("status")
                        in {"blocked", "entry_pending", "entry_repriced", "entry_cancelled"}
                        and result.get("pair") in current_pairs
                    )
                ]
                latest_status_by_pair: dict[object, object] = {}
                for previous in previous_results:
                    latest_status_by_pair.setdefault(previous.get("pair"), previous.get("status"))
                # A closed market repeats every cycle; keep one entry until the state changes.
                visible_results = [
                    result
                    for result in visible_results
                    if not (
                        result.get("status") == "market_closed"
                        and latest_status_by_pair.get(result.get("pair")) == "market_closed"
                    )
                ]
                state["results"] = (visible_results + previous_results)[:50]
                state["lastError"] = None
                state["lastCycleAt"] = datetime.now(timezone.utc).isoformat()
                write_strategy_execution_state(state)
                for result in results:
                    status = result.get("status")
                    if status in {"entry_pending", "entry_repriced"} and (
                        status == "entry_repriced" or "fallbackPrice" in result
                    ):
                        record_audit_event(
                            "strategy.auto_order",
                            details=result,
                            username="system",
                            role="system",
                            allowed=True,
                        )
                    if status == "filled":
                        track_trade_for_close_notifications(
                            str(result["tradeId"]) if result.get("tradeId") else None,
                            "auto_trade_closed",
                            str(result.get("pair", "—")).replace("/", "_"),
                        )
                        queue_email_notification(
                            "auto_trade_opened",
                            "Automatic trade opened",
                            {
                                "Pair": result.get("pair", "—"),
                                "Side": result.get("signal", "—"),
                                "Units": result.get("units", "—"),
                                "Entry price": result.get(
                                    "fillPrice", result.get("entryPrice", "—")
                                ),
                                "Order ID": result.get("orderId", "—"),
                                "Time": state["lastCycleAt"],
                            },
                        )
                    elif status == "blocked" and result.get("riskFilterRejected") is True:
                        queue_email_notification(
                            "risk_filter_rejected",
                            "Aggregate stop-risk filter rejected a trade",
                            {
                                "Pair": result.get("pair", "—"),
                                "Signal": result.get("signal", "—"),
                                "Units": result.get("units", "—"),
                                "Reason": result.get(
                                    "reason",
                                    "The aggregate stop-risk limit was exceeded.",
                                ),
                                "Time": state["lastCycleAt"],
                            },
                        )
                    elif status in {"not_filled", "close_not_filled", "blocked"} and not (
                        is_market_closed_reason(result.get("reason", ""))
                    ):
                        queue_email_notification(
                            "auto_trade_failed",
                            "Automatic trade was not completed",
                            {
                                "Pair": result.get("pair", "—"),
                                "Side": result.get("signal", "—"),
                                "Status": status,
                                "Reason": result.get("reason", "No broker fill was confirmed."),
                                "Time": state["lastCycleAt"],
                            },
                        )
                    if "nextMarketCloseAt" in result:
                        record_audit_event(
                            "strategy.pre_close_protection",
                            details=result,
                            username="system",
                            role="system",
                            allowed=not bool(result.get("errors")),
                        )
                    if result.get("status") not in {
                        "filled",
                        "not_filled",
                        "closed",
                        "close_not_filled",
                    }:
                        continue
                    record_audit_event(
                        "strategy.auto_order",
                        details=result,
                        username="system",
                        role="system",
                        allowed=result.get("status") in {"filled", "closed"},
                    )
                    if result.get("status") == "filled":
                        ORDER_HISTORY.insert(
                            0,
                            {
                                "id": result.get("orderId"),
                                "symbol": result.get("pair"),
                                "side": "BUY" if result.get("signal") == "long" else "SELL",
                                "volume": str(abs(int(result.get("units", 0)))),
                                "status": "Filled",
                                "createdAt": state["lastCycleAt"],
                                "risk": "strategy policy",
                                "source": "auto",
                            },
                        )
                        del ORDER_HISTORY[100:]
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.exception("Automatic strategy execution cycle failed")
                state = read_strategy_execution_state()
                state["lastError"] = str(exc)
                state["lastCycleAt"] = datetime.now(timezone.utc).isoformat()
                write_strategy_execution_state(state)
                if not is_market_closed_reason(exc):
                    queue_email_notification(
                        "auto_execution_error",
                        "Automatic execution cycle failed",
                        {
                            "Reason": str(exc),
                            "Time": state["lastCycleAt"],
                        },
                    )
            await asyncio.sleep(15)

    def reset_pair_research_state(pair: str, strategy_class: str, timeframe: str) -> None:
        normalized = pair.replace("_", "/").upper()
        scope_key = hyperopt_scope(normalized, strategy_class, timeframe)
        PENDING_HYPEROPT_RESULTS.pop(scope_key, None)
        HYPEROPT_REPORTS.pop(scope_key, None)
        HYPEROPT_JOBS.pop(scope_key, None)
        BACKTEST_HISTORY[:] = [
            item
            for item in BACKTEST_HISTORY
            if not (
                item.get("pair") == normalized
                and item.get("timeframe", "").upper() == timeframe.upper()
                and item.get("strategy") == strategy_class
            )
        ]

    def resolve_history_request(
        payload: dict, timeframe: str, *, max_candles: int | None = 10000
    ) -> tuple[str, int]:
        mode = str(payload.get("historyMode", "candles")).lower()
        value = max(1, int(payload.get("historyValue", payload.get("steps", 250))))
        if mode == "candles":
            return mode, value if max_candles is None else min(value, max_candles)
        if mode != "days":
            raise HTTPException(status_code=400, detail="historyMode must be candles or days")
        try:
            normalized_timeframe = freqtrade_timeframe(timeframe)
            timeframe_seconds = (
                30 * 86400
                if normalized_timeframe == "1M"
                else timeframe_to_seconds(normalized_timeframe)
            )
        except ValueError as exc:
            raise HTTPException(
                status_code=400, detail=f"Days history is unsupported for timeframe {timeframe}"
            ) from exc
        requested_candles = (value * 86400 + timeframe_seconds - 1) // timeframe_seconds
        return mode, (
            requested_candles
            if max_candles is None
            else min(requested_candles, max_candles)
        )

    def resolve_date_range_request(payload: dict) -> tuple[datetime, datetime]:
        try:
            start_date = date.fromisoformat(str(payload.get("startDate", "")))
            end_date = date.fromisoformat(str(payload.get("endDate", "")))
        except ValueError as exc:
            raise HTTPException(
                status_code=400,
                detail="Date range requires valid startDate and endDate values",
            ) from exc
        if start_date > end_date:
            raise HTTPException(status_code=400, detail="startDate must not be after endDate")
        start = datetime.combine(start_date, datetime.min.time(), tzinfo=UTC)
        requested_end = datetime.combine(
            end_date + timedelta(days=1), datetime.min.time(), tzinfo=UTC
        )
        end = min(requested_end, datetime.now(UTC) - timedelta(minutes=1))
        if start >= end:
            raise HTTPException(
                status_code=400,
                detail="The selected range contains no completed candles before the current UTC time",
            )
        return start, end

    STRATEGY_REVIEW_STATE: dict[str, object] = {
        "status": "pending",
        "guardrails": [
            "execution mode must be explicitly configured",
            "manual approval required",
        ],
        "notes": "Awaiting manual review for a strategy revision.",
        "lastUpdated": datetime.now(timezone.utc).isoformat(),
    }
    STRATEGY_REVIEW_BY_SCOPE: dict[tuple[str, str, str], dict[str, object]] = {}
    BACKTEST_HISTORY: list[dict] = []
    BACKTEST_JOBS: dict[str, dict] = {}

    revision_db = sqlite3.connect(ledger_path, check_same_thread=False)
    revision_db.execute(
        "CREATE TABLE IF NOT EXISTS strategy_scope_revisions (scope TEXT PRIMARY KEY, config_json TEXT NOT NULL, review_json TEXT NOT NULL)"
    )
    revision_db.execute(
        "CREATE TABLE IF NOT EXISTS strategy_hyperopt_reports (scope TEXT PRIMARY KEY, completed_at TEXT NOT NULL, report_json TEXT NOT NULL)"
    )
    revision_db.execute(
        "CREATE TABLE IF NOT EXISTS strategy_hyperopt_history (scope TEXT NOT NULL, data_revision TEXT NOT NULL, completed_at TEXT NOT NULL, report_json TEXT NOT NULL, PRIMARY KEY (scope, data_revision))"
    )
    revision_db.execute(
        "CREATE TABLE IF NOT EXISTS auto_hyperopt_state (id INTEGER PRIMARY KEY CHECK (id = 1), state_json TEXT NOT NULL)"
    )
    revision_db.commit()

    legacy_scope_table = revision_db.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'ai_scope_revisions'"
    ).fetchone()
    if legacy_scope_table:
        for scope, config_json, review_json in revision_db.execute(
            "SELECT scope, config_json, review_json FROM ai_scope_revisions"
        ):
            try:
                legacy_config = json.loads(config_json)
                legacy_review = json.loads(review_json)
            except json.JSONDecodeError:
                logger.warning("Skipping malformed legacy strategy revision %s", scope)
                continue
            if not isinstance(legacy_config, dict) or not isinstance(legacy_review, dict):
                logger.warning("Skipping invalid legacy strategy revision %s", scope)
                continue
            clean_config = {
                key: legacy_config[key]
                for key in ("strategyClass", "timeframe")
                if key in legacy_config
            }
            clean_review = {
                key: legacy_review[key]
                for key in (
                    "status",
                    "guardrails",
                    "notes",
                    "lastUpdated",
                    "pair",
                    "timeframe",
                    "strategyClass",
                )
                if key in legacy_review
            }
            revision_db.execute(
                "INSERT OR IGNORE INTO strategy_scope_revisions(scope, config_json, review_json) VALUES (?, ?, ?)",
                (scope, json.dumps(clean_config), json.dumps(clean_review)),
            )
        revision_db.commit()

    def persist_scope_revision(
        pair: str, timeframe: str, strategy_class: str | None = None
    ) -> None:
        normalized_pair = pair.replace("_", "/").upper()
        selected_class = strategy_class or str(
            strategy_config_for_pair(normalized_pair).get("strategyClass", "ForexMasterStrategy")
        )
        scope = f"{normalized_pair}|{timeframe.upper()}|{selected_class}"
        with AUTO_HYPEROPT_DB_LOCK:
            revision_db.execute(
                "INSERT OR REPLACE INTO strategy_scope_revisions(scope, config_json, review_json) VALUES (?, ?, ?)",
                (
                    scope,
                    json.dumps(strategy_config_for_pair(normalized_pair), default=str),
                    json.dumps(
                        STRATEGY_REVIEW_BY_SCOPE.get(
                            (normalized_pair, timeframe.upper(), selected_class), {}
                        ),
                        default=str,
                    ),
                ),
            )
            revision_db.commit()

    def restore_scope_revisions() -> None:
        for scope, config_json, review_json in revision_db.execute(
            "SELECT scope, config_json, review_json FROM strategy_scope_revisions"
        ):
            parts = scope.split("|")
            pair = parts[0]
            if len(parts) == 2:
                timeframe, strategy_class = parts[1], "ForexMasterStrategy"
            else:
                timeframe, strategy_class = parts[1], parts[2]
            pair = pair.replace("_", "/").upper()
            config = json.loads(config_json)
            STRATEGY_CONFIG_BY_PAIR.setdefault(
                pair,
                {
                    "strategyClass": config.get("strategyClass", "ForexMasterStrategy"),
                    "timeframe": config.get("timeframe", "M15"),
                },
            )
            review = json.loads(review_json)
            if review:
                STRATEGY_REVIEW_BY_SCOPE[(pair, timeframe, strategy_class)] = review

    restore_scope_revisions()

    for report_scope, completed_at, report_json in revision_db.execute(
        "SELECT scope, completed_at, report_json FROM strategy_hyperopt_reports"
    ).fetchall():
        report = json.loads(report_json)
        HYPEROPT_REPORTS[report_scope] = {
            "completedAt": completed_at,
            "report": report,
        }
        revision_db.execute(
            "INSERT OR IGNORE INTO strategy_hyperopt_history(scope, data_revision, completed_at, report_json) VALUES (?, ?, ?, ?)",
            (
                report_scope,
                str(report.get("dataRevision") or completed_at),
                completed_at,
                report_json,
            ),
        )
    revision_db.commit()

    saved_auto_hyperopt_state = revision_db.execute(
        "SELECT state_json FROM auto_hyperopt_state WHERE id = 1"
    ).fetchone()
    if saved_auto_hyperopt_state:
        try:
            restored_auto_state = json.loads(saved_auto_hyperopt_state[0])
        except json.JSONDecodeError:
            logger.warning("Ignoring malformed persisted automatic Hyperopt schedule")
        else:
            if isinstance(restored_auto_state, dict):
                AUTO_HYPEROPT_STATE.update(restored_auto_state)
                restored_workflow = restored_auto_state.get("manualWorkflow")
                if isinstance(restored_workflow, dict):
                    MANUAL_HYPEROPT_WORKFLOW_STATE.update(restored_workflow)
                    if MANUAL_HYPEROPT_WORKFLOW_STATE.get("status") in {"queued", "running"}:
                        MANUAL_HYPEROPT_WORKFLOW_STATE.update({
                            "status": "interrupted",
                            "completedAt": datetime.now(UTC).isoformat(),
                            "message": "The server restarted while the Hyperopt workflow was running.",
                        })
                    AUTO_HYPEROPT_STATE["manualWorkflow"] = dict(
                        MANUAL_HYPEROPT_WORKFLOW_STATE
                    )
                restored_approval_mode = AUTO_HYPEROPT_STATE.get("approvalMode")
                if not isinstance(restored_approval_mode, str) or restored_approval_mode not in {
                    "automatic",
                    "manual",
                }:
                    logger.warning(
                        "Resetting invalid persisted automatic Hyperopt approval mode"
                    )
                    AUTO_HYPEROPT_STATE["approvalMode"] = "automatic"
                saved_workers = AUTO_HYPEROPT_STATE.get("workers")
                if (
                    isinstance(saved_workers, bool)
                    or not isinstance(saved_workers, int)
                    or not 1 <= saved_workers <= hyperopt_worker_limit()
                ):
                    logger.warning(
                        "Resetting invalid persisted automatic Hyperopt worker count"
                    )
                    AUTO_HYPEROPT_STATE["workers"] = hyperopt_worker_limit()
                restored_queue = AUTO_HYPEROPT_STATE.get("queue")
                if isinstance(restored_queue, dict) and restored_queue.get("status") == "running":
                    interrupted_queue = {
                        "status": "interrupted",
                        "message": "The server restarted while the automatic Hyperopt queue was running.",
                    }
                    for key in (
                        "scheduledAt",
                        "startedAt",
                        "completedAt",
                        "activePair",
                        "position",
                        "total",
                        "launchStatus",
                        "launchRequestedAt",
                        "hyperoptStartedAt",
                        "launchFailedAt",
                        "launchError",
                    ):
                        if key in restored_queue:
                            interrupted_queue[key] = restored_queue[key]
                    AUTO_HYPEROPT_STATE["queue"] = interrupted_queue
                    restored_queue = interrupted_queue
                last_triggered_date = AUTO_HYPEROPT_STATE.get("lastTriggeredDate")
                today_local = datetime.now().astimezone().date().isoformat()
                if last_triggered_date == today_local and isinstance(restored_queue, dict):
                    queue_timestamps = (
                        restored_queue.get("startedAt"),
                        restored_queue.get("completedAt"),
                    )
                    queue_ran_today = False
                    for timestamp in queue_timestamps:
                        if not isinstance(timestamp, str):
                            continue
                        try:
                            timestamp_date = datetime.fromisoformat(timestamp).astimezone().date()
                        except ValueError:
                            logger.warning(
                                "Ignoring invalid persisted automatic Hyperopt timestamp %s",
                                timestamp,
                            )
                            continue
                        if timestamp_date.isoformat() == today_local:
                            queue_ran_today = True
                            break
                    if not queue_ran_today:
                        AUTO_HYPEROPT_STATE["lastTriggeredDate"] = None
                        logger.warning(
                            "Cleared a stale automatic Hyperopt trigger marker for %s; "
                            "the queue had not started today",
                            today_local,
                        )

    def persist_auto_hyperopt_state() -> None:
        with AUTO_HYPEROPT_DB_LOCK:
            AUTO_HYPEROPT_STATE["manualWorkflow"] = dict(
                MANUAL_HYPEROPT_WORKFLOW_STATE
            )
            revision_db.execute(
                "INSERT OR REPLACE INTO auto_hyperopt_state(id, state_json) VALUES (1, ?)",
                (json.dumps(AUTO_HYPEROPT_STATE, default=str),),
            )
            revision_db.commit()

    def persist_hyperopt_report(pair: str, completed_at: str, report: dict) -> None:
        with AUTO_HYPEROPT_DB_LOCK:
            revision_db.execute(
                "INSERT OR REPLACE INTO strategy_hyperopt_reports(scope, completed_at, report_json) VALUES (?, ?, ?)",
                (pair, completed_at, json.dumps(report, default=str)),
            )
            revision_db.execute(
                "INSERT OR REPLACE INTO strategy_hyperopt_history(scope, data_revision, completed_at, report_json) VALUES (?, ?, ?, ?)",
                (
                    pair,
                    str(report.get("hyperoptId") or report.get("dataRevision") or completed_at),
                    completed_at,
                    json.dumps(report, default=str),
                ),
            )
            revision_db.commit()

    def update_backtest_job(job_id: str | None, **updates: object) -> None:
        if job_id and job_id in BACKTEST_JOBS:
            BACKTEST_JOBS[job_id].update(updates)

    def df_from_raw_candles(candles: object) -> pd.DataFrame:
        if isinstance(candles, pd.DataFrame):
            return candles
        if not candles:
            return pd.DataFrame(columns=["date", "open", "high", "low", "close", "volume"])
        rows: list[dict[str, object]] = []
        for candle in candles:
            if hasattr(candle, "time"):
                time_value = getattr(candle, "time")
                open_value = getattr(candle, "open", 0)
                high_value = getattr(candle, "high", 0)
                low_value = getattr(candle, "low", 0)
                close_value = getattr(candle, "close", 0)
                volume_value = getattr(candle, "volume", 0)
            elif isinstance(candle, dict):
                time_value = candle.get("time")
                mid = candle.get("mid") if isinstance(candle.get("mid"), dict) else candle
                open_value = mid.get("o") if isinstance(mid, dict) else candle.get("open", 0)
                high_value = mid.get("h") if isinstance(mid, dict) else candle.get("high", 0)
                low_value = mid.get("l") if isinstance(mid, dict) else candle.get("low", 0)
                close_value = mid.get("c") if isinstance(mid, dict) else candle.get("close", 0)
                volume_value = candle.get("volume", 0)
            else:
                continue
            if time_value is None:
                continue
            rows.append(
                {
                    "date": pd.Timestamp(time_value).tz_localize("UTC")
                    if pd.Timestamp(time_value).tzinfo is None
                    else pd.Timestamp(time_value).tz_convert("UTC"),
                    "open": float(open_value),
                    "high": float(high_value),
                    "low": float(low_value),
                    "close": float(close_value),
                    "volume": int(volume_value),
                }
            )
        return pd.DataFrame(rows, columns=["date", "open", "high", "low", "close", "volume"])

    def format_decimal(value: Decimal | float | int | str | None) -> str:
        return f"{Decimal(str(value)):.2f}" if value is not None else "0.00"

    def strategy_schema_hash(strategy_class: str, timeframe: str) -> str:
        payload = f"{strategy_class}|{freqtrade_timeframe(timeframe)}".encode()
        return hashlib.sha256(payload).hexdigest()[:16]

    def candle_frame_hash(frames: dict[str, pd.DataFrame]) -> str:
        digest = hashlib.sha256()
        for key in sorted(frames):
            digest.update(key.encode())
            digest.update(frames[key].to_json(orient="split", date_format="iso").encode())
        return digest.hexdigest()[:16]

    def normalize_pair(pair: str) -> str:
        return pair.replace("_", "/").upper()

    def trailing_profile_for_trade(
        trade: dict,
        trade_state: dict[str, object] | None,
        *,
        closed: bool,
    ) -> dict[str, object]:
        portfolio_risk = load_portfolio_risk_state()
        saved_parameters = (
            trade_state.get("automaticTrailingParameters")
            if isinstance(trade_state, dict)
            else None
        )
        if isinstance(saved_parameters, dict):
            try:
                activation_offset = Decimal(
                    str(saved_parameters["activationOffsetPips"])
                )
                initial_gap = Decimal(str(saved_parameters["initialGapPips"]))
                cycle_minutes = Decimal(str(saved_parameters["cycleMinutes"]))
                if (
                    not activation_offset.is_finite()
                    or not Decimal(0) < activation_offset <= Decimal(10000)
                    or not initial_gap.is_finite()
                    or not Decimal(0) < initial_gap <= Decimal(10000)
                    or not cycle_minutes.is_finite()
                    or cycle_minutes != cycle_minutes.to_integral_value()
                    or cycle_minutes < 15
                    or cycle_minutes > 4320
                    or cycle_minutes % 15 != 0
                ):
                    raise ValueError("Persisted automatic trailing profile is invalid")
            except (KeyError, InvalidOperation, TypeError, ValueError):
                return {
                    "mode": "automatic",
                    "status": "unavailable",
                    "cycleMinutes": None,
                    "activationOffsetPips": None,
                    "initialGapPips": None,
                }
            return {
                "mode": "automatic",
                "status": "ready",
                "cycleMinutes": int(cycle_minutes),
                "activationOffsetPips": format(activation_offset, "f"),
                "initialGapPips": format(initial_gap, "f"),
            }

        opened_at: datetime | None = None
        opened_at_value = trade.get("openTime")
        if opened_at_value:
            try:
                opened_at = datetime.fromisoformat(str(opened_at_value))
            except ValueError:
                opened_at = None
            if opened_at is not None and opened_at.tzinfo is None:
                opened_at = opened_at.replace(tzinfo=UTC)

        automatic_periods = portfolio_risk["_trailingAutoPeriods"]
        automatic_for_trade = opened_at is not None and any(
            opened_at >= datetime.fromisoformat(str(period["startedAt"]))
            and (
                period["endedAt"] is None
                or opened_at < datetime.fromisoformat(str(period["endedAt"]))
            )
            for period in automatic_periods
        )
        if automatic_for_trade or (
            opened_at is None
            and portfolio_risk["trailingParameterMode"] == "automatic"
        ):
            management = app.state.trailing_management_status.get(
                str(trade.get("id", ""))
            )
            profile_unavailable = (
                isinstance(management, dict)
                and management.get("reasonCode")
                == "automatic_trailing_profile_unavailable"
            )
            return {
                "mode": "automatic",
                "status": (
                    "unavailable"
                    if profile_unavailable or closed
                    else "pending"
                ),
                "cycleMinutes": None,
                "activationOffsetPips": None,
                "initialGapPips": None,
            }

        return {
            "mode": "manual",
            "status": "ready",
            "cycleMinutes": portfolio_risk["trailingTimeCycleMinutes"],
            "activationOffsetPips": portfolio_risk[
                "trailingActivationOffsetPips"
            ],
            "initialGapPips": portfolio_risk["trailingGapPips"],
        }

    def entry_signal_metadata(record: dict) -> dict[str, str | None]:
        extension = (
            record.get("tradeClientExtensions")
            or record.get("clientExtensions")
            or {}
        )
        comment = (
            str(extension.get("comment", "")).split("|vsl1:", 1)[0]
            if isinstance(extension, dict)
            else ""
        )
        parts = comment.split(":", 2)
        if (
            len(parts) == 3
            and parts[0] == "entry-signal"
            and parts[1] in {"global", "strategy"}
            and parts[2]
        ):
            return {
                "entrySignalSource": (
                    "Global Signal" if parts[1] == "global" else "Approved strategy"
                ),
                "entrySignalTimeframe": parts[2],
            }
        return {"entrySignalSource": None, "entrySignalTimeframe": None}

    def serialize_broker_trade(trade: dict, quotes: dict[str, object], *, closed: bool) -> dict:
        instrument = str(trade.get("instrument", ""))
        unit_value = trade.get("initialUnits") if closed else trade.get("currentUnits")
        units = Decimal(str(unit_value or "0"))
        side = "BUY" if units >= 0 else "SELL"
        extension = trade.get("tradeClientExtensions") or trade.get("clientExtensions") or {}
        client_order_id = str(extension.get("id", "")) if isinstance(extension, dict) else ""
        source = (
            "manual"
            if client_order_id.startswith("manual-ui-")
            else "auto"
            if client_order_id.startswith("auto-")
            else "strategy"
        )
        quote = quotes.get(instrument)
        current_price = None
        if quote is not None and not closed:
            current_price = str(quote.bid if side == "BUY" else quote.ask)
        stop_loss = trade.get("stopLossOrder") or {}
        trailing_stop_loss = trade.get("trailingStopLossOrder") or {}
        take_profit = trade.get("takeProfitOrder") or {}
        stop_loss_price = (
            trailing_stop_loss.get("trailingStopValue")
            if trailing_stop_loss
            else stop_loss.get("price")
        )
        stop_loss_type = (
            "trailing"
            if trailing_stop_loss
            else "fixed"
            if stop_loss
            else "none"
        )
        row = {
            "id": str(trade.get("id", "")),
            "symbol": normalize_pair(instrument),
            "side": side,
            "units": str(abs(units)),
            "entryPrice": str(trade.get("price", "")),
            "currentPrice": current_price,
            "exitPrice": str(trade.get("averageClosePrice", "")) or None,
            "stopLoss": str(stop_loss_price or "") or None,
            "stopLossType": stop_loss_type,
            "trailingStopDistance": (
                str(trailing_stop_loss.get("distance", "")) or None
            ),
            "takeProfit": str(take_profit.get("price", "")) or None,
            "pnl": str(trade.get("realizedPL" if closed else "unrealizedPL", "0")),
            "financing": str(trade.get("financing") or "0"),
            "openedAt": trade.get("openTime"),
            "closedAt": trade.get("closeTime") if closed else None,
            "status": "closed" if closed else "open",
            "manual": source == "manual",
            "source": source,
            "clientOrderId": client_order_id or None,
            **entry_signal_metadata(trade),
        }
        trade_states = app.state.trailing_direction_state.get("trades", {})
        trade_state = (
            trade_states.get(str(trade.get("id", "")))
            if isinstance(trade_states, dict)
            else None
        )
        row["trailingProfile"] = trailing_profile_for_trade(
            trade,
            trade_state if isinstance(trade_state, dict) else None,
            closed=closed,
        )
        if not closed and isinstance(trade_state, dict):
            row["stopLossExtended"] = (
                trade_state.get("globalStopLossExtended") is True
            )
            if isinstance(trade_state.get("virtualStopPrice"), str):
                row["virtualStopPrice"] = trade_state["virtualStopPrice"]
                row["virtualStopActivated"] = (
                    trade_state.get("virtualStopActivated") is True
                )
                row["virtualStopDynamic"] = (
                    trade_state.get("virtualStopDynamic") is True
                )
                row["virtualStopRefreshed"] = (
                    trade_state.get("virtualStopRefreshed") is True
                )
                row["emergencyStopPrice"] = trade_state.get(
                    "brokerEmergencyStopPrice"
                )
        management = app.state.trailing_management_status.get(str(trade.get("id", "")))
        monitor_task = getattr(app.state, "open_trade_trailing_monitor_task", None)
        monitor_stopped = monitor_task is not None and monitor_task.done()
        if monitor_stopped and not closed:
            monitor_error = None
            if not monitor_task.cancelled():
                task_error = monitor_task.exception()
                monitor_error = str(task_error) if task_error is not None else None
            row["trailingManagement"] = {
                "reasonCode": "monitor_stopped",
                "error": monitor_error,
                "trailingActive": bool(trailing_stop_loss),
                "updatedAt": app.state.trailing_monitor_status.get("updatedAt"),
            }
        elif management is not None and not closed:
            row["trailingManagement"] = dict(management)
        elif not closed:
            monitor_status = app.state.trailing_monitor_status
            monitor_state = str(monitor_status.get("state", "starting"))
            reason_code = {
                "error": "monitor_error",
                "paused": "monitor_paused",
                "stopped": "monitor_stopped",
            }.get(monitor_state, "monitor_pending")
            row["trailingManagement"] = {
                "reasonCode": reason_code,
                "monitorState": monitor_state,
                "error": monitor_status.get("error"),
                "updatedAt": monitor_status.get("updatedAt"),
            }
        recovery = app.state.trailing_recovery_status.get(str(trade.get("id", "")))
        if recovery is not None:
            recovery_view = dict(recovery)
            reference_price = Decimal(str(recovery["selectionPrice"]))
            current_recovery_price = (
                Decimal(str(recovery["fillPrice"]))
                if closed
                and recovery.get("fillPrice") is not None
                else Decimal(str(current_price))
                if current_price is not None
                else Decimal(str(trade["averageClosePrice"]))
                if closed and trade.get("averageClosePrice") is not None
                else None
            )
            current_recovery_pnl = Decimal(
                str(trade.get("realizedPL" if closed else "unrealizedPL", "0"))
            )
            if current_recovery_price is not None:
                recovery_view.update(
                    _trailing_recovery_price_result(
                        side,
                        reference_price,
                        current_recovery_price,
                        Decimal(str(recovery["selectionPnl"])),
                        current_recovery_pnl,
                    )
                )
            else:
                recovery_view["priceChange"] = None
                recovery_view["priceImproved"] = None
                recovery_view["pnlChange"] = str(
                    current_recovery_pnl - Decimal(str(recovery["selectionPnl"]))
                )
            row["trailingRecovery"] = recovery_view
        return row

    async def broker_trade_rows(client: OandaClient) -> tuple[list[dict], list[dict]]:
        open_trades = await client.get_open_trades()
        closed_trades = await client.get_closed_trades(count=500)
        instruments = sorted(
            {
                str(trade.get("instrument", ""))
                for trade in [*open_trades, *closed_trades]
                if trade.get("instrument")
            }
        )
        quotes = (
            {quote.instrument: quote for quote in await client.get_prices(instruments)}
            if instruments
            else {}
        )
        return (
            [serialize_broker_trade(trade, quotes, closed=False) for trade in open_trades],
            [serialize_broker_trade(trade, quotes, closed=True) for trade in closed_trades],
        )

    async def currency_conversion_rate(
        client: OandaClient,
        source_currency: str | None,
        target_currency: str,
    ) -> tuple[str | None, str | None]:
        if source_currency == target_currency:
            return "1", None
        if not source_currency:
            return None, "Broker quote has no quote currency"

        direct_pair = f"{source_currency}_{target_currency}"
        inverse_pair = f"{target_currency}_{source_currency}"
        conversion_error: str | None = None
        try:
            prices = await client.get_prices((direct_pair,))
            if prices:
                return str(prices[0].bid), None
            conversion_error = f"No broker conversion quote for {direct_pair}"
        except OandaAPIError as exc:
            conversion_error = str(exc)

        try:
            prices = await client.get_prices((inverse_pair,))
            if prices:
                return str(Decimal(1) / prices[0].ask), None
        except OandaAPIError as exc:
            conversion_error = str(exc)
        return None, conversion_error or (
            f"No broker conversion quote for {source_currency}/{target_currency}"
        )

    def find_manual_pending_order(orders: list[dict], order_id: str) -> dict:
        order = next((item for item in orders if str(item.get("id")) == order_id), None)
        if order is None:
            raise HTTPException(status_code=404, detail="Pending broker order not found")
        extension = order.get("clientExtensions") or {}
        if not str(extension.get("id", "")).startswith("manual-ui-"):
            raise HTTPException(
                status_code=403,
                detail="Only orders created from the manual ticket can be modified here",
            )
        return order

    def parse_pending_order_modification(
        payload: dict, existing_order: dict
    ) -> tuple[str | None, int | None]:
        price = payload.get("price")
        if price is not None:
            try:
                parsed_price = Decimal(str(price))
            except (InvalidOperation, TypeError, ValueError) as exc:
                raise HTTPException(status_code=400, detail="price must be a number") from exc
            if not parsed_price.is_finite() or parsed_price <= 0:
                raise HTTPException(status_code=400, detail="price must be positive")

        raw_units = payload.get("units")
        try:
            units = Decimal(str(raw_units)) if raw_units is not None else None
        except (InvalidOperation, TypeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail="units must be a number") from exc
        if units is not None and (
            not units.is_finite() or units == 0 or units != units.to_integral_value()
        ):
            raise HTTPException(status_code=400, detail="units must be a non-zero whole number")
        if units is not None and Decimal(str(existing_order.get("units", "0"))) < 0:
            units = -units
        return (
            str(price) if price is not None else None,
            int(units) if units is not None else None,
        )

    def report_age_days(completed_at: str) -> int:
        completed = datetime.fromisoformat(completed_at)
        return max(0, (datetime.now(timezone.utc) - completed).days)

    def strategy_review_for_scope(
        pair: str,
        timeframe: str,
        strategy_class: str,
    ) -> dict[str, object]:
        normalized_pair = normalize_pair(pair)
        scoped = STRATEGY_REVIEW_BY_SCOPE.get((normalized_pair, timeframe.upper(), strategy_class))
        if scoped is not None:
            return dict(scoped)
        return {
            **STRATEGY_REVIEW_STATE,
            "status": "pending",
            "pair": normalized_pair,
            "timeframe": timeframe.upper(),
            "strategyClass": strategy_class,
            "notes": "Awaiting manual review for this pair, timeframe, and strategy.",
            "approvedRevision": None,
        }

    def live_event(channel: str, event_type: str, data: dict | list[dict]) -> dict:
        return {
            "type": event_type,
            "channel": channel,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "data": data,
        }

    async def resolve_live_health_payload() -> dict:
        try:
            settings = OandaSettings.from_environment()
            async with OandaClient(
                settings.token,
                settings.account_id,
                environment=settings.environment,
            ) as client:
                report = await OandaHealthCheck(client).run(settings.instruments)
        except (OandaAPIError, ValueError, InvalidOperation) as exc:
            raise HTTPException(
                status_code=503,
                detail=f"Live OANDA account and market data unavailable: {exc}",
            ) from exc
        return {
            "healthy": report.healthy,
            "account_id": report.account.account_id,
            "currency": report.account.currency,
            "balance": str(report.account.balance),
            "nav": str(report.account.nav),
            "margin_available": str(report.account.margin_available),
            "margin_used": (
                str(report.account.margin_used)
                if report.account.margin_used is not None
                else None
            ),
            "instruments": [instrument.name for instrument in report.instruments],
            "prices": [
                {
                    "instrument": price.instrument,
                    "bid": str(price.bid),
                    "ask": str(price.ask),
                    "spread": str(price.spread),
                }
                for price in report.prices
            ],
        }

    async def resolve_health_payload() -> dict:
        try:
            return await resolve_live_health_payload()
        except HTTPException:
            return fallback_health()

    @app.get("/api/v1/paper/report")
    def paper_report() -> dict:
        performance = ledger.performance()
        return {
            "performance": {
                "realized_pl": str(performance.realized_pl),
                "unrealized_pl": str(performance.unrealized_pl),
                "closed_trades": performance.closed_trades,
                "open_trades": performance.open_trades,
            },
            "trades": [
                {
                    "trade_id": trade.trade_id,
                    "instrument": trade.instrument,
                    "units": trade.units,
                    "entry_price": str(trade.entry_price),
                    "exit_price": str(trade.exit_price) if trade.exit_price is not None else None,
                    "realized_pl": str(trade.realized_pl)
                    if trade.realized_pl is not None
                    else None,
                    "unrealized_pl": str(trade.unrealized_pl)
                    if trade.unrealized_pl is not None
                    else None,
                    "status": trade.status,
                }
                for trade in ledger.all_trades()
            ],
        }

    @app.get("/api/v1/paper/trades")
    def paper_trades() -> list[dict]:
        return paper_report()["trades"]

    @app.get("/api/v1/health")
    async def health() -> dict:
        return await resolve_health_payload()

    @app.get("/api/v1/system/metrics")
    def system_metrics() -> dict:
        memory = psutil.virtual_memory()
        return {
            "cpuPercent": psutil.cpu_percent(interval=None),
            "memoryPercent": memory.percent,
            "memoryUsed": memory.used,
            "memoryTotal": memory.total,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }

    @app.get("/api/v1/system/execution-status")
    def system_execution_status() -> dict:
        exchange = load_forex_config().get("exchange", {})

        environment_source = (
            "environment"
            if "OANDA_ENVIRONMENT" in os.environ
            else "config"
            if "oanda_environment" in exchange
            else "default"
        )
        environment_value = os.environ.get(
            "OANDA_ENVIRONMENT", exchange.get("oanda_environment", "practice")
        )
        if not isinstance(environment_value, str):
            raise HTTPException(
                status_code=500, detail="Invalid server OANDA environment configuration"
            )
        try:
            environment = OandaEnvironment(environment_value).value
        except ValueError as exc:
            raise HTTPException(
                status_code=500, detail="Invalid server OANDA environment configuration"
            ) from exc

        execution_mode_source = (
            "environment"
            if "OANDA_EXECUTION_MODE" in os.environ
            else "config"
            if "oanda_execution_mode" in exchange
            else "default"
        )
        execution_mode = os.environ.get(
            "OANDA_EXECUTION_MODE", exchange.get("oanda_execution_mode", "dry_run")
        )
        if not isinstance(execution_mode, str) or execution_mode not in VALID_EXECUTION_MODES:
            raise HTTPException(
                status_code=500, detail="Invalid server OANDA execution mode configuration"
            )

        return {
            "environment": environment,
            "environmentSource": environment_source,
            "executionMode": execution_mode,
            "executionModeSource": execution_mode_source,
        }

    @app.get("/api/v1/account/summary")
    async def account_summary() -> dict:
        try:
            settings = OandaSettings.from_environment()
            async with OandaClient(
                settings.token,
                settings.account_id,
                environment=settings.environment,
            ) as client:
                account = await client.get_account_summary()
        except (OandaAPIError, ValueError, InvalidOperation) as exc:
            raise HTTPException(
                status_code=503,
                detail=f"Live OANDA account data unavailable: {exc}",
            ) from exc
        nav = account.nav
        balance = account.balance
        margin_available = account.margin_available
        margin_used = account.margin_used
        if margin_used is None:
            margin_used = max(Decimal("0"), nav - margin_available)
        margin_used_percent = (margin_used / nav * 100) if nav else Decimal("0")
        currency = account.currency
        return {
            "equity": f"{nav:,.2f} {currency}",
            "balance": f"{balance:,.2f} {currency}",
            "netPnl": f"{(nav - balance):+,.2f} {currency}",
            "realizedPnl": f"{account.realized_pl:+,.2f} {currency}",
            "marginAvailable": f"{margin_available:,.2f} {currency}",
            "marginUsed": f"{margin_used:,.2f} {currency}",
            "marginUsedPercent": f"{margin_used_percent:.1f}%",
            "marginLevel": (
                f"{(nav / margin_used * 100):.1f}%"
                if margin_used > 0
                else None
            ),
            "accountCurrency": currency,
        }

    @app.get("/api/v1/account/portfolio-summary")
    async def account_portfolio_summary() -> dict:
        try:
            settings = OandaSettings.from_environment()
            async with OandaClient(
                settings.token,
                settings.account_id,
                environment=settings.environment,
            ) as client:
                account, positions = await asyncio.gather(
                    client.get_account_summary(),
                    client.get_open_positions(),
                )
        except (OandaAPIError, ValueError, InvalidOperation) as exc:
            raise HTTPException(
                status_code=503,
                detail=f"Live OANDA portfolio data unavailable: {exc}",
            ) from exc
        margin_used = account.margin_used
        if margin_used is None:
            margin_used = max(
                Decimal("0"),
                account.nav - account.margin_available,
            )
        return {
            "accountCurrency": account.currency,
            "marginUsed": str(margin_used),
            "marginLevel": (
                f"{(account.nav / margin_used * 100):.1f}%"
                if margin_used > 0
                else None
            ),
            "exposureByPair": [
                {
                    "pair": position.instrument.replace("_", "/"),
                    "value": str(position.margin_used),
                    "unrealizedPL": str(position.unrealized_pl),
                    "units": str(position.net_units),
                }
                for position in positions
                if position.margin_used is not None and position.margin_used > 0
            ],
        }

    @app.get("/api/v1/account/performance-history")
    async def account_performance_history() -> dict:
        as_of = datetime.now(UTC)
        start_month = as_of.month - 6
        start_year = as_of.year
        if start_month <= 0:
            start_month += 12
            start_year -= 1
        start_date = date(
            start_year,
            start_month,
            min(as_of.day, monthrange(start_year, start_month)[1]),
        )
        history_days = (as_of.date() - start_date).days + 1
        start_time = datetime.combine(start_date, datetime.min.time(), tzinfo=UTC)
        first_hour = as_of.replace(minute=0, second=0, microsecond=0) - timedelta(hours=23)
        daily_totals = {
            start_date + timedelta(days=day): {
                "realizedPnl": Decimal("0"),
                "finance": Decimal("0"),
            }
            for day in range(history_days)
        }
        hourly_totals = {
            first_hour + timedelta(hours=hour): {
                "realizedPnl": Decimal("0"),
                "finance": Decimal("0"),
            }
            for hour in range(24)
        }

        try:
            settings = OandaSettings.from_environment()
            async with OandaClient(
                settings.token,
                settings.account_id,
                environment=settings.environment,
            ) as client:
                account, transactions = await asyncio.gather(
                    client.get_account_summary(),
                    client.get_performance_transactions(
                        start_time=start_time,
                        end_time=as_of,
                    ),
                )

            for transaction in transactions:
                transaction_type = transaction.get("type")
                if transaction_type not in {"ORDER_FILL", "DAILY_FINANCING"}:
                    continue
                timestamp = datetime.fromisoformat(
                    str(transaction["time"]).replace("Z", "+00:00")
                )
                if timestamp.tzinfo is None:
                    raise ValueError("OANDA returned a transaction timestamp without a timezone")
                timestamp = timestamp.astimezone(UTC)
                transaction_date = timestamp.date()
                if transaction_date not in daily_totals:
                    continue

                if transaction_type == "ORDER_FILL":
                    raw_value = transaction.get("pl", "0")
                    total_key = "realizedPnl"
                else:
                    raw_value = transaction.get("financing")
                    if raw_value is None:
                        raise ValueError("OANDA daily financing transaction has no account amount")
                    total_key = "finance"
                amount = Decimal(str(raw_value))
                if not amount.is_finite():
                    raise ValueError("OANDA returned a non-finite performance amount")

                daily_totals[transaction_date][total_key] += amount
                transaction_hour = timestamp.replace(minute=0, second=0, microsecond=0)
                if transaction_hour in hourly_totals:
                    hourly_totals[transaction_hour][total_key] += amount
        except (OandaAPIError, ValueError, InvalidOperation, KeyError) as exc:
            raise HTTPException(
                status_code=503,
                detail=f"Live OANDA performance history unavailable: {exc}",
            ) from exc

        def performance_point(
            label: str,
            totals: dict[str, Decimal],
            cumulative_finance: Decimal | None = None,
        ) -> dict[str, str]:
            realized_pnl = totals["realizedPnl"]
            finance = totals["finance"]
            point = {
                "realizedPnl": str(realized_pnl),
                "finance": str(finance),
                "netProfit": str(realized_pnl + finance),
            }
            if cumulative_finance is not None:
                point["cumulativeFinance"] = str(cumulative_finance)
            return {"date": label, **point}

        cumulative_finance = Decimal("0")
        daily = []
        for point_date, totals in daily_totals.items():
            cumulative_finance += totals["finance"]
            daily.append(
                performance_point(
                    point_date.isoformat(),
                    totals,
                    cumulative_finance,
                )
            )

        hourly = [
            {
                "time": point_time.isoformat().replace("+00:00", "Z"),
                "realizedPnl": str(totals["realizedPnl"]),
                "finance": str(totals["finance"]),
                "netProfit": str(totals["realizedPnl"] + totals["finance"]),
            }
            for point_time, totals in hourly_totals.items()
        ]
        return {
            "accountCurrency": account.currency,
            "startDate": start_date.isoformat(),
            "asOf": as_of.isoformat().replace("+00:00", "Z"),
            "daily": daily,
            "hourly": hourly,
        }

    @app.get("/api/v1/markets/summary")
    async def markets_summary() -> dict:
        health_payload = await resolve_live_health_payload()
        prices = health_payload.get("prices", [])
        instruments = [
            {
                "pair": item["instrument"].replace("_", "/"),
                "bid": float(item["bid"]),
                "ask": float(item["ask"]),
                "spread": float(item["spread"]),
            }
            for item in prices
        ]
        if not instruments:
            raise HTTPException(
                status_code=503,
                detail="Live OANDA prices are unavailable for the configured instruments.",
            )
        return {
            "instruments": instruments,
            "strategySignals": [],
            "alerts": [],
        }

    @app.get("/api/v1/markets/status")
    async def market_status() -> dict:
        schedule = market_schedule()
        broker_tradeable: bool | None = None
        try:
            settings = OandaSettings.from_environment()
            if settings.instruments:
                async with OandaClient(
                    settings.token,
                    settings.account_id,
                    environment=settings.environment,
                ) as client:
                    prices = await client.get_prices((settings.instruments[0],))
                if prices:
                    broker_tradeable = any(price.tradeable for price in prices)
                else:
                    logger.warning("OANDA returned no prices for market status")
            else:
                logger.warning("No OANDA instruments are configured for market status")
        except (OandaAPIError, ValueError) as exc:
            logger.warning("Could not read OANDA market status: %s", exc)

        scheduled_open = bool(schedule["scheduledOpen"])
        broker_closed = scheduled_open and broker_tradeable is False
        is_open = scheduled_open and broker_tradeable is True
        holiday_name = schedule.get("holidayName")
        scheduled_reason = schedule.get("closureReason")
        closure_reason = (
            "broker_closed"
            if broker_closed
            else (scheduled_reason or "weekend")
            if not scheduled_open
            else None
        )
        state = (
            "broker_closed"
            if broker_closed
            else "open"
            if is_open
            else "closed_weekly"
            if not scheduled_open
            else "unknown"
        )
        return {
            "state": state,
            "isOpen": is_open,
            "scheduledOpen": scheduled_open,
            "brokerTradeable": broker_tradeable,
            "brokerStatusKnown": broker_tradeable is not None,
            "closureReason": closure_reason,
            "holidayName": None if broker_closed else holiday_name,
            "nextTransitionReason": None
            if broker_closed
            else schedule.get("nextTransitionReason"),
            "updatedAt": datetime.now(UTC).isoformat(),
            "nextTransition": None if broker_closed else schedule["nextTransition"],
            "nextTransitionAt": None if broker_closed else schedule["nextTransitionAt"],
            "timezone": schedule["timezone"],
            "schedule": schedule["schedule"],
            "source": "OANDA pricing and New York FX weekly session, shown in Europe/London",
        }

    @app.get("/api/v1/markets/quote")
    async def market_quote(pair: str = "EUR/USD") -> dict:
        try:
            settings = OandaSettings.from_environment()
            instrument = normalize_pair(pair).replace("/", "_")
            async with OandaClient(
                settings.token, settings.account_id, environment=settings.environment
            ) as client:
                prices = await client.get_prices(
                    (instrument,),
                    include_units_available=True,
                )
                if not prices:
                    raise HTTPException(
                        status_code=502,
                        detail="Broker returned no quote for this instrument",
                    )
                price = prices[0]
                metadata_key = (settings.account_id, instrument)
                now = datetime.now(timezone.utc)
                cached_metadata = instrument_metadata_cache.get(metadata_key)
                if cached_metadata is None or cached_metadata[0] <= now:
                    instruments = await client.get_instruments((instrument,))
                    if not instruments:
                        raise HTTPException(
                            status_code=502,
                            detail=f"Broker returned no instrument metadata for {instrument}",
                        )
                    broker_instrument = instruments[0]
                    instrument_metadata_cache[metadata_key] = (
                        now + instrument_metadata_cache_ttl,
                        broker_instrument,
                    )
                else:
                    broker_instrument = cached_metadata[1]
                account = await client.get_account_summary()
                quote_currency = broker_instrument.quote_currency
                account_currency = account.currency
                quote_to_account_rate, conversion_error = await currency_conversion_rate(
                    client, quote_currency, account_currency
                )
                account_to_gbp_rate, margin_conversion_error = await currency_conversion_rate(
                    client, account_currency, "GBP"
                )
                margin_available_gbp = None
                if account_to_gbp_rate is not None:
                    margin_available_gbp = str(
                        account.margin_available * Decimal(account_to_gbp_rate)
                    )
            return {
                "pair": normalize_pair(price.instrument),
                "bid": str(price.bid),
                "ask": str(price.ask),
                "spread": str(price.spread),
                "time": price.time,
                "tradeable": price.tradeable,
                "environment": settings.environment.value,
                "displayName": str(
                    getattr(broker_instrument, "display_name", instrument)
                    or instrument
                ),
                "instrumentType": getattr(
                    broker_instrument,
                    "instrument_type",
                    getattr(broker_instrument, "type", None),
                ),
                "displayPrecision": broker_instrument.display_precision,
                "tradeUnitsPrecision": broker_instrument.trade_units_precision,
                "minimumTradeSize": str(broker_instrument.minimum_trade_size),
                "maximumOrderUnits": (
                    str(broker_instrument.maximum_order_units)
                    if broker_instrument.maximum_order_units is not None
                    else None
                ),
                "maximumPositionSize": (
                    str(broker_instrument.maximum_position_size)
                    if broker_instrument.maximum_position_size is not None
                    else None
                ),
                "baseCurrency": broker_instrument.base_currency,
                "quoteCurrency": quote_currency,
                "pipSize": str(broker_instrument.pip_size),
                "pipLocation": broker_instrument.pip_location,
                "marginRate": (
                    str(broker_instrument.margin_rate)
                    if broker_instrument.margin_rate is not None
                    else None
                ),
                "bids": [
                    {"price": str(level_price), "units": str(liquidity)}
                    for level_price, liquidity in price.bids
                ],
                "asks": [
                    {"price": str(level_price), "units": str(liquidity)}
                    for level_price, liquidity in price.asks
                ],
                "unitsAvailable": price.units_available,
                "accountCurrency": account_currency,
                "marginAvailable": str(account.margin_available),
                "marginUsed": (
                    str(account.margin_used) if account.margin_used is not None else None
                ),
                "marginAvailableGbp": margin_available_gbp,
                "marginConversionError": margin_conversion_error,
                "quoteToAccountRate": quote_to_account_rate,
                "conversionError": conversion_error,
            }
        except HTTPException:
            raise
        except (OandaAPIError, ValueError) as exc:
            raise HTTPException(status_code=503, detail=f"Broker quote unavailable: {exc}") from exc

    def portfolio_risk_defaults() -> dict[str, object]:
        return {
            "maxOpenTrades": 5,
            "maxDrawdownPercent": 10.0,
            "dailyLossLimitPercent": 2.0,
            "maxMarginUsagePercent": 70.0,
            "maxAccountExposurePercent": 80.0,
            "entryPriceSource": "order_book",
            "orderBookLevel": 1,
            "inverseTrailingEntryEnabled": True,
            "inverseTrailingEntryWaitMinutes": 15,
            "stopped": False,
            "stopReason": None,
            "emailSummaryEnabled": True,
            "trailingActivationOffsetPips": "2",
            "trailingGapPips": "2",
            "trailingTimeCycleMinutes": 1440,
            "trailingParameterMode": "manual",
            "trailingProfitBufferPips": "2",
            "trailingTimeCycleHours": 24,
            "globalStopLossEnabled": True,
            "globalStopLossMode": "fixed_percent",
            "globalStopLossPercent": "2",
            "globalStopLossScale": "1.00",
            "highRiskFilterEnabled": True,
            "maxAggregateStopRiskPercent": "5",
            "cancelCorrelatedOrdersOnFill": False,
        }

    def load_portfolio_risk_state() -> dict[str, object]:
        nonlocal portfolio_risk_state_migrated, portfolio_risk_state_path, \
            PORTFOLIO_RISK_STATE
        defaults = portfolio_risk_defaults()
        if not PORTFOLIO_RISK_STATE:
            loaded: dict[str, object] = {}
            if portfolio_risk_state_path.exists():
                try:
                    loaded = json.loads(portfolio_risk_state_path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError) as exc:
                    logger.exception("Could not read portfolio risk state")
                    raise HTTPException(status_code=500, detail="Portfolio risk configuration is unavailable") from exc
            if not isinstance(loaded, dict):
                loaded = {}
            if "trailingParameterMode" not in loaded:
                if not risk_config_state_loaded:
                    risk_config_for_pair("EUR/USD")
                portfolio_risk_state_migrated = (
                    portfolio_risk_state_path.exists()
                    or legacy_automatic_trailing_mode_found
                )
                loaded["trailingParameterMode"] = (
                    "automatic"
                    if legacy_automatic_trailing_mode_found
                    else "manual"
                )
                if legacy_automatic_trailing_mode_found:
                    loaded["_trailingAutoPeriods"] = [{
                        "startedAt": datetime.now(UTC).isoformat(),
                        "endedAt": None,
                    }]
            if "_trailingAutoPeriods" not in loaded:
                loaded["_trailingAutoPeriods"] = []
            legacy_stop_mode = loaded.get("globalStopLossMode")
            if legacy_stop_mode in {"off", "fixed_pips", None}:
                loaded["globalStopLossMode"] = "fixed_percent"
                loaded.setdefault("globalStopLossPercent", defaults["globalStopLossPercent"])
                portfolio_risk_state_migrated = True
            elif legacy_stop_mode == "daily_volatility":
                loaded["globalStopLossMode"] = "automatic_ema"
                loaded.setdefault("globalStopLossScale", defaults["globalStopLossScale"])
                portfolio_risk_state_migrated = True
            elif legacy_stop_mode == "fixed_percent":
                loaded.setdefault("globalStopLossPercent", defaults["globalStopLossPercent"])
            elif legacy_stop_mode == "automatic_ema":
                loaded.setdefault("globalStopLossScale", defaults["globalStopLossScale"])
            if "trailingActivationOffsetPips" not in loaded:
                loaded["trailingActivationOffsetPips"] = loaded.get(
                    "trailingProfitBufferPips", defaults["trailingActivationOffsetPips"]
                )
            if "trailingGapPips" not in loaded:
                loaded["trailingGapPips"] = defaults["trailingGapPips"]
            if "trailingTimeCycleMinutes" not in loaded:
                try:
                    old_cycle_hours = Decimal(
                        str(loaded.get("trailingTimeCycleHours", defaults["trailingTimeCycleHours"]))
                    )
                    loaded["trailingTimeCycleMinutes"] = int(old_cycle_hours * Decimal(60))
                except (InvalidOperation, TypeError, ValueError, OverflowError):
                    loaded["trailingTimeCycleMinutes"] = defaults["trailingTimeCycleMinutes"]
            PORTFOLIO_RISK_STATE = loaded
        merged = {**defaults, **PORTFOLIO_RISK_STATE}
        if not isinstance(merged["trailingParameterMode"], str) or merged[
            "trailingParameterMode"
        ] not in {"manual", "automatic"}:
            raise HTTPException(
                status_code=500,
                detail="Saved account-wide trailing parameter mode is invalid",
            )
        trailing_auto_periods = merged.get("_trailingAutoPeriods")
        if not isinstance(trailing_auto_periods, list):
            raise HTTPException(
                status_code=500,
                detail="Saved account-wide automatic trailing periods are invalid",
            )
        validated_periods: list[dict[str, str | None]] = []
        for period in trailing_auto_periods:
            if not isinstance(period, dict):
                raise HTTPException(
                    status_code=500,
                    detail="Saved account-wide automatic trailing period is invalid",
                )
            try:
                started_at = datetime.fromisoformat(str(period["startedAt"]))
                ended_at_value = period.get("endedAt")
                ended_at = (
                    datetime.fromisoformat(str(ended_at_value))
                    if ended_at_value is not None
                    else None
                )
            except (KeyError, TypeError, ValueError) as exc:
                raise HTTPException(
                    status_code=500,
                    detail="Saved account-wide automatic trailing period is invalid",
                ) from exc
            if started_at.tzinfo is None:
                started_at = started_at.replace(tzinfo=UTC)
            if ended_at is not None and ended_at.tzinfo is None:
                ended_at = ended_at.replace(tzinfo=UTC)
            if ended_at is not None and ended_at <= started_at:
                raise HTTPException(
                    status_code=500,
                    detail="Saved account-wide automatic trailing period is invalid",
                )
            validated_periods.append({
                "startedAt": started_at.isoformat(),
                "endedAt": ended_at.isoformat() if ended_at else None,
            })
        if merged["trailingParameterMode"] == "automatic" and (
            not validated_periods or validated_periods[-1]["endedAt"] is not None
        ):
            raise HTTPException(
                status_code=500,
                detail="Active automatic trailing mode has no active period",
            )
        if merged["trailingParameterMode"] == "manual" and (
            validated_periods and validated_periods[-1]["endedAt"] is None
        ):
            raise HTTPException(
                status_code=500,
                detail="Manual trailing mode has an unclosed automatic period",
            )
        merged["_trailingAutoPeriods"] = validated_periods
        if not isinstance(merged["globalStopLossMode"], str) or merged[
            "globalStopLossMode"
        ] not in {"fixed_percent", "automatic_ema"}:
            raise HTTPException(
                status_code=500,
                detail="Saved account-wide stop-loss mode is invalid",
            )
        merged["globalStopLossEnabled"] = True
        merged.pop("globalStopLossPips", None)
        try:
            global_stop_loss_percent = Decimal(str(merged["globalStopLossPercent"]))
        except (InvalidOperation, TypeError, ValueError) as exc:
            raise HTTPException(
                status_code=500,
                detail="Saved account-wide stop-loss percentage is invalid",
            ) from exc
        if (
            not global_stop_loss_percent.is_finite()
            or global_stop_loss_percent < Decimal("0.01")
            or global_stop_loss_percent > Decimal(30)
        ):
            raise HTTPException(
                status_code=500,
                detail="Saved account-wide stop-loss percentage must be between 0.01 and 30%",
            )
        merged["globalStopLossPercent"] = format(global_stop_loss_percent, "f")
        try:
            global_stop_loss_scale = Decimal(str(merged["globalStopLossScale"]))
        except (InvalidOperation, TypeError, ValueError) as exc:
            raise HTTPException(
                status_code=500,
                detail="Saved automatic stop-loss scale is invalid",
            ) from exc
        if (
            not global_stop_loss_scale.is_finite()
            or global_stop_loss_scale < Decimal("0.25")
            or global_stop_loss_scale > Decimal(3)
            or (global_stop_loss_scale - Decimal("0.25")) % Decimal("0.05") != 0
        ):
            raise HTTPException(
                status_code=500,
                detail="Saved automatic stop-loss scale must be 0.25 to 3.00 in 0.05 steps",
            )
        merged["globalStopLossScale"] = format(global_stop_loss_scale, ".2f")
        if not isinstance(merged["highRiskFilterEnabled"], bool):
            raise HTTPException(
                status_code=500,
                detail="Saved aggregate stop-risk filter enabled flag is invalid",
            )
        try:
            aggregate_risk_percent = Decimal(
                str(merged["maxAggregateStopRiskPercent"])
            )
        except (InvalidOperation, TypeError, ValueError) as exc:
            raise HTTPException(
                status_code=500,
                detail="Saved aggregate stop-risk limit is invalid",
            ) from exc
        if (
            not aggregate_risk_percent.is_finite()
            or aggregate_risk_percent < Decimal("0.1")
            or aggregate_risk_percent > Decimal(100)
        ):
            raise HTTPException(
                status_code=500,
                detail="Saved aggregate stop-risk limit must be between 0.1 and 100% NAV",
            )
        merged["maxAggregateStopRiskPercent"] = format(
            aggregate_risk_percent,
            "f",
        )
        if not isinstance(merged["cancelCorrelatedOrdersOnFill"], bool):
            raise HTTPException(
                status_code=500,
                detail="Saved correlated-order protection flag is invalid",
            )
        if not isinstance(merged["entryPriceSource"], str) or merged[
            "entryPriceSource"
        ] not in {"market", "order_book", "order_book_level"}:
            raise HTTPException(
                status_code=500,
                detail="Saved account-wide entry price source is invalid",
            )
        if not isinstance(merged["inverseTrailingEntryEnabled"], bool):
            raise HTTPException(
                status_code=500,
                detail="Saved account-wide inverse trailing entry setting is invalid",
            )
        try:
            inverse_entry_wait_minutes = Decimal(
                str(merged["inverseTrailingEntryWaitMinutes"])
            )
        except (InvalidOperation, TypeError, ValueError) as exc:
            raise HTTPException(
                status_code=500,
                detail="Saved account-wide inverse entry wait must be a whole number of minutes",
            ) from exc
        if (
            not inverse_entry_wait_minutes.is_finite()
            or inverse_entry_wait_minutes
            != inverse_entry_wait_minutes.to_integral_value()
            or inverse_entry_wait_minutes < 1
            or inverse_entry_wait_minutes > 60
        ):
            raise HTTPException(
                status_code=500,
                detail="Saved account-wide inverse entry wait must be between 1 and 60 minutes",
            )
        merged["inverseTrailingEntryWaitMinutes"] = int(
            inverse_entry_wait_minutes
        )
        try:
            order_book_level = Decimal(str(merged["orderBookLevel"]))
        except (InvalidOperation, TypeError, ValueError) as exc:
            raise HTTPException(
                status_code=500,
                detail="Saved account-wide order-book row is invalid",
            ) from exc
        if (
            not order_book_level.is_finite()
            or order_book_level != order_book_level.to_integral_value()
            or order_book_level < 1
            or order_book_level > 10
        ):
            raise HTTPException(
                status_code=500,
                detail="Saved account-wide order-book row must be between 1 and 10",
            )
        merged["orderBookLevel"] = int(order_book_level)
        for key in ("trailingActivationOffsetPips", "trailingGapPips"):
            try:
                value = Decimal(str(merged[key]))
            except (InvalidOperation, TypeError, ValueError) as exc:
                raise HTTPException(
                    status_code=500,
                    detail=f"Saved account-wide {key} is invalid",
                ) from exc
            if not value.is_finite() or value <= 0 or value > 10000:
                raise HTTPException(
                    status_code=500,
                    detail=f"Saved account-wide {key} must be between 0 and 10000 pips",
                )
            merged[key] = format(value, "f")
        try:
            trailing_time_cycle_minutes = Decimal(
                str(merged["trailingTimeCycleMinutes"])
            )
        except (InvalidOperation, TypeError, ValueError) as exc:
            raise HTTPException(
                status_code=500,
                detail="Saved account-wide trailing time cycle is invalid",
            ) from exc
        if (
            not trailing_time_cycle_minutes.is_finite()
            or trailing_time_cycle_minutes
            != trailing_time_cycle_minutes.to_integral_value()
            or trailing_time_cycle_minutes < 15
            or trailing_time_cycle_minutes > 4320
            or trailing_time_cycle_minutes % 15 != 0
        ):
            raise HTTPException(
                status_code=500,
                detail="Saved account-wide trailing time cycle must be a 15-minute interval from 15 to 4320 minutes",
            )
        merged["trailingTimeCycleMinutes"] = int(trailing_time_cycle_minutes)
        merged["trailingProfitBufferPips"] = merged["trailingActivationOffsetPips"]
        merged["trailingTimeCycleHours"] = trailing_time_cycle_minutes / Decimal(60)
        if portfolio_risk_state_migrated:
            save_portfolio_risk_state(merged)
            portfolio_risk_state_migrated = False
        return merged

    def save_portfolio_risk_state(state: dict[str, object]) -> None:
        try:
            portfolio_risk_state_path.parent.mkdir(parents=True, exist_ok=True)
            temporary_path = portfolio_risk_state_path.with_suffix(".tmp")
            temporary_path.write_text(json.dumps(state, indent=2, default=str) + "\n", encoding="utf-8")
            temporary_path.replace(portfolio_risk_state_path)
        except OSError as exc:
            logger.exception("Could not persist portfolio risk state")
            raise HTTPException(status_code=500, detail="Portfolio risk configuration could not be saved") from exc
        PORTFOLIO_RISK_STATE.clear()
        PORTFOLIO_RISK_STATE.update(state)

    async def live_portfolio_risk(client: "OandaClient" | None = None) -> dict[str, object]:
        owns_client = client is None
        settings = OandaSettings.from_environment() if owns_client else None
        active_client = client
        if active_client is None:
            active_client = OandaClient(settings.token, settings.account_id, settings.environment)
        try:
            if owns_client:
                await active_client.__aenter__()
            if not hasattr(active_client, "get_account_summary") or not hasattr(active_client, "get_open_positions"):
                config = load_portfolio_risk_state()
                now = datetime.now(timezone.utc).isoformat()
                return {
                    "dailyLoss": "0.00%", "maxExposure": "0.00%", "marginLevel": "Unlimited",
                    "killSwitch": bool(config.get("stopped")), "stopped": bool(config.get("stopped")),
                    "stopReason": str(config.get("stopReason") or None) if config.get("stopped") else None,
                    "violations": [str(config.get("stopReason"))] if config.get("stopped") else [],
                    "exposureByPair": [], "maxOpenTrades": int(config["maxOpenTrades"]), "openTrades": 0,
                    "dailyLossPercent": 0.0, "dailyLossLimitPercent": float(config["dailyLossLimitPercent"]),
                    "drawdownPercent": 0.0, "maxDrawdownPercent": float(config["maxDrawdownPercent"]),
                    "marginUsedPercent": 0.0, "maxMarginUsagePercent": float(config["maxMarginUsagePercent"]),
                    "updatedAt": now, "config": {key: config[key] for key in portfolio_risk_defaults()},
                }
            account, positions = await asyncio.gather(
                active_client.get_account_summary(),
                active_client.get_open_positions(),
            )
        finally:
            if owns_client:
                await active_client.__aexit__(None, None, None)

        config = load_portfolio_risk_state()
        nav = account.nav
        margin_used = account.margin_used if account.margin_used is not None else max(Decimal("0"), nav - account.margin_available)
        margin_percent = float(margin_used / nav * Decimal("100") if nav else Decimal("0"))
        open_trades = sum(1 for position in positions if position.net_units != 0)

        runtime = PORTFOLIO_RISK_STATE
        today_key = datetime.now(timezone.utc).date().isoformat()
        if runtime.get("dayKey") != today_key:
            runtime["dayKey"] = today_key
            runtime["dayStartNav"] = str(nav)
        day_start_nav = Decimal(str(runtime.get("dayStartNav", nav)))
        daily_loss_percent = float(max(Decimal("0"), (day_start_nav - nav) / day_start_nav * Decimal("100"))) if day_start_nav else 0.0
        peak_nav = Decimal(str(runtime.get("peakNav", nav)))
        if nav > peak_nav:
            peak_nav = nav
        runtime["peakNav"] = str(peak_nav)
        drawdown_percent = float(max(Decimal("0"), (peak_nav - nav) / peak_nav * Decimal("100"))) if peak_nav else 0.0

        violations: list[str] = []
        if bool(config.get("stopped")):
            violations.append(str(config.get("stopReason") or "Portfolio risk gate is manually stopped"))
        if open_trades > int(config["maxOpenTrades"]):
            violations.append(f"Maximum open trades exceeded: {open_trades}/{config['maxOpenTrades']}")
        if drawdown_percent > float(config["maxDrawdownPercent"]):
            violations.append(f"Maximum drawdown exceeded: {drawdown_percent:.2f}%/{config['maxDrawdownPercent']}%")
        if daily_loss_percent > float(config["dailyLossLimitPercent"]):
            violations.append(f"Daily loss exceeded: {daily_loss_percent:.2f}%/{config['dailyLossLimitPercent']}%")
        if margin_percent > float(config["maxMarginUsagePercent"]):
            violations.append(f"Margin usage exceeded: {margin_percent:.2f}%/{config['maxMarginUsagePercent']}%")

        exposure = sum(abs(position.margin_used) for position in positions)
        exposure_percent = float(exposure / nav * Decimal("100") if nav else Decimal("0"))
        if exposure_percent > float(config["maxAccountExposurePercent"]):
            violations.append(f"Account exposure exceeded: {exposure_percent:.2f}%/{config['maxAccountExposurePercent']}%")

        save_portfolio_risk_state({key: value for key, value in {**config, **runtime}.items()})
        exposure_by_pair = [{"pair": position.instrument.replace("_", "/"), "value": f"{position.margin_used:,.2f}"} for position in positions if position.net_units != 0]
        blocked = bool(violations)
        return {
            "dailyLoss": f"{daily_loss_percent:.2f}%",
            "maxExposure": f"{exposure_percent:.2f}%",
            "marginLevel": f"{(nav / margin_used * Decimal('100')):.1f}%" if margin_used > 0 else "Unlimited",
            "killSwitch": blocked,
            "stopped": bool(config.get("stopped")) or blocked,
            "stopReason": " · ".join(violations) if violations else None,
            "violations": violations,
            "exposureByPair": exposure_by_pair,
            "maxOpenTrades": int(config["maxOpenTrades"]),
            "openTrades": open_trades,
            "dailyLossPercent": round(daily_loss_percent, 2),
            "dailyLossLimitPercent": float(config["dailyLossLimitPercent"]),
            "drawdownPercent": round(drawdown_percent, 2),
            "maxDrawdownPercent": float(config["maxDrawdownPercent"]),
            "marginUsedPercent": round(margin_percent, 2),
            "maxMarginUsagePercent": float(config["maxMarginUsagePercent"]),
            "updatedAt": datetime.now(timezone.utc).isoformat(),
            "config": {key: config[key] for key in portfolio_risk_defaults()},
        }

    @app.get("/api/v1/account/risk/portfolio/config")
    async def portfolio_risk_config_get() -> dict:
        config = load_portfolio_risk_state()
        defaults = portfolio_risk_defaults()
        return {key: config.get(key, defaults[key]) for key in defaults}

    @app.post("/api/v1/account/risk/portfolio/config")
    async def portfolio_risk_config_save(
        payload: dict,
        user_role: str | None = Header(default=None, alias="X-User-Role"),
        csrf_token: str | None = Header(default=None, alias="X-CSRF-Token"),
        session_token: str | None = Header(default=None, alias="X-Session-Token"),
    ) -> dict:
        validate_write_access(user_role, csrf_token, session_token)
        current = load_portfolio_risk_state()
        candidate = {**current}
        if "trailingParameterMode" in payload:
            mode = payload["trailingParameterMode"]
            if not isinstance(mode, str) or mode not in {"manual", "automatic"}:
                raise HTTPException(
                    status_code=400,
                    detail="trailingParameterMode must be manual or automatic",
                )
            previous_mode = current["trailingParameterMode"]
            periods = list(current["_trailingAutoPeriods"])
            changed_at = datetime.now(UTC).isoformat()
            if mode != previous_mode and mode == "automatic":
                periods.append({"startedAt": changed_at, "endedAt": None})
            elif mode != previous_mode:
                if not periods or periods[-1]["endedAt"] is not None:
                    raise HTTPException(
                        status_code=500,
                        detail="Active automatic trailing period could not be closed",
                    )
                periods[-1] = {
                    "startedAt": periods[-1]["startedAt"],
                    "endedAt": changed_at,
                }
            candidate["trailingParameterMode"] = mode
            candidate["_trailingAutoPeriods"] = periods
        numeric_fields = {
            "maxOpenTrades": (1, 1000, True),
            "maxDrawdownPercent": (0.1, 100, False),
            "dailyLossLimitPercent": (0.1, 100, False),
            "maxMarginUsagePercent": (1, 100, False),
            "maxAccountExposurePercent": (1, 1000, False),
        }
        for key, (minimum, maximum, integer_only) in numeric_fields.items():
            if key in payload:
                try:
                    value = Decimal(str(payload[key]))
                except (InvalidOperation, TypeError, ValueError) as exc:
                    raise HTTPException(status_code=400, detail=f"{key} must be a number") from exc
                if (
                    not value.is_finite()
                    or value < Decimal(str(minimum))
                    or value > Decimal(str(maximum))
                    or (integer_only and value != value.to_integral_value())
                ):
                    raise HTTPException(status_code=400, detail=f"{key} is outside the allowed range")
                candidate[key] = int(value) if integer_only else float(value)
        if "entryPriceSource" in payload:
            source = payload["entryPriceSource"]
            if not isinstance(source, str) or source not in {
                "market",
                "order_book",
                "order_book_level",
            }:
                raise HTTPException(
                    status_code=400,
                    detail="entryPriceSource must be 'market', 'order_book', or 'order_book_level'",
                )
            candidate["entryPriceSource"] = source
        if "inverseTrailingEntryEnabled" in payload:
            if not isinstance(payload["inverseTrailingEntryEnabled"], bool):
                raise HTTPException(
                    status_code=400,
                    detail="inverseTrailingEntryEnabled must be a boolean",
                )
            candidate["inverseTrailingEntryEnabled"] = payload[
                "inverseTrailingEntryEnabled"
            ]
        if "inverseTrailingEntryWaitMinutes" in payload:
            try:
                wait_minutes = Decimal(
                    str(payload["inverseTrailingEntryWaitMinutes"])
                )
            except (InvalidOperation, TypeError, ValueError) as exc:
                raise HTTPException(
                    status_code=400,
                    detail="inverseTrailingEntryWaitMinutes must be a whole number from 1 to 60",
                ) from exc
            if (
                not wait_minutes.is_finite()
                or wait_minutes != wait_minutes.to_integral_value()
                or wait_minutes < 1
                or wait_minutes > 60
            ):
                raise HTTPException(
                    status_code=400,
                    detail="inverseTrailingEntryWaitMinutes must be between 1 and 60",
                )
            candidate["inverseTrailingEntryWaitMinutes"] = int(wait_minutes)
        if "orderBookLevel" in payload:
            try:
                level = Decimal(str(payload["orderBookLevel"]))
            except (InvalidOperation, TypeError, ValueError) as exc:
                raise HTTPException(
                    status_code=400,
                    detail="orderBookLevel must be an integer from 1 to 10",
                ) from exc
            if (
                not level.is_finite()
                or level != level.to_integral_value()
                or level < 1
                or level > 10
            ):
                raise HTTPException(
                    status_code=400,
                    detail="orderBookLevel must be an integer from 1 to 10",
                )
            candidate["orderBookLevel"] = int(level)
        if "trailingTimeCycleMinutes" in payload:
            try:
                cycle_minutes = Decimal(str(payload["trailingTimeCycleMinutes"]))
            except (InvalidOperation, TypeError, ValueError) as exc:
                raise HTTPException(
                    status_code=400,
                    detail="trailingTimeCycleMinutes must be a 15-minute interval",
                ) from exc
            if (
                not cycle_minutes.is_finite()
                or cycle_minutes != cycle_minutes.to_integral_value()
                or cycle_minutes < 15
                or cycle_minutes > 4320
                or cycle_minutes % 15 != 0
            ):
                raise HTTPException(
                    status_code=400,
                    detail="trailingTimeCycleMinutes must be a 15-minute interval from 15 to 4320",
                )
            candidate["trailingTimeCycleMinutes"] = int(cycle_minutes)
        elif "trailingTimeCycleHours" in payload:
            try:
                cycle_minutes = Decimal(str(payload["trailingTimeCycleHours"])) * Decimal(60)
            except (InvalidOperation, TypeError, ValueError) as exc:
                raise HTTPException(
                    status_code=400,
                    detail="trailingTimeCycleHours must convert to a 15-minute interval",
                ) from exc
            if (
                not cycle_minutes.is_finite()
                or cycle_minutes != cycle_minutes.to_integral_value()
                or cycle_minutes < 15
                or cycle_minutes > 4320
                or cycle_minutes % 15 != 0
            ):
                raise HTTPException(
                    status_code=400,
                    detail="trailingTimeCycleHours must convert to a 15-minute interval from 15 to 4320 minutes",
                )
            candidate["trailingTimeCycleMinutes"] = int(cycle_minutes)
        for key in ("trailingActivationOffsetPips", "trailingGapPips"):
            if key in payload:
                value = positive_risk_config_value(payload[key], key)
                if value > 10000:
                    raise HTTPException(
                        status_code=400,
                        detail=f"{key} must not exceed 10000 pips",
                    )
                candidate[key] = format(value, "f")
        if (
            "trailingActivationOffsetPips" not in payload
            and "trailingProfitBufferPips" in payload
        ):
            value = positive_risk_config_value(
                payload["trailingProfitBufferPips"],
                "trailingProfitBufferPips",
            )
            if value > 10000:
                raise HTTPException(
                    status_code=400,
                    detail="trailingProfitBufferPips must not exceed 10000 pips",
                )
            candidate["trailingActivationOffsetPips"] = format(value, "f")
        candidate["trailingProfitBufferPips"] = candidate[
            "trailingActivationOffsetPips"
        ]
        candidate["trailingTimeCycleHours"] = candidate[
            "trailingTimeCycleMinutes"
        ] / 60
        if "globalStopLossMode" in payload:
            global_stop_mode = payload["globalStopLossMode"]
            if not isinstance(global_stop_mode, str) or global_stop_mode not in {
                "fixed_percent",
                "automatic_ema",
            }:
                raise HTTPException(
                    status_code=400,
                    detail="globalStopLossMode must be fixed_percent or automatic_ema",
                )
            if "globalStopLossEnabled" in payload and (
                not isinstance(payload["globalStopLossEnabled"], bool)
                or not payload["globalStopLossEnabled"]
            ):
                raise HTTPException(
                    status_code=400,
                    detail="globalStopLossEnabled must be true",
                )
            candidate["globalStopLossMode"] = global_stop_mode
            candidate["globalStopLossEnabled"] = True
        elif "globalStopLossEnabled" in payload:
            if payload["globalStopLossEnabled"] is not True:
                raise HTTPException(
                    status_code=400,
                    detail="globalStopLossEnabled must be true",
                )
            candidate["globalStopLossEnabled"] = True
        if "highRiskFilterEnabled" in payload:
            if not isinstance(payload["highRiskFilterEnabled"], bool):
                raise HTTPException(
                    status_code=400,
                    detail="highRiskFilterEnabled must be a boolean",
                )
            candidate["highRiskFilterEnabled"] = payload["highRiskFilterEnabled"]
        if "maxAggregateStopRiskPercent" in payload:
            try:
                aggregate_risk_percent = Decimal(
                    str(payload["maxAggregateStopRiskPercent"])
                )
            except (InvalidOperation, TypeError, ValueError) as exc:
                raise HTTPException(
                    status_code=400,
                    detail="maxAggregateStopRiskPercent must be a number",
                ) from exc
            if (
                not aggregate_risk_percent.is_finite()
                or aggregate_risk_percent < Decimal("0.1")
                or aggregate_risk_percent > Decimal(100)
            ):
                raise HTTPException(
                    status_code=400,
                    detail="maxAggregateStopRiskPercent must be between 0.1 and 100% NAV",
                )
            candidate["maxAggregateStopRiskPercent"] = format(
                aggregate_risk_percent,
                "f",
            )
        if "cancelCorrelatedOrdersOnFill" in payload:
            if not isinstance(payload["cancelCorrelatedOrdersOnFill"], bool):
                raise HTTPException(
                    status_code=400,
                    detail="cancelCorrelatedOrdersOnFill must be a boolean",
                )
            candidate["cancelCorrelatedOrdersOnFill"] = payload[
                "cancelCorrelatedOrdersOnFill"
            ]
        if "globalStopLossPercent" in payload:
            try:
                global_stop_loss_percent = Decimal(str(payload["globalStopLossPercent"]))
            except (InvalidOperation, TypeError, ValueError) as exc:
                raise HTTPException(
                    status_code=400,
                    detail="globalStopLossPercent must be a number",
                ) from exc
            if (
                not global_stop_loss_percent.is_finite()
                or global_stop_loss_percent < Decimal("0.01")
                or global_stop_loss_percent > Decimal(30)
            ):
                raise HTTPException(
                    status_code=400,
                    detail="globalStopLossPercent must be between 0.01 and 30",
                )
            candidate["globalStopLossPercent"] = format(global_stop_loss_percent, "f")
        if "globalStopLossScale" in payload:
            try:
                global_stop_loss_scale = Decimal(str(payload["globalStopLossScale"]))
            except (InvalidOperation, TypeError, ValueError) as exc:
                raise HTTPException(
                    status_code=400,
                    detail="globalStopLossScale must be a number",
                ) from exc
            if (
                not global_stop_loss_scale.is_finite()
                or global_stop_loss_scale < Decimal("0.25")
                or global_stop_loss_scale > Decimal(3)
                or (global_stop_loss_scale - Decimal("0.25")) % Decimal("0.05") != 0
            ):
                raise HTTPException(
                    status_code=400,
                    detail="globalStopLossScale must be 0.25 to 3.00 in 0.05 steps",
                )
            candidate["globalStopLossScale"] = format(global_stop_loss_scale, ".2f")
        candidate["stopped"] = bool(payload.get("stopped", current.get("stopped", False)))
        if candidate["stopped"]:
            candidate["stopReason"] = str(payload.get("stopReason") or "Manually stopped from the risk control panel")
        else:
            candidate["stopReason"] = None
        candidate["emailSummaryEnabled"] = bool(payload.get("emailSummaryEnabled", current.get("emailSummaryEnabled", True)))
        save_portfolio_risk_state(candidate)
        if candidate["emailSummaryEnabled"] and candidate["stopped"]:
            queue_email_notification(
                "auto_trade_failed",
                "Portfolio risk status: trading stopped",
                {"Status": "STOPPED", "Reason": str(candidate.get("stopReason") or "Manual portfolio stop"), "Limits": "Account-wide risk limits are active"},
            )
        record_audit_event("risk.portfolio.update", details={"source": "operator-config"}, username=user_role)
        defaults = portfolio_risk_defaults()
        return {key: candidate.get(key, defaults[key]) for key in defaults}

    @app.get("/api/v1/account/risk/portfolio")
    async def portfolio_risk_summary() -> dict:
        try:
            return await live_portfolio_risk()
        except (OandaAPIError, ValueError, InvalidOperation) as exc:
            raise HTTPException(status_code=503, detail=f"Live portfolio risk unavailable: {exc}") from exc

    @app.get("/api/v1/account/risk/aggregate-stop-risk")
    async def aggregate_stop_risk_summary(
        user_role: str | None = Header(default=None, alias="X-User-Role"),
        session_token: str | None = Header(default=None, alias="X-Session-Token"),
    ) -> dict:
        validate_read_access(user_role, session_token)
        config = load_portfolio_risk_state()
        try:
            settings = OandaSettings.from_environment()
            async with OandaClient(
                settings.token,
                settings.account_id,
                settings.environment,
            ) as client:
                account = await client.get_account_summary()
                assessment = await calculate_live_aggregate_stop_risk(
                    client,
                    account_nav=account.nav,
                    account_currency=account.currency,
                    max_risk_percent=Decimal(
                        str(config["maxAggregateStopRiskPercent"])
                    ),
                )
        except (OandaAPIError, RiskFilterUnavailable, ValueError, InvalidOperation) as exc:
            raise HTTPException(
                status_code=503,
                detail=f"Aggregate stop risk unavailable: {exc}",
            ) from exc
        return {
            "riskAmount": (
                format(assessment.risk_amount, "f")
                if assessment.risk_amount is not None
                else None
            ),
            "limitAmount": format(assessment.limit_amount, "f"),
            "utilizationPercent": (
                float(assessment.utilization_percent)
                if assessment.utilization_percent is not None
                else None
            ),
            "level": assessment.level,
            "blocked": assessment.blocked,
            "reason": assessment.reason,
            "unprotectedPositions": assessment.unprotected_positions,
            "accountCurrency": account.currency,
            "filterEnabled": config["highRiskFilterEnabled"],
            "maxRiskPercent": config["maxAggregateStopRiskPercent"],
            "updatedAt": datetime.now(UTC).isoformat(),
        }

    async def live_automatic_trailing_parameters(
        client: OandaClient,
        instrument: OandaInstrument,
        *,
        side: str,
        reference_price: Decimal,
    ) -> AutomaticTrailingParameters:
        m5_candles = await client.get_candles(instrument.name, "M5", count=31)
        h1_candles = await client.get_candles(instrument.name, "H1", count=31)
        d1_candles = await client.get_candles(instrument.name, "D", count=31)
        h4_candles = await client.get_candles(instrument.name, "H4", count=31)
        return automatic_trailing_parameters(
            m5_candles,
            h1_candles,
            d1_candles,
            h4_candles,
            instrument,
            side=side,
            reference_price=reference_price,
        )

    @app.get("/api/v1/account/risk")
    async def account_risk() -> dict:
        try:
            return await live_portfolio_risk()
        except (OandaAPIError, ValueError, InvalidOperation) as exc:
            raise HTTPException(status_code=503, detail=f"Live portfolio risk unavailable: {exc}") from exc

    @app.get("/api/v1/account/risk/config")
    async def risk_config(pair: str = "EUR/USD") -> dict:
        config = effective_risk_config_for_pair(pair)
        warning = RISK_CONFIG_RECOVERY_WARNINGS.get(normalize_pair(pair))
        if warning:
            config["globalSignalConfigWarning"] = warning
        return config

    @app.get("/api/v1/markets/global-signal-ema-band")
    async def global_signal_ema_band(
        pair: str = "EUR/USD",
        timeframe: str = "M15",
        count: int = 500,
    ) -> dict:
        normalized_pair = normalize_pair(pair)
        instrument = normalized_pair.replace("/", "_")
        try:
            primary_timeframe = validate_supertrend_timeframe(timeframe)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        count = max(30, min(count, 5000))
        settings = OandaSettings.from_environment()
        if not settings.token or not settings.account_id:
            raise HTTPException(
                status_code=503,
                detail="Complete and confirm the OANDA account in Setup to load D1 EMA guides.",
            )
        try:
            async with OandaClient(
                settings.token,
                settings.account_id,
                environment=settings.environment,
            ) as client:
                primary_candles = await client.get_candles(
                    instrument,
                    supertrend_granularity(primary_timeframe),
                    count=count,
                )
                primary_times = [
                    pd.Timestamp(candle.time) for candle in primary_candles
                ]
                daily_span_seconds = (
                    (max(primary_times) - min(primary_times)).total_seconds()
                    if primary_times
                    else 0
                )
                daily_count = min(
                    max(60, math.ceil(daily_span_seconds / 86400) + 60),
                    5000,
                )
                daily_candles = await client.get_candles(
                    instrument,
                    "D",
                    count=daily_count,
                )
            bands = global_signal_ema_band_series(
                [candle.time for candle in primary_candles],
                primary_timeframe,
                [
                    {
                        "time": candle.time,
                        "high": candle.high,
                        "low": candle.low,
                        "complete": candle.complete,
                    }
                    for candle in daily_candles
                ],
            )
            ema_close_values = global_signal_ema_close_series(
                [candle.time for candle in primary_candles],
                primary_timeframe,
                [
                    {
                        "time": candle.time,
                        "close": candle.close,
                        "complete": candle.complete,
                    }
                    for candle in daily_candles
                ],
            )
        except (OandaAPIError, OSError, InvalidOperation, ValueError) as exc:
            raise HTTPException(
                status_code=503,
                detail=f"Global Signal D1 EMA guides unavailable for {normalized_pair}: {exc}",
            ) from exc

        return {
            "pair": normalized_pair,
            "timeframe": primary_timeframe,
            "points": [
                {
                    "time": candle.time,
                    "emaHigh": str(band[0]) if band else None,
                    "emaLow": str(band[1]) if band else None,
                    "emaClose": str(ema_close) if ema_close is not None else None,
                }
                for candle, band, ema_close in zip(
                    primary_candles,
                    bands,
                    ema_close_values,
                    strict=True,
                )
            ],
        }

    @app.get("/api/v1/account/risk/ema-stop-preview")
    async def risk_ema_stop_preview(pair: str = "EUR/USD") -> dict:
        normalized_pair = normalize_pair(pair)
        instrument = normalized_pair.replace("/", "_")
        settings = OandaSettings.from_environment()
        if not settings.token or not settings.account_id:
            raise HTTPException(
                status_code=503,
                detail="Complete and confirm the OANDA account in Setup to load daily EMA(5).",
            )
        try:
            async with OandaClient(
                settings.token,
                settings.account_id,
                environment=settings.environment,
            ) as client:
                candles = await client.get_candles(instrument, "D", count=31)
            band = calculate_daily_ema_band(candles)
        except (OandaAPIError, OSError, InvalidOperation, ValueError) as exc:
            raise HTTPException(
                status_code=503,
                detail=f"Daily EMA(5) band unavailable for {normalized_pair}: {exc}",
            ) from exc
        return {
            "pair": normalized_pair,
            "emaHigh5Daily": str(band.ema_high_5),
            "emaLow5Daily": str(band.ema_low_5),
            "rangePercent": str(band.range_percent),
            "completedDailyCandles": band.completed_daily_candles,
        }

    @app.get("/api/v1/account/risk/stop-preview")
    async def risk_stop_preview(
        pair: str = "EUR/USD",
        side: str = "BUY",
    ) -> dict:
        normalized_pair = normalize_pair(pair)
        instrument = normalized_pair.replace("/", "_")
        normalized_side = side.upper()
        if normalized_side not in {"BUY", "SELL"}:
            raise HTTPException(status_code=422, detail="side must be BUY or SELL")

        settings = OandaSettings.from_environment()
        if not settings.token or not settings.account_id:
            raise HTTPException(
                status_code=503,
                detail="Complete and confirm the OANDA account in Setup to preview risk.",
            )
        try:
            async with OandaClient(
                settings.token,
                settings.account_id,
                environment=settings.environment,
            ) as client:
                instruments = await client.get_instruments((instrument,))
                if not instruments:
                    raise HTTPException(
                        status_code=503,
                        detail=f"OANDA instrument metadata is unavailable for {normalized_pair}.",
                    )
                metadata = instruments[0]
                pricing = await client.get_pricing(
                    (instrument,),
                    include_home_conversions=True,
                )
                if not pricing.prices:
                    raise HTTPException(
                        status_code=503,
                        detail=f"OANDA quote is unavailable for {normalized_pair}.",
                    )
                account = await client.get_account_summary()
                candles = await client.get_candles(instrument, "D", count=31)
                portfolio_config = load_portfolio_risk_state()
                if portfolio_config["globalStopLossMode"] == "automatic_ema":
                    ema_band = calculate_daily_ema_band(candles)
                    stop_percent = ema_band.range_percent * Decimal(
                        str(portfolio_config["globalStopLossScale"])
                    )
                else:
                    stop_percent = Decimal(
                        str(portfolio_config["globalStopLossPercent"])
                    )
                quote_currency = metadata.quote_currency
                if not quote_currency:
                    raise HTTPException(
                        status_code=503,
                        detail=f"OANDA quote currency is unavailable for {normalized_pair}.",
                    )
                if quote_currency.upper() == account.currency.upper():
                    quote_to_account_rate = Decimal(1)
                else:
                    conversion = pricing.home_conversions.get(quote_currency.upper())
                    if conversion is None:
                        raise HTTPException(
                            status_code=503,
                            detail=(
                                f"OANDA account-loss conversion is unavailable for "
                                f"{quote_currency.upper()} to {account.currency.upper()}."
                            ),
                        )
                    quote_to_account_rate = conversion.account_loss

                quote = pricing.prices[0]
                preview = calculate_risk_stop_preview(
                    candles=candles,
                    instrument=metadata,
                    side=normalized_side,
                    bid=quote.bid,
                    ask=quote.ask,
                    account_nav=account.nav,
                    risk_fraction=Decimal(str(settings.risk_fraction)),
                    quote_to_account_rate=quote_to_account_rate,
                    stop_percent=stop_percent,
                )
        except HTTPException:
            raise
        except (OandaAPIError, OSError, InvalidOperation, ValueError) as exc:
            raise HTTPException(
                status_code=503,
                detail=f"Risk preview unavailable for {normalized_pair}: {exc}",
            ) from exc

        return {
            "pair": normalized_pair,
            "side": preview.side,
            "entryPrice": str(preview.entry_price),
            "stopPrice": str(preview.stop_price),
            "emergencyStopPrice": str(preview.emergency_stop_price),
            "pipSize": str(preview.pip_size),
            "pipLocation": metadata.pip_location,
            "stopDistancePips": str(preview.pip_distance),
            "emergencyStopDistancePips": str(preview.emergency_pip_distance),
            "stopPercent": str(preview.stop_percent),
            "emaRangePercent": str(preview.ema_range_percent),
            "emaHigh5Daily": str(preview.ema_high_5),
            "emaLow5Daily": str(preview.ema_low_5),
            "riskFraction": str(preview.risk_fraction),
            "riskBudget": str(preview.risk_budget),
            "estimatedRisk": str(preview.estimated_risk),
            "accountCurrency": account.currency,
            "quoteToAccountLossRate": str(preview.quote_to_account_rate),
            "units": str(preview.units),
            "sizingStatus": (
                "below_minimum_trade_size" if preview.units == 0 else "sized"
            ),
            "completedDailyCandles": preview.completed_daily_candles,
        }

    @app.get("/api/v1/account/risk/trailing-preview")
    async def risk_trailing_preview(
        pair: str = "EUR/USD",
        side: str = "BUY",
        user_role: str | None = Header(default=None, alias="X-User-Role"),
        session_token: str | None = Header(default=None, alias="X-Session-Token"),
    ) -> dict:
        validate_read_access(user_role, session_token)
        if side not in {"BUY", "SELL"}:
            raise HTTPException(
                status_code=400,
                detail="Trailing preview side must be BUY or SELL.",
            )
        normalized_pair = normalize_pair(pair)
        instrument_name = normalized_pair.replace("/", "_")
        settings = OandaSettings.from_environment()
        if not settings.token or not settings.account_id:
            raise HTTPException(
                status_code=503,
                detail=(
                    "Complete and confirm the OANDA account in Setup to preview "
                    "trailing parameters."
                ),
            )
        try:
            async with OandaClient(
                settings.token,
                settings.account_id,
                environment=settings.environment,
            ) as client:
                instruments = await client.get_instruments((instrument_name,))
                if not instruments:
                    raise HTTPException(
                        status_code=503,
                        detail=f"OANDA instrument metadata is unavailable for {normalized_pair}.",
                    )
                metadata = instruments[0]
                quotes = await client.get_prices((instrument_name,))
                quote = next(
                    (
                        item
                        for item in quotes
                        if item.instrument == instrument_name
                    ),
                    None,
                )
                if quote is None or not quote.tradeable:
                    raise ValueError(
                        f"A tradeable OANDA quote is unavailable for {normalized_pair}."
                    )
                reference_price = quote.ask if side == "BUY" else quote.bid
                parameters = await live_automatic_trailing_parameters(
                    client,
                    metadata,
                    side=side,
                    reference_price=reference_price,
                )
        except HTTPException:
            raise
        except (
            AttributeError,
            InvalidOperation,
            OandaAPIError,
            OSError,
            TimeoutError,
            TypeError,
            ValueError,
        ) as exc:
            logger.warning(
                "Automatic trailing preview calculation failed for %s: %s",
                normalized_pair,
                exc,
            )
            raise HTTPException(
                status_code=503,
                detail=(
                    "Automatic trailing preview is unavailable because the live quote, "
                    "completed candles, or instrument metadata could not be validated."
                ),
            ) from exc
        return {
            "pair": normalized_pair,
            "side": side,
            "referencePrice": format(parameters.reference_price, "f"),
            "activationOffsetPips": format(parameters.activation_offset_pips, "f"),
            "initialGapPips": format(parameters.initial_gap_pips, "f"),
            "cycleMinutes": parameters.cycle_minutes,
            "atrM5": format(parameters.atr_m5, "f"),
            "atrH1": format(parameters.atr_h1, "f"),
            "atrD1": format(parameters.atr_d1, "f"),
            "smaHighH4": format(parameters.sma_high_h4, "f"),
            "smaLowH4": format(parameters.sma_low_h4, "f"),
            "channelPositionPercent": format(
                parameters.channel_position_percent, "f"
            ),
            "directionalMultiplier": format(
                parameters.directional_multiplier, "f"
            ),
            "pipSize": format(metadata.pip_size, "f"),
            "completedM5Candles": parameters.completed_m5_candles,
            "completedH1Candles": parameters.completed_h1_candles,
            "completedD1Candles": parameters.completed_d1_candles,
            "completedH4Candles": parameters.completed_h4_candles,
        }

    @app.get("/api/v1/account/risk/supertrend-filter")
    async def risk_supertrend_filter(
        pair: str = "EUR/USD",
        timeframe: str = "15m",
        count: int = Query(default=500, ge=1, le=5000),
        supertrend_timeframe: str | None = None,
    ) -> dict:
        normalized_pair = normalize_pair(pair)
        instrument = normalized_pair.replace("/", "_")
        risk = risk_config_for_pair(normalized_pair)
        try:
            configured_timeframe = supertrend_filter_settings(risk)
            selected_timeframe = validate_supertrend_timeframe(
                supertrend_timeframe or configured_timeframe
            )
            normalized_primary_timeframe = freqtrade_timeframe(timeframe)
            primary_granularity = oanda_granularity(normalized_primary_timeframe)
            filter_count = required_supertrend_candle_count(
                normalized_primary_timeframe,
                selected_timeframe,
                count,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        settings = OandaSettings.from_environment()
        if not settings.token or not settings.account_id:
            raise HTTPException(
                status_code=503,
                detail="Complete and confirm the OANDA account in Setup to load Supertrend data.",
            )
        try:
            async with OandaClient(
                settings.token,
                settings.account_id,
                environment=settings.environment,
            ) as client:
                primary_raw = await client.get_candles(
                    instrument, primary_granularity, count=count
                )
                filter_raw = await client.get_candles(
                    instrument, supertrend_granularity(selected_timeframe), count=filter_count
                )
                primary = _candle_frame(
                    [candle for candle in primary_raw if candle.complete]
                )
                higher = _candle_frame(
                    [candle for candle in filter_raw if candle.complete]
                )
                analysis = analyze_supertrend_filter(
                    primary,
                    higher,
                    normalized_primary_timeframe,
                    selected_timeframe,
                )
        except (OandaAPIError, OSError, ValueError) as exc:
            raise HTTPException(
                status_code=503,
                detail=f"Supertrend analysis unavailable for {normalized_pair}: {exc}",
            ) from exc
        return {
            "pair": normalized_pair,
            "timeframe": normalized_primary_timeframe,
            "checkedAt": datetime.now(UTC).isoformat(),
            **analysis,
        }

    def positive_risk_config_value(value: object, name: str) -> Decimal:
        try:
            parsed = Decimal(
                str(value)
                .replace(",", "")
                .replace("$", "")
                .replace("%", "")
                .strip()
            )
        except (InvalidOperation, TypeError, ValueError) as exc:
            raise HTTPException(
                status_code=400, detail=f"{name} must be a positive number"
            ) from exc
        if not parsed.is_finite() or parsed <= 0:
            raise HTTPException(status_code=400, detail=f"{name} must be a positive number")
        return parsed

    @app.post("/api/v1/account/risk/config")
    async def save_risk_config(
        payload: dict,
        user_role: str | None = Header(default=None, alias="X-User-Role"),
        csrf_token: str | None = Header(default=None, alias="X-CSRF-Token"),
        session_token: str | None = Header(default=None, alias="X-Session-Token"),
    ) -> dict:
        validate_write_access(user_role, csrf_token, session_token)
        pair = str(payload.get("pair", "EUR/USD"))
        current = effective_risk_config_for_pair(pair)
        candidate = dict(current)
        configurable_fields = (
            "leverage",
            "maxExposure",
            "maxExposureMode",
            "side",
            "supertrendTimeframe",
            "globalSignalEnabled",
            "globalSignalEma7FilterEnabled",
            "globalSignalEntryMomentumFilterEnabled",
            "globalSignalLossTrailingEnabled",
            "globalSignalPrimaryTimeframe",
            "globalSignalExtremaOrder",
            "globalSignalExitMode",
            "globalSignalEntryMode",
            "globalSignalEntryTrackingSeconds",
            "stopLoss",
            "stopLossMode",
            "takeProfit",
            "takeProfitMode",
            "averageEntry",
            "averageEntryMode",
            "maxAdds",
        )
        for key in configurable_fields:
            if key in payload:
                candidate[key] = payload[key]
        previous_stop_loss_override = current.get("stopLossOverride") is True
        stop_loss_changed = any(
            key in payload and payload[key] != current.get(key)
            for key in ("stopLoss", "stopLossMode")
        )
        candidate["stopLossOverride"] = previous_stop_loss_override or stop_loss_changed
        candidate["stopLossSource"] = (
            "operator-config"
            if candidate["stopLossOverride"]
            else current.get("stopLossSource", "default-policy")
        )
        if str(candidate["side"]).upper() not in {"LONG", "SHORT", "BOTH", "NONE", "AUTO"}:
            raise HTTPException(
                status_code=400,
                detail="Risk side must be LONG, SHORT, BOTH, NONE, or AUTO",
            )
        try:
            candidate["supertrendTimeframe"] = validate_supertrend_timeframe(
                candidate["supertrendTimeframe"]
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        try:
            global_signal = validate_global_signal_settings(candidate)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        candidate.update({
            "globalSignalEnabled": global_signal["enabled"],
            "globalSignalEma7FilterEnabled": global_signal[
                "ema7_filter_enabled"
            ],
            "globalSignalEntryMomentumFilterEnabled": (
                global_signal["entry_momentum_filter_enabled"]
            ),
            "globalSignalLossTrailingEnabled": (
                global_signal["loss_trailing_enabled"]
            ),
            "globalSignalPrimaryTimeframe": global_signal["primary_timeframe"],
            "globalSignalExtremaOrder": global_signal["extrema_order"],
            "globalSignalExitMode": global_signal["exit_mode"],
            "globalSignalEntryMode": global_signal["entry_mode"],
            "globalSignalEntryTrackingSeconds": global_signal[
                "entry_tracking_seconds"
            ],
        })
        candidate.pop("globalSignalRegimeTimeframe", None)
        candidate.pop("globalSignalCrossSource", None)
        candidate.pop("globalSignalEntryRetracementPips", None)
        if candidate["maxExposureMode"] not in {
            "margin_gbp",
            "margin_percent",
            "units",
            "percent",
            "absolute",
        }:
            raise HTTPException(
                status_code=400,
                detail="maxExposureMode must be margin_gbp, margin_percent, or units",
            )
        for key in ("stopLossMode", "takeProfitMode", "averageEntryMode"):
            if candidate[key] not in {"percent", "price", "pips"}:
                raise HTTPException(
                    status_code=400, detail=f"{key} must be percent, price, or pips"
                )
        candidate["pair"] = pair.replace("_", "/").upper()
        candidate["source"] = "operator-config"
        candidate.pop("units", None)
        candidate.pop("riskBudget", None)
        candidate.pop("riskBudgetMode", None)
        max_exposure = positive_risk_config_value(candidate["maxExposure"], "maxExposure")
        if candidate["maxExposureMode"] == "margin_percent" and max_exposure > 100:
            raise HTTPException(
                status_code=400,
                detail="maxExposure must be positive; margin_percent cannot exceed 100",
            )
        candidate["maxExposure"] = str(max_exposure)
        candidate["trailingProfitBufferPips"] = str(
            positive_risk_config_value(
                candidate["trailingProfitBufferPips"],
                "trailingProfitBufferPips",
            )
        )
        persisted_configs = {
            **RISK_CONFIG_BY_PAIR,
            candidate["pair"]: candidate,
        }
        try:
            risk_config_state_path.parent.mkdir(parents=True, exist_ok=True)
            temporary_path = risk_config_state_path.with_suffix(".tmp")
            temporary_path.write_text(
                json.dumps(persisted_configs, indent=2, default=str) + "\n",
                encoding="utf-8",
            )
            temporary_path.replace(risk_config_state_path)
        except OSError as exc:
            logger.exception("Could not persist risk configuration")
            raise HTTPException(
                status_code=500,
                detail=f"Risk configuration could not be saved: {exc}",
            ) from exc
        RISK_CONFIG_BY_PAIR[candidate["pair"]] = candidate
        RISK_CONFIG_RECOVERY_WARNINGS.pop(candidate["pair"], None)
        record_audit_event(
            "risk.config.update",
            details={"pair": candidate["pair"], "source": candidate["source"]},
            username=user_role,
            role=user_role,
            allowed=True,
        )
        return dict(candidate)

    @app.post("/api/v1/account/risk/config/apply-global-signal")
    async def apply_global_signal_to_all_pairs(
        payload: dict,
        user_role: str | None = Header(default=None, alias="X-User-Role"),
        csrf_token: str | None = Header(default=None, alias="X-CSRF-Token"),
        session_token: str | None = Header(default=None, alias="X-Session-Token"),
    ) -> dict:
        validate_write_access(user_role, csrf_token, session_token)

        global_signal_fields = (
            "globalSignalEnabled",
            "globalSignalPrimaryTimeframe",
            "globalSignalExtremaOrder",
            "globalSignalExitMode",
        )
        if not isinstance(payload.get("pair"), str) or any(
            field not in payload for field in global_signal_fields
        ):
            raise HTTPException(
                status_code=400,
                detail="A source pair and complete Global Signal settings are required",
            )
        source_pair = normalize_pair(payload["pair"].strip())
        if re.fullmatch(r"[A-Z0-9]{2,6}/[A-Z0-9]{2,6}", source_pair) is None:
            raise HTTPException(status_code=400, detail="Source pair is invalid")
        global_signal_input = {
            field: payload[field] for field in global_signal_fields
        }
        if "globalSignalEma7FilterEnabled" in payload:
            global_signal_input["globalSignalEma7FilterEnabled"] = payload[
                "globalSignalEma7FilterEnabled"
            ]
        for optional_field in (
            "globalSignalEntryMomentumFilterEnabled",
            "globalSignalLossTrailingEnabled",
        ):
            if optional_field in payload:
                global_signal_input[optional_field] = payload[optional_field]
        try:
            validated_global_signal = validate_global_signal_settings({
                **GLOBAL_SIGNAL_DEFAULTS,
                **global_signal_input,
            })
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        settings_to_apply = {
            "globalSignalEnabled": validated_global_signal["enabled"],
            "globalSignalEma7FilterEnabled": validated_global_signal[
                "ema7_filter_enabled"
            ],
            "globalSignalPrimaryTimeframe": validated_global_signal[
                "primary_timeframe"
            ],
            "globalSignalExtremaOrder": validated_global_signal["extrema_order"],
            "globalSignalExitMode": validated_global_signal["exit_mode"],
        }
        for optional_field, setting_name in (
            (
                "globalSignalEntryMomentumFilterEnabled",
                "entry_momentum_filter_enabled",
            ),
            ("globalSignalLossTrailingEnabled", "loss_trailing_enabled"),
        ):
            if optional_field in payload:
                settings_to_apply[optional_field] = validated_global_signal[
                    setting_name
                ]

        risk_config_for_pair(source_pair)
        setup = load_forex_config(
            Path(os.environ.get("OANDA_CONFIG_PATH", "user_data/config.json"))
        )
        configured_instruments = os.environ.get("OANDA_INSTRUMENTS")
        exchange_config = setup.get("exchange", {})
        if not isinstance(exchange_config, dict):
            exchange_config = {}
        raw_pairs: object = (
            configured_instruments.split(",")
            if configured_instruments
            else exchange_config.get("pair_whitelist", ())
        )
        if isinstance(raw_pairs, (list, tuple, set)):
            configured_pairs = [
                normalize_pair(str(raw_pair).strip())
                for raw_pair in raw_pairs
                if str(raw_pair).strip()
                and re.fullmatch(
                    r"[A-Z0-9]{2,6}/[A-Z0-9]{2,6}",
                    normalize_pair(str(raw_pair).strip()),
                )
            ]
        elif isinstance(raw_pairs, str):
            configured_pairs = [
                normalize_pair(raw_pair.strip())
                for raw_pair in raw_pairs.split(",")
                if raw_pair.strip()
                and re.fullmatch(
                    r"[A-Z0-9]{2,6}/[A-Z0-9]{2,6}",
                    normalize_pair(raw_pair.strip()),
                )
            ]
        else:
            configured_pairs = []

        if configured_pairs:
            if source_pair not in configured_pairs:
                raise HTTPException(
                    status_code=400,
                    detail="The source pair is not part of the configured instrument list",
                )
            target_pairs = list(dict.fromkeys(configured_pairs))
        else:
            target_pairs = list(RISK_CONFIG_BY_PAIR)
            if source_pair not in target_pairs:
                raise HTTPException(
                    status_code=400,
                    detail="No configured instrument list is available for this source pair",
                )

        updated_configs: dict[str, dict[str, object]] = {}
        for target_pair in target_pairs:
            candidate = dict(risk_config_for_pair(target_pair))
            candidate.update(settings_to_apply)
            candidate["pair"] = target_pair
            updated_configs[target_pair] = candidate

        persisted_configs = {**RISK_CONFIG_BY_PAIR, **updated_configs}
        try:
            risk_config_state_path.parent.mkdir(parents=True, exist_ok=True)
            temporary_path = risk_config_state_path.with_suffix(".tmp")
            temporary_path.write_text(
                json.dumps(persisted_configs, indent=2, default=str) + "\n",
                encoding="utf-8",
            )
            temporary_path.replace(risk_config_state_path)
        except OSError as exc:
            logger.exception("Could not persist Global Signal settings for all pairs")
            raise HTTPException(
                status_code=500,
                detail=f"Global Signal settings could not be saved: {exc}",
            ) from exc

        RISK_CONFIG_BY_PAIR.update(updated_configs)
        for target_pair in updated_configs:
            RISK_CONFIG_RECOVERY_WARNINGS.pop(target_pair, None)
        record_audit_event(
            "risk.global_signal.apply_all",
            details={
                "sourcePair": source_pair,
                "affectedPairs": target_pairs,
                "settings": settings_to_apply,
            },
            username=user_role,
            role=user_role,
            allowed=True,
        )
        return {
            "pairCount": len(updated_configs),
            "pairs": target_pairs,
            "settings": settings_to_apply,
        }

    @app.get("/api/v1/audit/logs")
    async def audit_logs() -> list[dict]:
        return [
            {
                "timestamp": entry["timestamp"],
                "event": entry["event"],
                "username": entry["username"],
                "role": entry["role"],
                "allowed": entry["allowed"],
                "details": entry["details"],
            }
            for entry in AUDIT_LOGS
        ]

    @app.get("/api/v1/orders")
    async def orders(
        status: str = "all",
        limit: int = Query(default=50, ge=1, le=500),
    ) -> dict:
        normalized_status = status.strip().lower()
        allowed_statuses = {
            "all",
            "open",
            "closed",
            "profitable",
            "losing",
            "filled",
            "pending",
            "cancelled",
            "rejected",
        }
        if normalized_status not in allowed_statuses:
            raise HTTPException(
                status_code=400,
                detail=f"status must be one of: {', '.join(sorted(allowed_statuses))}",
            )

        try:
            settings = OandaSettings.from_environment()
            async with OandaClient(
                settings.token, settings.account_id, environment=settings.environment
            ) as client:
                tasks: list[tuple[str, object]] = []
                pnl_status = normalized_status in {"profitable", "losing"}
                history_limit = 500 if pnl_status else limit
                if normalized_status in {"all", "pending"}:
                    tasks.append(("pending", client.get_pending_orders()))
                if normalized_status in {
                    "all",
                    "open",
                    "profitable",
                    "losing",
                    "filled",
                }:
                    tasks.append(("open", client.get_open_trades()))
                if normalized_status in {
                    "all",
                    "closed",
                    "profitable",
                    "losing",
                    "filled",
                }:
                    tasks.append(("closed", client.get_closed_trades(count=history_limit)))
                if normalized_status in {
                    "all",
                    "filled",
                    "cancelled",
                    "rejected",
                }:
                    transaction_types = {
                        "filled": ("ORDER_FILL",),
                        "cancelled": ("ORDER_CANCEL",),
                        "rejected": ORDER_REJECTION_TRANSACTION_TYPES,
                    }.get(
                        normalized_status,
                        ORDER_TRANSACTION_FILTERS,
                    )
                    tasks.append(
                        (
                            "transactions",
                            client.get_order_transactions(
                                count=limit,
                                transaction_types=transaction_types,
                            ),
                        )
                    )
                tasks.append(("account", client.get_account_summary()))
                results = await asyncio.gather(*(task for _, task in tasks))
            fetched = dict(zip((name for name, _ in tasks), results, strict=True))
            account_currency = str(fetched["account"].currency)

            rows: list[dict] = []
            open_trade_pnl: dict[str, str] = {}
            entry_signal_by_trade_id: dict[str, dict[str, str | None]] = {}
            open_trades = fetched.get("open", [])
            closed_trades = fetched.get("closed", [])
            for trade in open_trades:
                trade_id = str(trade.get("id", ""))
                signal_metadata = entry_signal_metadata(trade)
                if trade_id:
                    entry_signal_by_trade_id[trade_id] = signal_metadata
                if trade_id:
                    open_trade_pnl[trade_id] = str(trade.get("unrealizedPL", "0"))
                units = Decimal(str(trade.get("currentUnits", "0")))
                rows.append(
                    {
                        "id": trade_id,
                        "symbol": normalize_pair(str(trade.get("instrument", ""))),
                        "side": "BUY" if units >= 0 else "SELL",
                        "volume": str(abs(units)),
                        "status": "Open",
                        "createdAt": trade.get("openTime"),
                        "risk": "—",
                        "pnl": str(trade.get("unrealizedPL", "0")),
                        "pnlCurrency": account_currency,
                        "source": "trade",
                        "reason": None,
                        **signal_metadata,
                    }
                )
            for trade in closed_trades:
                trade_id = str(trade.get("id", ""))
                signal_metadata = entry_signal_metadata(trade)
                if trade_id:
                    entry_signal_by_trade_id[trade_id] = signal_metadata
                units = Decimal(str(trade.get("initialUnits", "0")))
                rows.append(
                    {
                        "id": trade_id,
                        "symbol": normalize_pair(str(trade.get("instrument", ""))),
                        "side": "BUY" if units >= 0 else "SELL",
                        "volume": str(abs(units)),
                        "status": "Closed",
                        "createdAt": trade.get("closeTime") or trade.get("openTime"),
                        "risk": "—",
                        "pnl": str(trade.get("realizedPL", "0")),
                        "pnlCurrency": account_currency,
                        "source": "trade",
                        "reason": trade.get("closeReason")
                        or trade.get("closeTransactionReason"),
                        **signal_metadata,
                    }
                )
            for order in fetched.get("pending", []):
                units = Decimal(str(order.get("units", "0")))
                rows.append(
                    {
                        "id": str(order.get("id", "")),
                        "symbol": normalize_pair(str(order.get("instrument", ""))),
                        "side": "BUY" if units >= 0 else "SELL",
                        "volume": str(abs(units)),
                        "status": "Pending",
                        "createdAt": order.get("createTime"),
                        "risk": "—",
                        "pnl": None,
                        "pnlCurrency": account_currency,
                        "source": "order",
                        "reason": None,
                        **entry_signal_metadata(order),
                    }
                )
            for transaction in fetched.get("transactions", []):
                transaction_type = transaction.get("type")
                transaction_status = {
                    "ORDER_FILL": "Filled",
                    "ORDER_CANCEL": "Cancelled",
                }.get(transaction_type)
                if (
                    transaction_status is None
                    and transaction_type in ORDER_REJECTION_TRANSACTION_TYPES
                ):
                    transaction_status = "Rejected"
                if transaction_status is None:
                    continue

                related_trade_ids = {
                    str(trade.get("tradeID"))
                    for trade in transaction.get("tradesClosed", [])
                    if isinstance(trade, dict) and trade.get("tradeID")
                }
                related_trade_ids.update(
                    str(trade.get("tradeID"))
                    for trade in (
                        transaction.get("tradeOpened"),
                        transaction.get("tradeReduced"),
                    )
                    if isinstance(trade, dict) and trade.get("tradeID")
                )
                units = Decimal(str(transaction.get("units", "0")))
                transaction_pnl = transaction.get("pl")
                for trade_id in related_trade_ids:
                    if trade_id in open_trade_pnl:
                        transaction_pnl = open_trade_pnl[trade_id]
                        break
                signal_metadata = entry_signal_metadata(transaction)
                for trade_id in related_trade_ids:
                    trade_metadata = entry_signal_by_trade_id.get(trade_id)
                    if trade_metadata and trade_metadata["entrySignalSource"]:
                        signal_metadata = trade_metadata
                        break
                rows.append(
                    {
                        "id": str(transaction.get("orderID") or transaction.get("id", "")),
                        "symbol": normalize_pair(str(transaction.get("instrument", ""))),
                        "side": "BUY" if units >= 0 else "SELL",
                        "volume": str(abs(units)),
                        "status": transaction_status,
                        "createdAt": transaction.get("time"),
                        "risk": "—",
                        "pnl": transaction_pnl,
                        "pnlCurrency": account_currency,
                        "source": "transaction",
                        "transactionId": str(transaction.get("id", "")),
                        "reason": transaction.get("reason"),
                        **signal_metadata,
                    }
                )

            rows.sort(key=lambda item: str(item.get("createdAt") or ""), reverse=True)
            if normalized_status in {"profitable", "losing"}:
                expected_sign = 1 if normalized_status == "profitable" else -1
                rows = [
                    row
                    for row in rows
                    if row["source"] == "trade"
                    and row["pnl"] is not None
                    and Decimal(str(row["pnl"])) * expected_sign > 0
                ]
            elif normalized_status != "all":
                status_label = {
                    "open": "Open",
                    "closed": "Closed",
                    "filled": "Filled",
                    "pending": "Pending",
                    "cancelled": "Cancelled",
                    "rejected": "Rejected",
                }[normalized_status]
                rows = [row for row in rows if row["status"] == status_label]

            total = len(rows)
            return {
                "orders": rows[:limit],
                "total": total,
                "limit": limit,
                "status": normalized_status,
                "asOf": datetime.now(timezone.utc).isoformat(),
                "historyDays": 365,
            }
        except HTTPException:
            raise
        except (OandaAPIError, ValueError, InvalidOperation) as exc:
            raise HTTPException(
                status_code=503, detail=f"Live OANDA order history unavailable: {exc}"
            ) from exc

    @app.get("/api/v1/orders/pending")
    async def pending_orders() -> list[dict]:
        try:
            settings = OandaSettings.from_environment()
            async with OandaClient(
                settings.token, settings.account_id, environment=settings.environment
            ) as client:
                broker_orders = await client.get_pending_orders()
            return [
                {
                    "id": str(item.get("id", "")),
                    "symbol": normalize_pair(str(item.get("instrument", ""))),
                    "side": "BUY" if Decimal(str(item.get("units", "0"))) > 0 else "SELL",
                    "volume": str(abs(Decimal(str(item.get("units", "0"))))),
                    "price": str(item.get("price", "")),
                    "status": "Pending",
                    "createdAt": item.get("createTime"),
                    "risk": "—",
                    "manual": str((item.get("clientExtensions") or {}).get("id", "")).startswith(
                        "manual-ui-"
                    ),
                }
                for item in broker_orders
            ]
        except (OandaAPIError, ValueError) as exc:
            raise HTTPException(
                status_code=503, detail=f"Broker pending orders unavailable: {exc}"
            ) from exc

    @app.get("/api/v1/positions")
    async def broker_positions() -> dict:
        try:
            settings = OandaSettings.from_environment()
            async with OandaClient(
                settings.token, settings.account_id, environment=settings.environment
            ) as client:
                account = await client.get_account_summary()
                open_rows, closed_rows = await broker_trade_rows(client)
            fast_trade_enabled = read_fast_trade_enabled()
            now = datetime.now(timezone.utc)
            for row in open_rows:
                due_at = fast_trade_due_at(row.get("openedAt"))
                row["fastTradeDueAt"] = due_at.isoformat() if due_at else None
                row["fastTradeActive"] = bool(
                    fast_trade_enabled and due_at is not None and now >= due_at
                )
            return {
                "fastTradeEnabled": fast_trade_enabled,
                "open": open_rows,
                "closed": closed_rows,
                "accountCurrency": account.currency,
            }
        except (OandaAPIError, ValueError) as exc:
            raise HTTPException(
                status_code=503,
                detail=f"Broker positions unavailable: {exc}",
            ) from exc

    @app.get("/api/v1/markets/trade-history")
    async def trade_price_history(
        pair: str,
        opened_at: str,
        closed_at: str | None = None,
    ) -> dict:
        try:
            normalized_pair = normalize_pair(pair)
            pair_parts = normalized_pair.split("/")
            if (
                len(pair_parts) != 2
                or any(not part.isalnum() or not 3 <= len(part) <= 8 for part in pair_parts)
            ):
                raise HTTPException(status_code=400, detail="Invalid instrument pair")
            try:
                opened = datetime.fromisoformat(opened_at.replace("Z", "+00:00"))
                ended = (
                    datetime.fromisoformat(closed_at.replace("Z", "+00:00"))
                    if closed_at
                    else datetime.now(UTC)
                )
            except ValueError as exc:
                raise HTTPException(
                    status_code=400,
                    detail="Trade history timestamps must be valid ISO-8601 values",
                ) from exc
            if opened.tzinfo is None or ended.tzinfo is None:
                raise HTTPException(
                    status_code=400,
                    detail="Trade history timestamps must include a timezone",
                )
            opened = opened.astimezone(UTC)
            ended = ended.astimezone(UTC)
            duration = (ended - opened).total_seconds()
            if duration <= 0:
                raise HTTPException(
                    status_code=400,
                    detail="Trade history end must be later than its open time",
                )
            if ended > datetime.now(UTC) + timedelta(minutes=1):
                raise HTTPException(
                    status_code=400,
                    detail="Trade history end cannot be in the future",
                )

            if duration <= timedelta(days=7).total_seconds():
                granularity = "M15"
            elif duration <= timedelta(days=30).total_seconds():
                granularity = "H1"
            elif duration <= timedelta(days=120).total_seconds():
                granularity = "H4"
            elif duration <= timedelta(days=365 * 3).total_seconds():
                granularity = "D"
            else:
                granularity = "W"

            settings = OandaSettings.from_environment()
            instrument = normalized_pair.replace("/", "_")
            async with OandaClient(
                settings.token,
                settings.account_id,
                environment=settings.environment,
            ) as client:
                candles = await client.get_candles(
                    instrument,
                    granularity,
                    from_time=opened.isoformat(),
                    to_time=ended.isoformat(),
                )
            return {
                "pair": normalized_pair,
                "granularity": granularity,
                "from": opened.isoformat(),
                "to": ended.isoformat(),
                "candles": [
                    {
                        "time": candle.time,
                        "high": str(candle.high),
                        "low": str(candle.low),
                        "close": str(candle.close),
                    }
                    for candle in candles
                ],
            }
        except HTTPException:
            raise
        except (OandaAPIError, OSError, ValueError) as exc:
            raise HTTPException(
                status_code=503,
                detail=f"Trade price history unavailable: {exc}",
            ) from exc

    @app.get("/api/v1/orders/chart")
    async def orders_chart(pair: str = "EUR/USD", timeframe: str = "M15", count: int = 120) -> dict:
        """Return chart candles with approved-strategy or active Global Signal markers."""
        try:
            normalized_pair = normalize_pair(pair)
            instrument_name = normalized_pair.replace("/", "_")
            view_timeframe = timeframe.upper()
            supported_granularities = {
                "S5",
                "S10",
                "S15",
                "S30",
                "M1",
                "M2",
                "M4",
                "M5",
                "M10",
                "M15",
                "M30",
                "H1",
                "H2",
                "H3",
                "H4",
                "H6",
                "H8",
                "H12",
                "D",
                "W",
                "M",
            }
            granularity = view_timeframe if view_timeframe in supported_granularities else None
            if granularity is None:
                raise HTTPException(status_code=400, detail="Unsupported chart timeframe")
            count = max(30, min(int(count), 5000))
            approved_revision = approved_runtime_revision(normalized_pair)
            if approved_revision is None:
                raise HTTPException(
                    status_code=409,
                    detail="No approved strategy/timeframe is configured for this pair",
                )
            chart_risk = risk_config_for_pair(normalized_pair)
            try:
                global_signal_settings = validate_global_signal_settings(chart_risk)
            except ValueError as exc:
                raise HTTPException(
                    status_code=500,
                    detail=f"Global Signal settings are invalid: {exc}",
                ) from exc
            config_key = json.dumps(
                {
                    "approvedRevision": approved_revision,
                    "globalSignal": global_signal_settings,
                },
                sort_keys=True,
                default=str,
            )
            cache_key = (normalized_pair, view_timeframe, count, config_key)
            now = asyncio.get_running_loop().time()
            cached_chart = chart_cache.get(cache_key)
            if cached_chart and cached_chart[0] > now:
                return cached_chart[1]
            if cached_chart:
                chart_cache.pop(cache_key, None)

            settings = OandaSettings.from_environment()
            approved_timeframe = str(approved_revision.get("timeframe", "M15")).upper()
            approved_strategy = str(approved_revision.get("strategyClass", "ForexMasterStrategy"))
            approved_granularity = oanda_granularity(freqtrade_timeframe(approved_timeframe))
            view_seconds = (
                30 * 86400
                if view_timeframe == "M"
                else timeframe_to_seconds(freqtrade_timeframe(view_timeframe))
            )
            approved_seconds = (
                30 * 86400
                if approved_timeframe in {"M", "MN1"}
                else timeframe_to_seconds(freqtrade_timeframe(approved_timeframe))
            )
            signal_count = min(
                max(count * max(1, view_seconds // approved_seconds), count),
                5000,
            )
            async with OandaClient(
                settings.token, settings.account_id, environment=settings.environment
            ) as client:
                view_candles = await client.get_candles(instrument_name, granularity, count=count)
                signal_candles = await client.get_candles(
                    instrument_name, approved_granularity, count=signal_count
                )
                frame = df_from_raw_candles(signal_candles)
                view_times = [candle.time for candle in view_candles]
                hyperopt = approved_revision.get("hyperopt", {})
                hyperopt = hyperopt if isinstance(hyperopt, dict) else {}
                approved_roi_ratio: Decimal | None = None
                approved_minimal_roi = hyperopt.get("minimal_roi")
                if (
                    hyperopt.get("optimizeRoi") is not False
                    and isinstance(approved_minimal_roi, dict)
                    and "0" in approved_minimal_roi
                ):
                    try:
                        parsed_roi_ratio = Decimal(str(approved_minimal_roi["0"]))
                    except (InvalidOperation, TypeError, ValueError) as exc:
                        raise HTTPException(
                            status_code=409,
                            detail="Approved Hyperopt ROI at minute 0 must be a number",
                        ) from exc
                    if not parsed_roi_ratio.is_finite():
                        raise HTTPException(
                            status_code=409,
                            detail="Approved Hyperopt ROI at minute 0 must be finite",
                        )
                    if parsed_roi_ratio > 0:
                        approved_roi_ratio = parsed_roi_ratio
                parameters = hyperopt.get("parameters", {})
                run_settings = hyperopt.get("runSettings")
                run_settings = run_settings if isinstance(run_settings, dict) else {}
                mtf_filter = hyperopt.get("mtfFilter", run_settings.get("mtfFilter"))
                strategy = load_strategy(
                    approved_strategy,
                    freqtrade_timeframe(approved_timeframe),
                    normalized_pair,
                    parameter_values=parameters if isinstance(parameters, dict) else None,
                    minimal_roi=(
                        hyperopt.get("minimal_roi")
                        if isinstance(hyperopt.get("minimal_roi"), dict)
                        else None
                    ),
                    use_roi=(
                        hyperopt.get("optimizeRoi")
                        if isinstance(hyperopt.get("optimizeRoi"), bool)
                        else None
                    ),
                )
                informative_candles = {}
                for informative_timeframe in strategy_required_informative_timeframes(
                    strategy, normalized_pair
                ):
                    informative_count = strategy_informative_candle_count(
                        strategy,
                        informative_timeframe,
                        signal_count,
                    )
                    informative_raw = await client.get_candles(
                        instrument_name,
                        oanda_granularity(informative_timeframe),
                        count=min(informative_count, 5000),
                    )
                    informative_candles[informative_timeframe] = df_from_raw_candles(
                        informative_raw
                    )
                strategy_adapter = FreqtradeStrategyAdapter(
                    strategy,
                    normalized_pair,
                    informative_candles,
                    mtf_filter=mtf_filter if isinstance(mtf_filter, dict) else None,
                )

                signals: list[dict] = []
                strategy_signals = strategy_adapter.signal_series(frame)
                indicator_frame = strategy_adapter.indicator_frame(frame)
                source_times = pd.to_datetime(indicator_frame["date"], utc=True)
                chart_times = pd.to_datetime(view_times, utc=True)
                source_positions = source_times.searchsorted(chart_times, side="right") - 1
                strategy_indicators: dict[str, dict[str, object]] = {}
                excluded_indicator_columns = {
                    "date",
                    "open",
                    "high",
                    "low",
                    "close",
                    "volume",
                    "enter_long",
                    "enter_short",
                    "exit_long",
                    "exit_short",
                }
                oscillator_names = (
                    "rsi",
                    "adx",
                    "di_",
                    "macd",
                    "cci",
                    "stoch",
                    "mfi",
                    "atr",
                    "roc",
                    "williams",
                    "momentum",
                    "oscillator",
                    "std_dev",
                )
                close_values = pd.to_numeric(
                    indicator_frame["close"], errors="coerce"
                ).to_numpy(dtype=float)
                for column in indicator_frame.columns:
                    name = str(column)
                    if (
                        name.lower() in excluded_indicator_columns
                        or name.lower().startswith(("enter_", "exit_"))
                    ):
                        continue
                    numeric_values = pd.to_numeric(
                        indicator_frame[name], errors="coerce"
                    ).to_numpy(dtype=float)
                    finite_values = numeric_values[pd.notna(numeric_values)]
                    if not len(finite_values):
                        continue
                    panel = "lower"
                    if not any(token in name.lower() for token in oscillator_names):
                        comparable = (
                            pd.notna(numeric_values)
                            & pd.notna(close_values)
                            & (close_values != 0)
                        )
                        if comparable.any():
                            relative_distance = (
                                abs(numeric_values[comparable] - close_values[comparable])
                                / abs(close_values[comparable])
                            )
                            if float(pd.Series(relative_distance).median()) <= 0.25:
                                panel = "overlay"
                    chart_values = [
                        (
                            float(numeric_values[position])
                            if 0 <= position < len(numeric_values)
                            and pd.notna(numeric_values[position])
                            else None
                        )
                        for position in source_positions
                    ]
                    strategy_indicators[name] = {
                        "panel": panel,
                        "values": chart_values,
                    }
                for index, strategy_signal in enumerate(strategy_signals):
                    signal = strategy_signal.value
                    if signal in {"long", "short"}:
                        row = frame.iloc[index]
                        signal_time = pd.Timestamp(row["date"])
                        signal_time = (
                            signal_time.tz_localize("UTC")
                            if signal_time.tzinfo is None
                            else signal_time.tz_convert("UTC")
                        )
                        mapped_time = next(
                            (
                                candidate
                                for candidate in reversed(view_times)
                                if pd.Timestamp(candidate) <= signal_time
                            ),
                            view_times[0] if view_times else row["date"].isoformat(),
                        )
                        signal_side = "BUY" if signal == "long" else "SELL"
                        signal_price = float(row["close"])
                        signal_data = {
                            "time": mapped_time,
                            "signalTime": (
                                signal_time + pd.Timedelta(seconds=approved_seconds)
                            ).isoformat(),
                            "side": signal_side,
                            "price": signal_price,
                            "sourceTimeframe": approved_timeframe,
                            "signalType": (
                                "entry_long" if signal == "long" else "entry_short"
                            ),
                        }
                        if approved_roi_ratio is not None:
                            roi_multiplier = (
                                Decimal(1) + approved_roi_ratio
                                if signal_side == "BUY"
                                else Decimal(1) - approved_roi_ratio
                            )
                            roi_target_price = Decimal(str(signal_price)) * roi_multiplier
                            if roi_target_price > 0:
                                target_price_value = float(roi_target_price)
                                roi_percent_value = float(approved_roi_ratio * 100)
                                if not math.isfinite(target_price_value) or not math.isfinite(
                                    roi_percent_value
                                ):
                                    raise HTTPException(
                                        status_code=409,
                                        detail="Approved Hyperopt ROI target is outside the chartable numeric range",
                                    )
                                signal_data["roiTargetPrice"] = target_price_value
                                signal_data["roiPercent"] = roi_percent_value
                        signals.append(signal_data)
                    signal_row = indicator_frame.iloc[index]
                    for direction, signal_column in (
                        ("long", "exit_long"),
                        ("short", "exit_short"),
                    ):
                        exit_signal = signal_row.get(signal_column, False)
                        if pd.isna(exit_signal) or not bool(exit_signal):
                            continue
                        signal_time = pd.Timestamp(frame.iloc[index]["date"])
                        signal_time = (
                            signal_time.tz_localize("UTC")
                            if signal_time.tzinfo is None
                            else signal_time.tz_convert("UTC")
                        )
                        mapped_time = next(
                            (
                                candidate
                                for candidate in reversed(view_times)
                                if pd.Timestamp(candidate) <= signal_time
                            ),
                            view_times[0] if view_times else signal_time.isoformat(),
                        )
                        signals.append(
                            {
                                "time": mapped_time,
                                "signalTime": (
                                    signal_time + pd.Timedelta(seconds=approved_seconds)
                                ).isoformat(),
                                "side": "BUY" if direction == "long" else "SELL",
                                "price": float(frame.iloc[index]["close"]),
                                "sourceTimeframe": approved_timeframe,
                                "signalType": f"exit_{direction}",
                            }
                        )
                if global_signal_settings["enabled"]:
                    primary_timeframe = global_signal_settings["primary_timeframe"]
                    primary_seconds = (
                        30 * 86400
                        if primary_timeframe == "M"
                        else timeframe_to_seconds(freqtrade_timeframe(primary_timeframe))
                    )
                    confirmation_candles = (
                        global_signal_settings["extrema_order"] + 3
                    ) // 4
                    global_primary_count = min(
                        max(
                            math.ceil(count * view_seconds / primary_seconds)
                            + global_signal_settings["extrema_order"]
                            + confirmation_candles,
                            global_signal_settings["extrema_order"]
                            + confirmation_candles
                            + 1,
                        ),
                        5000,
                    )
                    global_primary_raw = await client.get_candles(
                        instrument_name,
                        supertrend_granularity(primary_timeframe),
                        count=global_primary_count,
                    )
                    global_primary = df_from_raw_candles(
                        [candle for candle in global_primary_raw if candle.complete]
                    ).sort_values("date").reset_index(drop=True)
                    if global_primary.empty:
                        raise HTTPException(
                            status_code=503,
                            detail=f"No completed Global Signal candles returned for {normalized_pair}",
                        )
                    try:
                        global_analysis = global_signal_extrema_analysis(
                            pd.to_numeric(global_primary["close"], errors="coerce")
                            .to_numpy(dtype=float)
                            .tolist(),
                            global_primary["date"].tolist(),
                            primary_timeframe,
                            order=global_signal_settings["extrema_order"],
                        )
                    except ValueError as exc:
                        raise HTTPException(
                            status_code=503,
                            detail=f"Global Signal extrema analysis is unavailable: {exc}",
                        ) from exc
                    global_primary_times = global_primary["date"].tolist()
                    primary_span_seconds = (
                        (
                            global_primary_times[-1] - global_primary_times[0]
                        ).total_seconds()
                        if len(global_primary_times) > 1
                        else 0
                    )
                    daily_count = min(
                        max(60, math.ceil(primary_span_seconds / 86400) + 60),
                        5000,
                    )
                    global_daily_raw = await client.get_candles(
                        instrument_name,
                        "D",
                        count=daily_count,
                    )
                    try:
                        daily_ema_values = global_signal_ema_close_series(
                            global_primary_times,
                            primary_timeframe,
                            [
                                {
                                    "time": candle.time,
                                    "close": candle.close,
                                    "complete": candle.complete,
                                }
                                for candle in global_daily_raw
                            ],
                        )
                        entry_filter_points = [
                            {
                                "side": global_signal_ema7_position(
                                    point["close"],
                                    ema_value,
                                )
                            }
                            for point, ema_value in zip(
                                global_analysis["points"],
                                daily_ema_values,
                                strict=True,
                            )
                        ]
                    except ValueError as exc:
                        raise HTTPException(
                            status_code=503,
                            detail=(
                                "Global Signal Daily EMA(7) filter is unavailable: "
                                f"{exc}"
                            ),
                        ) from exc
                    global_point_index_by_end_time = {
                        point["endTime"]: index
                        for index, point in enumerate(global_analysis["points"])
                    }
                    if global_signal_settings["exit_mode"] in {
                        "signal",
                        "signal_trailing",
                    }:
                        global_markers = global_signal_history(
                            global_analysis["points"],
                            pd.to_numeric(
                                global_primary["close"], errors="coerce"
                            ).to_numpy(dtype=float).tolist(),
                            1,
                            exit_mode=global_signal_settings["exit_mode"],
                            entry_filter_points=(
                                entry_filter_points
                                if global_signal_settings["ema7_filter_enabled"]
                                else None
                            ),
                        )
                        signals = []
                    else:
                        transitions = global_signal_transitions(
                            global_analysis["points"],
                            1,
                        )
                        global_markers = [
                            {
                                "index": transition["index"],
                                "pivotTime": global_analysis["points"][
                                    transition["index"]
                                ]["pivotTime"],
                                "pivotPrice": global_analysis["points"][
                                    transition["index"]
                                ]["pivotPrice"],
                                "confirmationTime": global_analysis["points"][
                                    transition["index"]
                                ]["endTime"],
                                "confirmationPrice": global_analysis["points"][
                                    transition["index"]
                                ]["close"],
                                "side": (
                                    "BUY"
                                    if transition["side"] == "LONG"
                                    else "SELL"
                                ),
                                "signalType": (
                                    "entry_long"
                                    if transition["side"] == "LONG"
                                    else "entry_short"
                                ),
                                "price": float(
                                    global_primary.iloc[transition["index"]]["close"]
                                ),
                                "signalTime": global_analysis["points"][
                                    transition["index"]
                                ]["endTime"],
                                **(
                                    {}
                                    if (
                                        not global_signal_settings[
                                            "ema7_filter_enabled"
                                        ]
                                        or entry_filter_points[
                                            transition["index"]
                                        ]["side"]
                                        == transition["side"]
                                    )
                                    else {"blockedReason": "ema7_position"}
                                ),
                            }
                            for transition in transitions
                        ]
                        signals = [
                            item
                            for item in signals
                            if item.get("signalType", "").startswith("exit_")
                        ]
                    chart_start_time = (
                        pd.Timestamp(view_times[0])
                        if view_times
                        else pd.Timestamp.max.tz_localize("UTC")
                    )
                    for marker in global_markers:
                        marker_index = int(marker["index"])
                        signal_time = pd.Timestamp(
                            marker.get(
                                "signalTime",
                                global_analysis["points"][marker_index]["endTime"],
                            )
                        )
                        if signal_time.tzinfo is None:
                            signal_time = signal_time.tz_localize("UTC")
                        else:
                            signal_time = signal_time.tz_convert("UTC")
                        raw_pivot_time = marker.get("pivotTime")
                        raw_confirmation_time = marker.get(
                            "confirmationTime",
                            global_analysis["points"][marker_index]["endTime"],
                        )
                        confirmation_time = pd.Timestamp(raw_confirmation_time)
                        if confirmation_time.tzinfo is None:
                            confirmation_time = confirmation_time.tz_localize("UTC")
                        else:
                            confirmation_time = confirmation_time.tz_convert("UTC")
                        marker_time = pd.Timestamp(
                            raw_pivot_time
                            if isinstance(raw_pivot_time, str)
                            else global_analysis["points"][marker_index]["endTime"]
                        )
                        if marker_time.tzinfo is None:
                            marker_time = marker_time.tz_localize("UTC")
                        else:
                            marker_time = marker_time.tz_convert("UTC")
                        if marker_time < chart_start_time:
                            continue
                        chart_position = (
                            pd.to_datetime(view_times, utc=True).searchsorted(
                                marker_time, side="right"
                            )
                            - 1
                        )
                        if chart_position < 0:
                            continue
                        confirmation_index = global_point_index_by_end_time.get(
                            str(raw_confirmation_time),
                            marker_index,
                        )
                        confirmation_point = global_analysis["points"][
                            confirmation_index
                        ]
                        confirmation_chart_position = (
                            pd.to_datetime(view_times, utc=True).searchsorted(
                                confirmation_time,
                                side="right",
                            )
                            - 1
                        )
                        signal_data = {
                            "time": view_times[chart_position],
                            "signalTime": signal_time.isoformat(),
                            "confirmationTime": str(raw_confirmation_time),
                            "confirmationPrice": float(
                                marker.get(
                                    "confirmationPrice",
                                    confirmation_point["close"],
                                )
                            ),
                            "ema7Value": (
                                str(daily_ema_values[confirmation_index])
                                if daily_ema_values[confirmation_index] is not None
                                else None
                            ),
                            "ema7FilterEnabled": global_signal_settings[
                                "ema7_filter_enabled"
                            ],
                            "ema7Allowed": (
                                (
                                    global_signal_ema7_allows_side(
                                        confirmation_point["close"],
                                        daily_ema_values[confirmation_index],
                                        (
                                            "LONG"
                                            if marker["side"] == "BUY"
                                            else "SHORT"
                                        ),
                                    )
                                    if global_signal_settings[
                                        "ema7_filter_enabled"
                                    ]
                                    else True
                                )
                                if marker["signalType"].startswith("entry_")
                                else None
                            ),
                            "confirmationChartTime": (
                                view_times[confirmation_chart_position]
                                if 0 <= confirmation_chart_position < len(view_times)
                                else None
                            ),
                            "pivotTime": (
                                raw_pivot_time
                                if isinstance(raw_pivot_time, str)
                                else None
                            ),
                            "side": marker["side"],
                            "price": float(
                                marker.get("pivotPrice", marker["price"])
                            ),
                            "sourceTimeframe": primary_timeframe,
                            "signalSource": "global",
                            "signalType": marker["signalType"],
                        }
                        if "profitPercent" in marker:
                            signal_data["profitPercent"] = marker["profitPercent"]
                        if "blockedReason" in marker:
                            signal_data["blockedReason"] = marker["blockedReason"]
                        signals.append(signal_data)
                    signals.sort(
                        key=lambda item: pd.Timestamp(
                            item.get("signalTime", item["time"])
                        )
                    )
                # Backtests hold one position per pair, so an entry signal repeated
                # while the same direction is still open does not become a new trade.
                open_direction: str | None = None
                for chart_signal in signals:
                    if chart_signal.get("blockedReason"):
                        continue
                    signal_type = chart_signal["signalType"]
                    if signal_type.startswith("entry_"):
                        direction = signal_type.removeprefix("entry_")
                        chart_signal["repeat"] = open_direction == direction
                        open_direction = direction
                    elif signal_type.removeprefix("exit_") == open_direction:
                        open_direction = None
                open_trades = await client.get_open_trades()
                closed_trades = await client.get_closed_trades(count=100)
                chart_trades: list[dict] = []
                all_chart_trades = [
                    *((item, False) for item in open_trades),
                    *((item, True) for item in closed_trades),
                ]
                for trade, closed in all_chart_trades:
                    row = serialize_broker_trade(trade, {}, closed=closed)
                    if row["openedAt"] and row["entryPrice"]:
                        chart_trades.append(
                            {
                                "pair": row["symbol"],
                                "time": row["openedAt"],
                                "side": row["side"],
                                "price": float(row["entryPrice"]),
                                "source": row["source"],
                                "entrySignalSource": row["entrySignalSource"],
                                "entrySignalTimeframe": row["entrySignalTimeframe"],
                                "markerType": "entry",
                                "pnl": row["pnl"],
                            }
                        )
                    if row["closedAt"] and row["exitPrice"]:
                        chart_trades.append(
                            {
                                "pair": row["symbol"],
                                "time": row["closedAt"],
                                "side": row["side"],
                                "price": float(row["exitPrice"]),
                                "source": row["source"],
                                "entrySignalSource": row["entrySignalSource"],
                                "entrySignalTimeframe": row["entrySignalTimeframe"],
                                "markerType": "exit",
                                "pnl": row["pnl"],
                            }
                        )
                chart_data = {
                    "pair": normalized_pair,
                    "timeframe": view_timeframe,
                    "strategyClass": approved_strategy,
                    "strategyTimeframe": approved_timeframe,
                    "approvedTimeframe": (
                        global_signal_settings["primary_timeframe"]
                        if global_signal_settings["enabled"]
                        else approved_timeframe
                    ),
                    "approvedStrategy": (
                        "Global Signal"
                        if global_signal_settings["enabled"]
                        else approved_strategy
                    ),
                    "signalMode": (
                        "global"
                        if global_signal_settings["enabled"]
                        else "strategy"
                    ),
                    "candles": [
                        {
                            "time": candle.time,
                            "open": float(candle.open),
                            "high": float(candle.high),
                            "low": float(candle.low),
                            "close": float(candle.close),
                            "volume": int(getattr(candle, "volume", 0) or 0),
                            "complete": candle.complete,
                        }
                        for candle in view_candles
                    ],
                    "signals": signals,
                    "trades": [trade for trade in chart_trades if trade["pair"] == normalized_pair],
                    "indicators": {"ema": [], "strategy": strategy_indicators},
                }
                if len(chart_cache) >= chart_cache_capacity:
                    chart_cache.pop(next(iter(chart_cache)))
                chart_cache[cache_key] = (now + chart_cache_ttl, chart_data)
                return chart_data
        except HTTPException:
            raise
        except Exception as exc:  # pragma: no cover - API boundary
            raise HTTPException(status_code=502, detail=f"Chart data unavailable: {exc}") from exc

    @app.post("/api/v1/ops/validation")
    async def operation_validation(
        payload: dict,
        user_role: str | None = Header(default=None, alias="X-User-Role"),
        csrf_token: str | None = Header(default=None, alias="X-CSRF-Token"),
        session_token: str | None = Header(default=None, alias="X-Session-Token"),
    ) -> dict:
        validate_write_access(user_role, csrf_token, session_token)
        session_user = resolve_session_user(session_token)
        environment_name = str(payload.get("environment", "practice")).lower()
        execution_mode = str(payload.get("executionMode", "Practice")).lower()
        release_gate = str(payload.get("releaseGate", "")).lower()
        checks = {
            "sessionValid": session_user is not None,
            "roleAllowed": user_role in {"operator", "admin"},
            "csrfPresent": bool(csrf_token),
            "environmentAllowed": environment_name in {"dev", "staging", "practice", "live"},
            "executionModeAllowed": execution_mode in {"dry-run", "practice", "backtest", "live"},
            "releaseGateApproved": release_gate == "approved"
            if environment_name == "live"
            else True,
        }
        if not session_user:
            raise HTTPException(status_code=401, detail="Missing or invalid session token")
        if user_role is None:
            raise HTTPException(status_code=403, detail="Forbidden: missing user role")
        if user_role != session_user["role"]:
            raise HTTPException(status_code=403, detail="Forbidden: session role mismatch")
        if user_role not in {"operator", "admin"}:
            raise HTTPException(
                status_code=403, detail="Forbidden: role not permitted for operations"
            )
        if not csrf_token:
            raise HTTPException(status_code=403, detail="Missing CSRF token")
        if environment_name == "live":
            if user_role != "admin":
                raise HTTPException(status_code=403, detail="Live environment requires admin role")
            if release_gate != "approved":
                raise HTTPException(
                    status_code=403,
                    detail="Live environment requires explicit release gate approval",
                )

        response = {
            "allowed": True,
            "checks": checks,
            "environment": payload.get("environment", "practice"),
            "executionMode": payload.get("executionMode", "Practice"),
            "instrument": payload.get("instrument", "EUR/USD"),
        }
        record_audit_event(
            "ops.validation",
            details={
                "environment": payload.get("environment", "practice"),
                "executionMode": payload.get("executionMode", "Practice"),
                "instrument": payload.get("instrument", "EUR/USD"),
                "checks": checks,
            },
            username=session_user["username"],
            role=session_user["role"],
            allowed=True,
        )
        return response

    @app.post("/api/v1/auth/login")
    async def login(payload: dict) -> dict:
        username = str(payload.get("username", "")).strip()
        password = payload.get("password")
        if not SESSION_USERS:
            raise HTTPException(status_code=503, detail="No API users are configured")
        user = SESSION_USERS.get(username)
        if (
            not user
            or not isinstance(password, str)
            or not hmac.compare_digest(user["password"], password)
        ):
            raise HTTPException(status_code=401, detail="Invalid username or password")

        session_token = create_session_token()
        csrf_token = create_session_token()
        expires_at = datetime.now(timezone.utc) + session_lifetime
        ACTIVE_SESSIONS[session_token] = {
            "username": username,
            "role": user["role"],
            "csrfToken": csrf_token,
            "expiresAt": str(expires_at.timestamp()),
        }
        record_audit_event(
            "auth.login",
            details={"username": username, "role": user["role"], "sessionCreated": True},
            username=username,
            role=user["role"],
            allowed=True,
        )
        return {
            "user": {"username": username, "role": user["role"]},
            "sessionToken": session_token,
            "csrfToken": csrf_token,
            "expiresIn": int(session_lifetime.total_seconds()),
        }

    @app.get("/api/v1/auth/session")
    async def session(
        authorization: str | None = Header(default=None, alias="Authorization"),
        session_token: str | None = Header(default=None, alias="X-Session-Token"),
    ) -> dict:
        token = None
        if authorization and authorization.lower().startswith("bearer "):
            token = authorization.split(" ", 1)[1]
        elif session_token:
            token = session_token

        if not token:
            raise HTTPException(status_code=401, detail="Missing session token")

        session_user = resolve_session_user(token)
        if session_user is None:
            raise HTTPException(status_code=401, detail="Invalid or expired session token")

        return {
            "username": session_user["username"],
            "role": session_user["role"],
            "sessionToken": token,
        }

    @app.post("/api/v1/auth/logout")
    async def logout(
        session_token: str | None = Header(default=None, alias="X-Session-Token"),
        csrf_token: str | None = Header(default=None, alias="X-CSRF-Token"),
    ) -> dict:
        session_user = resolve_session_user(session_token)
        if session_user is None:
            raise HTTPException(status_code=401, detail="Missing or invalid session token")
        expected_csrf = session_user.get("csrfToken", "")
        if not csrf_token or not hmac.compare_digest(csrf_token, expected_csrf):
            raise HTTPException(status_code=403, detail="Invalid CSRF token")
        ACTIVE_SESSIONS.pop(session_token, None)
        record_audit_event(
            "auth.logout",
            username=session_user["username"],
            role=session_user["role"],
            allowed=True,
        )
        return {"loggedOut": True}

    async def enforce_live_portfolio_risk(client: "OandaClient") -> dict[str, object]:
        summary = await live_portfolio_risk(client)
        if summary["stopped"] or summary["killSwitch"]:
            reason = str(summary.get("stopReason") or "Portfolio risk policy violated")
            queue_email_notification(
                "auto_trade_failed",
                "New trade blocked by portfolio risk",
                {"Reason": reason, "Updated": str(summary.get("updatedAt") or datetime.now(timezone.utc).isoformat())},
            )
            raise HTTPException(status_code=403, detail=f"New trade blocked by portfolio risk: {reason}")
        return summary

    async def cancel_correlated_pending_orders(
        client: "OandaClient",
        open_trades: list[dict[str, object]],
        pending_orders: list[dict[str, object]] | None = None,
    ) -> list[str]:
        if pending_orders is None:
            pending_orders = await client.get_pending_orders()
        cancelled_order_ids: list[str] = []
        for order in correlated_pending_orders(open_trades, pending_orders):
            order_id = str(order["id"])
            try:
                await client.cancel_order(order_id)
            except (OandaAPIError, ValueError):
                logger.exception(
                    "Could not cancel correlated pending OANDA order %s after a related trade opened",
                    order_id,
                )
                record_audit_event(
                    "risk.correlated_order.cancel",
                    details={
                        "orderId": order_id,
                        "instrument": order.get("instrument"),
                        "status": "failed",
                    },
                    username="system",
                    role="system",
                    allowed=False,
                )
                continue
            cancelled_order_ids.append(order_id)
            record_audit_event(
                "risk.correlated_order.cancel",
                details={
                    "orderId": order_id,
                    "instrument": order.get("instrument"),
                    "status": "cancelled",
                },
                username="system",
                role="system",
                allowed=True,
            )
        return cancelled_order_ids

    @app.post("/api/v1/orders/market")
    async def submit_market_order(
        payload: dict,
        user_role: str | None = Header(default=None, alias="X-User-Role"),
        csrf_token: str | None = Header(default=None, alias="X-CSRF-Token"),
        session_token: str | None = Header(default=None, alias="X-Session-Token"),
    ) -> dict:
        validate_write_access(user_role, csrf_token, session_token)

        resolved_user = resolve_session_user(session_token) or {
            "username": "anonymous",
            "role": user_role or "viewer",
        }
        symbol = str(payload.get("symbol", "EUR/USD")).strip()
        side = str(payload.get("side", "BUY")).upper().strip()
        raw_units = payload.get("units", payload.get("volume", 0))
        try:
            parsed_units = Decimal(str(raw_units))
        except (InvalidOperation, TypeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail="units must be a number") from exc
        if not parsed_units.is_finite() or parsed_units != parsed_units.to_integral_value():
            raise HTTPException(status_code=400, detail="units must be a whole number")
        units = int(parsed_units)
        if units <= 0:
            raise HTTPException(status_code=400, detail="units must be positive")
        if side not in {"BUY", "SELL"}:
            raise HTTPException(status_code=400, detail="side must be BUY or SELL")

        settings_obj = None
        try:
            settings_obj = OandaSettings.from_environment()
        except ValueError:
            settings_obj = None

        instrument = symbol.replace("/", "_")
        stop_loss = payload.get("stopLoss") or payload.get("stop_loss")
        take_profit = payload.get("takeProfit") or payload.get("take_profit")
        client_order_id = str(
            payload.get("clientOrderId")
            or f"ui-{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')}"
        )
        normalized_units = units if side == "BUY" else -units

        if settings_obj and settings_obj.token and settings_obj.account_id:
            environment_name = str(
                getattr(settings_obj.environment, "value", settings_obj.environment)
            ).lower()
            if client_order_id.startswith("manual-ui-") and environment_name != "practice":
                raise HTTPException(
                    status_code=403,
                    detail=(
                        "Manual dashboard orders are restricted to the OANDA Practice environment"
                    ),
                )
            try:
                async with OandaClient(
                    settings_obj.token,
                    settings_obj.account_id,
                    settings_obj.environment,
                ) as client:
                    await enforce_live_portfolio_risk(client)
                    portfolio_config = load_portfolio_risk_state()
                    entry_price = None
                    needs_entry_price = bool(stop_loss) or (
                        portfolio_config["globalStopLossMode"]
                        in {"fixed_percent", "automatic_ema"}
                    ) or portfolio_config["highRiskFilterEnabled"]
                    if needs_entry_price:
                        prices = await client.get_prices((instrument,))
                        if not prices:
                            raise HTTPException(
                                status_code=503,
                                detail=f"OANDA market price is unavailable for {instrument}",
                            )
                        quote = prices[0]
                        if not quote.tradeable:
                            raise HTTPException(
                                status_code=409,
                                detail=f"OANDA market is not tradeable for {instrument}",
                            )
                        entry_price = quote.ask if side == "BUY" else quote.bid
                    stop_loss = await account_global_stop_loss_price(
                        client,
                        instrument,
                        side,
                        entry_price,
                    )
                    instrument_values = (
                        await client.get_instruments((instrument,))
                        if stop_loss and entry_price is not None
                        else []
                    )
                    if stop_loss and entry_price is not None and not instrument_values:
                        raise HTTPException(
                            status_code=503,
                            detail=f"OANDA instrument metadata is unavailable for {instrument}",
                        )
                    emergency_price = (
                        emergency_stop_price(
                            entry_price,
                            Decimal(str(stop_loss)),
                            side,
                            instrument_values[0].display_precision,
                        )
                        if stop_loss and entry_price is not None
                        else None
                    )
                    broker_stop_loss = (
                        str(emergency_price) if emergency_price is not None else None
                    )
                    if portfolio_config["highRiskFilterEnabled"]:
                        if entry_price is None:
                            raise HTTPException(
                                status_code=503,
                                detail="Current entry price is unavailable for risk verification",
                            )
                        await enforce_aggregate_stop_risk_filter(
                            client,
                            instrument=instrument,
                            side=side,
                            units=units,
                            entry_price=entry_price,
                            stop_loss=broker_stop_loss,
                            order_source="manual market",
                            username=str(resolved_user["username"]),
                            role=str(resolved_user["role"]),
                        )
                    trade_extensions = (
                        {
                            "id": client_order_id,
                            "tag": "manual",
                            "comment": (
                                virtual_stop_order_comment(
                                    "Manual dashboard ticket",
                                    Decimal(str(stop_loss)),
                                    refresh_daily_volatility=False,
                                )
                                if stop_loss
                                else "Manual dashboard ticket"
                            ),
                        }
                        if client_order_id.startswith("manual-ui-")
                        else {}
                    )
                    extension_kwargs = (
                        {"trade_client_extensions": trade_extensions} if trade_extensions else {}
                    )
                    result = await client.create_market_order(
                        instrument,
                        normalized_units,
                        stop_loss_price=broker_stop_loss,
                        take_profit_price=str(take_profit) if take_profit else None,
                        client_order_id=client_order_id,
                        **extension_kwargs,
                    )
                    if (
                        result.fill_price is not None
                        and load_portfolio_risk_state()["cancelCorrelatedOrdersOnFill"]
                    ):
                        try:
                            await cancel_correlated_pending_orders(
                                client,
                                [{"instrument": instrument}],
                            )
                        except (OandaAPIError, ValueError):
                            logger.exception(
                                "Market order for %s filled, but correlated pending orders could not be checked",
                                instrument,
                            )
            except OandaAPIError as exc:
                queue_email_notification(
                    "manual_order_failed",
                    "Manual order rejected",
                    {
                        "Pair": symbol,
                        "Side": side,
                        "Units": normalized_units,
                        "Reason": str(exc),
                        "Time": datetime.now(UTC).isoformat(),
                    },
                )
                status_code = (
                    409
                    if "not tradeable" in str(exc).lower() or "market halted" in str(exc).lower()
                    else 502
                )
                raise HTTPException(status_code=status_code, detail=str(exc)) from exc
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc

            cancel_reason = getattr(result, "cancel_reason", None) or None
            final_status = (
                "filled"
                if result.fill_price is not None
                else "cancelled"
                if cancel_reason
                else "queued"
            )
            if final_status == "filled":
                track_trade_for_close_notifications(
                    getattr(result, "trade_id", None),
                    "manual_trade_closed",
                    instrument,
                )
            order = {
                "status": final_status,
                "symbol": symbol,
                "side": side,
                "units": normalized_units,
                "volume": str(abs(normalized_units)),
                "clientOrderId": client_order_id,
                "orderId": result.order_id,
                "transactionId": result.transaction_id,
                "fillPrice": str(result.fill_price) if result.fill_price is not None else None,
                "environment": getattr(
                    getattr(settings_obj, "environment", None), "value", "practice"
                ),
                "executionMode": getattr(settings_obj, "execution_mode", "practice"),
                "role": user_role,
                "reason": cancel_reason,
                "cancelReason": cancel_reason,
            }
        else:
            order = {
                "status": "accepted",
                "symbol": symbol,
                "side": side,
                "units": normalized_units,
                "volume": str(abs(normalized_units)),
                "clientOrderId": client_order_id,
                "orderId": f"demo-{client_order_id}",
                "transactionId": None,
                "fillPrice": None,
                "environment": payload.get("environment", "practice"),
                "executionMode": payload.get("executionMode", "practice"),
                "role": user_role,
                "createdAt": datetime.now(timezone.utc).isoformat(),
                "risk": f"{float(payload.get('riskPercent', payload.get('risk', 0.75)) or 0.75):.2f}%",
            }

        order.setdefault("createdAt", datetime.now(timezone.utc).isoformat())
        order.setdefault(
            "risk",
            f"{float(payload.get('riskPercent', payload.get('risk', 0.75)) or 0.75):.2f}%",
        )
        order["source"] = "manual"
        order["stopLoss"] = str(stop_loss) if stop_loss else None
        order["takeProfit"] = str(take_profit) if take_profit else None
        ORDER_HISTORY.append(order)
        ORDER_HISTORY[:] = ORDER_HISTORY[-20:]
        record_audit_event(
            "orders.market.submit",
            details={
                "symbol": order["symbol"],
                "side": order["side"],
                "volume": order["volume"],
                "clientOrderId": order["clientOrderId"],
                "status": order["status"],
                "environment": order["environment"],
            },
            username=resolved_user["username"],
            role=resolved_user["role"],
            allowed=True,
        )
        if order["status"] == "cancelled":
            queue_email_notification(
                "manual_order_failed",
                "Manual order was not filled",
                {
                    "Pair": symbol,
                    "Side": side,
                    "Units": normalized_units,
                    "Reason": cancel_reason or "The broker did not confirm a fill.",
                    "Time": order["createdAt"],
                },
            )
        else:
            queue_email_notification(
                "manual_order_submitted",
                "Manual order submitted",
                {
                    "Pair": symbol,
                    "Side": side,
                    "Units": normalized_units,
                    "Status": order["status"],
                    "Order ID": order["orderId"],
                    "Time": order["createdAt"],
                },
            )
        return order

    @app.post("/api/v1/orders/limit")
    async def submit_limit_order(
        payload: dict,
        user_role: str | None = Header(default=None, alias="X-User-Role"),
        csrf_token: str | None = Header(default=None, alias="X-CSRF-Token"),
        session_token: str | None = Header(default=None, alias="X-Session-Token"),
    ) -> dict:
        validate_write_access(user_role, csrf_token, session_token)
        try:
            settings = OandaSettings.from_environment()
        except ValueError as exc:
            raise HTTPException(
                status_code=503, detail=f"OANDA account unavailable: {exc}"
            ) from exc
        if str(getattr(settings.environment, "value", settings.environment)).lower() != "practice":
            raise HTTPException(
                status_code=403,
                detail="Manual dashboard orders are restricted to the OANDA Practice environment",
            )
        try:
            symbol = normalize_pair(str(payload.get("symbol", "EUR/USD")))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        side = str(payload.get("side", "BUY")).upper().strip()
        if side not in {"BUY", "SELL"}:
            raise HTTPException(status_code=400, detail="side must be BUY or SELL")
        try:
            units = Decimal(str(payload.get("units", payload.get("volume", "0"))))
            price = Decimal(str(payload.get("price", "")))
        except (InvalidOperation, TypeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail="units and price must be numbers") from exc
        if not units.is_finite() or units != units.to_integral_value() or units <= 0:
            raise HTTPException(status_code=400, detail="units must be a positive whole number")
        if not price.is_finite() or price <= 0:
            raise HTTPException(status_code=400, detail="price must be a positive number")
        client_order_id = str(payload.get("clientOrderId") or f"manual-ui-{secrets.token_hex(16)}")
        if not client_order_id.startswith("manual-ui-"):
            raise HTTPException(status_code=400, detail="Manual order ID is invalid")
        signed_units = int(units) if side == "BUY" else -int(units)
        try:
            async with OandaClient(
                settings.token, settings.account_id, settings.environment
            ) as client:
                await enforce_live_portfolio_risk(client)
                portfolio_config = load_portfolio_risk_state()
                stop_loss = payload.get("stopLoss")
                stop_loss = await account_global_stop_loss_price(
                    client,
                    symbol.replace("/", "_"),
                    side,
                    price,
                )
                instrument = symbol.replace("/", "_")
                instrument_values = (
                    await client.get_instruments((instrument,)) if stop_loss else []
                )
                if stop_loss and not instrument_values:
                    raise HTTPException(
                        status_code=503,
                        detail=f"OANDA instrument metadata is unavailable for {instrument}",
                    )
                emergency_price = (
                    emergency_stop_price(
                        price,
                        Decimal(str(stop_loss)),
                        side,
                        instrument_values[0].display_precision,
                    )
                    if stop_loss
                    else None
                )
                broker_stop_loss = (
                    str(emergency_price) if emergency_price is not None else None
                )
                if portfolio_config["highRiskFilterEnabled"]:
                    await enforce_aggregate_stop_risk_filter(
                        client,
                        instrument=instrument,
                        side=side,
                        units=int(units),
                        entry_price=price,
                        stop_loss=broker_stop_loss,
                        order_source="manual limit",
                        username=(resolve_session_user(session_token) or {}).get(
                            "username", "anonymous"
                        ),
                        role=user_role or "viewer",
                    )
                result = await client.create_limit_order(
                    instrument,
                    signed_units,
                    str(price),
                    stop_loss_price=broker_stop_loss,
                    take_profit_price=(
                        str(payload["takeProfit"]) if payload.get("takeProfit") else None
                    ),
                    client_order_id=client_order_id,
                    trade_client_extensions={
                        "id": client_order_id,
                        "tag": "manual",
                        "comment": (
                            virtual_stop_order_comment(
                                "Manual dashboard ticket",
                                Decimal(str(stop_loss)),
                                refresh_daily_volatility=False,
                            )
                            if stop_loss
                            else "Manual dashboard ticket"
                        ),
                    },
                )
                if (
                    result.fill_price is not None
                    and load_portfolio_risk_state()["cancelCorrelatedOrdersOnFill"]
                ):
                    try:
                        await cancel_correlated_pending_orders(
                            client,
                            [{"instrument": symbol.replace("/", "_")}],
                        )
                    except (OandaAPIError, ValueError):
                        logger.exception(
                            "Limit order for %s filled, but correlated pending orders could not be checked",
                            symbol,
                        )
                if result.fill_price is not None:
                    track_trade_for_close_notifications(
                        getattr(result, "trade_id", None),
                        "manual_trade_closed",
                        symbol.replace("/", "_"),
                    )
        except OandaAPIError as exc:
            queue_email_notification(
                "manual_order_failed",
                "Manual limit order rejected",
                {
                    "Pair": symbol,
                    "Side": side,
                    "Units": str(units),
                    "Reason": str(exc),
                    "Time": datetime.now(UTC).isoformat(),
                },
            )
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        record_audit_event(
            "orders.limit.submit",
            details={
                "symbol": symbol,
                "side": side,
                "volume": str(units),
                "price": str(price),
                "clientOrderId": client_order_id,
            },
            username=(resolve_session_user(session_token) or {}).get("username", "anonymous"),
            role=user_role,
            allowed=True,
        )
        queue_email_notification(
            "manual_order_submitted",
            "Manual limit order submitted",
            {
                "Pair": symbol,
                "Side": side,
                "Units": signed_units,
                "Limit price": price,
                "Order ID": result.order_id,
                "Time": datetime.now(UTC).isoformat(),
            },
        )
        return {
            "status": "pending",
            "symbol": symbol,
            "side": side,
            "units": signed_units,
            "volume": str(units),
            "clientOrderId": client_order_id,
            "orderId": result.order_id,
            "transactionId": result.transaction_id,
            "fillPrice": str(result.fill_price) if result.fill_price is not None else None,
            "environment": settings.environment.value,
            "price": str(price),
        }

    @app.post("/api/v1/orders/{order_id}/modify")
    async def modify_pending_order(
        order_id: str,
        payload: dict,
        user_role: str | None = Header(default=None, alias="X-User-Role"),
        csrf_token: str | None = Header(default=None, alias="X-CSRF-Token"),
        session_token: str | None = Header(default=None, alias="X-Session-Token"),
    ) -> dict:
        validate_write_access(user_role, csrf_token, session_token)
        try:
            settings = OandaSettings.from_environment()
        except ValueError as exc:
            raise HTTPException(
                status_code=503, detail=f"OANDA account unavailable: {exc}"
            ) from exc
        environment_name = str(getattr(settings.environment, "value", settings.environment)).lower()
        if environment_name != "practice":
            raise HTTPException(
                status_code=403,
                detail=(
                    "Manual dashboard orders can only be modified in the OANDA Practice environment"
                ),
            )
        try:
            async with OandaClient(
                settings.token, settings.account_id, settings.environment
            ) as client:
                order = find_manual_pending_order(await client.get_pending_orders(), order_id)
                price, units = parse_pending_order_modification(payload, order)
                result = await client.modify_order(
                    order_id,
                    existing_order=order,
                    price=price,
                    units=units,
                )
        except HTTPException:
            raise
        except OandaAPIError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        record_audit_event(
            "orders.pending.modify",
            details={
                "orderId": order_id,
                "price": price,
                "units": str(units) if units is not None else None,
            },
            username=(resolve_session_user(session_token) or {}).get("username", "anonymous"),
            role=user_role,
            allowed=True,
        )
        return {
            "status": "modified",
            "orderId": result.order_id,
            "transactionId": result.transaction_id,
        }

    @app.delete("/api/v1/orders/{order_id}")
    async def cancel_pending_order(
        order_id: str,
        user_role: str | None = Header(default=None, alias="X-User-Role"),
        csrf_token: str | None = Header(default=None, alias="X-CSRF-Token"),
        session_token: str | None = Header(default=None, alias="X-Session-Token"),
    ) -> dict:
        validate_write_access(user_role, csrf_token, session_token)
        try:
            settings = OandaSettings.from_environment()
        except ValueError as exc:
            raise HTTPException(
                status_code=503, detail=f"OANDA account unavailable: {exc}"
            ) from exc
        try:
            async with OandaClient(
                settings.token, settings.account_id, settings.environment
            ) as client:
                pending_order = next(
                    (
                        item
                        for item in await client.get_pending_orders()
                        if str(item.get("id")) == order_id
                    ),
                    None,
                )
                if pending_order is None:
                    raise HTTPException(status_code=404, detail="Pending broker order not found")
                result = await client.cancel_order(order_id)
        except HTTPException:
            raise
        except OandaAPIError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        record_audit_event(
            "orders.pending.cancel",
            details={
                "orderId": order_id,
                "instrument": pending_order.get("instrument"),
                "clientOrderId": (pending_order.get("clientExtensions") or {}).get("id"),
            },
            username=(resolve_session_user(session_token) or {}).get("username", "anonymous"),
            role=user_role,
            allowed=True,
        )
        return {
            "status": "cancelled",
            "orderId": result.order_id,
            "transactionId": result.transaction_id,
        }

    @app.post("/api/v1/positions/{trade_id}/close")
    async def close_manual_position(
        trade_id: str,
        user_role: str | None = Header(default=None, alias="X-User-Role"),
        csrf_token: str | None = Header(default=None, alias="X-CSRF-Token"),
        session_token: str | None = Header(default=None, alias="X-Session-Token"),
    ) -> dict:
        validate_write_access(user_role, csrf_token, session_token)
        try:
            settings = OandaSettings.from_environment()
            async with OandaClient(
                settings.token, settings.account_id, environment=settings.environment
            ) as client:
                open_trades = await client.get_open_trades()
                trade = next(
                    (item for item in open_trades if str(item.get("id")) == trade_id),
                    None,
                )
                if trade is None:
                    raise HTTPException(status_code=404, detail="Open broker trade not found")
                extension = (
                    trade.get("tradeClientExtensions") or trade.get("clientExtensions") or {}
                )
                client_order_id = (
                    str(extension.get("id", "")) if isinstance(extension, dict) else ""
                )
                is_manual = client_order_id.startswith("manual-ui-")
                is_automated = (
                    isinstance(extension, dict)
                    and extension.get("tag") == "auto"
                    and client_order_id.startswith("auto-")
                )
                if not is_manual and not is_automated:
                    raise HTTPException(
                        status_code=403,
                        detail="Only dashboard manual trades and automatic strategy trades can be closed here",
                    )
                environment_name = settings.environment.value
                if is_manual and environment_name != "practice":
                    raise HTTPException(
                        status_code=403,
                        detail="Manual dashboard positions can only be closed in the OANDA Practice environment",
                    )
                if is_automated and environment_name == "live" and user_role != "admin":
                    raise HTTPException(
                        status_code=403,
                        detail="Closing an automatic Live strategy trade requires admin role",
                    )
                result = await client.close_trade(trade_id)
            record_audit_event(
                "positions.manual.close",
                details={"tradeId": trade_id, "clientOrderId": client_order_id},
                username=(resolve_session_user(session_token) or {}).get("username", "anonymous"),
                role=user_role,
                allowed=True,
            )
            fill = result.get("orderFillTransaction") or {}
            if not fill:
                cancel = result.get("orderCancelTransaction") or {}
                reason = str(cancel.get("reason") or "OANDA did not confirm a close fill")
                raise HTTPException(
                    status_code=409,
                    detail=f"Broker did not confirm trade close: {reason}",
                )
            close_event = "auto_trade_closed" if is_automated else "manual_trade_closed"
            notify_trade_closed(
                trade_id,
                close_event,
                "Automatic trade closed" if is_automated else "Manual trade closed",
                {
                    "Pair": trade.get("instrument", "—"),
                    "Trade ID": trade_id,
                    "Fill price": fill.get("price", "—"),
                    "Transaction ID": fill.get("id", "—"),
                    "Close reason": "Closed from the dashboard.",
                    "Time": datetime.now(UTC).isoformat(),
                },
            )
            return {
                "status": "closed",
                "tradeId": trade_id,
                "transactionId": fill.get("id"),
                "fillPrice": fill.get("price"),
                "environment": settings.environment.value,
            }
        except HTTPException:
            raise
        except (OandaAPIError, ValueError) as exc:
            raise HTTPException(status_code=502, detail=f"Broker close rejected: {exc}") from exc

    @app.post("/api/v1/positions/{trade_id}/trailing-recovery")
    async def start_trailing_recovery(
        trade_id: str,
        user_role: str | None = Header(default=None, alias="X-User-Role"),
        csrf_token: str | None = Header(default=None, alias="X-CSRF-Token"),
        session_token: str | None = Header(default=None, alias="X-Session-Token"),
    ) -> dict:
        validate_write_access(user_role, csrf_token, session_token)
        try:
            settings = OandaSettings.from_environment()
            async with OandaClient(
                settings.token, settings.account_id, environment=settings.environment
            ) as client:
                trade = next(
                    (
                        item
                        for item in await client.get_open_trades()
                        if str(item.get("id")) == trade_id
                    ),
                    None,
                )
                if trade is None:
                    raise HTTPException(status_code=404, detail="Open broker trade not found")
                instrument = str(trade.get("instrument", ""))
                quotes = await client.get_prices((instrument,))
                if not instrument or not quotes:
                    raise OandaAPIError(
                        f"OANDA quote is unavailable for trailing management of {instrument or trade_id}"
                    )
                quote = quotes[0]
                units = Decimal(str(trade.get("currentUnits", "0")))
                if not units:
                    raise HTTPException(status_code=409, detail="Trade has no open units")
                selection_price = quote.bid if units > 0 else quote.ask
                selection_pnl = Decimal(str(trade.get("unrealizedPL", "0")))
                if selection_pnl >= 0:
                    raise HTTPException(
                        status_code=409,
                        detail="Trailing direction monitoring is only available for losing positions",
                    )
            selected_at = datetime.now(UTC)
            opened_at = trade.get("openTime")
            try:
                opened = datetime.fromisoformat(str(opened_at)) if opened_at else selected_at
            except ValueError:
                opened = selected_at
            if opened.tzinfo is None:
                opened = opened.replace(tzinfo=UTC)
            elapsed_seconds = max(0, int((selected_at - opened).total_seconds()))
            cycle_seconds = int(load_portfolio_risk_state()["trailingTimeCycleMinutes"]) * 60
            phase = "monitoring" if elapsed_seconds < cycle_seconds else "extended"
            status = {
                "status": phase,
                "phase": phase,
                "selectedAt": selected_at.isoformat(),
                "selectionPrice": str(selection_price),
                "selectionQuoteTime": quote.time,
                "selectionPnl": str(selection_pnl),
                "startedAt": opened.isoformat(),
                "initialPnl": str(selection_pnl),
                "currentPnl": str(selection_pnl),
                "trailingDistance": str(
                    (trade.get("trailingStopLossOrder") or {}).get("distance", "")
                ) or None,
                "trailingStopActive": bool(trade.get("trailingStopLossOrder")),
                "elapsedSeconds": elapsed_seconds,
                "nextMarketOpenAt": None,
                "message": (
                    "Loss-side trailing requires Global Signal to be enabled and a "
                    "confirmed close extremum opposite the trade. The existing broker "
                    "stop remains in place; activation is limited to losses below 50 pips."
                ),
            }
            app.state.trailing_recovery_status[trade_id] = status
            record_audit_event(
                "positions.trailing_recovery.start",
                details={
                    "tradeId": trade_id,
                    "selectionPnl": str(selection_pnl),
                    "selectionPrice": str(selection_price),
                    "selectionQuoteTime": quote.time,
                    "status": phase,
                    "management": "account-wide-trailing-cycle",
                },
                username=(resolve_session_user(session_token) or {}).get(
                    "username", "anonymous"
                ),
                role=user_role,
                allowed=True,
            )
            return {"tradeId": trade_id, **status}
        except HTTPException:
            raise
        except (
            AttributeError,
            OandaAPIError,
            InvalidOperation,
            OSError,
            TypeError,
            ValueError,
        ) as exc:
            raise HTTPException(
                status_code=502, detail=f"Trailing management could not start: {exc}"
            ) from exc

    @app.post("/api/v1/positions/{trade_id}/modify")
    async def modify_manual_position(
        trade_id: str,
        payload: dict,
        user_role: str | None = Header(default=None, alias="X-User-Role"),
        csrf_token: str | None = Header(default=None, alias="X-CSRF-Token"),
        session_token: str | None = Header(default=None, alias="X-Session-Token"),
    ) -> dict:
        validate_write_access(user_role, csrf_token, session_token)
        if payload.get("trailingStopLossDistance") not in (None, ""):
            raise HTTPException(
                status_code=400,
                detail=(
                    "Broker trailing starts only after the bot stop trigger is reached; "
                    "configure its gap in the account-wide Trailing profile."
                ),
            )
        stop_loss, take_profit, trailing_stop_loss_distance = _validated_protection_values(payload)
        try:
            settings = OandaSettings.from_environment()
            environment_name = str(
                getattr(settings.environment, "value", settings.environment)
            ).lower()
            if environment_name != "practice":
                raise HTTPException(
                    status_code=403,
                    detail=(
                        "Manual dashboard positions can only be modified "
                        "in the OANDA Practice environment"
                    ),
                )
            async with OandaClient(
                settings.token, settings.account_id, environment=settings.environment
            ) as client:
                trade = next(
                    (
                        item
                        for item in await client.get_open_trades()
                        if str(item.get("id")) == trade_id
                    ),
                    None,
                )
                if trade is None:
                    raise HTTPException(status_code=404, detail="Open broker trade not found")
                extension = (
                    trade.get("tradeClientExtensions") or trade.get("clientExtensions") or {}
                )
                client_order_id = (
                    str(extension.get("id", "")) if isinstance(extension, dict) else ""
                )
                if not client_order_id.startswith("manual-ui-"):
                    raise HTTPException(
                        status_code=403,
                        detail="Only trades opened from the manual ticket can be modified here",
                    )
                protection_updates = {}
                emergency_price = None
                existing_trailing = trade.get("trailingStopLossOrder")
                if stop_loss is not None:
                    units = Decimal(str(trade.get("currentUnits", "0")))
                    side = "BUY" if units > 0 else "SELL"
                    entry_price = Decimal(str(trade.get("price", "")))
                    instrument = str(trade.get("instrument", ""))
                    instrument_values = await client.get_instruments((instrument,))
                    if not instrument_values:
                        raise HTTPException(
                            status_code=503,
                            detail=f"OANDA instrument metadata is unavailable for {instrument}",
                        )
                    emergency_price = emergency_stop_price(
                        entry_price,
                        Decimal(str(stop_loss)),
                        side,
                        instrument_values[0].display_precision,
                    )
                    protection_updates["stop_loss_price"] = str(emergency_price)
                    protection_updates["instrument"] = instrument
                if take_profit is not None:
                    protection_updates["take_profit_price"] = str(take_profit)
                result = (
                    await client.modify_trade_orders(trade_id, **protection_updates)
                    if protection_updates
                    else {}
                )
                if protection_updates:
                    reloaded_trades = await client.get_open_trades()
                    confirmed_trade = next(
                        (
                            item
                            for item in reloaded_trades
                            if str(item.get("id")) == trade_id
                        ),
                        None,
                    )
                    if confirmed_trade is None:
                        raise HTTPException(
                            status_code=409,
                            detail="Broker stop update confirmation failed: trade disappeared",
                        )
                    if stop_loss is not None:
                        reconciliation = reconcile_broker_stop(
                            confirmed_trade,
                            fixed_price=Decimal(str(emergency_price)),
                        )
                        if reconciliation.status != "confirmed":
                            raise HTTPException(
                                status_code=409,
                                detail=(
                                    "Broker stop update confirmation failed: "
                                    f"{reconciliation.reason or reconciliation.status}"
                                ),
                            )
                if stop_loss is not None:
                    set_virtual_stop_state(
                        trade_id,
                        Decimal(str(stop_loss)),
                        refresh_daily_volatility=False,
                        emergency_price=emergency_price,
                        activated=bool(existing_trailing),
                    )
            record_audit_event(
                "positions.manual.modify",
                details={
                    "tradeId": trade_id,
                    "clientOrderId": client_order_id,
                    "stopLoss": stop_loss,
                    "takeProfit": take_profit,
                    "trailingStopLossDistance": trailing_stop_loss_distance,
                },
                username=(resolve_session_user(session_token) or {}).get("username", "anonymous"),
                role=user_role,
                allowed=True,
            )
            return {
                "status": "modified",
                "tradeId": trade_id,
                "transactionId": result.get("lastTransactionID"),
                "environment": settings.environment.value,
            }
        except HTTPException:
            raise
        except (OandaAPIError, ValueError) as exc:
            raise HTTPException(
                status_code=502, detail=f"Broker modification rejected: {exc}"
            ) from exc

    @app.post("/api/v1/positions/{trade_id}/risk-protection")
    async def apply_risk_protection(
        trade_id: str,
        payload: dict,
        user_role: str | None = Header(default=None, alias="X-User-Role"),
        csrf_token: str | None = Header(default=None, alias="X-CSRF-Token"),
        session_token: str | None = Header(default=None, alias="X-Session-Token"),
    ) -> dict:
        validate_write_access(user_role, csrf_token, session_token)
        if payload.get("trailingStopLossDistance") not in (None, ""):
            raise HTTPException(
                status_code=400,
                detail=(
                    "Broker trailing starts only after the bot stop trigger is reached; "
                    "configure its gap in the account-wide Trailing profile."
                ),
            )
        stop_loss, take_profit, trailing_stop_loss_distance = _validated_protection_values(payload)
        try:
            settings = OandaSettings.from_environment()
            environment_name = str(
                getattr(settings.environment, "value", settings.environment)
            ).lower()
            if environment_name != "practice":
                raise HTTPException(
                    status_code=403,
                    detail=(
                        "Risk protection updates are restricted to the OANDA Practice environment"
                    ),
                )
            async with OandaClient(
                settings.token, settings.account_id, environment=settings.environment
            ) as client:
                open_trades = await client.get_open_trades()
                trade = next(
                    (item for item in open_trades if str(item.get("id")) == trade_id),
                    None,
                )
                if trade is None:
                    raise HTTPException(status_code=404, detail="Open broker trade not found")
                protection_updates = {}
                emergency_price = None
                existing_trailing = trade.get("trailingStopLossOrder")
                if stop_loss is not None:
                    units = Decimal(str(trade.get("currentUnits", "0")))
                    side = "BUY" if units > 0 else "SELL"
                    entry_price = Decimal(str(trade.get("price", "")))
                    instrument = str(trade.get("instrument", ""))
                    instrument_values = await client.get_instruments((instrument,))
                    if not instrument_values:
                        raise HTTPException(
                            status_code=503,
                            detail=f"OANDA instrument metadata is unavailable for {instrument}",
                        )
                    emergency_price = emergency_stop_price(
                        entry_price,
                        Decimal(str(stop_loss)),
                        side,
                        instrument_values[0].display_precision,
                    )
                    protection_updates["stop_loss_price"] = str(emergency_price)
                    protection_updates["instrument"] = instrument
                if take_profit is not None:
                    protection_updates["take_profit_price"] = str(take_profit)
                result = (
                    await client.modify_trade_orders(trade_id, **protection_updates)
                    if protection_updates
                    else {}
                )
                if protection_updates:
                    reloaded_trades = await client.get_open_trades()
                    confirmed_trade = next(
                        (
                            item
                            for item in reloaded_trades
                            if str(item.get("id")) == trade_id
                        ),
                        None,
                    )
                    if confirmed_trade is None:
                        raise HTTPException(
                            status_code=409,
                            detail="Broker stop update confirmation failed: trade disappeared",
                        )
                    if stop_loss is not None:
                        reconciliation = reconcile_broker_stop(
                            confirmed_trade,
                            fixed_price=Decimal(str(emergency_price)),
                        )
                        if reconciliation.status != "confirmed":
                            raise HTTPException(
                                status_code=409,
                                detail=(
                                    "Broker stop update confirmation failed: "
                                    f"{reconciliation.reason or reconciliation.status}"
                                ),
                            )
                if stop_loss is not None:
                    set_virtual_stop_state(
                        trade_id,
                        Decimal(str(stop_loss)),
                        refresh_daily_volatility=False,
                        emergency_price=emergency_price,
                        activated=bool(existing_trailing),
                    )
            record_audit_event(
                "positions.risk_protection.update",
                details={
                    "tradeId": trade_id,
                    "stopLoss": stop_loss,
                    "takeProfit": take_profit,
                    "trailingStopLossDistance": trailing_stop_loss_distance,
                },
                username=(resolve_session_user(session_token) or {}).get("username", "anonymous"),
                role=user_role,
                allowed=True,
            )
            return {
                "status": "modified",
                "tradeId": trade_id,
                "transactionId": result.get("lastTransactionID"),
                "environment": settings.environment.value,
            }
        except HTTPException:
            raise
        except (OandaAPIError, ValueError) as exc:
            raise HTTPException(
                status_code=502, detail=f"Broker protection update rejected: {exc}"
            ) from exc

    @app.post("/api/v1/positions/{trade_id}/average-entry")
    async def create_average_entry_order(
        trade_id: str,
        payload: dict,
        user_role: str | None = Header(default=None, alias="X-User-Role"),
        csrf_token: str | None = Header(default=None, alias="X-CSRF-Token"),
        session_token: str | None = Header(default=None, alias="X-Session-Token"),
    ) -> dict:
        validate_write_access(user_role, csrf_token, session_token)
        try:
            units = Decimal(str(payload.get("units", "")))
            price = Decimal(str(payload.get("price", "")))
        except (InvalidOperation, TypeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail="units and price must be numbers") from exc
        if not units.is_finite() or units <= 0 or units != units.to_integral_value():
            raise HTTPException(status_code=400, detail="units must be a positive whole number")
        if not price.is_finite() or price <= 0:
            raise HTTPException(status_code=400, detail="price must be a positive number")
        try:
            settings = OandaSettings.from_environment()
            environment_name = str(
                getattr(settings.environment, "value", settings.environment)
            ).lower()
            if environment_name != "practice":
                raise HTTPException(
                    status_code=403,
                    detail=(
                        "Average-entry orders are restricted to the OANDA Practice environment"
                    ),
                )
            async with OandaClient(
                settings.token, settings.account_id, environment=settings.environment
            ) as client:
                open_trades = await client.get_open_trades()
                trade = next(
                    (item for item in open_trades if str(item.get("id")) == trade_id),
                    None,
                )
                if trade is None:
                    raise HTTPException(status_code=404, detail="Open broker trade not found")
                current_units = Decimal(str(trade.get("currentUnits", "0")))
                if current_units == 0:
                    raise HTTPException(status_code=409, detail="Broker trade has no open units")
                if Decimal(str(trade.get("unrealizedPL", "0"))) >= 0:
                    raise HTTPException(
                        status_code=409,
                        detail=(
                            "Average-entry orders can only be placed while the "
                            "broker trade is at a loss"
                        ),
                    )
                instrument = str(trade.get("instrument", ""))
                prices = await client.get_prices((instrument,))
                if not prices or not prices[0].tradeable:
                    raise HTTPException(
                        status_code=409, detail="Broker instrument is not tradeable"
                    )
                quote = prices[0]
                is_long = current_units > 0
                entry_price = Decimal(str(trade.get("price", "0")))
                price_is_adverse = price < entry_price if is_long else price > entry_price
                price_is_pending = price < quote.ask if is_long else price > quote.bid
                if not price_is_adverse or not price_is_pending:
                    raise HTTPException(
                        status_code=400,
                        detail=(
                            "Average-entry price must be adverse to entry and "
                            "remain beyond the live quote"
                        ),
                    )
                stop_loss = payload.get("stopLoss")
                take_profit = payload.get("takeProfit")
                portfolio_config = load_portfolio_risk_state()
                instrument_values = (
                    await client.get_instruments((instrument,)) if stop_loss else []
                )
                if stop_loss and not instrument_values:
                    raise HTTPException(
                        status_code=503,
                        detail=f"OANDA instrument metadata is unavailable for {instrument}",
                    )
                emergency_price = (
                    emergency_stop_price(
                        price,
                        Decimal(str(stop_loss)),
                        "BUY" if is_long else "SELL",
                        instrument_values[0].display_precision,
                    )
                    if stop_loss
                    else None
                )
                client_order_id = f"risk-average-for-{trade_id}-{secrets.token_hex(6)}"
                order_options = {}
                if emergency_price is not None:
                    order_options["stop_loss_price"] = str(emergency_price)
                if take_profit:
                    order_options["take_profit_price"] = str(take_profit)
                result = await client.create_limit_order(
                    instrument,
                    int(units) if is_long else -int(units),
                    str(price),
                    client_order_id=client_order_id,
                    trade_client_extensions={
                        "id": client_order_id,
                        "tag": "risk-average",
                        "comment": (
                            virtual_stop_order_comment(
                                f"average-for:{trade_id}",
                                Decimal(str(stop_loss)),
                                refresh_daily_volatility=False,
                            )
                            if stop_loss
                            else f"average-for:{trade_id}"
                        ),
                    },
                    **order_options,
                )
            record_audit_event(
                "positions.average_entry.create",
                details={
                    "tradeId": trade_id,
                    "orderId": result.order_id,
                    "units": str(units),
                    "price": str(price),
                },
                username=(resolve_session_user(session_token) or {}).get("username", "anonymous"),
                role=user_role,
                allowed=True,
            )
            return {
                "status": "created",
                "tradeId": trade_id,
                "orderId": result.order_id,
                "transactionId": result.transaction_id,
                "environment": settings.environment.value,
            }
        except HTTPException:
            raise
        except (OandaAPIError, ValueError) as exc:
            raise HTTPException(
                status_code=502, detail=f"Average-entry order rejected by broker: {exc}"
            ) from exc

    def require_calendar_admin(user_role: str | None, session_token: str | None) -> None:
        session_user = resolve_session_user(session_token)
        if session_user is None:
            raise HTTPException(status_code=401, detail="Missing or invalid session token")
        if user_role != session_user["role"]:
            raise HTTPException(
                status_code=403, detail="Forbidden: session role does not match request role"
            )
        if user_role != "admin":
            raise HTTPException(status_code=403, detail="Administrator role is required")

    @app.get("/api/v1/markets/calendar")
    async def get_market_calendar(
        user_role: str | None = Header(default=None, alias="X-User-Role"),
        session_token: str | None = Header(default=None, alias="X-Session-Token"),
    ) -> dict[str, object]:
        require_calendar_admin(user_role, session_token)
        return calendar_summary(get_active_calendar())

    @app.post("/api/v1/markets/calendar")
    async def save_market_calendar_endpoint(
        payload: dict,
        user_role: str | None = Header(default=None, alias="X-User-Role"),
        csrf_token: str | None = Header(default=None, alias="X-CSRF-Token"),
        session_token: str | None = Header(default=None, alias="X-Session-Token"),
    ) -> dict[str, object]:
        validate_write_access(user_role, csrf_token, session_token)
        if user_role != "admin":
            raise HTTPException(status_code=403, detail="Administrator role is required")
        content = payload.get("content")
        validate_only = bool(payload.get("validateOnly", False))
        try:
            if not isinstance(content, str):
                raise MarketCalendarError(["Send the calendar JSON text in the 'content' field"])
            calendar = build_calendar(parse_calendar_text(content))
            if not validate_only:
                calendar = save_market_calendar(market_calendar_path, calendar)
        except MarketCalendarError as exc:
            record_audit_event(
                "markets.calendar_rejected",
                details={"issues": exc.issues[:5]},
                role=user_role,
                allowed=False,
            )
            raise HTTPException(
                status_code=400, detail={"message": str(exc), "issues": exc.issues}
            ) from exc
        except OSError as exc:
            raise HTTPException(
                status_code=500, detail=f"The calendar could not be saved: {exc}"
            ) from exc
        if not validate_only:
            set_active_calendar(calendar)
            record_audit_event(
                "markets.calendar_updated",
                details={
                    "validUntil": calendar.valid_until.isoformat() if calendar.valid_until else None,
                    "closureCount": len(calendar.closures),
                },
                role=user_role,
                allowed=True,
            )
        summary = calendar_summary(calendar)
        summary["validateOnly"] = validate_only
        return summary

    @app.delete("/api/v1/markets/calendar")
    async def reset_market_calendar(
        user_role: str | None = Header(default=None, alias="X-User-Role"),
        csrf_token: str | None = Header(default=None, alias="X-CSRF-Token"),
        session_token: str | None = Header(default=None, alias="X-Session-Token"),
    ) -> dict[str, object]:
        validate_write_access(user_role, csrf_token, session_token)
        if user_role != "admin":
            raise HTTPException(status_code=403, detail="Administrator role is required")
        try:
            delete_market_calendar(market_calendar_path)
        except OSError as exc:
            raise HTTPException(
                status_code=500, detail=f"The calendar could not be removed: {exc}"
            ) from exc
        set_active_calendar(None)
        record_audit_event(
            "markets.calendar_reset", details={}, role=user_role, allowed=True
        )
        return calendar_summary(get_active_calendar())

    @app.get("/api/v1/notifications/email")
    async def get_email_notification_settings(
        user_role: str | None = Header(default=None, alias="X-User-Role"),
        session_token: str | None = Header(default=None, alias="X-Session-Token"),
    ) -> dict[str, object]:
        session_user = resolve_session_user(session_token)
        if session_user is None:
            raise HTTPException(status_code=401, detail="Missing or invalid session token")
        if user_role != session_user["role"]:
            raise HTTPException(
                status_code=403, detail="Forbidden: session role does not match request role"
            )
        if user_role != "admin":
            raise HTTPException(status_code=403, detail="Administrator role is required")
        return email_notification_settings_response()

    @app.post("/api/v1/notifications/email")
    async def save_email_notification_config(
        payload: dict,
        user_role: str | None = Header(default=None, alias="X-User-Role"),
        csrf_token: str | None = Header(default=None, alias="X-CSRF-Token"),
        session_token: str | None = Header(default=None, alias="X-Session-Token"),
    ) -> dict[str, object]:
        nonlocal email_notification_settings
        validate_write_access(user_role, csrf_token, session_token)
        if user_role != "admin":
            raise HTTPException(status_code=403, detail="Administrator role is required")
        try:
            updated_settings = validate_email_notification_settings(
                payload, email_notification_settings
            )
            save_email_notification_settings(
                email_notification_settings_path, updated_settings
            )
        except EmailNotificationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        email_notification_settings = updated_settings
        record_audit_event(
            "notifications.email_settings_updated",
            details={
                "enabled": updated_settings["enabled"],
                "recipientEmail": updated_settings["recipientEmail"],
                "events": updated_settings["events"],
                "appPasswordConfigured": bool(updated_settings["smtpAppPassword"]),
            },
            role=user_role,
            allowed=True,
        )
        return email_notification_settings_response()

    @app.post("/api/v1/notifications/email/test")
    async def test_email_notification(
        payload: dict,
        user_role: str | None = Header(default=None, alias="X-User-Role"),
        csrf_token: str | None = Header(default=None, alias="X-CSRF-Token"),
        session_token: str | None = Header(default=None, alias="X-Session-Token"),
    ) -> dict[str, object]:
        validate_write_access(user_role, csrf_token, session_token)
        if user_role != "admin":
            raise HTTPException(status_code=403, detail="Administrator role is required")
        events = email_notification_settings.get("events", {})
        try:
            test_settings = validate_email_notification_settings(
                {
                    "enabled": False,
                    "recipientEmail": payload.get(
                        "recipientEmail", email_notification_settings.get("recipientEmail", "")
                    ),
                    "smtpUsername": payload.get(
                        "smtpUsername", email_notification_settings.get("smtpUsername", "")
                    ),
                    "appPassword": payload.get("appPassword", ""),
                    "events": events,
                },
                email_notification_settings,
            )
        except EmailNotificationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if not test_settings["smtpAppPassword"]:
            raise HTTPException(
                status_code=400, detail="Enter a Gmail App Password before testing"
            )
        try:
            await asyncio.to_thread(
                send_gmail_email,
                str(test_settings["smtpUsername"]),
                str(test_settings["smtpAppPassword"]),
                str(test_settings["recipientEmail"]),
                "FX Control · Gmail SMTP connection test",
                (
                    "<div style=\"font-family:Arial,sans-serif\">"
                    "<h2>✅ Gmail SMTP connection successful</h2>"
                    "<p>Your FX Control email notification settings can send messages.</p>"
                    "</div>"
                ),
            )
        except EmailNotificationError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        record_audit_event(
            "notifications.email_test_sent",
            details={
                "recipientEmail": test_settings["recipientEmail"],
                "smtpUsername": test_settings["smtpUsername"],
            },
            role=user_role,
            allowed=True,
        )
        return {"sent": True, "message": "Test email sent using Gmail SMTP"}

    @app.get("/api/v1/settings")
    async def settings() -> dict:
        try:
            settings_obj = OandaSettings.from_environment()
            return {
                "environment": settings_obj.environment.title(),
                "broker": "OANDA",
                "database": "SQLite",
                "websocket": "Connected",
                "executionMode": settings_obj.execution_mode.value,
                "accountId": settings_obj.account_id,
                "instruments": settings_obj.instruments,
            }
        except Exception:
            return fallback_settings()

    @app.get("/api/v1/setup/status")
    async def setup_status() -> dict:
        config_path, strategy_path = resolve_setup_paths()
        persisted = load_forex_config(config_path)
        exchange = persisted.get("exchange", {})
        token = exchange.get("oanda_token", "")
        account_id = exchange.get("account_id", "")
        instruments = exchange.get("pair_whitelist", [])
        pair_timeframes = persisted.get("pair_timeframes", {})
        pair_strategies = persisted.get("pair_strategies", {})
        return {
            "configured": bool(token and account_id),
            "environment": exchange.get("oanda_environment", "practice"),
            "executionMode": exchange.get("oanda_execution_mode", "dry_run"),
            "liveTradingApproved": persisted.get("live_trading_approved") is True,
            "showPortfolioCockpit": persisted.get("show_portfolio_cockpit") is True,
            "instruments": instruments,
            "pairTimeframes": pair_timeframes,
            "pairStrategies": pair_strategies,
            "riskFraction": os.environ.get(
                "OANDA_RISK_FRACTION",
                exchange.get("oanda_risk_fraction", "0.01"),
            ),
            "accountIdConfigured": bool(account_id),
            "tokenConfigured": bool(token),
            "strategyFile": str(strategy_path),
            "configFile": str(config_path),
        }

    @app.post("/api/v1/setup/dashboard")
    async def save_dashboard_preferences(
        payload: dict,
        user_role: str | None = Header(default=None, alias="X-User-Role"),
        csrf_token: str | None = Header(default=None, alias="X-CSRF-Token"),
        session_token: str | None = Header(default=None, alias="X-Session-Token"),
    ) -> dict:
        validate_write_access(user_role, csrf_token, session_token)
        show_portfolio_cockpit = payload.get("showPortfolioCockpit")
        if not isinstance(show_portfolio_cockpit, bool):
            raise HTTPException(
                status_code=400, detail="showPortfolioCockpit must be a boolean"
            )
        config_path, _ = resolve_setup_paths()
        persisted = load_forex_config(config_path)
        persisted["show_portfolio_cockpit"] = show_portfolio_cockpit
        saved_path = save_forex_config(persisted, config_path)
        return {
            "showPortfolioCockpit": show_portfolio_cockpit,
            "configPath": str(saved_path),
        }

    @app.get("/api/v1/setup/instruments")
    async def setup_instruments(
        token: str | None = None,
        account_id: str | None = None,
        environment: str | None = None,
        accountId: str | None = None,
        user_role: str | None = Header(default=None, alias="X-User-Role"),
        session_token: str | None = Header(default=None, alias="X-Session-Token"),
    ) -> dict:
        token_value = str(token or "").strip()
        account_value = str(account_id or accountId or "").strip()
        if not token_value and not account_value:
            session_user = resolve_session_user(session_token)
            if session_user is None:
                raise HTTPException(status_code=401, detail="Sign in to view configured OANDA instruments")
            if user_role != session_user["role"]:
                raise HTTPException(
                    status_code=403, detail="Forbidden: session role does not match request role"
                )
            config_path, _ = resolve_setup_paths()
            configured_exchange = load_forex_config(config_path).get("exchange", {})
            token_value = str(configured_exchange.get("oanda_token", "")).strip()
            account_value = str(configured_exchange.get("account_id", "")).strip()
            environment_name = str(
                environment or configured_exchange.get("oanda_environment", "practice")
            ).strip().lower()
        else:
            if not token_value or not account_value:
                raise HTTPException(status_code=400, detail="token and account_id are required together")
            environment_name = str(environment or "practice").strip().lower()
        if not token_value or not account_value:
            raise HTTPException(status_code=400, detail="token and account_id are required")
        if environment_name not in {"practice", "live"}:
            raise HTTPException(status_code=400, detail="environment must be practice or live")
        try:
            env = OandaEnvironment(environment_name)
        except ValueError as exc:
            raise HTTPException(
                status_code=400, detail="environment must be practice or live"
            ) from exc

        try:
            async with OandaClient(token_value, account_value, env) as client:
                metadata = await client.get_instruments()
        except OandaAPIError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        priority_map = {
            "EUR_USD": "high",
            "GBP_USD": "high",
            "USD_JPY": "high",
            "AUD_USD": "high",
            "NZD_USD": "medium",
            "USD_CAD": "medium",
            "USD_CHF": "medium",
            "EUR_GBP": "medium",
        }
        priority_rank = {"high": 0, "medium": 1, "standard": 2}
        items = []
        for instrument in metadata:
            name = str(getattr(instrument, "name", "") or "").strip().upper()
            display_name = str(
                getattr(instrument, "display_name", getattr(instrument, "displayName", name))
                or name
            )
            base_currency = getattr(
                instrument, "base_currency", getattr(instrument, "baseCurrency", None)
            )
            quote_currency = getattr(
                instrument, "quote_currency", getattr(instrument, "quoteCurrency", None)
            )
            priority = priority_map.get(name, "standard")
            items.append(
                {
                    "name": name,
                    "displayName": display_name,
                    "baseCurrency": base_currency,
                    "quoteCurrency": quote_currency,
                    "priority": priority,
                    "volume": 100 if priority == "high" else 60 if priority == "medium" else 30,
                }
            )
        items.sort(key=lambda item: (priority_rank.get(item["priority"], 99), item["name"]))
        return {"environment": env.value, "accountId": account_value, "instruments": items}

    @app.post("/api/v1/setup/discover")
    async def setup_discover(
        payload: dict,
        user_role: str | None = Header(default=None, alias="X-User-Role"),
        csrf_token: str | None = Header(default=None, alias="X-CSRF-Token"),
        session_token: str | None = Header(default=None, alias="X-Session-Token"),
    ) -> dict:
        validate_write_access(user_role, csrf_token, session_token)
        token = str(payload.get("token", "")).strip()
        environment_name = str(payload.get("environment", "practice")).strip().lower()
        if not token:
            raise HTTPException(status_code=400, detail="OANDA token is required")
        try:
            environment = OandaEnvironment(environment_name)
        except ValueError as exc:
            raise HTTPException(
                status_code=400, detail="environment must be practice or live"
            ) from exc
        try:
            result = await discover_oanda_accounts(token, environment)
        except OandaAPIError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"environment": environment.value, **result}

    @app.post("/api/v1/setup")
    async def save_setup(
        payload: dict,
        user_role: str | None = Header(default=None, alias="X-User-Role"),
        csrf_token: str | None = Header(default=None, alias="X-CSRF-Token"),
        session_token: str | None = Header(default=None, alias="X-Session-Token"),
    ) -> dict:
        validate_write_access(user_role, csrf_token, session_token)
        token = str(payload.get("token", "")).strip()
        account_id = str(payload.get("accountId", "")).strip()
        environment = str(payload.get("environment", "practice")).strip().lower()
        instruments = [
            str(item).strip().upper().replace("/", "_")
            for item in payload.get("instruments", ["EUR_USD", "GBP_USD"])
            if str(item).strip()
        ]
        config_path = Path(
            payload.get("configPath")
            or os.environ.get("OANDA_CONFIG_PATH", "user_data/config.json")
        )
        current = load_forex_config(config_path)
        current_exchange = current.get("exchange", {})
        try:
            risk_fraction_value = payload.get(
                "riskFraction",
                os.environ.get(
                    "OANDA_RISK_FRACTION",
                    current_exchange.get("oanda_risk_fraction", "0.01"),
                ),
            )
            risk_fraction = Decimal(str(risk_fraction_value))
        except Exception as exc:
            raise HTTPException(status_code=400, detail="riskFraction must be a number") from exc
        if not token or not account_id:
            raise HTTPException(status_code=400, detail="token and accountId are required")
        if environment not in {"practice", "live"}:
            raise HTTPException(status_code=400, detail="environment must be practice or live")
        execution_mode = environment
        if payload.get("accountConfirmed") is not True:
            raise HTTPException(
                status_code=400, detail="Confirm the selected OANDA account before saving"
            )
        expected_type_code = str(payload.get("accountTypeCode", ""))
        supported_type = expected_type_code in {"002", "003"} or (
            environment == "practice" and expected_type_code == "PRACTICE"
        )
        if not supported_type:
            raise HTTPException(
                status_code=400,
                detail="Live supports Spread Betting (002) and CFD (003); Practice also supports verified V20 accounts.",
            )
        if environment == "live":
            if user_role != "admin":
                raise HTTPException(
                    status_code=403,
                    detail="Saving Live OANDA trading approval requires admin role",
                )
            if payload.get("liveConfirmed") is not True:
                raise HTTPException(
                    status_code=400, detail="Explicitly confirm that this is a Live OANDA account"
                )
        try:
            environment_enum = OandaEnvironment(environment)
            discovery = await discover_oanda_accounts(token, environment_enum)
        except OandaAPIError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        selected_account = next(
            (
                account
                for account in discovery["accounts"]
                if account["accountId"] == account_id
                and account["accountTypeCode"] == expected_type_code
                and account["summaryAccessible"]
            ),
            None,
        )
        if selected_account is None:
            raise HTTPException(
                status_code=400,
                detail="Selected account could not be verified as a supported OANDA account",
            )
        if not instruments:
            raise HTTPException(status_code=400, detail="at least one instrument is required")
        if not Decimal("0") < risk_fraction <= Decimal("1"):
            raise HTTPException(
                status_code=400, detail="riskFraction must be greater than 0 and at most 1"
            )
        pair_timeframes = {
            str(pair).strip().upper().replace("/", "_"): str(timeframe).strip().lower()
            for pair, timeframe in dict(
                payload.get("pairTimeframes", current.get("pair_timeframes", {}))
            ).items()
            if str(pair).strip() and str(timeframe).strip()
        }
        supported_timeframes = {"1m", "5m", "15m", "30m", "1h", "4h", "1d", "1w", "1mo"}
        if any(timeframe not in supported_timeframes for timeframe in pair_timeframes.values()):
            raise HTTPException(
                status_code=400, detail="pairTimeframes contains an unsupported timeframe"
            )
        pair_strategies = {
            str(pair).strip().upper().replace("/", "_"): str(strategy).strip()
            for pair, strategy in dict(
                payload.get("pairStrategies", current.get("pair_strategies", {}))
            ).items()
            if str(pair).strip() and str(strategy).strip()
        }
        if "pairStrategies" in payload:
            available_strategy_names = {item.name for item in discover_strategy_files()}
            unknown_strategies = sorted(set(pair_strategies.values()) - available_strategy_names)
            if unknown_strategies:
                raise HTTPException(
                    status_code=400,
                    detail=f"Unknown strategy class(es): {', '.join(unknown_strategies)}",
                )
        approved_revisions = dict(current.get("pair_approved_revisions") or {})
        for pair_key, revision in list(approved_revisions.items()):
            if (
                not isinstance(revision, dict)
                or pair_strategies.get(pair_key) != revision.get("strategyClass")
                or pair_timeframes.get(pair_key) is None
                or freqtrade_timeframe(str(revision.get("timeframe", "")))
                != pair_timeframes.get(pair_key)
            ):
                approved_revisions.pop(pair_key, None)
        current.update(
            {
                "schema_version": 1,
                "timeframe": "5m",
                "setup": {"configured": True, "credentials_source": "ui"},
                "live_trading_approved": environment == "live"
                and payload.get("liveConfirmed") is True,
                "pair_timeframes": pair_timeframes,
                "pair_strategies": pair_strategies,
                "pair_approved_revisions": approved_revisions,
                "exchange": {
                    **current.get("exchange", {}),
                    "name": "oanda",
                    "oanda_environment": environment,
                    "oanda_execution_mode": execution_mode,
                    "oanda_token": token,
                    "account_id": account_id,
                    "oanda_account_type_code": selected_account["accountTypeCode"],
                    "oanda_account_type": selected_account["accountType"],
                    "oanda_account_tags": selected_account["tags"],
                    "pair_whitelist": instruments,
                    "oanda_risk_fraction": str(risk_fraction),
                },
            }
        )
        await stop_strategy_execution()
        saved_path = save_forex_config(current, config_path)
        record_audit_event(
            "setup.saved",
            details={
                "environment": environment,
                "executionMode": execution_mode,
                "liveTradingApproved": environment == "live"
                and payload.get("liveConfirmed") is True,
                "instruments": instruments,
            },
            allowed=True,
        )
        return {
            "configured": True,
            "configPath": str(saved_path),
            "environment": environment,
            "executionMode": execution_mode,
            "liveTradingApproved": environment == "live"
            and payload.get("liveConfirmed") is True,
            "showPortfolioCockpit": current.get("show_portfolio_cockpit") is True,
            "accountTypeCode": selected_account["accountTypeCode"],
            "accountType": selected_account["accountType"],
            "instruments": instruments,
            "pairTimeframes": pair_timeframes,
            "pairStrategies": pair_strategies,
            "accountIdConfigured": True,
            "tokenConfigured": True,
        }

    @app.post("/api/v1/setup/pairs")
    async def save_setup_pairs(
        payload: dict,
        user_role: str | None = Header(default=None, alias="X-User-Role"),
        csrf_token: str | None = Header(default=None, alias="X-CSRF-Token"),
        session_token: str | None = Header(default=None, alias="X-Session-Token"),
    ) -> dict:
        validate_write_access(user_role, csrf_token, session_token)
        raw_instruments = payload.get("instruments")
        if not isinstance(raw_instruments, list):
            raise HTTPException(status_code=400, detail="instruments must be a list")
        instruments = list(dict.fromkeys(
            str(item).strip().upper().replace("/", "_")
            for item in raw_instruments
            if str(item).strip()
        ))
        if not instruments:
            raise HTTPException(status_code=400, detail="at least one instrument is required")

        config_path, _ = resolve_setup_paths()
        current = load_forex_config(config_path)
        exchange = current.get("exchange", {})
        if not isinstance(exchange, dict):
            raise HTTPException(status_code=409, detail="No valid OANDA setup is configured")
        token = str(exchange.get("oanda_token", "")).strip()
        account_id = str(exchange.get("account_id", "")).strip()
        environment_name = str(exchange.get("oanda_environment", "practice")).strip().lower()
        if not token or not account_id:
            raise HTTPException(
                status_code=409,
                detail="Connect an OANDA account before saving its trading pairs",
            )
        try:
            environment = OandaEnvironment(environment_name)
        except ValueError as exc:
            raise HTTPException(
                status_code=409, detail="Configured OANDA environment is invalid"
            ) from exc
        try:
            async with OandaClient(token, account_id, environment) as client:
                metadata = await client.get_instruments()
        except OandaAPIError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        available_instruments = {
            str(getattr(instrument, "name", "") or "").strip().upper()
            for instrument in metadata
        }
        unavailable = sorted(set(instruments) - available_instruments)
        if unavailable:
            raise HTTPException(
                status_code=400,
                detail=f"Unsupported OANDA instrument(s): {', '.join(unavailable)}",
            )

        exchange["pair_whitelist"] = instruments
        current["exchange"] = exchange
        await stop_strategy_execution()
        saved_path = save_forex_config(current, config_path)
        record_audit_event(
            "setup.pairs_saved",
            details={"environment": environment.value, "instruments": instruments},
            allowed=True,
        )
        return {
            "configPath": str(saved_path),
            "environment": environment.value,
            "instruments": instruments,
        }

    @app.get("/api/v1/setup/update")
    def setup_update_status(
        user_role: str | None = Header(default=None, alias="X-User-Role"),
        session_token: str | None = Header(default=None, alias="X-Session-Token"),
    ) -> dict:
        validate_service_admin_access(user_role, session_token)
        try:
            with UPDATE_COMMAND_LOCK:
                return _check_git_update_status()
        except HTTPException:
            raise
        except Exception as exc:
            logger.exception("Could not check Git updates")
            raise HTTPException(status_code=502, detail=f"Could not check for updates: {exc}") from exc

    @app.post("/api/v1/setup/update")
    def control_setup_update(
        payload: dict,
        user_role: str | None = Header(default=None, alias="X-User-Role"),
        csrf_token: str | None = Header(default=None, alias="X-CSRF-Token"),
        session_token: str | None = Header(default=None, alias="X-Session-Token"),
    ) -> dict:
        session_user = validate_write_access(user_role, csrf_token, session_token)
        validate_service_admin_access(user_role, session_token)
        action = str(payload.get("action", "")).strip().lower()
        if action not in {"check", "apply", "rollback", "restore-lockfile"}:
            raise HTTPException(status_code=400, detail="action must be check, apply, rollback, or restore-lockfile")
        if not UPDATE_COMMAND_LOCK.acquire(blocking=False):
            raise HTTPException(status_code=409, detail="Another Git update operation is already running.")
        try:
            if action == "check":
                return _check_git_update_status()

            if action == "restore-lockfile":
                root = _git_update_root()
                status = _read_git_update_status()
                if not status["supported"]:
                    raise HTTPException(status_code=409, detail=str(status["message"]))
                local_changes = [str(item) for item in status.get("localChanges", [])]
                if any("apps/ui/package-lock.json" in item for item in local_changes):
                    _git_result(root, "restore", "--source=HEAD", "--", "apps/ui/package-lock.json", timeout=120)
                    restored_status = _check_git_update_status()
                    record_audit_event(
                        "setup.update",
                        details={"action": action, "file": "apps/ui/package-lock.json"},
                        username=session_user["username"],
                        role=user_role,
                        allowed=True,
                    )
                    return {**restored_status, "applied": False, "message": "apps/ui/package-lock.json was restored from the current Git commit."}
                return {**status, "applied": False, "message": "apps/ui/package-lock.json has no local change to restore."}

            root = _git_update_root()
            status = _read_git_update_status()
            if not status["supported"]:
                raise HTTPException(status_code=409, detail=str(status["message"]))
            if action == "rollback":
                if status["hasLocalChanges"]:
                    raise HTTPException(status_code=409, detail="Local changes detected. Commit, stash, or remove them before rolling back.")
                rollback_path = Path("user_data/oanda/update-rollback.json")
                if not rollback_path.exists():
                    raise HTTPException(status_code=409, detail="No saved rollback commit is available.")
                try:
                    rollback = json.loads(rollback_path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError) as exc:
                    raise HTTPException(status_code=500, detail="The rollback record is damaged or unreadable.") from exc
                commit = str(rollback.get("commit", "")).strip()
                if not commit or not re.fullmatch(r"[0-9a-f]{40}", commit):
                    raise HTTPException(status_code=500, detail="The rollback record contains an invalid commit ID.")
                _git_result(root, "reset", "--hard", commit, timeout=120)
                previous_message = "Rollback completed. Python and UI dependencies are now being rebuilt."
            else:
                status = _check_git_update_status()
                if status.get("hasLocalChanges"):
                    raise HTTPException(status_code=409, detail="Local changes detected. Commit or discard them before applying an update.")
                if not status.get("updateAvailable"):
                    return {**status, "applied": False, "message": "The installation is already up to date."}
                previous_commit = str(_git_result(root, "rev-parse", "HEAD"))
                branch = str(status["branch"])
                _git_result(root, "pull", "--ff-only", "origin", branch, timeout=180)
                rollback_path = Path("user_data/oanda/update-rollback.json")
                rollback_path.parent.mkdir(parents=True, exist_ok=True)
                rollback_path.write_text(json.dumps({"commit": previous_commit, "createdAt": datetime.now(UTC).isoformat()}, indent=2) + "\n", encoding="utf-8")
                commit = previous_commit
                previous_message = "Update applied. Dependencies are now being rebuilt."

            python = root / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
            if python.exists():
                _run_update_build_step([str(python), "-m", "pip", "install", "--upgrade", "pip", "wheel", "setuptools"])
                _run_update_build_step([str(python), "-m", "pip", "install", "--upgrade", "-r", "requirements.txt"])
                _run_update_build_step([str(python), "-m", "pip", "install", "--editable", "."])
            else:
                raise HTTPException(status_code=409, detail="The .venv environment is missing. Run setup.sh --install-forex before using UI updates.")

            npm = shutil.which("npm")
            node = shutil.which("node")
            if not npm or not node:
                raise HTTPException(status_code=409, detail="npm and Node.js are required to rebuild the UI.")
            _run_update_build_step([npm, "ci", "--prefix", "apps/ui"])
            _run_update_build_step([npm, "run", "build", "--prefix", "apps/ui"])

            final_status = _check_git_update_status()
            record_audit_event(
                "setup.update",
                details={"action": action, "rollbackCommit": commit[:12]},
                username=session_user["username"],
                role=user_role,
                allowed=True,
            )
            return {
                **final_status,
                "applied": True,
                "message": previous_message,
                "restartRequired": True,
            }
        except HTTPException:
            raise
        except Exception as exc:
            logger.exception("Git update operation failed")
            raise HTTPException(status_code=502, detail=f"Update operation failed: {exc}") from exc
        finally:
            UPDATE_COMMAND_LOCK.release()

    @app.get("/api/v1/setup/runtime")
    async def setup_runtime_status() -> dict:
        state_path = Path("user_data/oanda/runtime-state.json")
        if not state_path.exists():
            return {
                "state": "running",
                "reloadPending": False,
                "message": "Bot is allowed to operate.",
            }
        try:
            state = json.loads(state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            state = {}
        return {
            "state": state.get("state", "running"),
            "reloadPending": bool(state.get("reloadPending", False)),
            "message": state.get("message", "Bot is allowed to operate."),
            "updatedAt": state.get("updatedAt"),
        }

    @app.post("/api/v1/setup/runtime")
    async def control_setup_runtime(
        payload: dict,
        user_role: str | None = Header(default=None, alias="X-User-Role"),
        csrf_token: str | None = Header(default=None, alias="X-CSRF-Token"),
        session_token: str | None = Header(default=None, alias="X-Session-Token"),
    ) -> dict:
        validate_write_access(user_role, csrf_token, session_token)
        action = str(payload.get("action", "")).strip().lower()
        actions = {
            "reload": (
                "running",
                True,
                "Configuration reload requested; the worker must reload before its next cycle.",
            ),
            "resume": ("running", False, "Bot operation resumed."),
            "pause": ("paused", False, "Paused: no new trades and no management of open trades."),
            "stop": ("stopped", False, "Stopped: trading and open-trade management are disabled."),
        }
        if action not in actions:
            raise HTTPException(
                status_code=400, detail="action must be reload, resume, pause, or stop"
            )
        state, reload_pending, message = actions[action]
        state_path = Path("user_data/oanda/runtime-state.json")
        state_path.parent.mkdir(parents=True, exist_ok=True)
        temporary_path = state_path.with_suffix(".tmp")
        temporary_path.write_text(
            json.dumps(
                {
                    "state": state,
                    "reloadPending": reload_pending,
                    "message": message,
                    "updatedAt": datetime.now(timezone.utc).isoformat(),
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        temporary_path.replace(state_path)
        record_audit_event(
            "setup.runtime", details={"action": action, "state": state}, allowed=True
        )
        return {"state": state, "reloadPending": reload_pending, "message": message}

    @app.get("/api/v1/setup/service")
    def setup_service_status(
        user_role: str | None = Header(default=None, alias="X-User-Role"),
        session_token: str | None = Header(default=None, alias="X-Session-Token"),
    ) -> dict:
        validate_service_admin_access(user_role, session_token)
        unavailable_reason = _systemd_user_unavailable_reason()
        if unavailable_reason:
            return {
                "supported": False,
                "serviceName": SYSTEMD_SERVICE_NAME,
                "message": unavailable_reason,
                "logs": [],
            }

        properties = _run_systemd_user_command(
            "show",
            SYSTEMD_SERVICE_NAME,
            "--property=LoadState,ActiveState,SubState,UnitFileState",
            "--no-pager",
        )
        service_status = dict(
            line.split("=", 1) for line in properties.splitlines() if "=" in line
        )
        logs = (
            _run_journalctl_user_command().splitlines()[-80:]
            if service_status.get("LoadState") != "not-found"
            else []
        )
        return {
            "supported": True,
            "serviceName": SYSTEMD_SERVICE_NAME,
            "loadState": service_status.get("LoadState", "unknown"),
            "activeState": service_status.get("ActiveState", "unknown"),
            "subState": service_status.get("SubState", "unknown"),
            "unitFileState": service_status.get("UnitFileState", "unknown"),
            "logs": logs,
        }

    @app.post("/api/v1/setup/service")
    def control_setup_service(
        payload: dict,
        user_role: str | None = Header(default=None, alias="X-User-Role"),
        csrf_token: str | None = Header(default=None, alias="X-CSRF-Token"),
        session_token: str | None = Header(default=None, alias="X-Session-Token"),
    ) -> dict:
        validate_write_access(user_role, csrf_token, session_token)
        session_user = validate_service_admin_access(user_role, session_token)
        action = str(payload.get("action", "")).strip().lower()
        commands = {
            "daemon-reload": ("daemon-reload",),
            "start": ("--no-block", "start", SYSTEMD_SERVICE_NAME),
            "stop": ("--no-block", "stop", SYSTEMD_SERVICE_NAME),
            "restart": ("--no-block", "restart", SYSTEMD_SERVICE_NAME),
            "enable": ("enable", SYSTEMD_SERVICE_NAME),
            "disable": ("disable", SYSTEMD_SERVICE_NAME),
            "enable-now": ("--no-block", "enable", "--now", SYSTEMD_SERVICE_NAME),
            "disable-now": ("--no-block", "disable", "--now", SYSTEMD_SERVICE_NAME),
        }
        if action not in commands:
            raise HTTPException(
                status_code=400,
                detail=(
                    "action must be daemon-reload, start, stop, restart, enable, "
                    "disable, enable-now, or disable-now"
                ),
            )
        unavailable_reason = _systemd_user_unavailable_reason()
        if unavailable_reason:
            raise HTTPException(status_code=409, detail=unavailable_reason)

        _run_systemd_user_command(*commands[action])
        record_audit_event(
            "setup.systemd_service",
            details={"action": action, "service": SYSTEMD_SERVICE_NAME},
            username=session_user["username"],
            role=user_role,
            allowed=True,
        )
        queued = action in {"start", "stop", "restart", "enable-now", "disable-now"}
        message = (
            "systemd user unit files reloaded."
            if action == "daemon-reload"
            else (
                f"{action} request queued for {SYSTEMD_SERVICE_NAME}."
                if queued
                else f"{SYSTEMD_SERVICE_NAME} was {action}d."
            )
        )
        return {
            "action": action,
            "serviceName": SYSTEMD_SERVICE_NAME,
            "queued": queued,
            "message": message,
        }

    @app.get("/api/v1/strategy/auto-execution")
    async def strategy_auto_execution_status() -> dict:
        state = read_strategy_execution_state()
        task = app.state.strategy_execution_task
        worker_running = task is not None and not task.done()
        last_error = state.get("lastError")
        if state.get("pendingStart") is True and not worker_running:
            last_error = last_error or "Automatic execution is queued but its worker is not running"
        elif state.get("enabled") is True and not worker_running:
            last_error = last_error or "Automatic execution is enabled but its worker is not running"
            if task is not None and not task.cancelled():
                task_error = task.exception()
                if task_error is not None:
                    last_error = f"Automatic execution worker stopped: {task_error}"
        settings: OandaSettings | None = None
        try:
            settings = OandaSettings.from_environment()
            environment = settings.environment.value
        except ValueError as exc:
            environment = "unconfigured"
            last_error = str(exc)
        return {
            "enabled": state.get("enabled") is True,
            "preCloseProtectionEnabled": state.get("preCloseProtectionEnabled") is True,
            "marketOpenProtectionEnabled": state.get("marketOpenProtectionEnabled") is True,
            "fastTradeEnabled": read_fast_trade_enabled(),
            "marketOpenCooldown": market_open_cooldown(),
            "pendingStart": state.get("pendingStart") is True,
            "workerRunning": worker_running,
            "environment": environment,
            "lastCycleAt": state.get("lastCycleAt"),
            "lastError": last_error,
            "pairStatuses": automatic_execution_pair_statuses(
                settings,
                enabled=state.get("enabled") is True,
                worker_running=worker_running,
            ),
            "globalSignalEntryTracking": state.get("globalSignalEntryTracking", {}),
            "globalSignalEntryTrackingHistory": state.get(
                "globalSignalEntryTrackingHistory",
                [],
            ),
            "globalSignalEntryBreakeven": state.get(
                "globalSignalEntryBreakeven",
                {
                    "sampleCount": 0,
                    "totalElapsedSeconds": 0,
                    "averageElapsedSeconds": 0,
                    "updatedAt": None,
                },
            ),
            "results": current_execution_results(state.get("results", []), settings),
        }

    @app.post("/api/v1/strategy/fast-trade")
    async def control_fast_trade(
        payload: dict,
        user_role: str | None = Header(default=None, alias="X-User-Role"),
        csrf_token: str | None = Header(default=None, alias="X-CSRF-Token"),
        session_token: str | None = Header(default=None, alias="X-Session-Token"),
    ) -> dict:
        validate_write_access(user_role, csrf_token, session_token)
        enabled = payload.get("enabled")
        if not isinstance(enabled, bool):
            raise HTTPException(status_code=400, detail="enabled must be a boolean")
        write_fast_trade_enabled(enabled)
        record_audit_event(
            "strategy.fast_trade",
            details={"enabled": enabled},
            username=(resolve_session_user(session_token) or {}).get("username", "anonymous"),
            role=user_role,
            allowed=True,
        )
        return {"fastTradeEnabled": enabled}

    @app.get("/api/v1/strategy/recent-signal")
    async def strategy_recent_signal(pair: str = Query(...)) -> dict[str, object]:
        normalized_pair = normalize_pair(pair)
        instrument = normalized_pair.replace("/", "_")
        try:
            settings = OandaSettings.from_environment()
        except ValueError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        if instrument not in settings.instruments:
            raise HTTPException(
                status_code=404,
                detail=f"{normalized_pair} is not configured for this account",
            )
        if not settings.token or not settings.account_id:
            raise HTTPException(
                status_code=503,
                detail="Complete and confirm the OANDA account in Setup first",
            )
        setup_path, _ = resolve_setup_paths()
        setup = load_forex_config(setup_path)
        try:
            async with OandaClient(
                settings.token,
                settings.account_id,
                environment=settings.environment,
            ) as client:
                executor = OandaAutoStrategyExecutor(
                    client,
                    settings,
                    setup,
                    {},
                )
                result = await executor.find_recent_signal(normalized_pair)
                if result["signal"] in {"long", "short"}:
                    prices = await client.get_prices((instrument,))
                    if not prices:
                        raise AutoExecutionError(
                            f"OANDA returned no current quote for {normalized_pair}"
                        )
                    price = prices[0]
                    result["currentPrice"] = str(
                        price.ask if result["signal"] == "short" else price.bid
                    )
                    result["quoteTime"] = price.time
        except (AutoExecutionError, OandaAPIError, OSError, ValueError) as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        return result

    @app.post("/api/v1/strategy/auto-execution")
    async def control_strategy_auto_execution(
        payload: dict,
        user_role: str | None = Header(default=None, alias="X-User-Role"),
        csrf_token: str | None = Header(default=None, alias="X-CSRF-Token"),
        session_token: str | None = Header(default=None, alias="X-Session-Token"),
    ) -> dict:
        validate_write_access(user_role, csrf_token, session_token)
        enabled = payload.get("enabled")
        if not isinstance(enabled, bool):
            raise HTTPException(status_code=400, detail="enabled must be a boolean")
        defer_until_ready = payload.get("deferUntilReady", False)
        if not isinstance(defer_until_ready, bool):
            raise HTTPException(status_code=400, detail="deferUntilReady must be a boolean")
        state = read_strategy_execution_state()
        pre_close_protection_enabled = payload.get(
            "preCloseProtectionEnabled",
            state.get("preCloseProtectionEnabled", False),
        )
        if not isinstance(pre_close_protection_enabled, bool):
            raise HTTPException(
                status_code=400,
                detail="preCloseProtectionEnabled must be a boolean",
            )
        market_open_protection_enabled = payload.get(
            "marketOpenProtectionEnabled",
            state.get("marketOpenProtectionEnabled", False),
        )
        if not isinstance(market_open_protection_enabled, bool):
            raise HTTPException(
                status_code=400,
                detail="marketOpenProtectionEnabled must be a boolean",
            )
        state["preCloseProtectionEnabled"] = pre_close_protection_enabled
        state["marketOpenProtectionEnabled"] = market_open_protection_enabled
        settings: OandaSettings | None = None
        if enabled:
            try:
                settings = OandaSettings.from_environment()
            except ValueError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
            if (
                settings.environment.value not in {"practice", "live"}
                or settings.execution_mode != settings.environment.value
                or not settings.token
                or not settings.account_id
            ):
                raise HTTPException(
                    status_code=409,
                    detail="Select and confirm a Practice or Live account in Setup first",
                )
            if settings.environment.value == "live" and user_role != "admin":
                raise HTTPException(
                    status_code=403,
                    detail="Enabling automatic execution for a Live account requires admin role",
                )
            preflight_issues = (
                []
                if state.get("enabled") is True and state.get("pendingStart") is not True
                else automatic_execution_preflight_issues(settings)
            )
            if preflight_issues:
                preflight_error = (
                    "Automatic execution was not started. Fix these settings: "
                    + "; ".join(preflight_issues)
                )
                if not defer_until_ready:
                    state["enabled"] = False
                    state["pendingStart"] = False
                    state["lastError"] = preflight_error
                    write_strategy_execution_state(state)
                    raise HTTPException(
                        status_code=409,
                        detail=preflight_error,
                    )
                state["pendingStart"] = True
                state["enabled"] = False
                state["lastError"] = "Waiting for setup readiness: " + "; ".join(preflight_issues)
            elif defer_until_ready:
                state["pendingStart"] = True
                state["enabled"] = False
                state["lastError"] = "Automatic execution is queued and will start when readiness checks pass"
            else:
                state["pendingStart"] = False
                state["enabled"] = True
                state["lastError"] = None
        else:
            state["pendingStart"] = False
        state["enabled"] = enabled and not defer_until_ready
        if enabled and not defer_until_ready:
            state["lastError"] = None
        if not enabled:
            state["lastError"] = None
        write_strategy_execution_state(state)
        current_task = app.state.strategy_execution_task
        should_run_worker = enabled or state.get("pendingStart") is True
        if should_run_worker and (current_task is None or current_task.done()):
            app.state.strategy_execution_task = asyncio.create_task(auto_execution_loop())
        elif not should_run_worker:
            await stop_strategy_execution()
        record_audit_event(
            "strategy.auto_execution",
            details={
                "enabled": state["enabled"],
                "preCloseProtectionEnabled": state["preCloseProtectionEnabled"],
                "marketOpenProtectionEnabled": state["marketOpenProtectionEnabled"],
                "pendingStart": state.get("pendingStart") is True,
                "environment": settings.environment.value if enabled and settings else None,
            },
            username=(resolve_session_user(session_token) or {}).get("username", "anonymous"),
            role=user_role,
            allowed=True,
        )
        return {
            "enabled": state["enabled"] is True,
            "preCloseProtectionEnabled": state["preCloseProtectionEnabled"] is True,
            "marketOpenProtectionEnabled": state["marketOpenProtectionEnabled"] is True,
            "fastTradeEnabled": read_fast_trade_enabled(),
            "marketOpenCooldown": market_open_cooldown(),
            "pendingStart": state.get("pendingStart") is True,
            "workerRunning": (
                app.state.strategy_execution_task is not None
                and not app.state.strategy_execution_task.done()
            ),
            "environment": settings.environment.value if should_run_worker and settings else None,
            "lastCycleAt": state.get("lastCycleAt"),
            "lastError": state.get("lastError"),
            "pairStatuses": automatic_execution_pair_statuses(
                settings,
                enabled=state.get("enabled") is True,
                worker_running=(
                    app.state.strategy_execution_task is not None
                    and not app.state.strategy_execution_task.done()
                ),
            ),
            "results": current_execution_results(state.get("results", []), settings),
        }

    @app.get("/api/v1/setup/hyperopt-backup")
    async def download_hyperopt_backup() -> Response:
        config_path, _ = resolve_setup_paths()
        setup_config = load_forex_config(config_path)
        active_scopes: list[str] = []
        for pair_key, revision in dict(
            setup_config.get("pair_approved_revisions") or {}
        ).items():
            if not isinstance(revision, dict):
                continue
            pair = normalize_pair(str(revision.get("pair") or pair_key.replace("_", "/")))
            timeframe = str(revision.get("timeframe") or "M15").upper()
            strategy_class = str(revision.get("strategyClass") or "ForexMasterStrategy")
            active_scopes.append(hyperopt_scope(pair, strategy_class, timeframe))
        with AUTO_HYPEROPT_DB_LOCK:
            report_rows = revision_db.execute(
                "SELECT scope, completed_at, report_json FROM strategy_hyperopt_reports"
            ).fetchall()
            history_rows = revision_db.execute(
                "SELECT scope, data_revision, completed_at, report_json "
                "FROM strategy_hyperopt_history"
            ).fetchall()
            revision_rows = revision_db.execute(
                "SELECT scope, config_json, review_json FROM strategy_scope_revisions"
            ).fetchall()
        for scope, _config_json, review_json in revision_rows:
            try:
                review = json.loads(review_json)
            except json.JSONDecodeError:
                continue
            if not isinstance(review, dict) or review.get("status") != "approved":
                continue
            parts = scope.split("|")
            if len(parts) >= 3:
                pair = normalize_pair(parts[0].replace("_", "/"))
                timeframe = str(review.get("timeframe") or parts[1]).upper()
                strategy_class = str(review.get("strategyClass") or parts[2])
                active_scopes.append(hyperopt_scope(pair, strategy_class, timeframe))
        payload = {
            "schemaVersion": 2,
            "kind": "freqtrade-to-forex-hyperopt-backup",
            "exportedAt": datetime.now(UTC).isoformat(),
            "activeScopes": sorted(set(active_scopes)),
            "reports": [
                {"scope": scope, "completedAt": completed_at, "report": json.loads(report_json)}
                for scope, completed_at, report_json in report_rows
            ],
            "history": [
                {
                    "scope": scope,
                    "dataRevision": data_revision,
                    "completedAt": completed_at,
                    "report": json.loads(report_json),
                }
                for scope, data_revision, completed_at, report_json in history_rows
            ],
            "scopeRevisions": [
                {
                    "scope": scope,
                    "config": json.loads(config_json),
                    "review": json.loads(review_json),
                }
                for scope, config_json, review_json in revision_rows
            ],
        }
        content = json.dumps(payload, indent=2, default=str) + "\n"
        return Response(
            content=content,
            media_type="application/json",
            headers={"Content-Disposition": 'attachment; filename="hyperopt-backup.json"'},
        )

    @app.delete("/api/v1/setup/hyperopt-backup")
    async def clear_hyperopt_database(
        confirmation: str = "",
        user_role: str | None = Header(default=None, alias="X-User-Role"),
        csrf_token: str | None = Header(default=None, alias="X-CSRF-Token"),
        session_token: str | None = Header(default=None, alias="X-Session-Token"),
    ) -> dict:
        validate_write_access(user_role, csrf_token, session_token)
        if confirmation != "DELETE_ALL_HYPEROPT_RESULTS":
            raise HTTPException(
                status_code=400,
                detail="Explicit confirmation code is required",
            )
        with AUTO_HYPEROPT_DB_LOCK:
            report_count = revision_db.execute(
                "SELECT COUNT(*) FROM strategy_hyperopt_reports"
            ).fetchone()[0]
            history_count = revision_db.execute(
                "SELECT COUNT(*) FROM strategy_hyperopt_history"
            ).fetchone()[0]
            revision_db.execute("DELETE FROM strategy_hyperopt_reports")
            revision_db.execute("DELETE FROM strategy_hyperopt_history")
            revision_db.commit()
        HYPEROPT_REPORTS.clear()
        PENDING_HYPEROPT_RESULTS.clear()
        record_audit_event(
            "hyperopt.database.cleared",
            details={
                "reportsDeleted": int(report_count),
                "historyEntriesDeleted": int(history_count),
            },
            username=(resolve_session_user(session_token) or {}).get("username", "anonymous"),
            role=user_role,
            allowed=True,
        )
        return {
            "cleared": True,
            "reportsDeleted": int(report_count),
            "historyEntriesDeleted": int(history_count),
        }

    @app.post("/api/v1/setup/hyperopt-backup")
    async def restore_hyperopt_backup(
        payload: dict,
        user_role: str | None = Header(default=None, alias="X-User-Role"),
        csrf_token: str | None = Header(default=None, alias="X-CSRF-Token"),
        session_token: str | None = Header(default=None, alias="X-Session-Token"),
    ) -> dict:
        validate_write_access(user_role, csrf_token, session_token)
        content = str(payload.get("content", ""))
        if not content.strip() or len(content.encode("utf-8")) > 10_000_000:
            raise HTTPException(status_code=400, detail="Backup is empty or exceeds the 10 MB limit")
        try:
            backup = json.loads(content)
        except json.JSONDecodeError as exc:
            raise HTTPException(status_code=400, detail="Hyperopt backup must contain valid JSON") from exc
        if not isinstance(backup, dict):
            raise HTTPException(status_code=400, detail="Hyperopt backup must contain a JSON object")
        if (
            backup.get("kind") != "freqtrade-to-forex-hyperopt-backup"
            or backup.get("schemaVersion") not in {1, 2}
        ):
            raise HTTPException(status_code=400, detail="Unsupported Hyperopt backup format")

        available_strategy_names = {item.name for item in discover_strategy_files()}
        active_scopes = backup.get("activeScopes")
        active_scopes = active_scopes if isinstance(active_scopes, list) else []

        config_path, _ = resolve_setup_paths()
        setup_config = load_forex_config(config_path)
        approved_revisions = dict(setup_config.get("pair_approved_revisions") or {})
        pair_strategies = dict(setup_config.get("pair_strategies") or {})
        pair_timeframes = dict(setup_config.get("pair_timeframes") or {})
        reset_pairs: set[str] = set()
        for active_scope in active_scopes:
            if not isinstance(active_scope, str):
                continue
            parts = active_scope.split("|")
            if len(parts) >= 3:
                reset_pairs.add(parts[0].replace("/", "_").upper())

        for pair_key in reset_pairs:
            approved_revisions.pop(pair_key, None)
            pair_strategies.pop(pair_key, None)
            pair_timeframes.pop(pair_key, None)
        setup_config["pair_approved_revisions"] = approved_revisions
        setup_config["pair_strategies"] = pair_strategies
        setup_config["pair_timeframes"] = pair_timeframes
        save_forex_config(setup_config, config_path)

        restored_reports = 0
        skipped_missing_strategies = 0
        skipped_duplicates = 0
        with AUTO_HYPEROPT_DB_LOCK:
            for active_scope in active_scopes:
                if not isinstance(active_scope, str):
                    continue
                active_parts = active_scope.split("|")
                if len(active_parts) >= 3:
                    pair, strategy_class, timeframe = (
                        active_parts[0],
                        active_parts[1],
                        active_parts[2],
                    )
                    for scope_key, review in list(STRATEGY_REVIEW_BY_SCOPE.items()):
                        if (
                            normalize_pair(scope_key[0]) == normalize_pair(pair)
                            and scope_key[1].upper() == timeframe.upper()
                            and scope_key[2] == strategy_class
                        ):
                            STRATEGY_REVIEW_BY_SCOPE[scope_key] = {
                                **review,
                                "status": "pending",
                                "approvedRevision": None,
                                "notes": "Approval required after Hyperopt backup restore.",
                                "lastUpdated": datetime.now(UTC).isoformat(),
                            }
                    revision_db.execute(
                        "UPDATE strategy_scope_revisions SET review_json = ? "
                        "WHERE scope IN (?, ?)",
                        (
                            json.dumps(
                                {
                                    "status": "pending",
                                    "approvedRevision": None,
                                    "notes": "Approval required after Hyperopt backup restore.",
                                    "lastUpdated": datetime.now(UTC).isoformat(),
                                }
                            ),
                            f"{pair}|{strategy_class}|{timeframe}",
                            f"{pair}|{timeframe}|{strategy_class}",
                        ),
                    )

            scope_revisions = backup.get("scopeRevisions")
            scope_revisions = scope_revisions if isinstance(scope_revisions, list) else []
            now = datetime.now(UTC).isoformat()
            for entry in scope_revisions:
                if not isinstance(entry, dict):
                    continue
                scope = str(entry.get("scope") or "")
                parts = scope.split("|")
                if len(parts) < 3:
                    continue
                pair, second, third = parts[0], parts[1], parts[2]
                review = entry.get("review")
                review = review if isinstance(review, dict) else {}
                review_pair = normalize_pair(str(review.get("pair") or pair.replace("_", "/")))
                review_strategy = str(review.get("strategyClass") or "")
                review_timeframe = str(review.get("timeframe") or "")
                if not review_strategy:
                    # Scope table format is pair|timeframe|strategy.
                    review_timeframe, review_strategy = second.upper(), third
                if not review_timeframe:
                    review_timeframe = third.upper()
                if review_strategy not in available_strategy_names:
                    continue
                storage_scope = f"{normalize_pair(review_pair)}|{review_timeframe.upper()}|{review_strategy}"
                if revision_db.execute(
                    "SELECT 1 FROM strategy_scope_revisions WHERE scope = ?", (storage_scope,)
                ).fetchone():
                    continue
                config = entry.get("config")
                config = config if isinstance(config, dict) else {}
                clean_config = {
                    key: config[key]
                    for key in ("strategyClass", "timeframe")
                    if key in config
                }
                pending_review = {
                    "status": "pending",
                    "pair": normalize_pair(review_pair),
                    "timeframe": review_timeframe.upper(),
                    "strategyClass": review_strategy,
                    "guardrails": ["manual approval required after restore"],
                    "notes": "Approval required after Hyperopt backup restore.",
                    "lastUpdated": now,
                    "approvedRevision": None,
                }
                revision_db.execute(
                    "INSERT INTO strategy_scope_revisions(scope, config_json, review_json) "
                    "VALUES (?, ?, ?)",
                    (
                        storage_scope,
                        json.dumps(clean_config, default=str),
                        json.dumps(pending_review, default=str),
                    ),
                )
                STRATEGY_REVIEW_BY_SCOPE[
                    (normalize_pair(review_pair), review_timeframe.upper(), review_strategy)
                ] = pending_review

            reports = backup.get("reports")
            reports = reports if isinstance(reports, list) else []
            for entry in reports:
                if not isinstance(entry, dict):
                    continue
                scope = str(entry.get("scope") or "")
                parts = scope.split("|")
                if len(parts) < 3:
                    continue
                strategy_class = parts[1]
                if strategy_class not in available_strategy_names:
                    skipped_missing_strategies += 1
                    continue
                if revision_db.execute(
                    "SELECT 1 FROM strategy_hyperopt_reports WHERE scope = ?", (scope,)
                ).fetchone():
                    skipped_duplicates += 1
                    continue
                completed_at = str(entry.get("completedAt") or "")
                report = entry.get("report")
                if not completed_at or not isinstance(report, dict):
                    continue
                revision_db.execute(
                    "INSERT INTO strategy_hyperopt_reports(scope, completed_at, report_json) "
                    "VALUES (?, ?, ?)",
                    (scope, completed_at, json.dumps(report, default=str)),
                )
                restored_reports += 1

            history = backup.get("history")
            history = history if isinstance(history, list) else []
            for entry in history:
                if not isinstance(entry, dict):
                    continue
                scope = str(entry.get("scope") or "")
                parts = scope.split("|")
                if len(parts) < 3:
                    continue
                strategy_class = parts[1]
                if strategy_class not in available_strategy_names:
                    skipped_missing_strategies += 1
                    continue
                data_revision = str(entry.get("dataRevision") or "")
                completed_at = str(entry.get("completedAt") or "")
                report = entry.get("report")
                if not data_revision or not completed_at or not isinstance(report, dict):
                    continue
                existing = revision_db.execute(
                    "SELECT 1 FROM strategy_hyperopt_history "
                    "WHERE scope = ? AND data_revision = ?",
                    (scope, data_revision),
                ).fetchone()
                if existing:
                    skipped_duplicates += 1
                    continue
                revision_db.execute(
                    "INSERT INTO strategy_hyperopt_history"
                    "(scope, data_revision, completed_at, report_json) VALUES (?, ?, ?, ?)",
                    (scope, data_revision, completed_at, json.dumps(report, default=str)),
                )
                restored_reports += 1
            revision_db.commit()

        HYPEROPT_REPORTS.clear()
        with AUTO_HYPEROPT_DB_LOCK:
            for report_scope, completed_at, report_json in revision_db.execute(
                "SELECT scope, completed_at, report_json FROM strategy_hyperopt_reports"
            ):
                HYPEROPT_REPORTS[report_scope] = {
                    "completedAt": completed_at,
                    "report": json.loads(report_json),
                }
        auto_execution_stopped = await stop_strategy_execution()
        record_audit_event(
            "hyperopt.backup_restored",
            details={
                "restoredEntries": restored_reports,
                "skippedMissingStrategies": skipped_missing_strategies,
                "skippedDuplicates": skipped_duplicates,
                "resetActiveScopes": len(reset_pairs),
            },
            allowed=True,
        )
        return {
            "restored": True,
            "restoredEntries": restored_reports,
            "skippedMissingStrategies": skipped_missing_strategies,
            "skippedDuplicates": skipped_duplicates,
            "activeScopesRequiringApproval": sorted(reset_pairs),
            "reloadRequired": True,
            "autoExecutionStopped": auto_execution_stopped,
        }

    @app.get("/api/v1/setup/files/{file_kind}")
    async def download_setup_file(file_kind: str, strategy_name: str | None = None) -> Response:
        config_path, strategy_path = resolve_setup_paths()
        if file_kind == "strategy" and strategy_name:
            selected = next(
                (item for item in discover_strategy_files() if item.name == strategy_name), None
            )
            if selected is None:
                raise HTTPException(status_code=404, detail="strategy class is not available")
            strategy_path = selected.path
        paths = {
            "config": config_path,
            "strategy": strategy_path,
        }
        path = paths.get(file_kind)
        if path is None:
            raise HTTPException(status_code=404, detail="unknown setup file")
        generated_content: str | None = None
        if not path.exists():
            if file_kind == "strategy":
                fallback_strategy_path = Path("freqtrade/forex/strategies/ema_cross.py")
                if fallback_strategy_path.exists():
                    path = fallback_strategy_path
            else:
                generated_content = (
                    json.dumps(
                        {
                            "schema_version": 1,
                            "timeframe": "5m",
                            "pair_timeframes": {"EUR_USD": "5m", "GBP_USD": "1h"},
                            "exchange": {
                                "name": "oanda",
                                "oanda_environment": "practice",
                                "oanda_execution_mode": "dry_run",
                                "oanda_token": "",
                                "account_id": "",
                                "pair_whitelist": ["EUR_USD", "GBP_USD"],
                                "oanda_risk_fraction": "0.01",
                            },
                        },
                        indent=2,
                    )
                    + "\n"
                )
            if not path.exists() and generated_content is None:
                raise HTTPException(status_code=404, detail=f"{file_kind} file is not available")
        media_type = "application/json" if file_kind == "config" else "text/x-python"
        return Response(
            content=generated_content
            if generated_content is not None
            else path.read_text(encoding="utf-8"),
            media_type=media_type,
            headers={"Content-Disposition": f'attachment; filename="{path.name}"'},
        )

    @app.post("/api/v1/setup/files/{file_kind}")
    async def upload_setup_file(
        file_kind: str,
        payload: dict,
        user_role: str | None = Header(default=None, alias="X-User-Role"),
        csrf_token: str | None = Header(default=None, alias="X-CSRF-Token"),
        session_token: str | None = Header(default=None, alias="X-Session-Token"),
    ) -> dict:
        validate_write_access(user_role, csrf_token, session_token)
        config_path, strategy_path = resolve_setup_paths()
        paths = {
            "config": config_path,
            "strategy": strategy_path,
        }
        path = paths.get(file_kind)
        if path is None:
            raise HTTPException(status_code=404, detail="unknown setup file")
        content = str(payload.get("content", ""))
        strategy_names: list[str] = []
        if file_kind == "config":
            if not content.strip() or len(content.encode("utf-8")) > 2_000_000:
                raise HTTPException(
                    status_code=400, detail="file is empty or exceeds the 2 MB limit"
                )
            try:
                config_payload = json.loads(content)
            except json.JSONDecodeError as exc:
                raise HTTPException(
                    status_code=400, detail="config.json must contain valid JSON"
                ) from exc
            if not isinstance(config_payload, dict):
                raise HTTPException(
                    status_code=400, detail="config.json must contain a JSON object"
                )
            uploaded_exchange = config_payload.get("exchange", {})
            if not isinstance(uploaded_exchange, dict):
                raise HTTPException(
                    status_code=400, detail="config.json exchange must be an object"
                )
            if (
                config_payload.get("live_trading_approved") is True
                or uploaded_exchange.get("oanda_environment") == "live"
            ):
                raise HTTPException(
                    status_code=403,
                    detail="Live OANDA configuration can only be saved through confirmed /setup",
                )
            approval_was_active = load_forex_config(path).get("live_trading_approved") is True
            config_payload["live_trading_approved"] = False
            # Strategy approvals are runtime activation decisions, not portable config data.
            config_payload["pair_approved_revisions"] = {}
            content = json.dumps(config_payload, indent=2) + "\n"
        else:
            file_name = str(payload.get("fileName") or strategy_path.name)
            strategy_directory = Path(
                os.environ.get("FOREX_STRATEGIES_DIR", "user_data/strategies")
            )
            path = strategy_directory / file_name
            try:
                strategy_names = validate_strategy_upload(
                    file_name,
                    content,
                    replacing=path if path.exists() else None,
                )
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary_path = path.with_suffix(f"{path.suffix}.tmp")
        temporary_path.write_text(content, encoding="utf-8")
        temporary_path.replace(path)
        auto_execution_stopped = False
        if file_kind == "config":
            auto_execution_stopped = await stop_strategy_execution()
        record_audit_event(
            "setup.file_uploaded", details={"fileKind": file_kind, "path": str(path)}, allowed=True
        )
        result = {
            "uploaded": True,
            "fileKind": file_kind,
            "path": str(path),
            "reloadRequired": True,
        }
        if file_kind == "config":
            result["autoExecutionStopped"] = auto_execution_stopped
            result["liveTradingApprovalRevoked"] = approval_was_active
        if file_kind == "strategy":
            result["strategyNames"] = strategy_names
        return result

    def _run_strategy_hyperopt_job(
        job: dict[str, object],
        *,
        pair: str,
        instrument_name: str,
        timeframe: str,
        strategy_class: str,
        informative_candles: dict[str, pd.DataFrame],
        history_mode: str,
        history_value: int,
        attempts: int,
        hyperopt_loss: str,
        slippage: Decimal,
        financing_rate_per_day: Decimal,
        commission_rate: Decimal,
        stop_loss_mode: str,
        stop_loss_value: Decimal,
        optimize_stop_distance: bool,
        optimize_roi: bool,
        analyze_per_epoch: bool,
        trailing_stop_loss: bool,
        mtf_filter: dict[str, object],
        position_size_mode: str,
        position_size: Decimal,
        account_currency: str,
        quote_to_account_rate: Decimal,
        workers: int,
        candles: pd.DataFrame,
        instrument: OandaInstrument,
        spread: Decimal,
        starting_balance: Decimal,
        risk_fraction: Decimal,
        data_hash: str,
        schema_hash: str,
    ) -> None:
        stop_event: threading.Event = job["stopEvent"]  # type: ignore[assignment]

        def on_attempt(done: int, total: int) -> None:
            job["attemptsCompleted"] = done
            job["attemptsTotal"] = total

        try:
            candidates = run_strategy_hyperopt(
                candles,
                informative_candles,
                instrument,
                pair=pair,
                strategy_class=strategy_class,
                timeframe=freqtrade_timeframe(timeframe),
                starting_balance=starting_balance,
                risk_fraction=risk_fraction,
                spread=spread,
                stop_loss_mode=stop_loss_mode,
                stop_loss_value=stop_loss_value,
                optimize_stop_distance=optimize_stop_distance,
                optimize_roi=optimize_roi,
                analyze_per_epoch=analyze_per_epoch,
                trailing_stop_loss=trailing_stop_loss,
                mtf_filter=mtf_filter,
                max_attempts=attempts,
                hyperopt_loss=hyperopt_loss,
                slippage=slippage,
                financing_rate_per_day=financing_rate_per_day,
                commission_rate=commission_rate,
                position_size_mode=position_size_mode,
                position_size=position_size,
                quote_to_account_rate=quote_to_account_rate,
                workers=workers,
                on_attempt=on_attempt,
                should_stop=stop_event.is_set,
            )
            best = candidates[0]
            best_mtf_filter = dict(best.get("mtfFilter") or mtf_filter)
            completed_at = datetime.now(timezone.utc).isoformat()
            scope_key = hyperopt_scope(pair, strategy_class, timeframe)
            best_stop_loss = dict(
                best.get("stopLoss")
                or {
                    "mode": stop_loss_mode,
                    "value": str(stop_loss_value),
                    "optimized": False,
                }
            )
            best_stop_loss["unit"] = (
                "pips"
                if best_stop_loss["mode"] == "pips"
                else "% of entry price"
                if best_stop_loss["mode"] == "percent"
                else account_currency
            )
            for candidate in candidates:
                candidate_stop_loss = dict(candidate.get("stopLoss") or best_stop_loss)
                candidate_stop_loss["unit"] = (
                    "pips"
                    if candidate_stop_loss["mode"] == "pips"
                    else "% of entry price"
                    if candidate_stop_loss["mode"] == "percent"
                    else account_currency
                )
                candidate["stopLoss"] = candidate_stop_loss
            pending = {
                "pair": pair,
                "timeframe": timeframe.upper(),
                "strategyClass": strategy_class,
                "hyperoptId": str(job.get("runId") or uuid.uuid4()),
                "steps": len(candles),
                "historyMode": history_mode,
                "historyValue": history_value,
                "attempts": attempts,
                "stopDistanceMode": str(job.get("stopDistanceMode", "static")),
                "optimizeRoi": optimize_roi,
                "runSettings": dict(job.get("runSettings") or {}),
                "mtfFilter": best_mtf_filter,
                "parameters": best.get("parameters", {}),
                "minimal_roi": best.get("minimal_roi"),
                "stopLoss": best_stop_loss,
                "trailingStopLoss": trailing_stop_loss,
                "objective": str(best["objective"]),
                "updatedAt": completed_at,
                "dataRevision": str(job.get("runId") or completed_at),
                "dataHash": data_hash,
                "strategySchemaHash": schema_hash,
            }
            PENDING_HYPEROPT_RESULTS[scope_key] = pending
            split_index = max(20, min(len(candles) - 20, len(candles) // 2))
            report = {
                "pair": pair,
                "timeframe": timeframe.upper(),
                "status": "stopped" if stop_event.is_set() else "completed",
                "strategy": strategy_class,
                "strategyClass": strategy_class,
                "dataSource": "OANDA historical candles",
                "hyperoptId": str(job.get("runId") or uuid.uuid4()),
                "executedAt": completed_at,
                "dataRevision": str(job.get("runId") or completed_at),
                "dataHash": data_hash,
                "strategySchemaHash": schema_hash,
                "candidatesTested": len(candidates),
                "pairsTested": 1,
                "periodsTested": 2,
                "coverage": 2,
                "attemptsRequested": attempts,
                "candleCount": len(candles),
                "startDate": str(job.get("runSettings", {}).get("startDate", "")) if isinstance(job.get("runSettings"), dict) else "",
                "endDate": str(job.get("runSettings", {}).get("endDate", "")) if isinstance(job.get("runSettings"), dict) else "",
                "hyperoptLoss": hyperopt_loss,
                "stopDistanceMode": str(job.get("stopDistanceMode", "static")),
                "optimizeRoi": optimize_roi,
                "useExitSignal": bool(best.get("useExitSignal", True)),
                "runSettings": dict(job.get("runSettings") or {}),
                "mtfFilter": best_mtf_filter,
                "stopLoss": best_stop_loss,
                "trailingStopLoss": trailing_stop_loss,
                "costSettings": {
                    "spread": str(spread),
                    "slippage": str(slippage),
                    "financingRatePerDayPercent": format(
                        (financing_rate_per_day * Decimal("100")).normalize(), "f"
                    ),
                    "commissionRatePercent": format(
                        (commission_rate * Decimal("100")).normalize(), "f"
                    ),
                },
                "positionSizing": {
                    "mode": position_size_mode,
                    "value": (
                        None if position_size_mode == "risk" else str(position_size)
                    ),
                    "unit": (
                        "units"
                        if position_size_mode == "units"
                        else account_currency
                        if position_size_mode == "account_amount"
                        else "risk"
                    ),
                    "accountCurrency": account_currency,
                    "riskFraction": str(risk_fraction),
                    "stopPips": (
                        str(best_stop_loss["value"])
                        if best_stop_loss["mode"] == "pips"
                        else "0.5"
                    ),
                    "quoteToAccountRate": str(quote_to_account_rate),
                },
                "historyMode": history_mode,
                "historyValue": history_value,
                "steps": len(candles),
                "trainCandles": split_index,
                "validationCandles": len(candles) - split_index,
                "bestParameters": dict(best.get("parameters") or {}),
                "bestMinimalRoi": dict(best.get("minimal_roi") or {}),
                "roiParameters": dict(best.get("roi_parameters") or {}),
                "objective": str(best["objective"]),
                "train": {
                    "netPl": str(best.get("trainNetPl", "0")),
                    "drawdown": str(best.get("trainDrawdown", "0")),
                    "trades": int(best.get("trainTrades", 0)),
                },
                "validation": {
                    "netPl": str(best.get("validationNetPl", "0")),
                    "drawdown": str(best.get("validationDrawdown", "0")),
                    "trades": int(best.get("validationTrades", 0)),
                    **(
                        {"winRate": str(best["validationWinRate"])}
                        if best.get("validationWinRate") is not None
                        else {}
                    ),
                    **(
                        {"profitPercent": str(best["validationProfitPercent"])}
                        if best.get("validationProfitPercent") is not None
                        else {}
                    ),
                },
                "candidates": [
                    {"rank": rank, **candidate}
                    for rank, candidate in enumerate(candidates, start=1)
                ],
            }
            report["reportText"] = format_hyperopt_report(report)
            job["report"] = report
            job["completedAt"] = completed_at
            HYPEROPT_REPORTS[scope_key] = {
                "report": report,
                "completedAt": completed_at,
            }
            persist_hyperopt_report(scope_key, completed_at, report)
            if report["status"] == "completed":
                STRATEGY_REVIEW_BY_SCOPE[(pair, timeframe.upper(), strategy_class)] = {
                    **strategy_review_for_scope(pair, timeframe, strategy_class),
                    "status": "pending",
                    "pair": pair,
                    "timeframe": timeframe.upper(),
                    "strategyClass": strategy_class,
                    "notes": "Awaiting manual review for the latest Hyperopt result.",
                    "lastUpdated": completed_at,
                }
                persist_scope_revision(pair, timeframe, strategy_class)
            job["status"] = report["status"]
        except Exception as exc:  # pragma: no cover - background worker boundary
            if stop_event.is_set():
                job["status"] = "stopped"
            else:
                job["status"] = "failed"
                job["error"] = str(exc)
            job["completedAt"] = datetime.now(UTC).isoformat()

    def resolve_candle_scope(pair: str, timeframe: str) -> tuple[str, str]:
        normalized_pair = normalize_pair(pair)
        try:
            normalized_timeframe = freqtrade_timeframe(timeframe)
            oanda_granularity(normalized_timeframe)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return normalized_pair, normalized_timeframe

    def auto_hyperopt_response() -> dict[str, object]:
        available_workers = hyperopt_worker_limit()
        configured_workers = AUTO_HYPEROPT_STATE.get("workers", available_workers)
        if (
            isinstance(configured_workers, bool)
            or not isinstance(configured_workers, int)
            or configured_workers < 1
        ):
            configured_workers = available_workers
        configured_workers = min(configured_workers, available_workers)
        setup = load_forex_config(
            Path(os.environ.get("OANDA_CONFIG_PATH", "user_data/config.json"))
        )
        approved_revisions = dict(setup.get("pair_approved_revisions") or {})
        selected_pairs = AUTO_HYPEROPT_STATE.get("pairs", [])
        selected_scopes = {
            hyperopt_scope(
                str(item.get("pair", "")),
                str(item.get("strategyClass", "")),
                str(item.get("timeframe", "")),
            )
            for item in selected_pairs
            if isinstance(item, dict)
        }
        last_results = AUTO_HYPEROPT_STATE.get("lastResults", {})
        if not isinstance(last_results, dict):
            last_results = {}
        available_pairs: list[dict[str, object]] = []
        for pair_key, revision in approved_revisions.items():
            if not isinstance(revision, dict):
                continue
            pair = normalize_pair(str(revision.get("pair", pair_key.replace("_", "/"))))
            current_revision = approved_runtime_revision(pair)
            if current_revision is None:
                continue
            timeframe = str(current_revision.get("timeframe", "M15")).upper()
            strategy_class = str(current_revision.get("strategyClass", ""))
            scope = hyperopt_scope(pair, strategy_class, timeframe)
            approved_hyperopt = current_revision.get("hyperopt")
            approved_hyperopt = (
                approved_hyperopt if isinstance(approved_hyperopt, dict) else {}
            )
            approved_settings = approved_hyperopt.get("runSettings")
            approved_settings = (
                approved_settings if isinstance(approved_settings, dict) else {}
            )
            result = last_results.get(scope)
            results = [result] if isinstance(result, dict) else []
            job = HYPEROPT_JOBS.get(scope)
            report_entry = HYPEROPT_REPORTS.get(scope)
            if job and job.get("status") in {"running", "completed", "stopped", "failed"}:
                job_report = job.get("report")
                job_validation = (
                    job_report.get("validation") if isinstance(job_report, dict) else None
                )
                results.append(
                    {
                        "status": job.get("status"),
                        "completedAt": job.get("completedAt") or job.get("startedAt"),
                        "error": job.get("error"),
                        "netPl": (
                            job_validation.get("netPl")
                            if isinstance(job_validation, dict)
                            else None
                        ),
                    }
                )
            if report_entry and isinstance(report_entry.get("report"), dict):
                report = report_entry["report"]
                validation = report.get("validation")
                results.append(
                    {
                        "status": report.get("status", "completed"),
                        "completedAt": report_entry.get("completedAt"),
                        "error": None,
                        "netPl": (
                            validation.get("netPl") if isinstance(validation, dict) else None
                        ),
                    }
                )
            result = max(
                results,
                key=lambda item: str(item.get("completedAt") or ""),
                default=None,
            )
            if job and job.get("status") == "running":
                result = {
                    "status": "running",
                    "completedAt": job.get("startedAt"),
                    "error": None,
                    "netPl": None,
                }
            available_pairs.append(
                {
                    "pair": pair,
                    "timeframe": timeframe,
                    "strategyClass": strategy_class,
                    "approvedAt": current_revision.get("approvedAt"),
                    "settings": {
                        "attempts": approved_settings.get(
                            "attempts", approved_hyperopt.get("attempts")
                        ),
                        "analyzePerEpoch": approved_settings.get(
                            "analyzePerEpoch", False
                        ) is True,
                        "optimizeRoi": approved_settings.get(
                            "optimizeRoi", approved_hyperopt.get("optimizeRoi", True)
                        ),
                        "stopDistanceMode": approved_settings.get(
                            "stopDistanceMode",
                            approved_hyperopt.get(
                                "stopDistanceMode",
                                "automatic"
                                if (
                                    isinstance(approved_hyperopt.get("stopLoss"), dict)
                                    and approved_hyperopt["stopLoss"].get("optimized") is True
                                )
                                else "static",
                            ),
                        ),
                    },
                    "selected": scope in selected_scopes,
                    "lastHyperopt": result,
                }
            )
        queue = AUTO_HYPEROPT_STATE.get("queue", {"status": "idle"})
        local_now = datetime.now().astimezone()
        scheduler = dict(AUTO_HYPEROPT_SCHEDULER)
        scheduler["serverNow"] = local_now.isoformat()
        scheduler["serverTimezone"] = local_now.tzname() or str(local_now.tzinfo)
        scheduler["nextRunAt"] = next_auto_hyperopt_run(local_now).isoformat() if (
            AUTO_HYPEROPT_STATE.get("enabled") is True
            and AUTO_HYPEROPT_STATE.get("weekdays")
        ) else None
        scheduler["lastTriggeredDate"] = AUTO_HYPEROPT_STATE.get("lastTriggeredDate")
        scheduler["scheduleDue"] = bool(
            AUTO_HYPEROPT_STATE.get("enabled") is True
            and isinstance(AUTO_HYPEROPT_STATE.get("weekdays"), list)
            and local_now.weekday() in AUTO_HYPEROPT_STATE.get("weekdays", [])
            and local_now.strftime("%H:%M") >= str(AUTO_HYPEROPT_STATE.get("time", "12:00"))
        )
        approval_mode = AUTO_HYPEROPT_STATE.get("approvalMode")
        if not isinstance(approval_mode, str) or approval_mode not in {
            "automatic",
            "manual",
        }:
            approval_mode = "automatic"
        return {
            "enabled": AUTO_HYPEROPT_STATE.get("enabled") is True,
            "weekdays": list(AUTO_HYPEROPT_STATE.get("weekdays", [])),
            "time": str(AUTO_HYPEROPT_STATE.get("time", "12:00")),
            "approvalMode": approval_mode,
            "workers": configured_workers,
            "availableWorkers": available_workers,
            "timezone": "server-local",
            "pairs": [
                dict(item) for item in selected_pairs if isinstance(item, dict)
            ],
            "availablePairs": available_pairs,
            "queue": dict(queue) if isinstance(queue, dict) else {"status": "idle"},
            "scheduler": scheduler,
        }

    def next_auto_hyperopt_run(local_now: datetime) -> datetime:
        weekdays = AUTO_HYPEROPT_STATE.get("weekdays", [])
        if not isinstance(weekdays, list) or not weekdays:
            return local_now
        try:
            hour, minute = map(int, str(AUTO_HYPEROPT_STATE.get("time", "12:00")).split(":"))
        except (TypeError, ValueError):
            return local_now
        for offset in range(8):
            candidate_day = local_now.date() + timedelta(days=offset)
            if candidate_day.weekday() not in weekdays:
                continue
            candidate = local_now.replace(
                year=candidate_day.year,
                month=candidate_day.month,
                day=candidate_day.day,
                hour=hour,
                minute=minute,
                second=0,
                microsecond=0,
            )
            if (
                candidate_day == local_now.date()
                and candidate <= local_now
                and AUTO_HYPEROPT_STATE.get("lastTriggeredDate")
                != candidate_day.isoformat()
            ):
                return local_now
            if candidate >= local_now and AUTO_HYPEROPT_STATE.get(
                "lastTriggeredDate"
            ) != candidate_day.isoformat():
                return candidate
            if candidate > local_now:
                return candidate
        return local_now

    def research_job_is_active() -> bool:
        return any(job.get("status") == "running" for job in HYPEROPT_JOBS.values()) or any(
            job.get("status") in {"queued", "running"} for job in BACKTEST_JOBS.values()
        )

    def automatic_hyperopt_is_running() -> bool:
        queue = AUTO_HYPEROPT_STATE.get("queue")
        workflow = MANUAL_HYPEROPT_WORKFLOW_STATE
        return (
            (
                isinstance(queue, dict)
                and queue.get("status") in {"queued", "running"}
            )
            or workflow.get("status") in {"queued", "running"}
            or any(
                job.get("automatic") is True and job.get("status") == "running"
                for job in HYPEROPT_JOBS.values()
            )
        )

    async def execute_auto_hyperopt_queue() -> None:
        selected_pairs = [
            dict(item)
            for item in AUTO_HYPEROPT_STATE.get("pairs", [])
            if isinstance(item, dict)
        ]
        approval_mode = AUTO_HYPEROPT_STATE.get("approvalMode", "automatic")
        AUTO_HYPEROPT_STATE["queue"] = {
            "status": "running",
            "startedAt": datetime.now().astimezone().isoformat(),
            "activePair": None,
            "position": 0,
            "total": len(selected_pairs),
        }
        persist_auto_hyperopt_state()
        queue_email_notification(
            "auto_hyperopt_started",
            "Automatic Hyperopt started",
            {
                "Selected pairs": len(selected_pairs),
                "Approval mode": approval_mode,
                "Started at": AUTO_HYPEROPT_STATE["queue"]["startedAt"],
            },
        )
        any_failed = False
        for index, selected in enumerate(selected_pairs, start=1):
            pair = normalize_pair(str(selected.get("pair", "")))
            timeframe = str(selected.get("timeframe", "M15")).upper()
            strategy_class = str(selected.get("strategyClass", ""))
            scope = hyperopt_scope(pair, strategy_class, timeframe)
            queue = dict(AUTO_HYPEROPT_STATE["queue"])
            queue.update({
                "activePair": pair,
                "position": index,
                "launchStatus": "preparing",
                "launchError": None,
            })
            AUTO_HYPEROPT_STATE["queue"] = queue
            persist_auto_hyperopt_state()
            revision = approved_runtime_revision(pair)
            if (
                revision is None
                or revision.get("strategyClass") != strategy_class
                or str(revision.get("timeframe", "")).upper() != timeframe
            ):
                launch_error = (
                    "The selected pair no longer has the matching approved strategy."
                )
                queue = dict(AUTO_HYPEROPT_STATE["queue"])
                queue.update({
                    "launchStatus": "failed",
                    "launchFailedAt": datetime.now().astimezone().isoformat(),
                    "launchError": launch_error,
                })
                AUTO_HYPEROPT_STATE["queue"] = queue
                AUTO_HYPEROPT_SCHEDULER["lastDecision"] = (
                    f"Hyperopt preparation failed for {pair}: {launch_error}"
                )
                persist_auto_hyperopt_state()
                result = {
                    "status": "failed",
                    "completedAt": datetime.now(UTC).isoformat(),
                    "error": launch_error,
                    "netPl": None,
                }
                any_failed = True
                _save_auto_hyperopt_result(scope, result)
                continue
            approved_hyperopt = revision.get("hyperopt")
            if not isinstance(approved_hyperopt, dict):
                launch_error = "The approved strategy has no Hyperopt settings."
                queue = dict(AUTO_HYPEROPT_STATE["queue"])
                queue.update({
                    "launchStatus": "failed",
                    "launchFailedAt": datetime.now().astimezone().isoformat(),
                    "launchError": launch_error,
                })
                AUTO_HYPEROPT_STATE["queue"] = queue
                AUTO_HYPEROPT_SCHEDULER["lastDecision"] = (
                    f"Hyperopt preparation failed for {pair}: {launch_error}"
                )
                persist_auto_hyperopt_state()
                result = {
                    "status": "failed",
                    "completedAt": datetime.now(UTC).isoformat(),
                    "error": launch_error,
                    "netPl": None,
                }
                any_failed = True
                _save_auto_hyperopt_result(scope, result)
                continue
            run_settings = approved_hyperopt.get("runSettings")
            run_settings = dict(run_settings) if isinstance(run_settings, dict) else {}
            latest_report = HYPEROPT_REPORTS.get(scope, {}).get("report")
            latest_report = latest_report if isinstance(latest_report, dict) else {}
            cost_settings = latest_report.get("costSettings")
            cost_settings = cost_settings if isinstance(cost_settings, dict) else {}
            position_sizing = latest_report.get("positionSizing")
            position_sizing = position_sizing if isinstance(position_sizing, dict) else {}
            approved_stop_loss = approved_hyperopt.get("stopLoss")
            approved_stop_loss = (
                approved_stop_loss if isinstance(approved_stop_loss, dict) else {}
            )
            history_mode = str(
                run_settings.get("historyMode", approved_hyperopt.get("historyMode", "candles"))
            )
            history_value = int(
                run_settings.get(
                    "historyValue",
                    approved_hyperopt.get("historyValue", approved_hyperopt.get("steps", 500)),
                )
            )
            if history_mode not in {"candles", "days", "date_range"}:
                history_mode = "candles"
            if history_mode == "date_range" and not (
                run_settings.get("startDate") and run_settings.get("endDate")
            ):
                history_mode = "candles"
                history_value = max(
                    40, int(approved_hyperopt.get("steps", history_value or 500))
                )
            elif history_mode == "date_range":
                try:
                    rolling_start = date.fromisoformat(str(run_settings["startDate"]))
                    rolling_end = date.fromisoformat(str(run_settings["endDate"]))
                    rolling_days = max(1, (rolling_end - rolling_start).days + 1)
                except (KeyError, ValueError):
                    rolling_days = max(40, history_value)
                history_mode = "days"
                history_value = rolling_days
            payload: dict[str, object] = {
                "pair": pair,
                "timeframe": timeframe,
                "strategyClass": strategy_class,
                "workers": min(
                    int(AUTO_HYPEROPT_STATE.get("workers", hyperopt_worker_limit())),
                    hyperopt_worker_limit(),
                ),
                "historyMode": history_mode,
                "historyValue": history_value,
                "steps": int(run_settings.get("steps", history_value)),
                "attempts": int(
                    run_settings.get(
                        "attempts",
                        approved_hyperopt.get(
                            "attempts",
                                latest_report.get("attemptsRequested", 24),
                        ),
                    )
                ),
                "hyperoptLoss": str(
                    run_settings.get(
                        "hyperoptLoss",
                        latest_report.get("hyperoptLoss", DEFAULT_HYPEROPT_LOSS),
                    )
                ),
                "optimizeRoi": run_settings.get(
                    "optimizeRoi", approved_hyperopt.get("optimizeRoi", True)
                ),
                "analyzePerEpoch": run_settings.get("analyzePerEpoch") is True,
                "mtfFilter": normalize_mtf_filter(
                    approved_hyperopt.get("mtfFilter", run_settings.get("mtfFilter")),
                    str(approved_hyperopt.get("timeframe") or latest_report.get("timeframe") or "M5"),
                ),
                "stopDistanceMode": str(
                    run_settings.get(
                        "stopDistanceMode",
                        approved_hyperopt.get(
                            "stopDistanceMode",
                            "automatic" if approved_stop_loss.get("optimized") else "static",
                        ),
                    )
                ),
                "stopLossMode": str(
                    run_settings.get(
                        "stopLossMode",
                        approved_stop_loss.get("mode", "pips"),
                    )
                ),
                "stopLossValue": str(
                    run_settings.get(
                        "stopLossValue",
                        approved_stop_loss.get("value", "0.5"),
                    )
                ),
                "trailingStopLoss": approved_hyperopt.get("trailingStopLoss") is True,
                "spread": str(
                    run_settings.get(
                        "spread",
                        cost_settings.get("spread", "0"),
                    )
                ),
                "slippage": str(run_settings.get("slippage", cost_settings.get("slippage", "0"))),
                "financingRatePerDayPercent": str(
                    run_settings.get(
                        "financingRatePerDayPercent",
                        cost_settings.get("financingRatePerDayPercent", "0"),
                    )
                ),
                "commissionRatePercent": str(
                    run_settings.get(
                        "commissionRatePercent", cost_settings.get("commissionRatePercent", "0")
                    )
                ),
                "positionSizeMode": str(
                    run_settings.get(
                        "positionSizeMode", position_sizing.get("mode", "risk")
                    )
                ),
                "positionSize": str(
                    run_settings.get("positionSize", position_sizing.get("value") or "1000")
                ),
            }
            if history_mode == "date_range":
                payload["startDate"] = run_settings["startDate"]
                payload["endDate"] = run_settings["endDate"]
            service_token = create_session_token()
            csrf_token = create_session_token()
            ACTIVE_SESSIONS[service_token] = {
                "username": "auto-hyperopt",
                "role": "operator",
                "csrfToken": csrf_token,
                "expiresAt": str(datetime.now(UTC).timestamp() + 3600),
            }
            context_token = AUTO_HYPEROPT_CONTEXT.set(True)
            try:
                queue = dict(AUTO_HYPEROPT_STATE["queue"])
                queue.update({
                    "launchStatus": "submitting",
                    "launchRequestedAt": datetime.now().astimezone().isoformat(),
                })
                AUTO_HYPEROPT_STATE["queue"] = queue
                persist_auto_hyperopt_state()
                AUTO_HYPEROPT_SCHEDULER["lastDecision"] = (
                    f"Submitting Hyperopt start request for {pair}."
                )
                start_response = await start_hyperopt(
                    payload,
                    user_role="operator",
                    csrf_token=csrf_token,
                    session_token=service_token,
                )
                job = HYPEROPT_JOBS.get(scope)
                if start_response.get("status") != "running" or not job:
                    raise RuntimeError(
                        f"Hyperopt start request for {pair} returned without a running job."
                    )
                queue = dict(AUTO_HYPEROPT_STATE["queue"])
                queue.update({
                    "launchStatus": "started",
                    "hyperoptStartedAt": job.get("startedAt"),
                    "launchError": None,
                })
                AUTO_HYPEROPT_STATE["queue"] = queue
                AUTO_HYPEROPT_SCHEDULER["lastDecision"] = (
                    f"Hyperopt started for {pair} at {job.get('startedAt')}."
                )
                persist_auto_hyperopt_state()
            except Exception as exc:
                queue = dict(AUTO_HYPEROPT_STATE["queue"])
                queue.update({
                    "launchStatus": "failed",
                    "launchError": (
                        str(exc.detail) if isinstance(exc, HTTPException) else str(exc)
                    ),
                    "launchFailedAt": datetime.now().astimezone().isoformat(),
                })
                AUTO_HYPEROPT_STATE["queue"] = queue
                AUTO_HYPEROPT_SCHEDULER["lastDecision"] = (
                    f"Hyperopt start failed for {pair}: {queue['launchError']}"
                )
                persist_auto_hyperopt_state()
                result = {
                    "status": "failed",
                    "completedAt": datetime.now(UTC).isoformat(),
                    "error": str(queue["launchError"]),
                    "netPl": None,
                }
                any_failed = True
                _save_auto_hyperopt_result(scope, result)
                continue
            finally:
                AUTO_HYPEROPT_CONTEXT.reset(context_token)
                ACTIVE_SESSIONS.pop(service_token, None)
            while True:
                job = HYPEROPT_JOBS.get(scope)
                if not job or job.get("status") != "running":
                    break
                await asyncio.sleep(1)
            job = HYPEROPT_JOBS.get(scope, {})
            report = job.get("report")
            if job.get("status") == "completed" and isinstance(report, dict):
                validation = report.get("validation")
                result = {
                    "status": "completed",
                    "completedAt": job.get("completedAt"),
                    "error": None,
                    "netPl": (
                        validation.get("netPl") if isinstance(validation, dict) else None
                    ),
                }
                if approval_mode == "automatic":
                    approval_token = create_session_token()
                    approval_csrf_token = create_session_token()
                    ACTIVE_SESSIONS[approval_token] = {
                        "username": "auto-hyperopt",
                        "role": "operator",
                        "csrfToken": approval_csrf_token,
                        "expiresAt": str(datetime.now(UTC).timestamp() + 3600),
                    }
                    try:
                        await save_strategy_review(
                            {
                                "status": "approved",
                                "pair": pair,
                                "timeframe": timeframe,
                                "strategyClass": strategy_class,
                                "requireOptimization": True,
                                "dataRevision": report.get("dataRevision"),
                                "notes": (
                                    "Automatically approved after successful scheduled "
                                    "Hyperopt validation."
                                ),
                            },
                            user_role="operator",
                            csrf_token=approval_csrf_token,
                            session_token=approval_token,
                        )
                    except Exception as exc:
                        logger.exception(
                            "Automatic Hyperopt result approval failed for %s (%s, %s)",
                            pair,
                            timeframe,
                            strategy_class,
                        )
                        result = {
                            "status": "failed",
                            "completedAt": job.get("completedAt"),
                            "error": f"Hyperopt completed, but automatic approval failed: {exc}",
                            "netPl": None,
                        }
                        any_failed = True
                    finally:
                        ACTIVE_SESSIONS.pop(approval_token, None)
            else:
                result = {
                    "status": str(job.get("status", "failed")),
                    "completedAt": job.get("completedAt") or datetime.now(UTC).isoformat(),
                    "error": job.get("error") or "Hyperopt did not complete successfully.",
                    "netPl": None,
                }
                any_failed = True
            _save_auto_hyperopt_result(scope, result)
        completed_queue = dict(AUTO_HYPEROPT_STATE["queue"])
        completed_queue.update({
            "status": "failed" if any_failed else "completed",
            "completedAt": datetime.now(UTC).isoformat(),
            "total": len(selected_pairs),
            "message": (
                "Queue finished; one or more pairs failed."
                if any_failed
                else "All selected pairs completed successfully."
            ),
        })
        AUTO_HYPEROPT_STATE["queue"] = completed_queue
        persist_auto_hyperopt_state()
        queue_email_notification(
            "auto_hyperopt_completed",
            "Automatic Hyperopt finished",
            {
                "Status": completed_queue["status"],
                "Completed pairs": len(selected_pairs),
                "Message": completed_queue["message"],
                "Completed at": completed_queue["completedAt"],
            },
        )

    def _save_auto_hyperopt_result(scope: str, result: dict[str, object]) -> None:
        last_results = AUTO_HYPEROPT_STATE.get("lastResults")
        if not isinstance(last_results, dict):
            last_results = {}
            AUTO_HYPEROPT_STATE["lastResults"] = last_results
        last_results[scope] = result
        persist_auto_hyperopt_state()

    @app.get("/api/v1/auto-hyperopt")
    async def get_auto_hyperopt_schedule() -> dict[str, object]:
        return auto_hyperopt_response()

    @app.post("/api/v1/auto-hyperopt")
    async def save_auto_hyperopt_schedule(
        payload: dict,
        user_role: str | None = Header(default=None, alias="X-User-Role"),
        csrf_token: str | None = Header(default=None, alias="X-CSRF-Token"),
        session_token: str | None = Header(default=None, alias="X-Session-Token"),
    ) -> dict[str, object]:
        validate_write_access(user_role, csrf_token, session_token)
        enabled = payload.get("enabled")
        if not isinstance(enabled, bool):
            raise HTTPException(status_code=400, detail="enabled must be a boolean")
        weekdays = payload.get("weekdays")
        if not isinstance(weekdays, list) or any(
            not isinstance(day, int) or isinstance(day, bool) or day not in range(7)
            for day in weekdays
        ):
            raise HTTPException(
                status_code=400, detail="weekdays must contain day numbers from 0 to 6"
            )
        weekdays = sorted(set(weekdays))
        workers = _parse_hyperopt_workers(
            payload.get(
                "workers",
                AUTO_HYPEROPT_STATE.get("workers", hyperopt_worker_limit()),
            ),
            available_workers=hyperopt_worker_limit(),
        )
        schedule_time = str(payload.get("time", ""))
        if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", schedule_time):
            raise HTTPException(status_code=400, detail="time must use the HH:MM format")
        approval_mode = payload.get("approvalMode", "automatic")
        if not isinstance(approval_mode, str) or approval_mode not in {
            "automatic",
            "manual",
        }:
            raise HTTPException(
                status_code=400,
                detail="approvalMode must be automatic or manual",
            )
        requested_pairs = payload.get("pairs")
        if not isinstance(requested_pairs, list):
            raise HTTPException(status_code=400, detail="pairs must be a list")
        selected_pairs: list[dict[str, str]] = []
        seen_scopes: set[str] = set()
        for item in requested_pairs:
            if not isinstance(item, dict):
                raise HTTPException(status_code=400, detail="Each selected pair must be an object")
            pair = normalize_pair(str(item.get("pair", "")))
            timeframe = str(item.get("timeframe", "")).upper()
            strategy_class = str(item.get("strategyClass", ""))
            revision = approved_runtime_revision(pair)
            if (
                revision is None
                or str(revision.get("timeframe", "")).upper() != timeframe
                or revision.get("strategyClass") != strategy_class
            ):
                raise HTTPException(
                    status_code=409,
                    detail=f"{pair} no longer has the selected approved strategy revision",
                )
            scope = hyperopt_scope(pair, strategy_class, timeframe)
            if scope in seen_scopes:
                raise HTTPException(status_code=400, detail="Selected pairs must be unique")
            seen_scopes.add(scope)
            selected_pairs.append(
                {"pair": pair, "timeframe": timeframe, "strategyClass": strategy_class}
            )
        if enabled and (not weekdays or not selected_pairs):
            raise HTTPException(
                status_code=400,
                detail=(
                    "Enable the schedule only after selecting at least one weekday "
                    "and approved pair"
                ),
            )
        AUTO_HYPEROPT_STATE.update(
            {
                "enabled": enabled,
                "weekdays": weekdays,
                "time": schedule_time,
                "approvalMode": approval_mode,
                "workers": workers,
                "pairs": selected_pairs,
            }
        )
        current_local_time = datetime.now().astimezone()
        last_triggered_date = AUTO_HYPEROPT_STATE.get("lastTriggeredDate")
        queue_state = AUTO_HYPEROPT_STATE.get("queue")
        queue_started_today = False
        if isinstance(queue_state, dict):
            started_at = queue_state.get("scheduledAt") or queue_state.get("startedAt")
            if isinstance(started_at, str):
                try:
                    queue_started_today = (
                        datetime.fromisoformat(started_at).astimezone().date()
                        == current_local_time.date()
                    )
                except ValueError:
                    logger.warning("Ignoring invalid automatic Hyperopt queue timestamp %s", started_at)
        if (
            last_triggered_date == current_local_time.date().isoformat()
            and not queue_started_today
        ):
            AUTO_HYPEROPT_STATE["lastTriggeredDate"] = None
        if (
            enabled
            and current_local_time.strftime("%H:%M") >= schedule_time
            and current_local_time.weekday() in weekdays
            and not queue_started_today
        ):
            AUTO_HYPEROPT_SCHEDULER["lastDecision"] = (
                "Today's start time has passed. The scheduler will start the queue now."
            )
        elif not enabled:
            AUTO_HYPEROPT_SCHEDULER["lastDecision"] = "Schedule is disabled."
        else:
            AUTO_HYPEROPT_SCHEDULER["lastDecision"] = (
                "Schedule saved. Waiting for the next selected weekday and start time."
            )
        persist_auto_hyperopt_state()
        record_audit_event(
            "hyperopt.auto_schedule_updated",
            details={
                "enabled": enabled,
                "weekdays": weekdays,
                "time": schedule_time,
                "approvalMode": approval_mode,
                "workers": workers,
                "pairs": selected_pairs,
            },
            username=user_role,
            role=user_role,
            allowed=True,
        )
        return auto_hyperopt_response()

    @app.get("/api/v1/hyperopt/data-cache")
    async def hyperopt_data_cache(pair: str, timeframe: str) -> dict:
        normalized_pair, normalized_timeframe = resolve_candle_scope(pair, timeframe)
        return get_candle_store().inventory(
            instrument=normalized_pair.replace("/", "_"),
            timeframe=normalized_timeframe,
        )

    @app.delete("/api/v1/hyperopt/data-cache")
    async def clear_hyperopt_data_cache(
        pair: str,
        timeframe: str,
        user_role: str | None = Header(default=None, alias="X-User-Role"),
        csrf_token: str | None = Header(default=None, alias="X-CSRF-Token"),
        session_token: str | None = Header(default=None, alias="X-Session-Token"),
    ) -> dict:
        validate_write_access(user_role, csrf_token, session_token)
        normalized_pair, normalized_timeframe = resolve_candle_scope(pair, timeframe)
        removed_ranges = get_candle_store().clear(
            instrument=normalized_pair.replace("/", "_"),
            timeframe=normalized_timeframe,
        )
        record_audit_event(
            "hyperopt.candle_cache_cleared",
            details={
                "pair": normalized_pair,
                "timeframe": normalized_timeframe,
                "removedRanges": removed_ranges,
            },
            role=user_role,
            allowed=True,
        )
        return {
            "pair": normalized_pair,
            "timeframe": normalized_timeframe,
            "removedRanges": removed_ranges,
        }

    @app.post("/api/v1/hyperopt/data-download")
    async def download_hyperopt_data(
        payload: dict,
        user_role: str | None = Header(default=None, alias="X-User-Role"),
        csrf_token: str | None = Header(default=None, alias="X-CSRF-Token"),
        session_token: str | None = Header(default=None, alias="X-Session-Token"),
    ) -> dict:
        validate_write_access(user_role, csrf_token, session_token)
        pair, normalized_timeframe = resolve_candle_scope(
            str(payload.get("pair", "")),
            str(payload.get("timeframe", "")),
        )
        try:
            start_date = date.fromisoformat(str(payload.get("startDate", "")))
            end_date = date.fromisoformat(str(payload.get("endDate", "")))
        except ValueError as exc:
            raise HTTPException(
                status_code=400,
                detail="startDate and endDate must be valid YYYY-MM-DD dates",
            ) from exc
        if start_date > end_date:
            raise HTTPException(status_code=400, detail="startDate must not be after endDate")
        start = datetime.combine(start_date, datetime.min.time(), tzinfo=UTC)
        requested_end = datetime.combine(
            end_date + timedelta(days=1), datetime.min.time(), tzinfo=UTC
        )
        end = min(requested_end, datetime.now(UTC) - timedelta(minutes=1))
        if start >= end:
            raise HTTPException(
                status_code=400,
                detail="The selected range contains no completed candles before the current UTC time",
            )
        settings = OandaSettings.from_environment()
        candle_store = get_candle_store()
        try:
            async with OandaClient(
                settings.token,
                settings.account_id,
                environment=settings.environment,
            ) as client:
                frame = await OandaMarketDataProvider(client, settings).fetch_historical(
                    pair,
                    normalized_timeframe,
                    start=start.isoformat().replace("+00:00", "Z"),
                    end=end.isoformat().replace("+00:00", "Z"),
                    store=candle_store,
                )
        except Exception as exc:
            logger.exception("Unable to download requested historical candle range")
            raise HTTPException(
                status_code=502,
                detail=f"Historical candle download failed: {exc}",
            ) from exc
        inventory = candle_store.inventory(
            instrument=pair.replace("/", "_"),
            timeframe=normalized_timeframe,
        )
        record_audit_event(
            "hyperopt.candles_downloaded",
            details={
                "pair": pair,
                "timeframe": normalized_timeframe,
                "startDate": start_date.isoformat(),
                "endDate": end_date.isoformat(),
                "effectiveEnd": end.isoformat(),
                "candles": len(frame),
            },
            role=user_role,
            allowed=True,
        )
        return {
            "pair": pair,
            "timeframe": normalized_timeframe,
            "startDate": start_date.isoformat(),
            "endDate": end_date.isoformat(),
            "effectiveEnd": end.isoformat(),
            "candles": len(frame),
            "from": frame["date"].min().isoformat() if not frame.empty else None,
            "to": frame["date"].max().isoformat() if not frame.empty else None,
            "cache": inventory,
        }

    @app.post("/api/v1/hyperopt/start")
    async def start_hyperopt(
        payload: dict,
        user_role: str | None = Header(default=None, alias="X-User-Role"),
        csrf_token: str | None = Header(default=None, alias="X-CSRF-Token"),
        session_token: str | None = Header(default=None, alias="X-Session-Token"),
    ) -> dict:
        validate_write_access(user_role, csrf_token, session_token)
        if (
            automatic_hyperopt_is_running()
            and not AUTO_HYPEROPT_CONTEXT.get()
            and not MANUAL_HYPEROPT_CONTEXT.get()
        ):
            raise HTTPException(
                status_code=409,
                detail="Automatic Hyperopt is running; manual Hyperopt is temporarily disabled",
            )
        pair = normalize_pair(str(payload.get("pair", "EUR/USD")))
        timeframe = str(payload.get("timeframe") or "M15").upper()
        strategy_class = str(
            payload.get("strategyClass")
            or strategy_config_for_pair(pair).get("strategyClass")
            or "ForexMasterStrategy"
        )
        scope_key = hyperopt_scope(pair, strategy_class, timeframe)
        active_job = HYPEROPT_JOBS.get(scope_key)
        if active_job is not None and active_job.get("status") == "running":
            raise HTTPException(
                status_code=409, detail="Hyperopt is already running for this scope"
            )
        if payload.get("resetPrevious", True):
            reset_pair_research_state(pair, strategy_class, timeframe)
        history_mode = str(payload.get("historyMode", "candles")).lower()
        date_range_mode = history_mode == "date_range"
        rolling_days_mode = AUTO_HYPEROPT_CONTEXT.get() and history_mode == "days"
        historical_range_mode = date_range_mode or rolling_days_mode
        start: datetime | None = None
        end: datetime | None = None
        if date_range_mode:
            start, end = resolve_date_range_request(payload)
            steps = 0
            history_value = 0
        else:
            history_mode, steps = resolve_history_request(
                payload, timeframe, max_candles=None
            )
            history_value = int(payload.get("historyValue", steps))
            if rolling_days_mode:
                end = datetime.now(UTC) - timedelta(minutes=1)
                start = end - timedelta(days=history_value)
        if not date_range_mode and steps < 40:
            raise HTTPException(status_code=400, detail="Hyperopt requires at least 40 candles")
        attempts = max(1, min(int(payload.get("attempts", 24)), 900))
        workers = _parse_hyperopt_workers(
            payload.get("workers", hyperopt_max_workers())
        )
        hyperopt_loss = str(payload.get("hyperoptLoss", DEFAULT_HYPEROPT_LOSS))
        if hyperopt_loss not in HYPEROPT_LOSS_FUNCTIONS:
            raise HTTPException(
                status_code=400, detail=f"Unsupported hyperopt loss: {hyperopt_loss}"
            )
        position_size_mode = str(payload.get("positionSizeMode", "risk"))
        if position_size_mode not in {"risk", "units", "account_amount"}:
            raise HTTPException(
                status_code=400, detail="Unsupported position size mode"
            )
        trailing_stop_loss = payload.get("trailingStopLoss", False)
        if not isinstance(trailing_stop_loss, bool):
            raise HTTPException(
                status_code=400, detail="trailingStopLoss must be a boolean"
            )
        optimize_roi = payload.get("optimizeRoi", True)
        analyze_per_epoch = payload.get("analyzePerEpoch", False)
        if (
            not isinstance(optimize_roi, bool)
            or not isinstance(analyze_per_epoch, bool)
        ):
            raise HTTPException(
                status_code=400,
                detail="optimizeRoi and analyzePerEpoch must be booleans",
            )
        try:
            mtf_filter = normalize_mtf_filter(payload.get("mtfFilter"), timeframe)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        try:
            position_size = Decimal(str(payload.get("positionSize", "1000")))
            stop_distance_mode = str(payload.get("stopDistanceMode", "static")).lower()
            stop_loss_mode = str(payload.get("stopLossMode", "pips"))
            stop_loss_value = Decimal(str(payload.get("stopLossValue", "0.5")))
            requested_spread = (
                Decimal(str(payload["spread"])) if payload.get("spread") is not None else None
            )
            slippage = Decimal(str(payload.get("slippage", "0")))
            financing_rate_per_day = Decimal(
                str(payload.get("financingRatePerDayPercent", "0"))
            ) / Decimal("100")
            commission_rate = Decimal(str(payload.get("commissionRatePercent", "0"))) / Decimal(
                "100"
            )
        except (ArithmeticError, TypeError, ValueError) as exc:
            raise HTTPException(
                status_code=400,
                detail="Hyperopt cost, position size, and stop-loss settings must be valid numbers",
            ) from exc
        cost_values = (slippage, financing_rate_per_day, commission_rate)
        if stop_loss_mode not in {"pips", "percent", "money"}:
            raise HTTPException(status_code=400, detail="Unsupported Hyperopt stop-loss mode")
        if stop_distance_mode not in {"static", "automatic"}:
            raise HTTPException(status_code=400, detail="Unsupported Hyperopt stop-distance mode")
        invalid_spread = requested_spread is not None and (
            not requested_spread.is_finite() or requested_spread < 0
        )
        invalid_rate = any(not value.is_finite() or value < 0 for value in cost_values)
        if not stop_loss_value.is_finite() or stop_loss_value <= 0:
            raise HTTPException(
                status_code=400,
                detail="Hyperopt stop loss must be finite and positive",
            )
        if (
            invalid_spread
            or invalid_rate
            or not position_size.is_finite()
            or position_size <= 0
        ):
            raise HTTPException(
                status_code=400,
                detail="Hyperopt costs must be finite and non-negative; position size must be finite and positive",
            )
        try:
            strategy = load_strategy(strategy_class, freqtrade_timeframe(timeframe), pair)
            informative_timeframes = strategy_required_informative_timeframes(strategy, pair)
            oanda_granularity(freqtrade_timeframe(timeframe))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        from freqtrade.strategy.parameters import BaseParameter

        parameters = [
            parameter
            for strategy_type in reversed(type(strategy).__mro__)
            for parameter in vars(strategy_type).values()
            if isinstance(parameter, BaseParameter) and parameter.optimize
        ]
        if (
            not parameters
            and not optimize_roi
            and stop_distance_mode != "automatic"
        ):
            raise HTTPException(
                status_code=400,
                detail=f"{strategy_class} has no optimizable parameters, ROI, or stop distance",
            )
        settings = OandaSettings.from_environment()
        # This endpoint only reads market data and simulates candidates; it never submits orders.
        if settings.execution_mode not in VALID_EXECUTION_MODES:
            raise HTTPException(status_code=400, detail="Hyperopt requires a safe execution mode")
        instrument_name = pair.replace("/", "_")
        candle_store = get_candle_store()
        try:
            async with OandaClient(
                settings.token,
                settings.account_id,
                environment=settings.environment,
            ) as client:
                provider = OandaMarketDataProvider(client, settings)
                account = await client.get_account_summary()
                metadata = await client.get_instruments((instrument_name,))
                instrument = next(
                    (item for item in metadata if item.name == instrument_name),
                    None,
                )
                if instrument is None:
                    raise HTTPException(status_code=400, detail=f"Unknown OANDA instrument: {pair}")
                if historical_range_mode:
                    if start is None or end is None:
                        raise RuntimeError("Hyperopt historical range was not initialized")
                    candles = await provider.fetch_historical(
                        pair,
                        freqtrade_timeframe(timeframe),
                        start=start.isoformat().replace("+00:00", "Z"),
                        end=end.isoformat().replace("+00:00", "Z"),
                        store=candle_store,
                        refresh=AUTO_HYPEROPT_CONTEXT.get(),
                    )
                else:
                    candles = await provider.fetch_latest(
                        pair,
                        freqtrade_timeframe(timeframe),
                        count=steps,
                        store=candle_store,
                        refresh=AUTO_HYPEROPT_CONTEXT.get(),
                    )
                if candles.empty:
                    raise HTTPException(
                        status_code=400, detail=f"No historical candles returned for {pair}"
                    )
                if historical_range_mode:
                    if len(candles) < 40:
                        raise HTTPException(
                            status_code=400,
                            detail=(
                                "Date range Hyperopt requires at least 40 completed candles"
                                if date_range_mode
                                else "Hyperopt requires at least 40 completed candles"
                            ),
                        )
                    steps = len(candles)
                    if date_range_mode:
                        history_value = steps
                market_spread: Decimal | None = None
                try:
                    market_prices = await client.get_prices((instrument_name,))
                except OandaAPIError:
                    if requested_spread is None:
                        raise
                    logger.warning(
                        "Using the saved Hyperopt spread for %s because the broker quote is unavailable",
                        pair,
                    )
                else:
                    if market_prices:
                        market_spread = market_prices[0].spread
                if AUTO_HYPEROPT_CONTEXT.get():
                    spread = market_spread if market_spread is not None else requested_spread
                else:
                    spread = requested_spread if requested_spread is not None else market_spread
                if spread is None:
                    raise HTTPException(
                        status_code=502,
                        detail=f"No broker spread is available for {pair} and no saved spread exists",
                    )
                account_currency = str(account.currency).upper()
                quote_to_account_value, conversion_error = await currency_conversion_rate(
                    client, instrument.quote_currency, account_currency
                )
                if quote_to_account_value is None:
                    raise HTTPException(
                        status_code=400,
                        detail=f"Cannot size Hyperopt trades in {account_currency}: {conversion_error}",
                    )
                quote_to_account_rate = Decimal(quote_to_account_value)
                informative_candles: dict[str, pd.DataFrame] = {}
                for informative_timeframe in informative_timeframes:
                    informative_count = min(
                        5000,
                        strategy_informative_candle_count(
                            strategy,
                            informative_timeframe,
                            len(candles),
                        ),
                    )
                    informative_frame = await provider.fetch_latest(
                        pair,
                        informative_timeframe,
                        count=informative_count,
                        store=candle_store,
                        refresh=AUTO_HYPEROPT_CONTEXT.get(),
                    )
                    if informative_frame.empty:
                        raise HTTPException(
                            status_code=400,
                            detail=f"No informative candles returned for {informative_timeframe}",
                        )
                    informative_candles[informative_timeframe] = informative_frame
        except HTTPException:
            raise
        except Exception as exc:  # pragma: no cover - API boundary
            raise HTTPException(
                status_code=502, detail=f"Hyperopt data request failed: {exc}"
            ) from exc

        data_hash = candle_frame_hash(
            {
                instrument_name: candles,
                **{
                    f"{instrument_name}:{key}": value
                    for key, value in informative_candles.items()
                },
            }
        )
        schema_hash = strategy_schema_hash(strategy_class, timeframe)
        run_settings: dict[str, object] = {
            "historyMode": history_mode,
            "historyValue": history_value,
            "steps": steps,
            "attempts": attempts,
            "workers": workers,
            "stopDistanceMode": stop_distance_mode,
            "stopLossMode": stop_loss_mode,
            "stopLossValue": str(stop_loss_value),
            "trailingStopLoss": trailing_stop_loss,
            "optimizeRoi": optimize_roi,
            "analyzePerEpoch": analyze_per_epoch,
            "mtfFilter": dict(mtf_filter),
            "spread": str(spread),
            "slippage": str(slippage),
            "financingRatePerDayPercent": str(
                (financing_rate_per_day * Decimal("100")).normalize()
            ),
            "commissionRatePercent": str((commission_rate * Decimal("100")).normalize()),
            "positionSizeMode": position_size_mode,
            "positionSize": str(position_size),
        }
        if date_range_mode:
            run_settings["startDate"] = str(payload.get("startDate", ""))
            run_settings["endDate"] = str(payload.get("endDate", ""))
        job: dict[str, object] = {
            "pair": pair,
            "timeframe": timeframe,
            "strategyClass": strategy_class,
            "scopeKey": scope_key,
            "runId": str(uuid.uuid4()),
            "status": "running",
            "automatic": AUTO_HYPEROPT_CONTEXT.get(),
            "attemptsCompleted": 0,
            "attemptsTotal": attempts,
            "workers": workers,
            "stopDistanceMode": stop_distance_mode,
            "optimizeRoi": optimize_roi,
            "analyzePerEpoch": analyze_per_epoch,
            "mtfFilter": dict(mtf_filter),
            "runSettings": run_settings,
            "startedAt": datetime.now(timezone.utc).isoformat(),
            "stopEvent": threading.Event(),
        }
        HYPEROPT_JOBS[scope_key] = job
        asyncio.get_running_loop().run_in_executor(
            None,
            partial(
                _run_strategy_hyperopt_job,
                job,
                pair=pair,
                instrument_name=instrument_name,
                timeframe=timeframe,
                strategy_class=strategy_class,
                informative_candles=informative_candles,
                history_mode=history_mode,
                history_value=history_value,
                attempts=attempts,
                hyperopt_loss=hyperopt_loss,
                slippage=slippage,
                financing_rate_per_day=financing_rate_per_day,
                commission_rate=commission_rate,
                stop_loss_mode=stop_loss_mode,
                stop_loss_value=stop_loss_value,
                optimize_stop_distance=stop_distance_mode == "automatic",
                optimize_roi=optimize_roi,
                analyze_per_epoch=analyze_per_epoch,
                trailing_stop_loss=trailing_stop_loss,
                mtf_filter=mtf_filter,
                position_size_mode=position_size_mode,
                position_size=position_size,
                account_currency=account_currency,
                quote_to_account_rate=quote_to_account_rate,
                candles=candles,
                instrument=instrument,
                spread=spread,
                starting_balance=Decimal(str(account.balance)),
                risk_fraction=Decimal(str(settings.risk_fraction)),
                workers=workers,
                data_hash=data_hash,
                schema_hash=schema_hash,
            ),
        )
        return {
            "pair": pair,
            "timeframe": timeframe,
            "strategyClass": strategy_class,
            "status": "running",
            "attemptsTotal": attempts,
            "workers": workers,
        }

    async def run_manual_hyperopt_workflow() -> None:
        workflow_mode = str(MANUAL_HYPEROPT_WORKFLOW_STATE.get("mode") or "")
        payload = MANUAL_HYPEROPT_WORKFLOW_STATE.get("payload")
        payload = dict(payload) if isinstance(payload, dict) else {}
        pairs = [
            dict(item) for item in MANUAL_HYPEROPT_WORKFLOW_STATE.get("pairs", [])
            if isinstance(item, dict)
        ]
        objectives = [
            str(item) for item in MANUAL_HYPEROPT_WORKFLOW_STATE.get("objectives", [])
            if str(item)
        ]
        any_failed = False

        if workflow_mode == "objective":
            pairs = [{
                "pair": payload.get("pair"),
                "timeframe": payload.get("timeframe"),
                "strategyClass": payload.get("strategyClass"),
            }]
            work_items = [
                (0, pairs[0], objective, index + 1)
                for index, objective in enumerate(objectives)
            ]
        else:
            work_items = [
                (index, pair, payload.get("hyperoptLoss", DEFAULT_HYPEROPT_LOSS), index + 1)
                for index, pair in enumerate(pairs)
            ]

        MANUAL_HYPEROPT_WORKFLOW_STATE.update({
            "status": "running",
            "startedAt": MANUAL_HYPEROPT_WORKFLOW_STATE.get("startedAt")
                or datetime.now(UTC).isoformat(),
            "position": 0,
            "total": len(work_items),
        })
        persist_auto_hyperopt_state()

        for index, selected, objective, position in work_items:
            if MANUAL_HYPEROPT_WORKFLOW_STATE.get("cancelRequested") is True:
                break
            pair = normalize_pair(str(selected.get("pair", "EUR/USD")))
            timeframe = str(selected.get("timeframe", "M15")).upper()
            strategy_class = str(
                selected.get("strategyClass")
                or strategy_config_for_pair(pair).get("strategyClass")
                or "ForexMasterStrategy"
            )
            scope = hyperopt_scope(pair, strategy_class, timeframe)
            MANUAL_HYPEROPT_WORKFLOW_STATE.update({
                "position": position,
                "currentPair": pair,
                "currentObjective": objective,
                "phase": "downloading historical data",
                "launchStatus": "preparing",
            })
            persist_auto_hyperopt_state()

            service_token = create_session_token()
            csrf_token = create_session_token()
            ACTIVE_SESSIONS[service_token] = {
                "username": "manual-hyperopt-workflow",
                "role": "operator",
                "csrfToken": csrf_token,
                "expiresAt": str(datetime.now(UTC).timestamp() + 3600),
            }
            try:
                await download_hyperopt_data(
                    {
                        "pair": pair,
                        "timeframe": timeframe,
                        "startDate": payload["startDate"],
                        "endDate": payload["endDate"],
                    },
                    user_role="operator",
                    csrf_token=csrf_token,
                    session_token=service_token,
                )
            except Exception as exc:
                launch_error = str(exc.detail) if isinstance(exc, HTTPException) else str(exc)
                result = {
                    "pair": pair,
                    "objective": objective,
                    "status": "failed",
                    "error": launch_error,
                    "completedAt": datetime.now(UTC).isoformat(),
                }
                results = list(MANUAL_HYPEROPT_WORKFLOW_STATE.get("results", []))
                results.append(result)
                MANUAL_HYPEROPT_WORKFLOW_STATE.update({
                    "results": results,
                    "launchStatus": "failed",
                    "launchError": launch_error,
                })
                any_failed = True
                persist_auto_hyperopt_state()
                ACTIVE_SESSIONS.pop(service_token, None)
                continue
            finally:
                ACTIVE_SESSIONS.pop(service_token, None)

            job_payload = dict(payload)
            job_payload.update({
                "pair": pair,
                "timeframe": timeframe,
                "strategyClass": strategy_class,
                "hyperoptLoss": objective,
                "historyMode": "date_range",
                "historyValue": 0,
                "steps": 0,
                "resetPrevious": position == 1,
            })
            pair_spreads = payload.get("pairSpreads")
            if workflow_mode == "pairs" and isinstance(pair_spreads, dict):
                pair_spread = pair_spreads.get(pair)
                if pair_spread is None:
                    pair_spread = pair_spreads.get(pair.replace("/", "_"))
                try:
                    normalized_spread = float(pair_spread) if pair_spread is not None else None
                except (TypeError, ValueError):
                    normalized_spread = None
                if normalized_spread is not None and normalized_spread >= 0:
                    job_payload["spread"] = str(normalized_spread)
            MANUAL_HYPEROPT_WORKFLOW_STATE.update({
                "phase": "running hyperopt",
                "launchStatus": "submitting",
            })
            persist_auto_hyperopt_state()

            service_token = create_session_token()
            csrf_token = create_session_token()
            ACTIVE_SESSIONS[service_token] = {
                "username": "manual-hyperopt-workflow",
                "role": "operator",
                "csrfToken": csrf_token,
                "expiresAt": str(datetime.now(UTC).timestamp() + 3600),
            }
            manual_context_token = MANUAL_HYPEROPT_CONTEXT.set(True)
            try:
                start_response = await start_hyperopt(
                    job_payload,
                    user_role="operator",
                    csrf_token=csrf_token,
                    session_token=service_token,
                )
                if start_response.get("status") != "running":
                    raise RuntimeError("Hyperopt did not start")
            except Exception as exc:
                launch_error = str(exc.detail) if isinstance(exc, HTTPException) else str(exc)
                result = {
                    "pair": pair,
                    "objective": objective,
                    "status": "failed",
                    "error": launch_error,
                    "completedAt": datetime.now(UTC).isoformat(),
                }
                results = list(MANUAL_HYPEROPT_WORKFLOW_STATE.get("results", []))
                results.append(result)
                MANUAL_HYPEROPT_WORKFLOW_STATE.update({
                    "results": results,
                    "launchStatus": "failed",
                    "launchError": launch_error,
                })
                any_failed = True
                persist_auto_hyperopt_state()
                ACTIVE_SESSIONS.pop(service_token, None)
                continue
            finally:
                MANUAL_HYPEROPT_CONTEXT.reset(manual_context_token)
                ACTIVE_SESSIONS.pop(service_token, None)

            while True:
                job = HYPEROPT_JOBS.get(scope, {})
                if job.get("status") != "running":
                    break
                await asyncio.sleep(1)
            job = HYPEROPT_JOBS.get(scope, {})
            status = str(job.get("status", "failed"))
            report = job.get("report")
            validation = report.get("validation") if isinstance(report, dict) else {}
            validation = validation if isinstance(validation, dict) else {}
            result = {
                "pair": pair,
                "objective": objective,
                "status": status,
                "error": job.get("error") if status != "completed" else None,
                "netPl": validation.get("netPl"),
                "completedAt": job.get("completedAt") or datetime.now(UTC).isoformat(),
            }
            results = list(MANUAL_HYPEROPT_WORKFLOW_STATE.get("results", []))
            results.append(result)
            MANUAL_HYPEROPT_WORKFLOW_STATE.update({
                "results": results,
                "launchStatus": "started" if status == "completed" else "failed",
                "launchError": result["error"],
            })
            if status != "completed":
                any_failed = True
            persist_auto_hyperopt_state()

        cancelled = MANUAL_HYPEROPT_WORKFLOW_STATE.get("cancelRequested") is True
        final_status = "stopped" if cancelled else ("failed" if any_failed else "completed")
        MANUAL_HYPEROPT_WORKFLOW_STATE.update({
            "status": final_status,
            "completedAt": datetime.now(UTC).isoformat(),
            "phase": "complete" if not cancelled else "stopped",
            "message": (
                "Workflow stopped by request."
                if cancelled
                else (
                    "One or more items failed; the remaining items were attempted."
                    if any_failed
                    else "All workflow items completed successfully."
                )
            ),
        })
        persist_auto_hyperopt_state()

    @app.get("/api/v1/hyperopt/manual-workflow")
    async def get_manual_hyperopt_workflow() -> dict:
        return dict(MANUAL_HYPEROPT_WORKFLOW_STATE)

    @app.post("/api/v1/hyperopt/manual-workflow/start")
    async def start_manual_hyperopt_workflow(
        payload: dict,
        user_role: str | None = Header(default=None, alias="X-User-Role"),
        csrf_token: str | None = Header(default=None, alias="X-CSRF-Token"),
        session_token: str | None = Header(default=None, alias="X-Session-Token"),
    ) -> dict:
        validate_write_access(user_role, csrf_token, session_token)
        mode = str(payload.get("mode") or "")
        if mode not in {"objective", "pairs"}:
            raise HTTPException(status_code=400, detail="mode must be objective or pairs")
        if (
            MANUAL_HYPEROPT_WORKFLOW_STATE.get("status") in {"queued", "running"}
            or automatic_hyperopt_is_running()
            or research_job_is_active()
        ):
            raise HTTPException(status_code=409, detail="Another Hyperopt workflow is already running")
        try:
            date.fromisoformat(str(payload.get("startDate", "")))
            date.fromisoformat(str(payload.get("endDate", "")))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="A valid historical date range is required") from exc
        if payload["startDate"] > payload["endDate"]:
            raise HTTPException(status_code=400, detail="startDate must not be after endDate")

        pairs_payload: list[dict[str, str]] = []
        if mode == "pairs":
            raw_pairs = payload.get("pairs")
            if not isinstance(raw_pairs, list) or not raw_pairs:
                raise HTTPException(status_code=400, detail="At least one pair is required")
            seen: set[str] = set()
            for item in raw_pairs:
                if not isinstance(item, dict):
                    continue
                pair = normalize_pair(str(item.get("pair", "")))
                timeframe = str(item.get("timeframe") or payload.get("timeframe") or "M15").upper()
                strategy_class = str(
                    item.get("strategyClass")
                    or payload.get("strategyClass")
                    or strategy_config_for_pair(pair).get("strategyClass")
                    or "ForexMasterStrategy"
                )
                scope = hyperopt_scope(pair, strategy_class, timeframe)
                if scope not in seen:
                    seen.add(scope)
                    pairs_payload.append({
                        "pair": pair,
                        "timeframe": timeframe,
                        "strategyClass": strategy_class,
                    })
        objectives: list[str] = []
        if mode == "objective":
            objectives = [str(item) for item in payload.get("objectives", []) if str(item)]
            if not objectives:
                raise HTTPException(status_code=400, detail="At least one objective is required")

        MANUAL_HYPEROPT_WORKFLOW_STATE.clear()
        MANUAL_HYPEROPT_WORKFLOW_STATE.update({
            "status": "queued",
            "mode": mode,
            "pairs": pairs_payload,
            "objectives": objectives,
            "payload": dict(payload),
            "results": [],
            "position": 0,
            "total": len(objectives) if mode == "objective" else len(pairs_payload),
            "cancelRequested": False,
            "startedAt": datetime.now(UTC).isoformat(),
        })
        persist_auto_hyperopt_state()
        asyncio.create_task(run_manual_hyperopt_workflow())
        return dict(MANUAL_HYPEROPT_WORKFLOW_STATE)

    @app.post("/api/v1/hyperopt/manual-workflow/stop")
    async def stop_manual_hyperopt_workflow(
        user_role: str | None = Header(default=None, alias="X-User-Role"),
        csrf_token: str | None = Header(default=None, alias="X-CSRF-Token"),
        session_token: str | None = Header(default=None, alias="X-Session-Token"),
    ) -> dict:
        validate_write_access(user_role, csrf_token, session_token)
        current_pair = str(MANUAL_HYPEROPT_WORKFLOW_STATE.get("currentPair") or "")
        payload = MANUAL_HYPEROPT_WORKFLOW_STATE.get("payload")
        payload = dict(payload) if isinstance(payload, dict) else {}
        if current_pair:
            pair_payload = next(
                (item for item in MANUAL_HYPEROPT_WORKFLOW_STATE.get("pairs", [])
                 if isinstance(item, dict)
                 and normalize_pair(str(item.get("pair", ""))) == current_pair),
                None,
            )
            if not pair_payload:
                pair_payload = {
                    "pair": current_pair,
                    "timeframe": payload.get("timeframe", "M15"),
                    "strategyClass": payload.get("strategyClass", "ForexMasterStrategy"),
                }
            scope = hyperopt_scope(
                current_pair,
                str(pair_payload.get("strategyClass") or payload.get("strategyClass") or "ForexMasterStrategy"),
                str(pair_payload.get("timeframe") or payload.get("timeframe") or "M15"),
            )
            job = HYPEROPT_JOBS.get(scope)
            if job and job.get("status") == "running":
                await stop_hyperopt({
                    "pair": current_pair,
                    "strategyClass": str(pair_payload.get("strategyClass") or payload.get("strategyClass") or "ForexMasterStrategy"),
                    "timeframe": str(pair_payload.get("timeframe") or payload.get("timeframe") or "M15"),
                })
        MANUAL_HYPEROPT_WORKFLOW_STATE["cancelRequested"] = True
        MANUAL_HYPEROPT_WORKFLOW_STATE["status"] = "stopped"
        persist_auto_hyperopt_state()
        return dict(MANUAL_HYPEROPT_WORKFLOW_STATE)

    @app.get("/api/v1/hyperopt/loss-functions")
    async def hyperopt_loss_functions() -> dict:
        return {"default": DEFAULT_HYPEROPT_LOSS, "options": list(HYPEROPT_LOSS_FUNCTIONS)}

    @app.get("/api/v1/hyperopt/status")
    async def hyperopt_status(
        pair: str = "EUR/USD",
        strategy_class: str = "ForexMasterStrategy",
        timeframe: str = "M15",
    ) -> dict:
        normalized_pair = normalize_pair(pair)
        scope_key = hyperopt_scope(normalized_pair, strategy_class, timeframe)
        job = HYPEROPT_JOBS.get(scope_key)
        if job is None:
            report_entry = HYPEROPT_REPORTS.get(scope_key)
            return {
                "pair": normalized_pair,
                "strategyClass": strategy_class,
                "timeframe": timeframe.upper(),
                "status": "idle",
                "attemptsCompleted": 0,
                "attemptsTotal": 0,
                "availableWorkers": hyperopt_max_workers(),
                "hasLastReport": report_entry is not None,
            }
        return {
            "pair": normalized_pair,
            "strategyClass": strategy_class,
            "timeframe": timeframe.upper(),
            "status": job["status"],
            "attemptsCompleted": job.get("attemptsCompleted", 0),
            "attemptsTotal": job.get("attemptsTotal", 0),
            "workers": job.get("workers", 1),
            "availableWorkers": hyperopt_max_workers(),
            "startedAt": job.get("startedAt"),
            "error": job.get("error"),
            "report": job.get("report") if job.get("status") in {"completed", "stopped"} else None,
        }

    @app.post("/api/v1/hyperopt/stop")
    async def stop_hyperopt(
        payload: dict,
        user_role: str | None = Header(default=None, alias="X-User-Role"),
        csrf_token: str | None = Header(default=None, alias="X-CSRF-Token"),
        session_token: str | None = Header(default=None, alias="X-Session-Token"),
    ) -> dict:
        validate_write_access(user_role, csrf_token, session_token)
        pair = normalize_pair(str(payload.get("pair", "EUR/USD")))
        strategy_class = str(payload.get("strategyClass", "ForexMasterStrategy"))
        timeframe = str(payload.get("timeframe", "M15")).upper()
        job = HYPEROPT_JOBS.get(hyperopt_scope(pair, strategy_class, timeframe))
        if job is None or job.get("status") != "running":
            raise HTTPException(
                status_code=400, detail="No running Hyperopt job exists for this scope"
            )
        stop_job = getattr(job.get("stopEvent"), "set", None)
        if not callable(stop_job):
            raise HTTPException(status_code=500, detail="Hyperopt stop control is unavailable")
        stop_job()
        return {"pair": pair, "status": "stopping"}

    @app.get("/api/v1/hyperopt/report")
    async def hyperopt_report(
        pair: str = "EUR/USD",
        strategy_class: str = "ForexMasterStrategy",
        timeframe: str = "M15",
    ) -> dict:
        normalized_pair = normalize_pair(pair)
        scope_key = hyperopt_scope(normalized_pair, strategy_class, timeframe)
        entry = HYPEROPT_REPORTS.get(scope_key)
        if entry is None:
            return {"pair": normalized_pair, "available": False}
        return {
            "pair": normalized_pair,
            "available": True,
            "completedAt": entry["completedAt"],
            "ageDays": report_age_days(str(entry["completedAt"])),
            "report": entry["report"],
        }

    @app.get("/api/v1/hyperopt/saved-pairs")
    async def hyperopt_saved_pairs() -> dict:
        with AUTO_HYPEROPT_DB_LOCK:
            rows = revision_db.execute(
                "SELECT scope FROM strategy_hyperopt_history "
                "UNION SELECT scope FROM strategy_hyperopt_reports"
            ).fetchall()
        scopes = []
        for (scope,) in rows:
            parts = str(scope or "").split("|")
            if len(parts) == 3:
                scopes.append({"pair": parts[0], "strategyClass": parts[1], "timeframe": parts[2]})
        scopes.sort(key=lambda item: (item["pair"], item["strategyClass"], item["timeframe"]))
        return {"pairs": sorted({item["pair"] for item in scopes}), "scopes": scopes}

    @app.get("/api/v1/hyperopt/reports")
    async def hyperopt_reports(
        pair: str = "EUR/USD",
        strategy_class: str = "ForexMasterStrategy",
        timeframe: str = "M15",
    ) -> dict:
        normalized_pair = normalize_pair(pair)
        scope_key = hyperopt_scope(normalized_pair, strategy_class, timeframe)
        with AUTO_HYPEROPT_DB_LOCK:
            rows = revision_db.execute(
                "SELECT completed_at, report_json FROM strategy_hyperopt_history WHERE scope = ? ORDER BY completed_at DESC, data_revision DESC",
                (scope_key,),
            ).fetchall()
        return {
            "pair": normalized_pair,
            "reports": [
                {"completedAt": completed_at, "report": json.loads(report_json)}
                for completed_at, report_json in rows
            ],
        }

    @app.delete("/api/v1/hyperopt/reports")
    async def delete_hyperopt_report(
        pair: str = "EUR/USD",
        strategy_class: str = "ForexMasterStrategy",
        timeframe: str = "M15",
        data_revision: str = "",
        user_role: str | None = Header(default=None, alias="X-User-Role"),
        csrf_token: str | None = Header(default=None, alias="X-CSRF-Token"),
        session_token: str | None = Header(default=None, alias="X-Session-Token"),
    ) -> dict:
        validate_write_access(user_role, csrf_token, session_token)
        if not data_revision:
            raise HTTPException(status_code=400, detail="Hyperopt data revision is required")
        normalized_pair = normalize_pair(pair)
        scope_key = hyperopt_scope(normalized_pair, strategy_class, timeframe)
        with AUTO_HYPEROPT_DB_LOCK:
            report_row = revision_db.execute(
                "SELECT 1 FROM strategy_hyperopt_history "
                "WHERE scope = ? AND data_revision = ?",
                (scope_key, data_revision),
            ).fetchone()
            if report_row is None:
                raise HTTPException(status_code=404, detail="Hyperopt result was not found")
            revision_db.execute(
                "DELETE FROM strategy_hyperopt_history WHERE scope = ? AND data_revision = ?",
                (scope_key, data_revision),
            )
            current_row = revision_db.execute(
                "SELECT completed_at, report_json FROM strategy_hyperopt_reports WHERE scope = ?",
                (scope_key,),
            ).fetchone()
            current_report_is_deleted = False
            promoted_entry: dict[str, object] | None = None
            if current_row:
                current_report = json.loads(current_row[1])
                current_revision = str(current_report.get("dataRevision") or current_row[0])
                if current_revision == data_revision:
                    current_report_is_deleted = True
                    # Keep the newest remaining result as the scope's current report.
                    remaining = revision_db.execute(
                        "SELECT completed_at, report_json FROM strategy_hyperopt_history "
                        "WHERE scope = ? ORDER BY completed_at DESC, data_revision DESC LIMIT 1",
                        (scope_key,),
                    ).fetchone()
                    if remaining:
                        revision_db.execute(
                            "INSERT OR REPLACE INTO strategy_hyperopt_reports(scope, completed_at, report_json) VALUES (?, ?, ?)",
                            (scope_key, remaining[0], remaining[1]),
                        )
                        promoted_entry = {
                            "completedAt": remaining[0],
                            "report": json.loads(remaining[1]),
                        }
                    else:
                        revision_db.execute(
                            "DELETE FROM strategy_hyperopt_reports WHERE scope = ?",
                            (scope_key,),
                        )
            revision_db.commit()

        if current_report_is_deleted:
            if promoted_entry is not None:
                HYPEROPT_REPORTS[scope_key] = promoted_entry
            else:
                HYPEROPT_REPORTS.pop(scope_key, None)
            PENDING_HYPEROPT_RESULTS.pop(scope_key, None)

        # Deleting the approved result must halt the pair until a new strategy is approved.
        setup_path = Path(os.environ.get("OANDA_CONFIG_PATH", "user_data/config.json"))
        setup_config = load_forex_config(setup_path)
        approved_revisions = dict(setup_config.get("pair_approved_revisions") or {})
        pair_key = normalized_pair.replace("/", "_")
        approved = approved_revisions.get(pair_key)
        approval_revoked = False
        if isinstance(approved, dict):
            approved_hyperopt = approved.get("hyperopt")
            approved_hyperopt = approved_hyperopt if isinstance(approved_hyperopt, dict) else {}
            approved_revision_ids = {
                str(approved.get("configRevision", "")),
                str(approved_hyperopt.get("dataRevision", "")),
            }
            try:
                same_timeframe = freqtrade_timeframe(
                    str(approved.get("timeframe", ""))
                ) == freqtrade_timeframe(timeframe)
            except ValueError:
                same_timeframe = False
            if (
                approved.get("strategyClass") == strategy_class
                and same_timeframe
                and data_revision in approved_revision_ids
            ):
                approved_revisions.pop(pair_key, None)
                pair_strategies = dict(setup_config.get("pair_strategies") or {})
                pair_timeframes = dict(setup_config.get("pair_timeframes") or {})
                pair_strategies.pop(pair_key, None)
                pair_timeframes.pop(pair_key, None)
                setup_config["pair_approved_revisions"] = approved_revisions
                setup_config["pair_strategies"] = pair_strategies
                setup_config["pair_timeframes"] = pair_timeframes
                save_forex_config(setup_config, setup_path)
                for review_scope, review in list(STRATEGY_REVIEW_BY_SCOPE.items()):
                    review_pair, review_timeframe, review_strategy = review_scope
                    if normalize_pair(review_pair) == normalized_pair and (
                        review_strategy == strategy_class
                    ):
                        STRATEGY_REVIEW_BY_SCOPE[review_scope] = {
                            **review,
                            "status": "pending",
                            "approvedRevision": None,
                            "notes": "Approved Hyperopt result was deleted; approve a new strategy to resume.",
                            "lastUpdated": datetime.now(timezone.utc).isoformat(),
                        }
                        persist_scope_revision(review_pair, review_timeframe, review_strategy)
                approval_revoked = True
                record_audit_event(
                    "strategy.approval_revoked",
                    details={
                        "pair": normalized_pair,
                        "strategyClass": strategy_class,
                        "reason": "approved hyperopt result deleted",
                    },
                    username=user_role,
                    role=user_role,
                    allowed=True,
                )
        return {
            "pair": normalized_pair,
            "dataRevision": data_revision,
            "deleted": True,
            "approvalRevoked": approval_revoked,
        }

    @app.get("/api/v1/strategy/review")
    async def strategy_review(
        pair: str = "EUR/USD",
        timeframe: str = "M15",
        strategy_class: str = "ForexMasterStrategy",
    ) -> dict:
        normalized_pair = normalize_pair(pair)
        selected_class = strategy_class or str(
            strategy_config_for_pair(normalized_pair).get("strategyClass", "ForexMasterStrategy")
        )
        selected_timeframe = timeframe.upper()
        review = strategy_review_for_scope(normalized_pair, selected_timeframe, selected_class)
        runtime_revision = approved_runtime_revision(normalized_pair)
        runtime_matches_scope = bool(
            runtime_revision
            and str(runtime_revision.get("pair", "")).replace("_", "/").upper()
            == normalized_pair.upper()
            and str(runtime_revision.get("timeframe", "")).upper() == selected_timeframe
            and str(runtime_revision.get("strategyClass", "")) == selected_class
        )
        review["approvedRevision"] = runtime_revision if runtime_matches_scope else None
        if review.get("status") == "approved" and not runtime_matches_scope:
            review["status"] = "pending"
            review["notes"] = "This pair is approved with a different strategy or timeframe."
        return review

    @app.post("/api/v1/strategy/review")
    async def save_strategy_review(
        payload: dict,
        user_role: str | None = Header(default=None, alias="X-User-Role"),
        csrf_token: str | None = Header(default=None, alias="X-CSRF-Token"),
        session_token: str | None = Header(default=None, alias="X-Session-Token"),
    ) -> dict:
        validate_write_access(user_role, csrf_token, session_token)
        if user_role not in {"operator", "admin"}:
            raise HTTPException(
                status_code=403, detail="Strategy approval requires operator access"
            )
        status = str(payload.get("status", "")).lower()
        if status not in {"approved", "rejected"}:
            raise HTTPException(
                status_code=400, detail="Review status must be approved or rejected"
            )
        pair = normalize_pair(str(payload.get("pair", "EUR/USD")))
        timeframe = str(payload.get("timeframe", "M15")).upper()
        strategy_class = str(payload.get("strategyClass", ""))
        if strategy_class not in {item.name for item in discover_strategy_files()}:
            raise HTTPException(status_code=400, detail=f"Unknown strategy class: {strategy_class}")
        scope_key = hyperopt_scope(pair, strategy_class, timeframe)
        pending = PENDING_HYPEROPT_RESULTS.get(scope_key)
        requested_revision = payload.get("dataRevision")
        if requested_revision is not None:
            with AUTO_HYPEROPT_DB_LOCK:
                report_row = revision_db.execute(
                    "SELECT report_json FROM strategy_hyperopt_history WHERE scope = ? AND data_revision = ?",
                    (scope_key, str(requested_revision)),
                ).fetchone()
            report = json.loads(report_row[0]) if report_row else None
        else:
            report_entry = HYPEROPT_REPORTS.get(scope_key)
            report = report_entry.get("report") if report_entry else None
        if (
            pending is not None
            and isinstance(report, dict)
            and pending.get("dataRevision") != report.get("dataRevision")
        ):
            pending = None
        if pending is None and isinstance(report, dict):
            pending = {
                "pair": pair,
                "timeframe": str(report.get("timeframe", "")).upper(),
                "strategyClass": str(report.get("strategyClass", report.get("strategy", ""))),
                "steps": int(report.get("steps", 0)),
                "historyMode": report.get("historyMode", "candles"),
                "historyValue": int(report.get("historyValue", report.get("steps", 0))),
                "attempts": int(report.get("attemptsRequested", 24)),
                "stopDistanceMode": report.get("stopDistanceMode", "static"),
                "runSettings": dict(report.get("runSettings") or {}),
                "mtfFilter": dict(
                    report.get("mtfFilter")
                    or dict(report.get("runSettings") or {}).get("mtfFilter")
                    or {}
                ),
                "parameters": dict(report.get("bestParameters") or {}),
                "minimal_roi": dict(report.get("bestMinimalRoi") or {}),
                "optimizeRoi": report.get("optimizeRoi", True),
                "stopLoss": dict(report.get("stopLoss") or {}),
                "trailingStopLoss": report.get("trailingStopLoss") is True,
                "objective": str(report.get("objective", "")),
                "dataRevision": report.get("dataRevision"),
                "dataHash": report.get("dataHash"),
                "strategySchemaHash": report.get("strategySchemaHash"),
            }
            PENDING_HYPEROPT_RESULTS[scope_key] = pending
        if status == "approved":
            if (
                not payload.get("requireOptimization")
                or pending is None
                or not isinstance(report, dict)
            ):
                raise HTTPException(
                    status_code=409, detail=f"No matching Hyperopt result is available for {pair}"
                )
            if (
                pending.get("pair") != pair
                or pending.get("timeframe") != timeframe
                or pending.get("strategyClass") != strategy_class
                or report.get("status") != "completed"
            ):
                raise HTTPException(
                    status_code=409,
                    detail="Hyperopt result must be completed and match the selected pair, timeframe, and strategy",
                )
        setup_path = Path(os.environ.get("OANDA_CONFIG_PATH", "user_data/config.json"))
        setup_config = load_forex_config(setup_path)
        pair_key = pair.replace("/", "_")
        pair_strategies = dict(setup_config.get("pair_strategies") or {})
        pair_timeframes = dict(setup_config.get("pair_timeframes") or {})
        approved_revisions = dict(setup_config.get("pair_approved_revisions") or {})
        current_revision = approved_revisions.get(pair_key)
        approved_revision: dict[str, object] | None = None
        if status == "approved":
            for review_scope, review in list(STRATEGY_REVIEW_BY_SCOPE.items()):
                review_pair, review_timeframe, review_strategy = review_scope
                if (
                    normalize_pair(review_pair) == pair
                    and (review_timeframe != timeframe or review_strategy != strategy_class)
                ):
                    STRATEGY_REVIEW_BY_SCOPE[review_scope] = {
                        **review,
                        "status": "pending",
                        "approvedRevision": None,
                        "notes": "Approval superseded because this pair must have only one active strategy.",
                        "lastUpdated": datetime.now(timezone.utc).isoformat(),
                    }
                    persist_scope_revision(review_pair, review_timeframe, review_strategy)

            approved_revision = {
                "pair": pair,
                "timeframe": timeframe,
                "strategyClass": strategy_class,
                "configRevision": str(pending.get("dataRevision", "")),
                "approvedAt": datetime.now(timezone.utc).isoformat(),
                "hyperopt": {
                    "parameters": dict(pending.get("parameters") or {}),
                    "minimal_roi": dict(pending.get("minimal_roi") or {}),
                    "optimizeRoi": pending.get("optimizeRoi", True),
                    "stopLoss": dict(pending.get("stopLoss") or {}),
                    "trailingStopLoss": pending.get("trailingStopLoss") is True,
                    "historyMode": pending.get("historyMode", "candles"),
                    "historyValue": pending.get("historyValue", pending.get("steps", 0)),
                    "steps": pending.get("steps", 0),
                    "attempts": pending.get("attempts", 24),
                    "stopDistanceMode": pending.get("stopDistanceMode", "static"),
                    "runSettings": dict(pending.get("runSettings") or {}),
                    "mtfFilter": dict(
                        pending.get("mtfFilter")
                        or dict(pending.get("runSettings") or {}).get("mtfFilter")
                        or {}
                    ),
                    "dataHash": pending.get("dataHash"),
                    "dataRevision": pending.get("dataRevision"),
                    "strategySchemaHash": pending.get("strategySchemaHash"),
                    "objective": pending.get("objective"),
                },
                "strategyConfig": {
                    "strategyClass": strategy_class,
                    "timeframe": timeframe,
                },
            }
            pair_timeframes[pair_key] = (
                "1mo" if timeframe in {"M", "MN1"} else freqtrade_timeframe(timeframe)
            )
            pair_strategies[pair_key] = strategy_class
            approved_revisions[pair_key] = approved_revision
        elif (
            isinstance(current_revision, dict)
            and current_revision.get("strategyClass") == strategy_class
            and str(current_revision.get("timeframe", "")).upper() == timeframe
        ):
            approved_revisions.pop(pair_key, None)
            pair_strategies.pop(pair_key, None)
            pair_timeframes.pop(pair_key, None)
        setup_config["pair_timeframes"] = pair_timeframes
        setup_config["pair_strategies"] = pair_strategies
        setup_config["pair_approved_revisions"] = approved_revisions
        save_forex_config(setup_config, setup_path)

        now = datetime.now(timezone.utc).isoformat()
        strategy_config_for_pair(pair).update(
            {"strategyClass": strategy_class, "timeframe": timeframe}
        )
        review = {
            **STRATEGY_REVIEW_STATE,
            "status": status,
            "pair": pair,
            "timeframe": timeframe,
            "strategyClass": strategy_class,
            "notes": str(payload.get("notes") or ""),
            "lastUpdated": now,
            "approvedRevision": approved_revision,
        }
        STRATEGY_REVIEW_BY_SCOPE[(pair, timeframe, strategy_class)] = review
        persist_scope_revision(pair, timeframe, strategy_class)
        record_audit_event(
            "strategy.review",
            details={
                "status": status,
                "pair": pair,
                "timeframe": timeframe,
                "strategyClass": strategy_class,
            },
            username=user_role,
            role=user_role,
            allowed=True,
        )
        return dict(review)

    @app.get("/api/v1/strategies")
    async def strategies() -> list[dict]:
        return fallback_strategies()

    @app.get("/api/v1/strategies/available")
    async def available_strategies() -> list[dict[str, str | bool]]:
        return [
            {"name": item.name, "fileName": item.file_name, "builtin": item.builtin}
            for item in discover_strategy_files()
        ]

    @app.get("/api/v1/backtests")
    async def backtests() -> list[dict]:
        if BACKTEST_HISTORY:
            return [dict(item) for item in BACKTEST_HISTORY]
        return fallback_backtests()

    @app.get("/api/v1/backtests/{job_id}")
    async def backtest_job(job_id: str) -> dict:
        job = BACKTEST_JOBS.get(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="Backtest job not found")
        return dict(job)

    @app.post("/api/v1/backtests/run")
    async def run_backtest(
        payload: dict,
        user_role: str | None = Header(default=None, alias="X-User-Role"),
        csrf_token: str | None = Header(default=None, alias="X-CSRF-Token"),
        session_token: str | None = Header(default=None, alias="X-Session-Token"),
    ) -> dict:
        validate_write_access(user_role, csrf_token, session_token)
        if automatic_hyperopt_is_running():
            raise HTTPException(
                status_code=409,
                detail="Automatic Hyperopt is running; backtests are temporarily disabled",
            )
        position_size_mode = str(payload.get("positionSizeMode", "risk"))
        if position_size_mode not in {"risk", "units", "account_amount"}:
            raise HTTPException(status_code=400, detail="Unsupported position size mode")
        stop_loss_mode = str(payload.get("stopLossMode", "pips"))
        if stop_loss_mode not in {"pips", "percent", "money"}:
            raise HTTPException(status_code=400, detail="Unsupported Backtest stop-loss mode")
        try:
            requested_position_size = payload.get("positionSize")
            position_size = (
                Decimal("1000")
                if requested_position_size is None
                else Decimal(str(requested_position_size))
            )
            requested_spread = (
                Decimal(str(payload["spread"])) if payload.get("spread") is not None else None
            )
            slippage = Decimal(str(payload.get("slippage", "0")))
            financing_rate_per_day = Decimal(
                str(payload.get("financingRatePerDayPercent", "0"))
            ) / Decimal("100")
            commission_rate = Decimal(str(payload.get("commissionRatePercent", "0"))) / Decimal(
                "100"
            )
            stop_loss_value = Decimal(str(payload.get("stopLossValue", "0.5")))
        except (ArithmeticError, TypeError, ValueError) as exc:
            raise HTTPException(
                status_code=400,
                detail="Backtest cost, position size, and stop-loss settings must be valid numbers",
            ) from exc
        invalid_spread = requested_spread is not None and (
            not requested_spread.is_finite() or requested_spread < 0
        )
        invalid_rate = any(
            not value.is_finite() or value < 0
            for value in (slippage, financing_rate_per_day, commission_rate)
        )
        if not stop_loss_value.is_finite() or stop_loss_value <= 0:
            raise HTTPException(
                status_code=400,
                detail="Backtest stop loss must be finite and positive",
            )
        if (
            invalid_spread
            or invalid_rate
            or not position_size.is_finite()
            or position_size <= 0
        ):
            raise HTTPException(
                status_code=400,
                detail="Backtest costs must be finite and non-negative; position size must be finite and positive",
            )
        if payload.get("trackProgress") and not payload.get("_job_id"):
            job_id = f"bt-job-{secrets.token_hex(4)}"
            BACKTEST_JOBS[job_id] = {
                "id": job_id,
                "pair": normalize_pair(str(payload.get("pair", "EUR/USD"))),
                "timeframe": str(payload.get("timeframe", "M5")).upper(),
                "status": "queued",
                "phase": "queued",
                "historyProgress": 0,
                "backtestProgress": 0,
                "message": "Backtest queued.",
            }

            async def execute_tracked_backtest() -> None:
                try:
                    await run_backtest(
                        {**payload, "_job_id": job_id},
                        user_role=user_role,
                        csrf_token=csrf_token,
                        session_token=session_token,
                    )
                except HTTPException as exc:
                    update_backtest_job(
                        job_id, status="failed", phase="failed", message=str(exc.detail)
                    )
                except Exception as exc:  # pragma: no cover - guarded task boundary
                    update_backtest_job(job_id, status="failed", phase="failed", message=str(exc))

            asyncio.create_task(execute_tracked_backtest())
            return dict(BACKTEST_JOBS[job_id])

        job_id = str(payload.get("_job_id", "")) or None
        pair = str(payload.get("pair", "EUR/USD"))
        timeframe = str(payload.get("timeframe", "M5"))
        normalized_pair = normalize_pair(pair)
        instrument_name = pair.replace("/", "_").upper()
        persisted_setup = load_forex_config(
            Path(os.environ.get("OANDA_CONFIG_PATH", "user_data/config.json"))
        )
        configured_strategy = dict(persisted_setup.get("pair_strategies", {})).get(instrument_name)
        strategy_class_name = str(
            payload.get("strategyClass")
            or configured_strategy
            or strategy_config_for_pair(normalized_pair).get("strategyClass", "ForexMasterStrategy")
        )
        selected_timeframe = freqtrade_timeframe(timeframe)
        try:
            mtf_filter = normalize_mtf_filter(payload.get("mtfFilter"), timeframe)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        history_mode = str(payload.get("historyMode", "candles")).lower()
        date_range_mode = history_mode == "date_range"
        if date_range_mode:
            start, end = resolve_date_range_request(payload)
            steps = 0
            history_value = 0
        else:
            history_mode, steps = resolve_history_request(payload, timeframe)
            history_value = int(payload.get("historyValue", steps))
        update_backtest_job(
            job_id,
            status="running",
            phase="validating",
            message=(
                f"Preparing the selected date range for {normalized_pair}."
                if date_range_mode
                else f"Preparing to download up to {steps} {timeframe} candles for {normalized_pair}."
            ),
        )
        BACKTEST_HISTORY[:] = [
            item
            for item in BACKTEST_HISTORY
            if not (
                item.get("pair") == normalized_pair
                and item.get("timeframe") == timeframe
                and item.get("strategy") == strategy_class_name
            )
        ]
        data_revision = datetime.now(timezone.utc).isoformat()
        settings = OandaSettings.from_environment()
        if settings.environment.value.lower() not in {"practice", "live"}:
            raise HTTPException(
                status_code=400, detail="Backtest requires a valid OANDA environment"
            )
        if settings.execution_mode.lower() not in {"dry_run", "backtest", "practice"}:
            raise HTTPException(
                status_code=400, detail="Backtest requires a safe OANDA execution mode"
            )

        approved_run = approved_runtime_revision(normalized_pair)
        approved_hyperopt = (
            approved_run.get("hyperopt")
            if isinstance(approved_run, dict)
            and approved_run.get("strategyClass") == strategy_class_name
            and freqtrade_timeframe(str(approved_run.get("timeframe", ""))) == selected_timeframe
            else None
        )
        if not isinstance(approved_hyperopt, dict):
            approved_hyperopt = None
        backtest_warning: str | None = None
        trailing_stop_loss = False
        stop_loss_optimized = False
        if isinstance(approved_hyperopt, dict):
            pair_matches = (
                str(approved_run.get("pair", normalized_pair)).upper() == normalized_pair.upper()
            )
            timeframe_matches = str(approved_run.get("timeframe", "")).upper() == timeframe.upper()
            strategy_matches = str(approved_run.get("strategyClass", "")) == strategy_class_name
            history_matches = (
                approved_hyperopt.get("historyMode", "candles") == history_mode
                and int(approved_hyperopt.get("historyValue", steps)) == history_value
            )
            if pair_matches and timeframe_matches and strategy_matches:
                run_settings = approved_hyperopt.get("runSettings")
                run_settings = run_settings if isinstance(run_settings, dict) else {}
                approved_mtf = approved_hyperopt.get(
                    "mtfFilter", run_settings.get("mtfFilter")
                )
                if isinstance(approved_mtf, dict):
                    try:
                        mtf_filter = normalize_mtf_filter(approved_mtf, timeframe)
                    except ValueError as exc:
                        raise HTTPException(
                            status_code=409,
                            detail=f"Approved multi-timeframe filter is invalid: {exc}",
                        ) from exc
                # Hyperopt parameters remain valid for the same pair/timeframe;
                # a different history window only changes the validation sample.
                if not history_matches:
                    backtest_warning = (
                        f"Selected history for {normalized_pair} at {timeframe} differs from the approved "
                        f"Hyperopt history ({approved_hyperopt.get('historyMode', 'candles')} "
                        f"{approved_hyperopt.get('historyValue', approved_hyperopt.get('steps'))}); "
                        "approved Hyperopt parameters are still being used."
                    )
                trailing_stop_loss = approved_hyperopt.get("trailingStopLoss") is True
                if trailing_stop_loss:
                    approved_stop_loss = approved_hyperopt.get("stopLoss")
                    if not isinstance(approved_stop_loss, dict):
                        raise HTTPException(
                            status_code=409,
                            detail="Approved trailing-stop configuration has no valid stop-loss distance",
                        )
                    approved_stop_loss_mode = approved_stop_loss.get("mode")
                    if approved_stop_loss_mode not in {"pips", "percent", "money"}:
                        raise HTTPException(
                            status_code=409,
                            detail="Approved trailing-stop distance mode is invalid",
                        )
                    try:
                        approved_stop_loss_value = Decimal(str(approved_stop_loss.get("value", "")))
                    except (ArithmeticError, TypeError, ValueError) as exc:
                        raise HTTPException(
                            status_code=409,
                            detail="Approved trailing-stop distance is invalid",
                        ) from exc
                    if not approved_stop_loss_value.is_finite() or approved_stop_loss_value <= 0:
                        raise HTTPException(
                            status_code=409,
                            detail="Approved trailing-stop distance must be finite and positive",
                        )
                    stop_loss_mode = str(approved_stop_loss_mode)
                    stop_loss_value = approved_stop_loss_value
                    stop_loss_optimized = approved_stop_loss.get("optimized") is True
            else:
                backtest_warning = (
                    f"Approved Hyperopt revision exists for {approved_run.get('pair', normalized_pair)} "
                    f"at {approved_run.get('timeframe')}, but this run is "
                    f"{normalized_pair} at {timeframe} using {strategy_class_name}; default parameters are being used."
                )
                approved_hyperopt = None
        try:
            strategy_instance = load_strategy(
                strategy_class_name,
                selected_timeframe,
                normalized_pair,
                parameter_values=(
                    approved_hyperopt.get("parameters")
                    if isinstance(approved_hyperopt, dict)
                    else None
                ),
                minimal_roi=(
                    approved_hyperopt.get("minimal_roi")
                    if isinstance(approved_hyperopt, dict)
                    and isinstance(
                        approved_hyperopt.get("minimal_roi"),
                        dict,
                    )
                    else None
                ),
                use_roi=(
                    approved_hyperopt.get("optimizeRoi")
                    if isinstance(approved_hyperopt, dict)
                    and isinstance(approved_hyperopt.get("optimizeRoi"), bool)
                    else None
                ),
            )
            informative_timeframes = strategy_required_informative_timeframes(
                strategy_instance, normalized_pair
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        try:
            oanda_granularity(selected_timeframe)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        try:
            async with OandaClient(
                settings.token, settings.account_id, environment=settings.environment
            ) as client:
                provider = OandaMarketDataProvider(client, settings)
                candle_store = get_candle_store()
                metadata = await client.get_instruments((instrument_name,))
                update_backtest_job(
                    job_id,
                    phase="history",
                    historyProgress=15,
                    backtestProgress=0,
                    message="Loading instrument metadata.",
                )
                if not metadata:
                    raise HTTPException(
                        status_code=404,
                        detail=f"Instrument {instrument_name} is not available in the configured OANDA account",
                    )
                account = await client.get_account_summary()
                update_backtest_job(job_id, historyProgress=25, message="Reading account baseline.")
                if date_range_mode:
                    frame = await provider.fetch_historical(
                        normalized_pair,
                        selected_timeframe,
                        start=start.isoformat().replace("+00:00", "Z"),
                        end=end.isoformat().replace("+00:00", "Z"),
                        store=candle_store,
                    )
                else:
                    frame = await provider.fetch_latest(
                        normalized_pair,
                        selected_timeframe,
                        count=steps,
                        store=candle_store,
                    )
                candles = frame
                update_backtest_job(
                    job_id,
                    historyProgress=85,
                    message=f"Received {len(candles)} historical candles from OANDA.",
                )
                if frame.empty:
                    raise HTTPException(
                        status_code=400,
                        detail="No historical candles were returned for the requested OANDA pair",
                    )
                if date_range_mode:
                    if len(candles) > 10000:
                        raise HTTPException(
                            status_code=400,
                            detail="Date range is limited to 10000 candles; narrow the selected range",
                        )
                    steps = len(candles)
                    history_value = steps
                informative_frames: dict[str, pd.DataFrame] = {}
                for informative_timeframe in informative_timeframes:
                    informative_count = min(
                        5000,
                        strategy_informative_candle_count(
                            strategy_instance,
                            informative_timeframe,
                            steps,
                        ),
                    )
                    informative_frame = await provider.fetch_latest(
                        normalized_pair,
                        informative_timeframe,
                        count=informative_count,
                        store=candle_store,
                    )
                    if informative_frame.empty:
                        raise HTTPException(
                            status_code=400,
                            detail=f"No informative candles returned for {informative_timeframe}",
                        )
                    informative_frames[informative_timeframe] = informative_frame
                data_hash = candle_frame_hash(
                    {
                        instrument_name: frame,
                        **{
                            f"{instrument_name}:{key}": value
                            for key, value in informative_frames.items()
                        },
                    }
                )
                price_row = (await client.get_prices((instrument_name,)))[0]
                spread = requested_spread if requested_spread is not None else Decimal(
                    str(price_row.spread)
                )
                account_currency = str(account.currency).upper()
                quote_to_account_rate, conversion_error = await currency_conversion_rate(
                    client, metadata[0].quote_currency, account_currency
                )
                if quote_to_account_rate is None:
                    raise HTTPException(
                        status_code=400,
                        detail=f"Cannot size Backtest trades in {account_currency}: {conversion_error}",
                    )
                update_backtest_job(
                    job_id,
                    phase="backtest",
                    historyProgress=100,
                    backtestProgress=10,
                    message=f"History ready: {len(frame)} {timeframe} candles and {len(informative_frames)} informative timeframe(s). Running {strategy_class_name}.",
                )
                strategy = FreqtradeStrategyAdapter(
                    strategy_instance,
                    normalized_pair,
                    informative_frames,
                    mtf_filter=mtf_filter,
                )
                strategy.prepare_backtest(frame)
                result = ForexBacktester(
                    strategy,
                    metadata[0],
                    starting_balance=Decimal(str(account.balance)),
                    risk_fraction=Decimal(str(settings.risk_fraction)),
                    stop_pips=(stop_loss_value if stop_loss_mode == "pips" else Decimal("0.5")),
                    spread=spread,
                    slippage=slippage,
                    financing_rate_per_day=financing_rate_per_day,
                    commission_rate=commission_rate,
                    position_size_mode=position_size_mode,
                    position_size=position_size,
                    quote_to_account_rate=Decimal(quote_to_account_rate),
                    stop_loss_mode=stop_loss_mode,
                    stop_loss_value=stop_loss_value,
                    trailing_stop_loss=trailing_stop_loss,
                ).run(frame, detail_candles=frame)
                strategy_parameters = dict(
                    approved_hyperopt.get("parameters", {})
                    if isinstance(approved_hyperopt, dict)
                    else {}
                )
                update_backtest_job(
                    job_id, backtestProgress=95, message="Aggregating trades, P/L and risk metrics."
                )
                drawdown_rate = getattr(result, "max_drawdown_rate", None)
                if drawdown_rate is None:
                    drawdown_rate = (
                        Decimal(str(getattr(result, "max_drawdown", 0))) / result.starting_balance
                    )
                winning_trades = [trade for trade in result.trades if trade.net_pl > 0]
                losing_trades = [trade for trade in result.trades if trade.net_pl < 0]
                drawn_trades = len(result.trades) - len(winning_trades) - len(losing_trades)
                gross_profit = sum((trade.net_pl for trade in winning_trades), Decimal("0"))
                gross_loss = abs(sum((trade.net_pl for trade in losing_trades), Decimal("0")))
                duration_minutes: list[float] = []
                for trade in result.trades:
                    entry_time = getattr(trade, "entry_time", None)
                    exit_time = getattr(trade, "exit_time", None)
                    if entry_time is None or exit_time is None:
                        continue
                    duration_minutes.append(
                        max(
                            0.0,
                            (pd.Timestamp(exit_time) - pd.Timestamp(entry_time)).total_seconds()
                            / 60,
                        )
                    )
                account_currency = str(account.currency)
                backtest_window = "full_range"
                backtest_metrics = {
                    "accountCurrency": account_currency,
                    "backtestWindow": backtest_window,
                    "candles": len(frame),
                    "trades": len(result.trades),
                    "wins": len(winning_trades),
                    "draws": drawn_trades,
                    "losses": len(losing_trades),
                    "winRate": format_decimal(result.win_rate * Decimal("100")),
                    "startingBalance": format_decimal(result.starting_balance),
                    "endingBalance": format_decimal(result.ending_balance),
                    "netProfit": format_decimal(result.net_pl),
                    "averageProfitPerTrade": format_decimal(
                        result.net_pl / len(result.trades) if result.trades else Decimal("0")
                    ),
                    "grossProfit": format_decimal(gross_profit),
                    "grossLoss": format_decimal(gross_loss),
                    "profitFactor": (
                        format_decimal(gross_profit / gross_loss) if gross_loss else None
                    ),
                    "maxDrawdown": format_decimal(result.max_drawdown),
                    "maxDrawdownRate": format_decimal(drawdown_rate * Decimal("100")),
                    "totalCosts": format_decimal(getattr(result, "total_costs", Decimal("0"))),
                    "averageDurationMinutes": (
                        sum(duration_minutes) / len(duration_minutes) if duration_minutes else 0
                    ),
                }
                summary = {
                    "id": f"bt-{secrets.token_hex(4)}",
                    "name": f"{normalize_pair(pair)} {strategy_class_name}",
                    "pair": normalize_pair(pair),
                    "timeframe": timeframe,
                    "strategy": strategy_class_name,
                    "status": "Completed",
                    "result": f"{((result.net_pl / result.starting_balance) * Decimal('100')):.2f}%",
                    "netProfit": f"${format_decimal(result.net_pl)}",
                    "drawdown": f"{format_decimal(drawdown_rate * Decimal('100'))}%",
                    "trades": len(result.trades),
                    "updatedAt": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
                    "dataRevision": data_revision,
                    "historyMode": history_mode,
                    "historyValue": history_value,
                    "dataHash": data_hash,
                }
                BACKTEST_HISTORY.insert(0, summary)
                history_summary = (
                    f"Requested up to {steps} {timeframe} candles; OANDA returned {len(frame)}."
                )
                response = {
                    "id": summary["id"],
                    "status": "completed",
                    "pair": summary["pair"],
                    "timeframe": timeframe,
                    "steps": len(frame),
                    "historyMode": history_mode,
                    "historyValue": history_value,
                    "message": history_summary
                    + (" " + backtest_warning if backtest_warning else "")
                    + f" Real OANDA historical backtest completed using {strategy_class_name}.",
                    "warning": history_summary
                    + (" " + backtest_warning if backtest_warning else ""),
                    "netPl": format_decimal(result.net_pl),
                    "trades": len(result.trades),
                    "startingBalance": format_decimal(result.starting_balance),
                    "endingBalance": format_decimal(result.ending_balance),
                    "winRate": format_decimal(result.win_rate * Decimal("100")),
                    "maxDrawdown": format_decimal(drawdown_rate * Decimal("100")),
                    "strategy": strategy_class_name,
                    "backtestWindow": backtest_window,
                    "dataSource": "OANDA historical candles",
                    "dataRevision": data_revision,
                    "summary": backtest_metrics,
                    "strategyParameters": strategy_parameters,
                    "minimalRoi": dict(getattr(strategy_instance, "minimal_roi", {})),
                    "execution": {
                        "timeframe": timeframe,
                        "riskFraction": str(settings.risk_fraction),
                        "stopPips": "0.5",
                        "stopLossMode": stop_loss_mode,
                        "stopLossValue": str(stop_loss_value),
                        "stopLossUnit": (
                            "pips"
                            if stop_loss_mode == "pips"
                            else "% of entry price"
                            if stop_loss_mode == "percent"
                            else account_currency
                        ),
                        "stopLossOptimized": stop_loss_optimized,
                        "trailingStopLoss": trailing_stop_loss,
                        "useRoi": bool(getattr(strategy_instance, "minimal_roi", {})),
                        "useExitSignal": bool(
                            getattr(strategy_instance, "use_exit_signal", True)
                        ),
                        "mtfFilter": dict(mtf_filter),
                        "spread": str(spread),
                        "slippage": str(slippage),
                        "financingRatePerDayPercent": str(financing_rate_per_day * Decimal("100")),
                        "commissionRatePercent": str(commission_rate * Decimal("100")),
                        "positionSizeMode": position_size_mode,
                        "positionSize": (
                            None if position_size_mode == "risk" else str(position_size)
                        ),
                        "positionSizeUnit": (
                            "units"
                            if position_size_mode == "units"
                            else account_currency
                            if position_size_mode == "account_amount"
                            else "risk"
                        ),
                        "accountCurrency": account_currency,
                        "quoteToAccountRate": str(quote_to_account_rate),
                        "executionMode": settings.execution_mode,
                        "configSource": "approved-hyperopt" if approved_hyperopt else "default",
                        "approvedObjective": str(approved_hyperopt.get("objective"))
                        if approved_hyperopt
                        else None,
                        "strategySchemaHash": strategy_schema_hash(strategy_class_name, timeframe),
                    },
                    "tradeDetails": [
                        {**trade, "volume": trade.get("units", 0), "leverage": "1x"}
                        for trade in result.trade_output
                    ],
                }
                update_backtest_job(
                    job_id,
                    status="completed",
                    phase="completed",
                    historyProgress=100,
                    backtestProgress=100,
                    message=response["message"],
                    result=response,
                )
                return response
        except HTTPException:
            raise
        except Exception as exc:  # pragma: no cover - guarded for API stability
            update_backtest_job(
                job_id, status="failed", phase="failed", message=f"Backtest failed: {exc}"
            )
            raise HTTPException(status_code=500, detail=f"Backtest failed: {exc}") from exc

    @app.websocket("/ws/market")
    async def ws_market(websocket: WebSocket):
        await websocket.accept()
        await websocket.send_json(
            live_event("market", "market.snapshot", fallback_market_summary())
        )
        try:
            while True:
                await websocket.receive_text()
        except WebSocketDisconnect:
            pass

    @app.websocket("/ws/account")
    async def ws_account(websocket: WebSocket):
        await websocket.accept()
        await websocket.send_json(
            live_event("account", "account.snapshot", fallback_account_summary())
        )
        try:
            while True:
                await websocket.receive_text()
        except WebSocketDisconnect:
            pass

    @app.websocket("/ws/orders")
    async def ws_orders(websocket: WebSocket):
        await websocket.accept()
        await websocket.send_json(live_event("orders", "orders.snapshot", fallback_orders()))
        try:
            while True:
                await websocket.receive_text()
        except WebSocketDisconnect:
            pass

    @app.websocket("/ws/alerts")
    async def ws_alerts(websocket: WebSocket):
        await websocket.accept()
        await websocket.send_json(
            live_event(
                "alerts",
                "alerts.snapshot",
                [
                    {
                        "title": "Practice mode active",
                        "detail": "Read-only broker health is confirmed and dry-run guard is enabled.",
                    },
                    {
                        "title": "Risk guard",
                        "detail": "Daily drawdown remains inside policy thresholds.",
                    },
                ],
            )
        )
        try:
            while True:
                await websocket.receive_text()
        except WebSocketDisconnect:
            pass

    @app.websocket("/ws/alerts")
    async def ws_alerts(websocket: WebSocket):
        await websocket.accept()
        await websocket.send_json(
            live_event("alerts", "alerts.snapshot", fallback_market_summary()["alerts"])
        )
        try:
            while True:
                await websocket.receive_text()
        except WebSocketDisconnect:
            pass

    @app.get("/", response_class=HTMLResponse)
    def dashboard() -> Response:
        if app.state.ui_assets_available:
            return HTMLResponse(_render_ui_index(ui_index))
        if ui_index.exists():
            return HTMLResponse(_ui_build_required_html(), status_code=503)
        return _dashboard_html()

    @app.get("/setup", response_class=HTMLResponse)
    def setup_page() -> Response:
        if app.state.ui_assets_available:
            return HTMLResponse(_render_ui_index(ui_index))
        return _setup_html()

    @app.on_event("startup")
    async def start_background_tasks() -> None:
        def completed_candle_frame(candles: list[object]) -> pd.DataFrame:
            complete = [
                candle
                for candle in candles
                if getattr(candle, "complete", False) is True
            ]
            return df_from_raw_candles(complete)

        def favorable_peak_granularity(elapsed_seconds: float) -> str:
            if elapsed_seconds <= timedelta(days=7).total_seconds():
                return "M5"
            if elapsed_seconds <= timedelta(days=120).total_seconds():
                return "H1"
            if elapsed_seconds <= timedelta(days=730).total_seconds():
                return "H4"
            if elapsed_seconds <= timedelta(days=3650).total_seconds():
                return "D"
            return "W"

        def candle_extremes_after_open(
            candles: list[OandaCandle],
            trade_side: str,
            opened_at: datetime,
        ) -> list[Decimal]:
            field = "high" if trade_side == "LONG" else "low"
            extremes = []
            for candle in candles:
                candle_time = datetime.fromisoformat(candle.time.replace("Z", "+00:00"))
                if candle_time.tzinfo is None:
                    candle_time = candle_time.replace(tzinfo=UTC)
                if candle_time >= opened_at:
                    extremes.append(Decimal(str(getattr(candle, field))))
            return extremes

        async def trailing_filter_for_instrument(
            client: OandaClient,
            instrument_name: str,
        ) -> dict[str, object] | None:
            retry_after = app.state.trailing_direction_retry_after.get(
                instrument_name, 0
            )
            if stdlib_time.monotonic() < retry_after:
                return None
            risk = risk_config_for_pair(normalize_pair(instrument_name))
            try:
                global_signal = validate_global_signal_settings(risk)
            except ValueError as exc:
                raise HTTPException(
                    status_code=500,
                    detail=f"Global Signal settings are invalid: {exc}",
                ) from exc
            global_enabled = global_signal["enabled"]
            if not global_enabled:
                return {
                    "approvedSide": None,
                    "enabled": False,
                    "source": "Global Signal is not enabled",
                }
            primary_timeframe = global_signal["primary_timeframe"]
            primary = df_from_raw_candles(
                [
                    candle
                    for candle in await client.get_candles(
                        instrument_name,
                        supertrend_granularity(primary_timeframe),
                        count=GLOBAL_SIGNAL_HISTORY_CANDLES,
                    )
                    if candle.complete
                ]
            ).sort_values("date").reset_index(drop=True)
            if primary.empty:
                raise HTTPException(
                    status_code=503,
                    detail=(
                        "Completed Global Signal candles are unavailable for "
                        f"{instrument_name}"
                    ),
                )
            analysis = global_signal_extrema_analysis(
                pd.to_numeric(primary["close"], errors="coerce")
                .to_numpy(dtype=float)
                .tolist(),
                primary["date"].tolist(),
                primary_timeframe,
                order=global_signal["extrema_order"],
            )
            app.state.trailing_direction_retry_after.pop(instrument_name, None)
            latest_extremum = next(
                (
                    point
                    for point in reversed(analysis["points"])
                    if point["pivotTime"] is not None
                ),
                None,
            )
            active_transition = global_signal_active_transition(
                analysis["points"],
                1,
            )
            transition_point = (
                analysis["points"][active_transition["index"]]
                if active_transition is not None
                else None
            )
            return {
                "approvedSide": analysis["currentSide"],
                "isNeutral": analysis["currentSide"] == "NEUTRAL",
                "enabled": True,
                "lossTrailingEnabled": global_signal["loss_trailing_enabled"],
                "transitionSide": (
                    active_transition["side"]
                    if active_transition is not None
                    else None
                ),
                "transitionTime": (
                    transition_point["endTime"]
                    if transition_point is not None
                    else None
                ),
                "pivotTime": latest_extremum["pivotTime"] if latest_extremum else None,
                "confirmedAt": (
                    latest_extremum["confirmedAt"] if latest_extremum else None
                ),
                "pivotPrice": latest_extremum["pivotPrice"] if latest_extremum else None,
                "source": "Global Signal confirmed close extrema",
            }

        async def loss_ema_close_state(
            client: OandaClient,
            instrument_name: str,
            trade_side: str,
            primary_timeframe: str,
        ) -> dict[str, str | bool]:
            primary_candles = [
                candle
                for candle in await client.get_candles(
                    instrument_name,
                    supertrend_granularity(primary_timeframe),
                    count=3,
                )
                if candle.complete
            ]
            if not primary_candles:
                raise ValueError(
                    f"Completed {primary_timeframe} candles are unavailable for {instrument_name}"
                )
            latest_candle = max(primary_candles, key=lambda candle: candle.time)
            daily_candles = await client.get_candles(
                instrument_name,
                "D",
                count=31,
            )
            ema_values = global_signal_ema_close_series(
                [latest_candle.time],
                primary_timeframe,
                [
                    {
                        "time": candle.time,
                        "close": candle.close,
                        "complete": candle.complete,
                    }
                    for candle in daily_candles
                ],
            )
            ema_close = ema_values[0]
            if ema_close is None:
                raise ValueError(
                    f"Daily EMA(7) Close is unavailable for {instrument_name}"
                )
            close = latest_candle.close
            active = (
                close < ema_close
                if trade_side == "LONG"
                else close > ema_close
            )
            return {
                "close": format(close, "f"),
                "emaClose": format(ema_close, "f"),
                "timeframe": primary_timeframe,
                "candleTime": latest_candle.time,
                "active": active,
            }

        async def close_near_peak_profitable_trade(
            client: OandaClient,
            trade_id: str,
            instrument_name: str,
            instrument: OandaInstrument,
            trade_side: str,
            best_price: Decimal,
            profit_pips: Decimal,
            decision: PeakProtectionDecision,
            now: datetime,
            reason: str,
        ) -> None:
            result = await client.close_trade(trade_id)
            trade_states = app.state.trailing_direction_state["trades"]
            if isinstance(trade_states, dict):
                trade_states.pop(trade_id, None)
                persist_trailing_direction_state()
            app.state.trailing_management_status[trade_id] = {
                "reasonCode": "peak_profit_closed",
                "tradeSide": trade_side,
                "profitPips": str(profit_pips),
                "bestFavorablePrice": str(best_price),
                "distanceToBestPricePips": str(decision.distance_to_peak_pips),
                "minimumTrailingDistancePips": str(
                    decision.minimum_distance / instrument.pip_size
                ),
                "closeReason": reason,
                "trailingActive": False,
                "transactionId": (
                    result.get("lastTransactionID")
                    if isinstance(result, dict)
                    else None
                ),
                "updatedAt": now.isoformat(),
            }
            record_audit_event(
                "positions.trailing_near_peak.close_profit",
                details={
                    "tradeId": trade_id,
                    "instrument": instrument_name,
                    "side": trade_side,
                    "bestFavorablePrice": str(best_price),
                    "profitPips": str(profit_pips),
                    "distanceToBestPricePips": str(decision.distance_to_peak_pips),
                    "minimumTrailingDistance": str(decision.minimum_distance),
                    "reason": reason,
                },
                username="system",
                role="system",
                allowed=True,
            )

        async def open_trade_trailing_monitor_loop() -> None:
            configuration_warning_logged = False
            first_iteration = True
            while True:
                if not first_iteration:
                    await asyncio.sleep(OPEN_TRADE_TRAILING_INTERVAL_SECONDS)
                first_iteration = False
                app.state.trailing_monitor_status = {
                    "state": "checking",
                    "reasonCode": "monitor_checking",
                    "updatedAt": datetime.now(UTC).isoformat(),
                }
                try:
                    settings = OandaSettings.from_environment()
                except ValueError as exc:
                    if str(exc) not in {
                        "OANDA token is required",
                        "OANDA account ID is required",
                    }:
                        app.state.trailing_monitor_status = {
                            "state": "error",
                            "reasonCode": "monitor_error",
                            "error": str(exc),
                            "updatedAt": datetime.now(UTC).isoformat(),
                        }
                        logger.exception("Open-trade trailing monitor configuration is invalid")
                        continue
                    app.state.trailing_monitor_status = {
                        "state": "paused",
                        "reasonCode": "monitor_paused",
                        "error": str(exc),
                        "updatedAt": datetime.now(UTC).isoformat(),
                    }
                    if not configuration_warning_logged:
                        logger.warning(
                            "Open-trade trailing management is paused: %s. Configure OANDA "
                            "credentials at /setup or set OANDA_TOKEN and OANDA_ACCOUNT_ID.",
                            exc,
                        )
                        configuration_warning_logged = True
                    continue
                configuration_warning_logged = False
                try:
                    async with OandaClient(
                        settings.token, settings.account_id, environment=settings.environment
                    ) as client:
                        trades = await client.get_open_trades()
                        now = datetime.now(UTC)
                        app.state.trailing_monitor_status = {
                            "state": "running",
                            "reasonCode": "monitor_active",
                            "openTradeCount": len(trades),
                            "updatedAt": now.isoformat(),
                        }
                        open_trade_ids = {
                            str(trade.get("id", ""))
                            for trade in trades
                            if trade.get("id")
                        }
                        for managed_trade_id in tuple(
                            app.state.trailing_management_status
                        ):
                            if managed_trade_id not in open_trade_ids:
                                app.state.trailing_management_status.pop(
                                    managed_trade_id, None
                                )
                        if not trades:
                            continue
                        instrument_names = tuple(
                            sorted(
                                {
                                    str(trade.get("instrument", ""))
                                    for trade in trades
                                    if trade.get("instrument")
                                }
                            )
                        )
                        quotes = {
                            quote.instrument: quote
                            for quote in await client.get_prices(instrument_names)
                        }
                        instruments = {
                            instrument.name: instrument
                            for instrument in await client.get_instruments(instrument_names)
                        }
                        config = load_portfolio_risk_state()
                        candle_frames: dict[str, pd.DataFrame] = {}
                        peak_candle_cache: dict[
                            tuple[str, str], list[OandaCandle]
                        ] = {}
                        direction_frames: dict[
                            str, dict[str, object] | None
                        ] = {}
                        ema_stop_band_cache: dict[str, DailyEmaBand] = {}
                        loss_ema_state_cache: dict[
                            tuple[str, str], dict[str, str | bool]
                        ] = {}
                        automatic_trailing_profile_cache: dict[
                            tuple[str, str], AutomaticTrailingParameters | None
                        ] = {}
                        for trade in trades:
                            trade_id = str(trade.get("id", ""))
                            instrument_name = str(trade.get("instrument", ""))
                            quote = quotes.get(instrument_name)
                            instrument = instruments.get(instrument_name)
                            if not trade_id:
                                continue
                            if quote is None or instrument is None:
                                missing = []
                                if quote is None:
                                    missing.append("broker quote")
                                if instrument is None:
                                    missing.append("instrument metadata")
                                app.state.trailing_management_status[trade_id] = {
                                    "reasonCode": "market_data_unavailable",
                                    "error": f"Missing {' and '.join(missing)} for {instrument_name}.",
                                    "trailingActive": bool(
                                        trade.get("trailingStopLossOrder")
                                    ),
                                    "updatedAt": now.isoformat(),
                                }
                                continue
                            try:
                                units = Decimal(str(trade.get("currentUnits", "0")))
                                if not units:
                                    app.state.trailing_management_status[trade_id] = {
                                        "reasonCode": "management_error",
                                        "error": "The broker returned zero current units; protection was not evaluated.",
                                        "trailingActive": bool(
                                            trade.get("trailingStopLossOrder")
                                        ),
                                        "updatedAt": now.isoformat(),
                                    }
                                    continue
                                opened_at_value = trade.get("openTime")
                                opened_at_known = bool(opened_at_value)
                                try:
                                    opened_at = (
                                        datetime.fromisoformat(str(opened_at_value))
                                        if opened_at_value
                                        else now
                                    )
                                except ValueError:
                                    opened_at = now
                                    opened_at_known = False
                                if opened_at.tzinfo is None:
                                    opened_at = opened_at.replace(tzinfo=UTC)
                                elapsed_seconds = max(
                                    0.0, (now - opened_at).total_seconds()
                                )
                                if not quote.tradeable:
                                    app.state.trailing_management_status[trade_id] = {
                                        "reasonCode": "market_unavailable",
                                        "trailingActive": bool(trade.get("trailingStopLossOrder")),
                                        "updatedAt": now.isoformat(),
                                    }
                                    continue

                                trade_states = app.state.trailing_direction_state["trades"]
                                if not isinstance(trade_states, dict):
                                    raise RuntimeError("Trailing direction trade state is invalid")
                                existing_trade_state = trade_states.get(trade_id)
                                saved_parameters = (
                                    existing_trade_state.get("automaticTrailingParameters")
                                    if isinstance(existing_trade_state, dict)
                                    else None
                                )
                                automatic_snapshot: dict[str, object] | None = None
                                if isinstance(saved_parameters, dict):
                                    activation_offset_pips = Decimal(
                                        str(saved_parameters["activationOffsetPips"])
                                    )
                                    initial_gap_pips = Decimal(
                                        str(saved_parameters["initialGapPips"])
                                    )
                                    cycle_value = Decimal(
                                        str(saved_parameters["cycleMinutes"])
                                    )
                                    if (
                                        not activation_offset_pips.is_finite()
                                        or not Decimal(0)
                                        < activation_offset_pips
                                        <= Decimal(10000)
                                        or not initial_gap_pips.is_finite()
                                        or not Decimal(0)
                                        < initial_gap_pips
                                        <= Decimal(10000)
                                        or not cycle_value.is_finite()
                                        or cycle_value
                                        != cycle_value.to_integral_value()
                                        or cycle_value < 15
                                        or cycle_value > 4320
                                        or cycle_value % 15 != 0
                                    ):
                                        raise ValueError(
                                            "Persisted automatic trailing parameters are invalid"
                                        )
                                    cycle_minutes = int(cycle_value)
                                else:
                                    if (
                                        config["trailingParameterMode"] == "automatic"
                                        and not opened_at_known
                                    ):
                                        app.state.trailing_management_status[
                                            trade_id
                                        ] = {
                                            "reasonCode": (
                                                "automatic_trailing_profile_unavailable"
                                            ),
                                            "error": (
                                                "The broker did not provide a valid open "
                                                "time, so this trade cannot be safely "
                                                "classified for automatic trailing."
                                            ),
                                            "trailingActive": bool(
                                                trade.get("trailingStopLossOrder")
                                            ),
                                            "updatedAt": now.isoformat(),
                                        }
                                        continue
                                    use_automatic_parameters = (
                                        opened_at_known
                                        and any(
                                            opened_at
                                            >= datetime.fromisoformat(
                                                period["startedAt"]
                                            )
                                            and (
                                                period["endedAt"] is None
                                                or opened_at
                                                < datetime.fromisoformat(
                                                    period["endedAt"]
                                                )
                                            )
                                            for period in config[
                                                "_trailingAutoPeriods"
                                            ]
                                        )
                                    )
                                    if use_automatic_parameters:
                                        trade_side = "BUY" if units > 0 else "SELL"
                                        reference_price = (
                                            quote.ask if units > 0 else quote.bid
                                        )
                                        profile_cache_key = (
                                            instrument_name,
                                            trade_side,
                                        )
                                        if (
                                            profile_cache_key
                                            not in automatic_trailing_profile_cache
                                        ):
                                            try:
                                                automatic_trailing_profile_cache[
                                                    profile_cache_key
                                                ] = await live_automatic_trailing_parameters(
                                                    client,
                                                    instrument,
                                                    side=trade_side,
                                                    reference_price=reference_price,
                                                )
                                            except (
                                                AttributeError,
                                                HTTPException,
                                                InvalidOperation,
                                                OandaAPIError,
                                                OSError,
                                                TimeoutError,
                                                TypeError,
                                                ValueError,
                                            ) as exc:
                                                logger.warning(
                                                    "Automatic trailing profile unavailable "
                                                    "for %s: %s",
                                                    instrument_name,
                                                    exc,
                                                )
                                                automatic_trailing_profile_cache[
                                                    profile_cache_key
                                                ] = None
                                        parameters = automatic_trailing_profile_cache[
                                            profile_cache_key
                                        ]
                                        if parameters is None:
                                            app.state.trailing_management_status[
                                                trade_id
                                            ] = {
                                                "reasonCode": (
                                                    "automatic_trailing_profile_unavailable"
                                                ),
                                                "error": (
                                                    "Market data, completed candles, or "
                                                    "instrument metadata could not be validated; "
                                                    "existing protection was retained."
                                                ),
                                                "trailingActive": bool(
                                                    trade.get("trailingStopLossOrder")
                                                ),
                                                "updatedAt": now.isoformat(),
                                            }
                                            continue
                                        activation_offset_pips = (
                                            parameters.activation_offset_pips
                                        )
                                        initial_gap_pips = parameters.initial_gap_pips
                                        cycle_minutes = parameters.cycle_minutes
                                        automatic_snapshot = {
                                            "activationOffsetPips": format(
                                                activation_offset_pips, "f"
                                            ),
                                            "initialGapPips": format(
                                                initial_gap_pips, "f"
                                            ),
                                            "cycleMinutes": cycle_minutes,
                                            "atrM5": format(parameters.atr_m5, "f"),
                                            "atrH1": format(parameters.atr_h1, "f"),
                                            "atrD1": format(parameters.atr_d1, "f"),
                                            "smaHighH4": format(
                                                parameters.sma_high_h4, "f"
                                            ),
                                            "smaLowH4": format(
                                                parameters.sma_low_h4, "f"
                                            ),
                                            "channelPositionPercent": format(
                                                parameters.channel_position_percent,
                                                "f",
                                            ),
                                            "directionalMultiplier": format(
                                                parameters.directional_multiplier,
                                                "f",
                                            ),
                                            "referencePrice": format(
                                                parameters.reference_price, "f"
                                            ),
                                            "side": trade_side,
                                            "capturedAt": now.isoformat(),
                                        }
                                    else:
                                        activation_offset_pips = Decimal(
                                            str(config["trailingActivationOffsetPips"])
                                        )
                                        initial_gap_pips = Decimal(
                                            str(config["trailingGapPips"])
                                        )
                                        cycle_minutes = int(
                                            config["trailingTimeCycleMinutes"]
                                        )
                                profile = trailing_profile(
                                    elapsed_seconds,
                                    cycle_minutes,
                                    activation_offset_pips,
                                    initial_gap_pips,
                                )
                                profit_pips = favorable_profit_pips(
                                    trade, quote, instrument
                                )
                                try:
                                    unrealized_pl = Decimal(
                                        str(trade.get("unrealizedPL", ""))
                                    )
                                    if not unrealized_pl.is_finite():
                                        unrealized_pl = None
                                except (InvalidOperation, TypeError, ValueError):
                                    unrealized_pl = None

                                if instrument_name not in direction_frames:
                                    try:
                                        direction_frames[instrument_name] = (
                                            await trailing_filter_for_instrument(
                                                client,
                                                instrument_name,
                                            )
                                        )
                                    except (
                                        AttributeError,
                                        HTTPException,
                                        InvalidOperation,
                                        OandaAPIError,
                                        OSError,
                                        TypeError,
                                        ValueError,
                                    ) as exc:
                                        app.state.trailing_direction_retry_after[
                                            instrument_name
                                        ] = stdlib_time.monotonic() + 300
                                        logger.warning(
                                            "Global Signal extrema trailing direction unavailable "
                                            "for %s: %s",
                                            instrument_name,
                                            exc,
                                        )
                                        queue_email_notification(
                                            "trailing_direction_changed",
                                            "Global Signal trailing direction unavailable",
                                            {
                                                "Pair": instrument_name.replace("_", "/"),
                                                "Status": "Existing fixed protection retained",
                                                "Reason": str(exc),
                                            },
                                        )
                                        direction_frames[instrument_name] = None
                                filter_state = direction_frames[instrument_name]
                                current_direction = (
                                    str(filter_state["approvedSide"])
                                    if isinstance(filter_state, dict)
                                    and filter_state.get("approvedSide") in {"LONG", "SHORT"}
                                    else None
                                )
                                trade_side = "LONG" if units > 0 else "SHORT"
                                trade_state = trade_states.get(trade_id)
                                trailing_order = trade.get("trailingStopLossOrder")
                                if not isinstance(trade_state, dict):
                                    initial_phase = "trailing" if trailing_order else "waiting"
                                    previous_direction = trade_side
                                    if trailing_order and current_direction == trade_side:
                                        previous_direction = (
                                            "SHORT" if trade_side == "LONG" else "LONG"
                                        )
                                    trade_state = {
                                        "instrument": instrument_name,
                                        "side": trade_side,
                                        "phase": initial_phase,
                                        "direction": previous_direction,
                                        "directionSource": "global-signal-extrema",
                                        "fixedStopPrice": (
                                            (trade.get("stopLossOrder") or {}).get("price")
                                            if isinstance(trade.get("stopLossOrder"), dict)
                                            else None
                                        ),
                                        "startedAt": now.isoformat(),
                                    }
                                    trade_states[trade_id] = trade_state
                                    persist_trailing_direction_state()
                                elif trade_state.get("directionSource") != "global-signal-extrema":
                                    trade_state.update({
                                        "instrument": instrument_name,
                                        "side": trade_side,
                                        "phase": "trailing" if trailing_order else "waiting",
                                        "direction": (
                                            ("SHORT" if trade_side == "LONG" else "LONG")
                                            if trailing_order and current_direction == trade_side
                                            else trade_side
                                        ),
                                        "directionSource": "global-signal-extrema",
                                        "fixedStopPrice": (
                                            (trade.get("stopLossOrder") or {}).get("price")
                                            if isinstance(trade.get("stopLossOrder"), dict)
                                            else None
                                        ),
                                    })
                                    persist_trailing_direction_state()

                                if unrealized_pl is not None:
                                    prior_mfe = trade_state.get("mfe")
                                    prior_mae = trade_state.get("mae")
                                    try:
                                        mfe = Decimal(str(prior_mfe)) if prior_mfe is not None else unrealized_pl
                                        mae = Decimal(str(prior_mae)) if prior_mae is not None else unrealized_pl
                                    except (InvalidOperation, TypeError, ValueError):
                                        mfe = unrealized_pl
                                        mae = unrealized_pl
                                    trade_state.update({
                                        "mfe": format(max(mfe, unrealized_pl), "f"),
                                        "mae": format(min(mae, unrealized_pl), "f"),
                                        "mfeMaeUpdatedAt": now.isoformat(),
                                    })
                                    persist_trailing_direction_state()

                                current_loss = (
                                    unrealized_pl is not None and unrealized_pl < 0
                                )
                                global_signal_loss_pending = (
                                    trade_state.get(
                                        "globalSignalLossTrailingPending"
                                    ) is True
                                )
                                if (
                                    global_signal_loss_pending
                                    and trade_state.get(
                                        "globalSignalLossTrailingRequestAccepted"
                                    ) is True
                                    and isinstance(trailing_order, dict)
                                ):
                                    try:
                                        requested_distance = Decimal(
                                            str(
                                                trade_state.get(
                                                    "globalSignalLossTrailingRequestedDistance"
                                                )
                                            )
                                        )
                                        readback_distance = Decimal(
                                            str(trailing_order.get("distance"))
                                        )
                                        readback_stop_price = Decimal(
                                            str(trailing_order.get("trailingStopValue"))
                                        )
                                    except (InvalidOperation, TypeError, ValueError):
                                        requested_distance = Decimal(0)
                                        readback_distance = Decimal(-1)
                                        readback_stop_price = Decimal(0)
                                    if (
                                        requested_distance.is_finite()
                                        and requested_distance > 0
                                        and readback_stop_price.is_finite()
                                        and readback_stop_price > 0
                                        and readback_distance == requested_distance
                                    ):
                                        trade_state.update({
                                            "globalSignalLossTrailing": True,
                                            "globalSignalLossTrailingPending": False,
                                            "globalSignalLossTrailingStatus": "active",
                                            "globalSignalLossTrailingConfirmedAt": (
                                                now.isoformat()
                                            ),
                                            "phase": "trailing",
                                        })
                                        persist_trailing_direction_state()
                                global_signal_exit_trailing = (
                                    trade_state.get("globalSignalExitTrailing") is True
                                    and not current_loss
                                )
                                global_signal_loss_trailing = (
                                    trade_state.get("globalSignalLossTrailing") is True
                                )
                                global_signal_loss_pending = (
                                    trade_state.get(
                                        "globalSignalLossTrailingPending"
                                    ) is True
                                )
                                global_signal_loss_attempt_ready = False
                                global_signal_loss_signal_side: str | None = None
                                if (
                                    current_loss
                                    and trade_state.get("globalSignalExitTrailing") is True
                                ):
                                    trade_state["globalSignalExitTrailing"] = False
                                    trade_state[
                                        "globalSignalExitTrailingNotified"
                                    ] = False
                                    persist_trailing_direction_state()
                                virtual_stop = virtual_stop_from_trade_comment(trade)
                                if virtual_stop is not None and not isinstance(
                                    trade_state.get("virtualStopPrice"), str
                                ):
                                    virtual_stop_price, refresh_daily = virtual_stop
                                    emergency_stop_price(
                                        Decimal(str(trade.get("price", ""))),
                                        virtual_stop_price,
                                        "BUY" if units > 0 else "SELL",
                                        instrument.display_precision,
                                    )
                                    trade_state.update({
                                        "virtualStopPrice": format(
                                            virtual_stop_price, "f"
                                        ),
                                        "virtualStopDynamic": refresh_daily,
                                        "virtualStopRefreshed": not refresh_daily,
                                        "virtualStopActivated": False,
                                        "brokerEmergencyStopPrice": (
                                            (trade.get("stopLossOrder") or {}).get("price")
                                            if isinstance(trade.get("stopLossOrder"), dict)
                                            else None
                                        ),
                                    })
                                    persist_trailing_direction_state()

                                policy_signature = ":".join((
                                    str(config["globalStopLossMode"]),
                                    str(config["globalStopLossPercent"]),
                                    str(config["globalStopLossScale"]),
                                ))
                                prior_policy_signature = trade_state.get(
                                    "globalStopLossPolicySignature"
                                )
                                if (
                                    prior_policy_signature != policy_signature
                                    or not isinstance(
                                        trade_state.get("virtualStopPrice"), str
                                    )
                                    or (
                                        unrealized_pl is not None
                                        and unrealized_pl < 0
                                        and trade_state.get(
                                            "brokerStopPolicySignature"
                                        ) != policy_signature
                                    )
                                ):
                                    entry_price = Decimal(str(trade.get("price", "")))
                                    if config["globalStopLossMode"] == "automatic_ema":
                                        if instrument_name not in ema_stop_band_cache:
                                            ema_stop_band_cache[instrument_name] = (
                                                calculate_daily_ema_band(
                                                    await client.get_candles(
                                                        instrument_name,
                                                        "D",
                                                        count=31,
                                                    )
                                                )
                                            )
                                        stop_band = ema_stop_band_cache[instrument_name]
                                        stop_percent = (
                                            stop_band.range_percent
                                            * Decimal(str(config["globalStopLossScale"]))
                                        )
                                    else:
                                        stop_percent = Decimal(
                                            str(config["globalStopLossPercent"])
                                        )
                                    stop_price = calculate_percent_stop_price(
                                        instrument=instrument,
                                        side="BUY" if units > 0 else "SELL",
                                        entry_price=entry_price,
                                        stop_percent=stop_percent,
                                    )
                                    emergency_price = emergency_stop_price(
                                        entry_price,
                                        stop_price,
                                        "BUY" if units > 0 else "SELL",
                                        instrument.display_precision,
                                    )
                                    trade_state.update({
                                        "virtualStopPrice": format(stop_price, "f"),
                                        "virtualStopDynamic": False,
                                        "virtualStopRefreshed": True,
                                        "stopLossPercent": format(stop_percent, "f"),
                                        "stopLossGapPrice": format(
                                            abs(entry_price - stop_price), "f"
                                        ),
                                        "globalStopLossPolicySignature": policy_signature,
                                    })
                                    if (
                                        unrealized_pl is not None
                                        and unrealized_pl < 0
                                        and trade_state.get(
                                            "brokerStopPolicySignature"
                                        ) != policy_signature
                                    ):
                                        if virtual_stop_triggered(
                                            "BUY" if units > 0 else "SELL",
                                            quote.bid,
                                            quote.ask,
                                            stop_price,
                                        ):
                                            trade_state.update({
                                                "brokerStopPolicySignature": policy_signature,
                                                "virtualStopActivated": True,
                                                "virtualStopActivatedAt": now.isoformat(),
                                                "phase": "trailing",
                                                "emaLossTrailActive": False,
                                                "globalSignalExitTrailing": False,
                                            })
                                        else:
                                            emergency_value = format(
                                                emergency_price,
                                                f".{instrument.display_precision}f",
                                            )
                                            candidate_stop = Decimal(emergency_value)
                                            existing_protection_prices = []
                                            fixed_stop_order = trade.get("stopLossOrder")
                                            if (
                                                isinstance(fixed_stop_order, dict)
                                                and fixed_stop_order.get("price") is not None
                                            ):
                                                existing_protection_prices.append(
                                                    Decimal(str(fixed_stop_order["price"]))
                                                )
                                            existing_trailing_order = trade.get(
                                                "trailingStopLossOrder"
                                            )
                                            if (
                                                isinstance(existing_trailing_order, dict)
                                                and existing_trailing_order.get(
                                                    "trailingStopValue"
                                                ) is not None
                                            ):
                                                existing_protection_prices.append(
                                                    Decimal(
                                                        str(
                                                            existing_trailing_order[
                                                                "trailingStopValue"
                                                            ]
                                                        )
                                                    )
                                                )
                                            if any(
                                                not existing_price.is_finite()
                                                or existing_price <= 0
                                                for existing_price in existing_protection_prices
                                            ):
                                                raise ValueError(
                                                    "Broker protection price is invalid"
                                                )
                                            existing_protection_is_tighter = any(
                                                existing_price >= candidate_stop
                                                if units > 0
                                                else existing_price <= candidate_stop
                                                for existing_price in existing_protection_prices
                                            )
                                            if existing_protection_is_tighter:
                                                retained_price = (
                                                    fixed_stop_order.get("price")
                                                    if isinstance(fixed_stop_order, dict)
                                                    else None
                                                )
                                                if (
                                                    retained_price is None
                                                    and isinstance(
                                                        existing_trailing_order,
                                                        dict,
                                                    )
                                                ):
                                                    retained_price = (
                                                        existing_trailing_order.get(
                                                            "trailingStopValue"
                                                        )
                                                    )
                                                trade_state.update({
                                                    "brokerEmergencyStopPrice": (
                                                        str(retained_price)
                                                        if retained_price is not None
                                                        else None
                                                    ),
                                                    "brokerStopPolicySignature": (
                                                        policy_signature
                                                    ),
                                                })
                                            else:
                                                await client.modify_trade_orders(
                                                    trade_id,
                                                    stop_loss_price=emergency_value,
                                                )
                                                trade["stopLossOrder"] = {
                                                    "price": emergency_value
                                                }
                                                trade.pop("trailingStopLossOrder", None)
                                                trade_state.update({
                                                    "brokerEmergencyStopPrice": emergency_value,
                                                    "brokerStopPolicySignature": policy_signature,
                                                    "virtualStopActivated": False,
                                                    "phase": "waiting",
                                                    "emaLossTrailActive": False,
                                                    "globalSignalExitTrailing": False,
                                                })
                                    persist_trailing_direction_state()

                                virtual_stop_activated = (
                                    trade_state.get("virtualStopActivated") is True
                                )
                                virtual_stop_just_activated = False
                                virtual_stop_price_value = trade_state.get(
                                    "virtualStopPrice"
                                )
                                virtual_stop_price = None
                                if virtual_stop_price_value is not None:
                                    virtual_stop_price = Decimal(
                                        str(virtual_stop_price_value)
                                    )
                                    if (
                                        not virtual_stop_price.is_finite()
                                        or virtual_stop_price <= 0
                                    ):
                                        raise ValueError(
                                            "Persisted bot stop trigger is invalid"
                                        )
                                if (
                                    virtual_stop_price is not None
                                    and not virtual_stop_activated
                                    and virtual_stop_triggered(
                                        "BUY" if units > 0 else "SELL",
                                        quote.bid,
                                        quote.ask,
                                        virtual_stop_price,
                                    )
                                ):
                                    virtual_stop_activated = True
                                    virtual_stop_just_activated = True
                                    trade_state.update({
                                        "virtualStopActivated": True,
                                        "virtualStopActivatedAt": now.isoformat(),
                                        "phase": "trailing",
                                    })
                                    persist_trailing_direction_state()

                                loss_ema_state: dict[str, str | bool] | None = None
                                loss_ema_trailing_active = False
                                if (
                                    current_loss
                                    and virtual_stop_price is not None
                                    and not virtual_stop_activated
                                ):
                                    global_signal = validate_global_signal_settings(
                                        config
                                    )
                                    primary_timeframe = global_signal[
                                        "primary_timeframe"
                                    ]
                                    loss_ema_key = (
                                        instrument_name,
                                        primary_timeframe,
                                    )
                                    if loss_ema_key not in loss_ema_state_cache:
                                        loss_ema_state_cache[loss_ema_key] = (
                                            await loss_ema_close_state(
                                                client,
                                                instrument_name,
                                                trade_side,
                                                primary_timeframe,
                                            )
                                        )
                                    loss_ema_state = loss_ema_state_cache[
                                        loss_ema_key
                                    ]
                                    loss_ema_trailing_active = (
                                        loss_ema_state.get("active") is True
                                    )
                                    trade_state.update({
                                        "emaCloseConditionActive": (
                                            loss_ema_trailing_active
                                        ),
                                        "emaCloseValue": loss_ema_state.get(
                                            "emaClose"
                                        ),
                                        "emaCloseCandleTime": loss_ema_state.get(
                                            "candleTime"
                                        ),
                                        "emaCloseTimeframe": primary_timeframe,
                                    })
                                elif current_loss:
                                    trade_state["emaCloseConditionActive"] = False

                                if automatic_snapshot is not None:
                                    trade_state["automaticTrailingParameters"] = (
                                        automatic_snapshot
                                    )
                                    persist_trailing_direction_state()

                                previous_peak_value = trade_state.get("bestFavorablePrice")
                                previous_peak = None
                                if previous_peak_value is not None:
                                    try:
                                        candidate_peak = Decimal(str(previous_peak_value))
                                        if candidate_peak.is_finite() and candidate_peak > 0:
                                            previous_peak = candidate_peak
                                    except (InvalidOperation, TypeError, ValueError):
                                        previous_peak = None
                                history_was_initialized = (
                                    trade_state.get("peakHistoryInitialized") is True
                                    and previous_peak is not None
                                    and trade_state.get("peakMonitorEpoch")
                                    == app.state.trailing_monitor_epoch
                                )
                                candle_price_component = "B" if units > 0 else "A"
                                peak_candles: list[OandaCandle] = []
                                peak_history_available = history_was_initialized
                                try:
                                    if history_was_initialized:
                                        peak_key = (
                                            instrument_name,
                                            candle_price_component,
                                        )
                                        if peak_key not in peak_candle_cache:
                                            peak_candle_cache[peak_key] = (
                                                await client.get_candles(
                                                    instrument_name,
                                                    "M5",
                                                    count=2,
                                                    price=candle_price_component,
                                                )
                                            )
                                        peak_candles = peak_candle_cache[peak_key]
                                    else:
                                        peak_candles = await client.get_candles(
                                            instrument_name,
                                            favorable_peak_granularity(elapsed_seconds),
                                            from_time=opened_at.isoformat(),
                                            to_time=now.isoformat(),
                                            price=candle_price_component,
                                        )
                                        peak_history_available = bool(peak_candles)
                                except (
                                    OandaAPIError,
                                    OSError,
                                    TypeError,
                                    ValueError,
                                ) as exc:
                                    logger.warning(
                                        "Could not refresh favorable-price history for "
                                        "broker trade %s: %s",
                                        trade_id,
                                        exc,
                                    )
                                executable_price = quote.bid if units > 0 else quote.ask
                                candle_extremes = candle_extremes_after_open(
                                    peak_candles,
                                    trade_side,
                                    opened_at,
                                )
                                best_price = best_favorable_price(
                                    trade_side,
                                    executable_price,
                                    candle_extremes,
                                    previous_peak,
                                )
                                formatted_best_price = format(
                                    best_price,
                                    f".{instrument.display_precision}f",
                                )
                                peak_state_changed = (
                                    str(previous_peak_value or "") != formatted_best_price
                                    or trade_state.get("peakHistoryInitialized")
                                    is not peak_history_available
                                    or (
                                        peak_history_available
                                        and trade_state.get("peakMonitorEpoch")
                                        != app.state.trailing_monitor_epoch
                                    )
                                )
                                trade_state["bestFavorablePrice"] = formatted_best_price
                                trade_state["peakHistoryInitialized"] = (
                                    peak_history_available
                                )
                                if peak_history_available:
                                    trade_state["peakMonitorEpoch"] = (
                                        app.state.trailing_monitor_epoch
                                    )

                                phase = str(trade_state.get("phase", "waiting"))
                                previous_direction = trade_state.get("direction")
                                activation_offset_pips = profile.activation_offset_pips
                                profit_trailing_active = (
                                    profit_pips >= activation_offset_pips
                                )
                                action = trailing_direction_action(
                                    trade_side,
                                    str(previous_direction) if previous_direction else None,
                                    current_direction,
                                    phase,
                                    profit_pips,
                                )
                                previous_ema_loss_trail_active = (
                                    trade_state.get("emaLossTrailActive") is True
                                )
                                if current_loss:
                                    action = None
                                    if not virtual_stop_activated:
                                        if loss_ema_trailing_active:
                                            if not previous_ema_loss_trail_active:
                                                action = (
                                                    "resume"
                                                    if phase == "paused"
                                                    else "activate"
                                                )
                                        elif (
                                            previous_ema_loss_trail_active
                                            and isinstance(trailing_order, dict)
                                            and not profit_trailing_active
                                        ):
                                            action = "pause"
                                if (
                                    current_loss
                                    and not virtual_stop_activated
                                    and not global_signal_exit_trailing
                                    and not global_signal_loss_trailing
                                    and not global_signal_loss_pending
                                    and phase in {"waiting", "pending"}
                                    and opened_at_known
                                    and isinstance(filter_state, dict)
                                    and filter_state.get("lossTrailingEnabled") is True
                                    and filter_state.get("transitionSide")
                                    == ("SHORT" if trade_side == "LONG" else "LONG")
                                    and isinstance(filter_state.get("transitionTime"), str)
                                ):
                                    try:
                                        loss_signal_time = datetime.fromisoformat(
                                            str(filter_state["transitionTime"])
                                        )
                                    except ValueError:
                                        loss_signal_time = None
                                    if loss_signal_time is not None:
                                        if loss_signal_time.tzinfo is None:
                                            loss_signal_time = loss_signal_time.replace(
                                                tzinfo=UTC
                                            )
                                        if opened_at.tzinfo is None:
                                            opened_at = opened_at.replace(tzinfo=UTC)
                                        if (
                                            opened_at < loss_signal_time <= now
                                            and trailing_direction_action(
                                                trade_side,
                                                str(previous_direction)
                                                if previous_direction
                                                else None,
                                                str(filter_state["transitionSide"]),
                                                phase,
                                                profit_pips,
                                            )
                                            == "activate"
                                        ):
                                            global_signal_loss_signal_side = str(
                                                filter_state["transitionSide"]
                                            )
                                            trade_state.update({
                                                "globalSignalLossTrailing": False,
                                                "globalSignalLossTrailingPending": True,
                                                "globalSignalLossTrailingStatus": (
                                                    "awaiting_safe_tightening"
                                                ),
                                                "globalSignalLossTrailingSignalSide": (
                                                    global_signal_loss_signal_side
                                                ),
                                                "globalSignalLossTrailingSignalTime": (
                                                    loss_signal_time.isoformat()
                                                ),
                                                "globalSignalLossTrailingAttemptCount": 0,
                                                "globalSignalLossTrailingRequestAccepted": (
                                                    False
                                                ),
                                                "globalSignalLossTrailingRetryAfter": None,
                                                "globalSignalLossTrailingRequestedDistance": (
                                                    None
                                                ),
                                            })
                                            global_signal_loss_pending = True
                                            persist_trailing_direction_state()
                                loss_trailing_attempt_count = trade_state.get(
                                    "globalSignalLossTrailingAttemptCount",
                                    0,
                                )
                                if (
                                    isinstance(loss_trailing_attempt_count, bool)
                                    or not isinstance(loss_trailing_attempt_count, int)
                                    or loss_trailing_attempt_count < 0
                                ):
                                    loss_trailing_attempt_count = 0
                                retry_after = None
                                retry_after_value = trade_state.get(
                                    "globalSignalLossTrailingRetryAfter"
                                )
                                if isinstance(retry_after_value, str):
                                    try:
                                        retry_after = datetime.fromisoformat(
                                            retry_after_value
                                        )
                                    except ValueError:
                                        retry_after = None
                                    if retry_after is not None and retry_after.tzinfo is None:
                                        retry_after = retry_after.replace(tzinfo=UTC)
                                request_accepted = (
                                    trade_state.get(
                                        "globalSignalLossTrailingRequestAccepted"
                                    ) is True
                                )
                                if global_signal_loss_pending:
                                    if (
                                        not current_loss
                                        and not request_accepted
                                    ):
                                        trade_state.update({
                                            "globalSignalLossTrailingPending": False,
                                            "globalSignalLossTrailingStatus": (
                                                "cancelled_loss_recovered"
                                            ),
                                        })
                                        global_signal_loss_pending = False
                                    elif (
                                        virtual_stop_activated
                                        and not request_accepted
                                    ):
                                        trade_state.update({
                                            "globalSignalLossTrailingPending": False,
                                            "globalSignalLossTrailingStatus": (
                                                "superseded_by_virtual_stop"
                                            ),
                                        })
                                        global_signal_loss_pending = False
                                    elif (
                                        current_loss
                                        and profit_pips <= Decimal(-50)
                                    ):
                                        trade_state.update({
                                            "globalSignalLossTrailingPending": False,
                                            "globalSignalLossTrailingStatus": (
                                                "loss_limit_exceeded"
                                            ),
                                        })
                                        global_signal_loss_pending = False
                                    elif loss_trailing_attempt_count >= (
                                        GLOBAL_SIGNAL_LOSS_TRAILING_MAX_ATTEMPTS
                                    ):
                                        trade_state[
                                            "globalSignalLossTrailingStatus"
                                        ] = (
                                            "readback_timeout"
                                            if request_accepted
                                            else "retry_limit_reached"
                                        )
                                    elif (
                                        current_loss
                                        and not virtual_stop_activated
                                        and phase in {"waiting", "pending"}
                                        and (
                                            retry_after is None
                                            or retry_after <= now
                                        )
                                    ):
                                        global_signal_loss_attempt_ready = True
                                    if global_signal_loss_attempt_ready:
                                        action = "activate"
                                    elif global_signal_loss_pending:
                                        action = None
                                    persist_trailing_direction_state()
                                if global_signal_exit_trailing:
                                    action = None
                                global_signal_exit_notification_changed = False
                                if virtual_stop_activated:
                                    action = None
                                if profit_trailing_active and action == "pause":
                                    action = None
                                if (
                                    not profit_trailing_active
                                    and phase == "pending"
                                    and current_direction == trade_side
                                    and not virtual_stop_activated
                                    and not global_signal_exit_trailing
                                    and not global_signal_loss_trailing
                                    and not global_signal_loss_pending
                                ):
                                    trade_state["phase"] = "waiting"
                                    phase = "waiting"
                                    action = None
                                    queue_email_notification(
                                        "trailing_direction_changed",
                                        "Trailing activation cancelled",
                                        {
                                            "Pair": instrument_name.replace("_", "/"),
                                            "Trade ID": trade_id,
                                            "Direction": current_direction,
                                            "Status": "Waiting for another adverse reversal",
                                        },
                                    )

                                peak_protection_reason = None
                                cycle_complete = elapsed_seconds >= cycle_minutes * 60
                                peak_decision = (
                                    near_peak_profit_protection(
                                        trade,
                                        quote,
                                        instrument,
                                        best_price,
                                        unrealized_pl,
                                        cycle_complete=cycle_complete,
                                    )
                                    if peak_history_available
                                    and not global_signal_exit_trailing
                                    else None
                                )
                                if peak_decision is not None:
                                    peak_details = {
                                        "tradeId": trade_id,
                                        "instrument": instrument_name,
                                        "side": trade_side,
                                        "bestFavorablePrice": str(best_price),
                                        "profitPips": str(profit_pips),
                                        "distanceToBestPricePips": str(
                                            peak_decision.distance_to_peak_pips
                                        ),
                                        "minimumTrailingDistance": str(
                                            peak_decision.minimum_distance
                                        ),
                                    }
                                    if peak_decision.action == "close":
                                        await close_near_peak_profitable_trade(
                                            client,
                                            trade_id,
                                            instrument_name,
                                            instrument,
                                            trade_side,
                                            best_price,
                                            profit_pips,
                                            peak_decision,
                                            now,
                                            "Minimum broker trailing distance cannot lock profit",
                                        )
                                        continue
                                    if peak_decision.action == "trail":
                                        trailing_distance = (
                                            instrument.format_trailing_stop_distance(
                                                peak_decision.minimum_distance
                                            )
                                        )
                                        try:
                                            await client.modify_trade_orders(
                                                trade_id,
                                                trailing_stop_loss_distance=trailing_distance,
                                                instrument=instrument_name,
                                            )
                                        except OandaAPIError as exc:
                                            if not str(exc).startswith("OANDA 400:"):
                                                raise
                                            if not cycle_complete:
                                                raise
                                            await close_near_peak_profitable_trade(
                                                client,
                                                trade_id,
                                                instrument_name,
                                                instrument,
                                                trade_side,
                                                best_price,
                                                profit_pips,
                                                peak_decision,
                                                now,
                                                f"Broker rejected minimum-distance trailing protection: {exc}",
                                            )
                                            continue
                                        trade_state["phase"] = "trailing"
                                        trade_state["direction"] = current_direction or trade_side
                                        app.state.trailing_management_status[trade_id] = {
                                            "reasonCode": "peak_profit_trailing_active",
                                            "tradeSide": trade_side,
                                            "approvedSide": current_direction,
                                            "profitPips": str(profit_pips),
                                            "bestFavorablePrice": str(best_price),
                                            "distanceToBestPricePips": str(
                                                peak_decision.distance_to_peak_pips
                                            ),
                                            "minimumTrailingDistancePips": str(
                                                peak_decision.minimum_distance
                                                / instrument.pip_size
                                            ),
                                            "brokerGapPips": str(
                                                peak_decision.minimum_distance
                                                / instrument.pip_size
                                            ),
                                            "trailingActive": True,
                                            "stopLossPrice": (
                                                str(peak_decision.stop_price)
                                                if peak_decision.stop_price is not None
                                                else None
                                            ),
                                            "updatedAt": now.isoformat(),
                                        }
                                        record_audit_event(
                                            "positions.trailing_near_peak.trailing_stop",
                                            details=peak_details,
                                            username="system",
                                            role="system",
                                            allowed=True,
                                        )
                                        persist_trailing_direction_state()
                                        continue
                                    peak_protection_reason = (
                                        "peak_profit_waiting_cycle"
                                        if peak_decision.action == "wait"
                                        else "peak_profit_already_protected"
                                    )

                                should_trail = (
                                    global_signal_exit_trailing
                                    or global_signal_loss_trailing
                                    or (
                                        global_signal_loss_pending
                                        and global_signal_loss_attempt_ready
                                    )
                                    or virtual_stop_activated
                                    or (
                                        current_loss
                                        and loss_ema_trailing_active
                                        and not virtual_stop_activated
                                    )
                                    or profit_trailing_active
                                    or action in {"activate", "resume"}
                                    or (
                                        phase == "trailing"
                                        and current_direction
                                        == ("SHORT" if trade_side == "LONG" else "LONG")
                                    )
                                )
                                candles: pd.DataFrame | None = None
                                if should_trail:
                                    if instrument_name not in candle_frames:
                                        candle_frames[instrument_name] = completed_candle_frame(
                                            await client.get_candles(
                                                instrument_name,
                                                "M5",
                                                count=30,
                                            )
                                        )
                                    candles = candle_frames[instrument_name]
                                loss_trailing_distance = None
                                if (
                                    current_loss
                                    and not profit_trailing_active
                                    and (
                                        virtual_stop_activated
                                        or loss_ema_trailing_active
                                    )
                                ):
                                    gap_value = trade_state.get("stopLossGapPrice")
                                    if gap_value is not None:
                                        loss_trailing_distance = Decimal(
                                            str(gap_value)
                                        )
                                        if (
                                            not loss_trailing_distance.is_finite()
                                            or loss_trailing_distance <= 0
                                        ):
                                            raise ValueError(
                                                "Persisted loss-trailing distance is invalid"
                                            )
                                update = position_protection_update(
                                    trade,
                                    quote,
                                    instrument,
                                    candles,
                                    profile=profile,
                                    trailing_active=should_trail,
                                    trailing_distance_override=loss_trailing_distance,
                                )
                                if action == "pause" and not profit_trailing_active:
                                    if not isinstance(trailing_order, dict):
                                        raise ValueError(
                                            "Active trailing order is missing while pausing"
                                        )
                                    frozen_stop = Decimal(
                                        str(trailing_order.get("trailingStopValue", ""))
                                    )
                                    if not frozen_stop.is_finite() or frozen_stop <= 0:
                                        raise ValueError(
                                            "Active trailing stop has no valid stop price to freeze"
                                        )
                                    fixed_stop_value = format(
                                        frozen_stop,
                                        f".{instrument.display_precision}f",
                                    )
                                    await client.modify_trade_orders(
                                        trade_id,
                                        stop_loss_price=fixed_stop_value,
                                    )
                                    trade_state["phase"] = "paused"
                                    trade_state["fixedStopPrice"] = fixed_stop_value
                                    trade_state["emaLossTrailActive"] = False
                                    action_title = (
                                        "EMA Close loss trailing paused at fixed protection"
                                        if current_loss
                                        else "Trailing stop paused at fixed protection"
                                    )
                                    action_status = "Paused"
                                elif should_trail and update is not None:
                                    if update.kind != "trailing":
                                        raise RuntimeError(
                                            "Trailing activation returned fixed protection"
                                        )
                                    if (
                                        global_signal_loss_pending
                                        and global_signal_loss_attempt_ready
                                    ):
                                        try:
                                            await client.modify_trade_orders(
                                                trade_id,
                                                trailing_stop_loss_distance=update.value,
                                                instrument=instrument_name,
                                            )
                                        except OandaAPIError as exc:
                                            loss_trailing_attempt_count += 1
                                            trade_state.update({
                                                "globalSignalLossTrailingAttemptCount": (
                                                    loss_trailing_attempt_count
                                                ),
                                                "globalSignalLossTrailingRetryAfter": (
                                                    (
                                                        now
                                                        + timedelta(
                                                            seconds=(
                                                                GLOBAL_SIGNAL_LOSS_TRAILING_RETRY_SECONDS
                                                            )
                                                        )
                                                    ).isoformat()
                                                ),
                                                "globalSignalLossTrailingStatus": (
                                                    "retry_wait"
                                                    if loss_trailing_attempt_count
                                                    < GLOBAL_SIGNAL_LOSS_TRAILING_MAX_ATTEMPTS
                                                    else (
                                                        "readback_timeout"
                                                        if request_accepted
                                                        else "retry_limit_reached"
                                                    )
                                                ),
                                                "globalSignalLossTrailingLastError": (
                                                    str(exc)
                                                ),
                                                "phase": "pending",
                                            })
                                            action_title = (
                                                "Global Signal loss trailing update rejected"
                                            )
                                            action_status = (
                                                "Broker rejected this retry; an earlier "
                                                "accepted modification remains unconfirmed. "
                                                "Verify broker orders; retry is delayed."
                                                if request_accepted
                                                else "Broker rejected the update; "
                                                "last-observed protection is retained. "
                                                "Retry is delayed."
                                            )
                                        else:
                                            loss_trailing_attempt_count += 1
                                            trade_state.update({
                                                "globalSignalLossTrailingAttemptCount": (
                                                    loss_trailing_attempt_count
                                                ),
                                                "globalSignalLossTrailingRequestAccepted": (
                                                    True
                                                ),
                                                "globalSignalLossTrailingRequestedDistance": (
                                                    update.value
                                                ),
                                                "globalSignalLossTrailingRequestAt": (
                                                    now.isoformat()
                                                ),
                                                "globalSignalLossTrailingRetryAfter": (
                                                    (
                                                        now
                                                        + timedelta(
                                                            seconds=(
                                                                GLOBAL_SIGNAL_LOSS_TRAILING_RETRY_SECONDS
                                                            )
                                                        )
                                                    ).isoformat()
                                                ),
                                                "globalSignalLossTrailingStatus": (
                                                    "request_pending_readback"
                                                ),
                                                "globalSignalLossTrailingLastError": None,
                                                "phase": "pending",
                                            })
                                            action_title = (
                                                "Global Signal loss trailing update requested"
                                            )
                                            action_status = (
                                                "Broker accepted the request; awaiting open-trade "
                                                "readback. Broker protection state is unconfirmed; "
                                                "verify broker orders before assuming the fixed "
                                                "stop remains. Trailing is not confirmed active."
                                            )
                                        global_signal_loss_attempt_ready = False
                                        persist_trailing_direction_state()
                                    else:
                                        await client.modify_trade_orders(
                                            trade_id,
                                            trailing_stop_loss_distance=update.value,
                                            instrument=instrument_name,
                                        )
                                        trade_state["phase"] = "trailing"
                                        if current_loss and not virtual_stop_activated:
                                            trade_state["emaLossTrailActive"] = (
                                                loss_ema_trailing_active
                                            )
                                        action_title = (
                                            "EMA Close loss trailing activated"
                                            if current_loss
                                            and loss_ema_trailing_active
                                            and not virtual_stop_activated
                                            else "Profit trailing stop activated"
                                            if profit_trailing_active and action is None
                                            else
                                            "Trailing stop resumed after adverse reversal"
                                            if action == "resume"
                                            else "Trailing stop activated after adverse reversal"
                                            if action == "activate"
                                            else ""
                                        )
                                        action_status = "Active"
                                elif should_trail and action in {"activate", "resume"}:
                                    trade_state["phase"] = "pending"
                                    if global_signal_loss_pending:
                                        if (
                                            not trade_state.get(
                                                "globalSignalLossTrailingRequestAccepted"
                                            )
                                        ):
                                            trade_state[
                                                "globalSignalLossTrailingStatus"
                                            ] = "awaiting_safe_tightening"
                                        action_status = (
                                            "No safe candidate is available; no new broker "
                                            "modification was sent. Last-observed protection "
                                            "is unchanged."
                                            if not trade_state.get(
                                                "globalSignalLossTrailingRequestAccepted"
                                            )
                                            else "No safe candidate is available this cycle; "
                                            "an earlier accepted modification remains "
                                            "unconfirmed. Verify broker orders."
                                        )
                                        persist_trailing_direction_state()
                                    if current_loss and loss_ema_trailing_active:
                                        trade_state["emaLossTrailActive"] = True
                                    action_title = (
                                        "Global Signal loss trailing waiting for safe tightening"
                                        if global_signal_loss_pending
                                        else "EMA Close loss trailing waiting for safe activation"
                                        if current_loss and loss_ema_trailing_active
                                        else "Trailing activation waiting for protected level"
                                        if phase != "pending"
                                        else ""
                                    )
                                    action_status = (
                                        "Waiting for a safely tighter stop; "
                                        "existing protection remains in place"
                                        if global_signal_loss_pending
                                        else (
                                            "Adverse direction detected; existing fixed stop "
                                            "retained"
                                        )
                                    )
                                else:
                                    update = position_protection_update(
                                        trade,
                                        quote,
                                        instrument,
                                        None,
                                        profile=profile,
                                    )
                                    action_title = ""
                                    action_status = ""
                                    if update is not None:
                                        await client.modify_trade_orders(
                                            trade_id,
                                            stop_loss_price=update.value,
                                        )
                                        trade_state["fixedStopPrice"] = update.value

                                if current_direction is not None:
                                    trade_state["direction"] = current_direction
                                effective_trailing_active = (
                                    bool(trailing_order)
                                    and action != "pause"
                                ) or (
                                    should_trail
                                    and update is not None
                                    and update.kind == "trailing"
                                    and not (
                                        global_signal_loss_pending
                                        and not isinstance(trailing_order, dict)
                                    )
                                )
                                if global_signal_exit_trailing:
                                    if effective_trailing_active:
                                        if (
                                            trade_state.get(
                                                "globalSignalExitTrailingNotified"
                                            )
                                            is not True
                                        ):
                                            action_title = (
                                                "Trailing stop activated after Global Signal reversal"
                                            )
                                            action_status = (
                                                "Account-wide trailing is active; "
                                                "the position remains open until its stop is reached"
                                            )
                                            trade_state[
                                                "globalSignalExitTrailingNotified"
                                            ] = True
                                            global_signal_exit_notification_changed = True
                                        else:
                                            action_title = ""
                                            action_status = (
                                                "Global Signal reversal trailing stop is active"
                                            )
                                    else:
                                        action_title = ""
                                        action_status = (
                                            "Global Signal reversal received; waiting for "
                                            "trailing protection to activate safely"
                                        )
                                elif global_signal_loss_pending:
                                    loss_pending_status = str(
                                        trade_state.get(
                                            "globalSignalLossTrailingStatus",
                                            "awaiting_safe_tightening",
                                        )
                                    )
                                    if loss_pending_status in {
                                        "readback_timeout",
                                        "retry_limit_reached",
                                    }:
                                        action_title = (
                                            "Global Signal loss trailing needs review"
                                        )
                                        action_status = (
                                            "Retries ended without confirming open-trade "
                                            "readback; broker protection state is unconfirmed. "
                                            "Verify broker orders; trailing is not confirmed."
                                            if trade_state.get(
                                                "globalSignalLossTrailingRequestAccepted"
                                            )
                                            else "Retries ended after broker rejections; "
                                            "last-observed protection is retained and trailing "
                                            "is not confirmed."
                                        )
                                    elif loss_pending_status == "request_pending_readback":
                                        action_title = (
                                            "Global Signal loss trailing request pending"
                                        )
                                        action_status = (
                                            "Awaiting open-trade readback; broker protection "
                                            "state is unconfirmed. Verify broker orders; trailing "
                                            "is not confirmed active."
                                        )
                                    elif loss_pending_status == "retry_wait":
                                        action_title = (
                                            "Global Signal loss trailing retry delayed"
                                        )
                                        action_status = (
                                            "Broker rejected this retry; an earlier accepted "
                                            "modification remains unconfirmed. Verify broker "
                                            "orders; retry is delayed."
                                            if trade_state.get(
                                                "globalSignalLossTrailingRequestAccepted"
                                            )
                                            else "Broker rejected the update; last-observed "
                                            "protection is retained during the bounded retry "
                                            "delay."
                                        )
                                    else:
                                        action_title = (
                                            "Global Signal loss trailing waiting for safe "
                                            "tightening"
                                        )
                                        action_status = (
                                            "No safe candidate yet; no broker modification "
                                            "was sent. Last-observed protection is unchanged "
                                            "and will be rechecked."
                                        )
                                if virtual_stop_just_activated:
                                    action_title = (
                                        "Bot stop trigger reached; broker trailing activated"
                                        if effective_trailing_active
                                        else "Bot stop trigger reached; waiting to activate broker trailing"
                                    )
                                    action_status = (
                                        "Account-wide trailing is active"
                                        if effective_trailing_active
                                        else "Emergency broker stop retained until trailing can safely activate"
                                    )
                                broker_gap_pips = None
                                if effective_trailing_active:
                                    broker_distance = (
                                        update.value
                                        if update is not None and update.kind == "trailing"
                                        else (trailing_order or {}).get("distance")
                                    )
                                    if broker_distance is not None:
                                        broker_gap_pips = (
                                            Decimal(str(broker_distance))
                                            / instrument.pip_size
                                        )
                                if virtual_stop_activated:
                                    reason_code = (
                                        "virtual_stop_trailing_active"
                                        if effective_trailing_active
                                        else "virtual_stop_trailing_pending"
                                    )
                                elif global_signal_exit_trailing:
                                    reason_code = (
                                        "global_signal_reversal_trailing_active"
                                        if effective_trailing_active
                                        else "global_signal_reversal_trailing_pending"
                                    )
                                elif global_signal_loss_pending:
                                    reason_code = (
                                        "global_signal_loss_trailing_error"
                                        if trade_state.get(
                                            "globalSignalLossTrailingStatus"
                                        ) in {
                                            "readback_timeout",
                                            "retry_limit_reached",
                                        }
                                        else "global_signal_loss_trailing_pending"
                                    )
                                elif global_signal_loss_trailing:
                                    reason_code = "global_signal_loss_trailing_active"
                                elif (
                                    current_loss
                                    and not profit_trailing_active
                                    and loss_ema_state is not None
                                ):
                                    if loss_ema_trailing_active:
                                        reason_code = (
                                            "ema_close_loss_trailing_active"
                                            if effective_trailing_active
                                            else "ema_close_loss_trailing_pending"
                                        )
                                    else:
                                        reason_code = "ema_close_loss_trailing_paused"
                                elif (
                                    virtual_stop_price is not None
                                    and not effective_trailing_active
                                    and not profit_trailing_active
                                ):
                                    reason_code = "virtual_stop_waiting"
                                elif effective_trailing_active:
                                    if profit_pips >= activation_offset_pips:
                                        reason_code = "profit_trailing_active"
                                    elif current_direction == (
                                        "SHORT" if trade_side == "LONG" else "LONG"
                                    ):
                                        reason_code = "loss_trailing_active"
                                    else:
                                        reason_code = "existing_trailing_active"
                                elif profit_pips > 0 and profit_pips < activation_offset_pips:
                                    reason_code = "profit_waiting_offset"
                                elif profit_pips >= activation_offset_pips:
                                    reason_code = "profit_trailing_pending"
                                elif filter_state is None:
                                    reason_code = "loss_filter_unavailable"
                                elif not filter_state.get("enabled"):
                                    reason_code = "loss_filter_disabled"
                                elif current_direction is None:
                                    reason_code = "loss_waiting_approval"
                                elif current_direction == trade_side:
                                    reason_code = "loss_waiting_reversal"
                                elif profit_pips <= Decimal(-50):
                                    reason_code = "loss_limit_exceeded"
                                else:
                                    reason_code = "loss_reversal_pending"
                                if peak_protection_reason is not None:
                                    reason_code = peak_protection_reason
                                trailing_management_status = {
                                    "reasonCode": reason_code,
                                    "tradeSide": trade_side,
                                    "approvedSide": current_direction,
                                    "filterSource": (
                                        filter_state.get("source")
                                        if isinstance(filter_state, dict)
                                        else None
                                    ),
                                    "filterEnabled": bool(
                                        isinstance(filter_state, dict)
                                        and filter_state.get("enabled")
                                    ),
                                    "filterAvailable": filter_state is not None,
                                    "profitPips": str(profit_pips),
                                    "bestFavorablePrice": str(best_price),
                                    "peakHistoryAvailable": peak_history_available,
                                    "distanceToBestPricePips": str(
                                        max(
                                            Decimal(0),
                                            (
                                                best_price - executable_price
                                                if units > 0
                                                else executable_price - best_price
                                            ),
                                        )
                                        / instrument.pip_size
                                    ),
                                    "activationOffsetPips": str(activation_offset_pips),
                                    "gapPips": str(profile.gap_pips),
                                    "brokerGapPips": (
                                        str(broker_gap_pips)
                                        if broker_gap_pips is not None
                                        else None
                                    ),
                                    "timeMultiplier": str(profile.time_multiplier),
                                    "maximumLossPips": "50",
                                    "trailingActive": effective_trailing_active,
                                    "virtualStopPrice": (
                                        str(virtual_stop_price)
                                        if virtual_stop_price is not None
                                        else None
                                    ),
                                    "virtualStopActivated": virtual_stop_activated,
                                    "stopLossPolicyMode": config[
                                        "globalStopLossMode"
                                    ],
                                    "lossStopPercent": trade_state.get(
                                        "stopLossPercent"
                                    ),
                                    "lossTrailingGapPrice": trade_state.get(
                                        "stopLossGapPrice"
                                    ),
                                    "lossTrailingSource": (
                                        "virtual_stop"
                                        if virtual_stop_activated
                                        else "ema_close"
                                        if loss_ema_trailing_active
                                        else None
                                    ),
                                    "emaCloseConditionActive": (
                                        loss_ema_trailing_active
                                    ),
                                    "emaCloseValue": (
                                        loss_ema_state.get("emaClose")
                                        if loss_ema_state is not None
                                        else trade_state.get("emaCloseValue")
                                    ),
                                    "emaCloseTimeframe": (
                                        loss_ema_state.get("timeframe")
                                        if loss_ema_state is not None
                                        else trade_state.get("emaCloseTimeframe")
                                    ),
                                    "emaCloseCandleTime": (
                                        loss_ema_state.get("candleTime")
                                        if loss_ema_state is not None
                                        else trade_state.get("emaCloseCandleTime")
                                    ),
                                    "virtualStopDynamic": (
                                        trade_state.get("virtualStopDynamic") is True
                                    ),
                                    "virtualStopRefreshed": (
                                        trade_state.get("virtualStopRefreshed") is True
                                    ),
                                    "globalSignalExitTrailing": (
                                        global_signal_exit_trailing
                                    ),
                                    "globalSignalExitSignalSide": trade_state.get(
                                        "globalSignalExitSignalSide"
                                    ),
                                    "globalSignalExitSignalTime": trade_state.get(
                                        "globalSignalExitSignalTime"
                                    ),
                                    "globalSignalLossTrailing": (
                                        global_signal_loss_trailing
                                    ),
                                    "globalSignalLossTrailingPending": (
                                        global_signal_loss_pending
                                    ),
                                    "globalSignalLossTrailingStatus": (
                                        trade_state.get(
                                            "globalSignalLossTrailingStatus"
                                        )
                                    ),
                                    "globalSignalLossTrailingProtectionState": (
                                        "confirmed"
                                        if global_signal_loss_trailing
                                        else "unconfirmed"
                                        if global_signal_loss_pending
                                        and trade_state.get(
                                            "globalSignalLossTrailingRequestAccepted"
                                        ) is True
                                        else "last_observed_retained"
                                        if global_signal_loss_pending
                                        else None
                                    ),
                                    "globalSignalLossTrailingAttemptCount": (
                                        loss_trailing_attempt_count
                                    ),
                                    "globalSignalLossTrailingConfirmedAt": (
                                        trade_state.get(
                                            "globalSignalLossTrailingConfirmedAt"
                                        )
                                    ),
                                    "globalSignalLossSignalSide": trade_state.get(
                                        "globalSignalLossTrailingSignalSide",
                                        trade_state.get("globalSignalLossSignalSide"),
                                    ),
                                    "globalSignalLossSignalTime": trade_state.get(
                                        "globalSignalLossTrailingSignalTime",
                                        trade_state.get("globalSignalLossSignalTime"),
                                    ),
                                    "emergencyStopPrice": trade_state.get(
                                        "brokerEmergencyStopPrice"
                                    ),
                                    "stopLossPrice": (
                                        (trailing_order or {}).get("trailingStopValue")
                                        if effective_trailing_active
                                        else (trade.get("stopLossOrder") or {}).get("price")
                                    ),
                                    "updatedAt": now.isoformat(),
                                }
                                app.state.trailing_management_status[trade_id] = (
                                    trailing_management_status
                                )
                                if action == "pause" or (
                                    should_trail
                                    and update is not None
                                    and update.kind == "trailing"
                                ):
                                    record_audit_event(
                                        "positions.trailing_direction.change",
                                        details={
                                            "tradeId": trade_id,
                                            "instrument": instrument_name,
                                            "action": action or "update",
                                            "direction": current_direction,
                                            "profitPips": str(profit_pips),
                                            "filterSource": (
                                                filter_state.get("source")
                                                if isinstance(filter_state, dict)
                                                else "unavailable"
                                            ),
                                        },
                                        username="system",
                                        role="system",
                                        allowed=True,
                                    )
                                    persist_trailing_direction_state()
                                elif (
                                    trade_state.get("direction") != previous_direction
                                    or peak_state_changed
                                    or global_signal_exit_notification_changed
                                ):
                                    persist_trailing_direction_state()
                                if action_title:
                                    queue_email_notification(
                                        "trailing_direction_changed",
                                        action_title,
                                        {
                                            "Pair": instrument_name.replace("_", "/"),
                                            "Trade ID": trade_id,
                                            "Direction": current_direction or "Unavailable",
                                            "Status": action_status,
                                            "Executable P/L": str(unrealized_pl)
                                            if unrealized_pl is not None
                                            else "Unavailable",
                                            "Profit (pips)": str(profit_pips),
                                            "Trailing gap (pips)": str(profile.gap_pips),
                                            "Filter": (
                                                filter_state.get("source")
                                                if isinstance(filter_state, dict)
                                                else "Unavailable"
                                            ),
                                        },
                                    )
                                recovery = app.state.trailing_recovery_status.get(trade_id)
                                if isinstance(recovery, dict) and recovery.get("status") not in {
                                    "closed",
                                    "failed",
                                }:
                                    phase = (
                                        "monitoring"
                                        if elapsed_seconds < cycle_minutes * 60
                                        else "extended"
                                    )
                                    current_trailing = trade.get(
                                        "trailingStopLossOrder"
                                    ) or {}
                                    trailing_distance = (
                                        str(current_trailing.get("distance", ""))
                                        or recovery.get("trailingDistance")
                                    )
                                    if update is not None and update.kind == "trailing":
                                        trailing_distance = update.value
                                    recovery.update(
                                        {
                                            "status": phase,
                                            "phase": phase,
                                            "currentPnl": str(unrealized_pl)
                                            if unrealized_pl is not None
                                            else recovery.get("currentPnl"),
                                            "trailingDistance": trailing_distance,
                                            "trailingStopActive": str(
                                                trade_state.get("phase", "waiting")
                                            )
                                            in {"trailing", "pending"},
                                            "elapsedSeconds": int(elapsed_seconds),
                                        }
                                    )
                            except (
                                AttributeError,
                                KeyError,
                                OandaAPIError,
                                InvalidOperation,
                                OSError,
                                RuntimeError,
                                TypeError,
                                ValueError,
                                ZeroDivisionError,
                            ) as exc:
                                app.state.trailing_management_status[trade_id] = {
                                    "reasonCode": "management_error",
                                    "trailingActive": bool(
                                        trade.get("trailingStopLossOrder")
                                    ),
                                    "error": str(exc),
                                    "updatedAt": now.isoformat(),
                                }
                                logger.warning(
                                    "Trailing-cycle management failed for broker trade %s: %s",
                                    trade_id,
                                    exc,
                                    exc_info=True,
                                )
                except (
                    AttributeError,
                    HTTPException,
                    InvalidOperation,
                    KeyError,
                    OandaAPIError,
                    OSError,
                    RuntimeError,
                    TypeError,
                    ValueError,
                    ZeroDivisionError,
                ) as exc:
                    app.state.trailing_monitor_status = {
                        "state": "error",
                        "reasonCode": "monitor_error",
                        "error": str(exc),
                        "updatedAt": datetime.now(UTC).isoformat(),
                    }
                    logger.exception("Open-trade trailing monitor cycle failed")

        async def auto_hyperopt_scheduler_loop() -> None:
            AUTO_HYPEROPT_SCHEDULER.update(
                {"running": True, "lastDecision": "Scheduler loop started."}
            )
            while True:
                await asyncio.sleep(3)
                local_now = datetime.now().astimezone()
                AUTO_HYPEROPT_SCHEDULER["lastCheckedAt"] = local_now.isoformat()
                if AUTO_HYPEROPT_STATE.get("enabled") is not True:
                    AUTO_HYPEROPT_SCHEDULER["lastDecision"] = "Schedule is disabled."
                    continue
                weekdays = AUTO_HYPEROPT_STATE.get("weekdays", [])
                if not isinstance(weekdays, list) or local_now.weekday() not in weekdays:
                    AUTO_HYPEROPT_SCHEDULER["lastDecision"] = (
                        f"Today is not selected ({local_now.strftime('%A')})."
                    )
                    continue
                if local_now.strftime("%H:%M") < str(AUTO_HYPEROPT_STATE.get("time", "12:00")):
                    AUTO_HYPEROPT_SCHEDULER["lastDecision"] = (
                        f"Waiting until {AUTO_HYPEROPT_STATE.get('time', '12:00')} "
                        f"{local_now.tzname() or 'server-local time'}."
                    )
                    continue
                if AUTO_HYPEROPT_STATE.get("lastTriggeredDate") == local_now.date().isoformat():
                    AUTO_HYPEROPT_SCHEDULER["lastDecision"] = (
                        f"Today's scheduled run was already triggered "
                        f"({AUTO_HYPEROPT_STATE.get('lastTriggeredDate')})."
                    )
                    continue
                if research_job_is_active():
                    AUTO_HYPEROPT_SCHEDULER["lastDecision"] = (
                        "Waiting for the active manual Hyperopt or Backtest to finish."
                    )
                    continue
                AUTO_HYPEROPT_SCHEDULER["lastDecision"] = "Starting today's scheduled queue."
                AUTO_HYPEROPT_STATE["lastTriggeredDate"] = local_now.date().isoformat()
                AUTO_HYPEROPT_STATE["queue"] = {
                    "status": "queued",
                    "scheduledAt": local_now.isoformat(),
                    "total": len(AUTO_HYPEROPT_STATE.get("pairs", [])),
                }
                persist_auto_hyperopt_state()
                try:
                    await execute_auto_hyperopt_queue()
                except Exception as exc:
                    logger.exception("Automatic Hyperopt queue failed unexpectedly")
                    launch_error = f"Unexpected queue error: {exc}"
                    queue = dict(AUTO_HYPEROPT_STATE.get("queue", {}))
                    queue.update({
                        "launchStatus": "failed",
                        "launchFailedAt": datetime.now().astimezone().isoformat(),
                        "launchError": launch_error,
                    })
                    AUTO_HYPEROPT_STATE["queue"] = queue
                    AUTO_HYPEROPT_SCHEDULER["lastDecision"] = (
                        f"Queue failed unexpectedly: {exc}"
                    )
                    queue.update({
                        "status": "failed",
                        "completedAt": datetime.now(UTC).isoformat(),
                        "message": launch_error,
                    })
                    AUTO_HYPEROPT_STATE["queue"] = queue
                    persist_auto_hyperopt_state()
                    queue_email_notification(
                        "auto_hyperopt_completed",
                        "Automatic Hyperopt failed",
                        {
                            "Status": "failed",
                            "Reason": launch_error,
                            "Completed at": queue["completedAt"],
                        },
                    )

        async def correlated_order_guard_loop() -> None:
            configuration_warning_logged = False
            while True:
                await asyncio.sleep(CORRELATED_ORDER_GUARD_INTERVAL_SECONDS)
                try:
                    if not load_portfolio_risk_state()["cancelCorrelatedOrdersOnFill"]:
                        configuration_warning_logged = False
                        continue
                    try:
                        settings = OandaSettings.from_environment()
                    except ValueError as exc:
                        if str(exc) not in {
                            "OANDA token is required",
                            "OANDA account ID is required",
                        }:
                            raise
                        if not configuration_warning_logged:
                            logger.warning(
                                "Correlated-order protection is paused: %s. Configure OANDA "
                                "credentials at /setup or set OANDA_TOKEN and OANDA_ACCOUNT_ID.",
                                exc,
                            )
                            configuration_warning_logged = True
                        continue
                    configuration_warning_logged = False
                    async with OandaClient(
                        settings.token,
                        settings.account_id,
                        environment=settings.environment,
                    ) as client:
                        pending_orders = await client.get_pending_orders()
                        if not pending_orders:
                            continue
                        open_trades = await client.get_open_trades()
                        if open_trades:
                            await cancel_correlated_pending_orders(
                                client,
                                open_trades,
                                pending_orders,
                            )
                except asyncio.CancelledError:
                    raise
                except (HTTPException, OandaAPIError, ValueError):
                    logger.exception("Correlated OANDA order protection check failed")

        async def average_order_cleanup_loop() -> None:
            configuration_warning_logged = False
            while True:
                await asyncio.sleep(AVERAGE_ORDER_CLEANUP_INTERVAL_SECONDS)
                try:
                    try:
                        settings = OandaSettings.from_environment()
                    except ValueError as exc:
                        if str(exc) not in {
                            "OANDA token is required",
                            "OANDA account ID is required",
                        }:
                            raise
                        if not configuration_warning_logged:
                            logger.warning(
                                "Average-entry order cleanup is paused: %s. Configure OANDA "
                                "credentials at /setup or set OANDA_TOKEN and OANDA_ACCOUNT_ID.",
                                exc,
                            )
                            configuration_warning_logged = True
                        continue
                    configuration_warning_logged = False
                    async with OandaClient(
                        settings.token, settings.account_id, environment=settings.environment
                    ) as client:
                        pending_orders = await client.get_pending_orders()
                        linked_orders = [
                            order
                            for order in pending_orders
                            if str((order.get("clientExtensions") or {}).get("id", "")).startswith(
                                "risk-average-for-"
                            )
                        ]
                        if not linked_orders:
                            continue
                        open_trade_ids = {
                            str(trade.get("id")) for trade in await client.get_open_trades()
                        }
                        for order in linked_orders:
                            client_order_id = str(
                                (order.get("clientExtensions") or {}).get("id", "")
                            )
                            parent_id = client_order_id.removeprefix("risk-average-for-").rsplit(
                                "-", 1
                            )[0]
                            if parent_id in open_trade_ids:
                                continue
                            try:
                                await client.cancel_order(str(order.get("id", "")))
                                record_audit_event(
                                    "positions.average_entry.cancel_parent_closed",
                                    details={
                                        "parentTradeId": parent_id,
                                        "orderId": str(order.get("id", "")),
                                    },
                                    username="system",
                                    role="system",
                                    allowed=True,
                                )
                            except (OandaAPIError, ValueError):
                                logger.exception(
                                    "Could not cancel average-entry order %s after parent trade %s closed",
                                    order.get("id"),
                                    parent_id,
                                )
                except (OandaAPIError, ValueError):
                    logger.warning(
                        "Could not check pending average-entry orders against open OANDA trades",
                        exc_info=True,
                    )

        async def fast_trade_loop() -> None:
            while True:
                await asyncio.sleep(FAST_TRADE_INTERVAL_SECONDS)
                try:
                    if not read_fast_trade_enabled():
                        continue
                    settings = OandaSettings.from_environment()
                    async with OandaClient(
                        settings.token, settings.account_id, environment=settings.environment
                    ) as client:
                        result = await apply_fast_trade(client)
                    for trade_id in result["closedTradeIds"]:
                        record_audit_event(
                            "positions.fast_trade.close_profit",
                            details={"tradeId": trade_id},
                            username="system",
                            role="system",
                            allowed=True,
                        )
                    for trade_id, price in result["limitOrders"].items():
                        record_audit_event(
                            "positions.fast_trade.breakeven_limit",
                            details={"tradeId": trade_id, "price": price},
                            username="system",
                            role="system",
                            allowed=True,
                        )
                    for error in result["errors"]:
                        logger.warning(error)
                except (OandaAPIError, ValueError, HTTPException):
                    logger.warning("Fast Trade check failed", exc_info=True)

        async def email_trade_close_monitor_loop() -> None:
            configuration_warning_logged = False
            first_iteration = True
            while True:
                if not first_iteration:
                    await asyncio.sleep(EMAIL_TRADE_CLOSE_MONITOR_INTERVAL_SECONDS)
                first_iteration = False
                events = email_notification_settings.get("events", {})
                if (
                    email_notification_settings.get("enabled") is not True
                    or not isinstance(events, dict)
                    or not (
                        events.get("auto_trade_closed") is True
                        or events.get("manual_trade_closed") is True
                    )
                ):
                    continue
                try:
                    settings = OandaSettings.from_environment()
                except ValueError as exc:
                    if str(exc) not in {
                        "OANDA token is required",
                        "OANDA account ID is required",
                    }:
                        raise
                    if not configuration_warning_logged:
                        logger.warning(
                            "Email trade-close monitoring is paused: %s. Configure OANDA "
                            "credentials at /setup or set OANDA_TOKEN and OANDA_ACCOUNT_ID.",
                            exc,
                        )
                        configuration_warning_logged = True
                    continue
                configuration_warning_logged = False
                try:
                    async with OandaClient(
                        settings.token, settings.account_id, environment=settings.environment
                    ) as client:
                        open_trades = await client.get_open_trades()
                        closed_trades = await client.get_closed_trades(count=500)
                except (OandaAPIError, ValueError):
                    logger.warning(
                        "Could not reconcile OANDA trade closures for email notifications",
                        exc_info=True,
                    )
                    continue

                tracked_trades = email_trade_close_monitor_state["trackedTrades"]
                notified_ids = email_trade_close_monitor_state["notifiedTradeIds"]
                if not isinstance(tracked_trades, dict) or not isinstance(notified_ids, list):
                    raise RuntimeError("Email trade-close monitor state is invalid")

                if email_trade_close_monitor_state.get("initialized") is not True:
                    for trade in open_trades:
                        event_type = email_close_event_for_trade(trade)
                        trade_id = str(trade.get("id", ""))
                        if event_type and trade_id:
                            tracked_trades[trade_id] = {
                                "eventType": event_type,
                                "instrument": trade.get("instrument", "—"),
                            }
                    for trade in closed_trades:
                        if trade.get("id") is None:
                            continue
                        closed_trade_id = str(trade["id"])
                        if closed_trade_id not in tracked_trades:
                            notified_ids.append(closed_trade_id)
                    email_trade_close_monitor_state["notifiedTradeIds"] = list(
                        dict.fromkeys(notified_ids)
                    )[-1000:]
                    email_trade_close_monitor_state["initialized"] = True
                    try:
                        persist_email_trade_close_monitor_state()
                    except OSError:
                        logger.exception("Could not initialize email trade-close monitor state")
                    continue

                state_changed = False
                for trade in open_trades:
                    event_type = email_close_event_for_trade(trade)
                    trade_id = str(trade.get("id", ""))
                    if event_type and trade_id and trade_id not in tracked_trades:
                        tracked_trades[trade_id] = {
                            "eventType": event_type,
                            "instrument": trade.get("instrument", "—"),
                        }
                        state_changed = True

                for trade in closed_trades:
                    trade_id = str(trade.get("id", ""))
                    tracked = tracked_trades.get(trade_id)
                    if not trade_id or not isinstance(tracked, dict):
                        continue
                    event_type = tracked.get("eventType")
                    if event_type not in {"auto_trade_closed", "manual_trade_closed"}:
                        continue
                    instrument = trade.get("instrument") or tracked.get("instrument") or "—"
                    close_time = trade.get("closeTime") or datetime.now(UTC).isoformat()
                    close_price = trade.get("averageClosePrice", "—")
                    close_transactions = trade.get("closingTransactionIDs", [])
                    notify_trade_closed(
                        trade_id,
                        str(event_type),
                        "Automatic trade closed"
                        if event_type == "auto_trade_closed"
                        else "Manual trade closed",
                        {
                            "Pair": instrument,
                            "Trade ID": trade_id,
                            "Fill price": close_price,
                            "Realized P/L": trade.get("realizedPL", "—"),
                            "Closing transaction IDs": ", ".join(
                                str(transaction_id)
                                for transaction_id in close_transactions
                            )
                            if isinstance(close_transactions, list)
                            else close_transactions,
                            "Close reason": trade.get("closeReason")
                            or trade.get("closeTransactionReason")
                            or "Closed by OANDA (strategy, dashboard, stop-loss, or take-profit).",
                            "Time": close_time,
                        },
                    )
                    state_changed = True

                if state_changed:
                    try:
                        persist_email_trade_close_monitor_state()
                    except OSError:
                        logger.exception("Could not persist email trade-close monitor state")

        app.state.open_trade_trailing_monitor_task = asyncio.create_task(
            open_trade_trailing_monitor_loop()
        )
        app.state.auto_hyperopt_scheduler_task = asyncio.create_task(
            auto_hyperopt_scheduler_loop()
        )
        app.state.average_order_cleanup_task = asyncio.create_task(average_order_cleanup_loop())
        app.state.correlated_order_guard_task = asyncio.create_task(
            correlated_order_guard_loop()
        )
        app.state.fast_trade_task = asyncio.create_task(fast_trade_loop())
        app.state.email_trade_close_monitor_task = asyncio.create_task(
            email_trade_close_monitor_loop()
        )
        try:
            strategy_execution_state = read_strategy_execution_state()
        except HTTPException:
            logger.exception(
                "Automatic strategy execution will remain stopped because its state is invalid"
            )
        else:
            if (
                strategy_execution_state.get("enabled") is True
                or strategy_execution_state.get("pendingStart") is True
            ):
                app.state.strategy_execution_task = asyncio.create_task(auto_execution_loop())

    @app.on_event("shutdown")
    async def stop_background_tasks() -> None:
        AUTO_HYPEROPT_SCHEDULER["running"] = False
        for task_name in (
            "auto_hyperopt_scheduler_task",
            "average_order_cleanup_task",
            "correlated_order_guard_task",
            "fast_trade_task",
            "email_trade_close_monitor_task",
            "open_trade_trailing_monitor_task",
            "strategy_execution_task",
        ):
            task = getattr(app.state, task_name, None)
            if task is not None:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task

    if app.state.ui_assets_available:
        from fastapi.staticfiles import StaticFiles

        ui_dir = ui_index.parent
        assets_dir = ui_dir / "assets"
        app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="ui_assets")

        @app.get("/favicon.svg")
        def favicon() -> FileResponse:
            return FileResponse(ui_dir / "favicon.svg")

        @app.get("/icons.svg")
        def icons() -> FileResponse:
            return FileResponse(ui_dir / "icons.svg")

        # Client-side routes (e.g. /login, /market) must serve the SPA on direct load/reload.
        @app.get("/{spa_path:path}", response_class=HTMLResponse, include_in_schema=False)
        def spa_fallback(spa_path: str) -> Response:
            if spa_path == "api" or spa_path.startswith(("api/", "assets/")):
                raise HTTPException(status_code=404, detail="Not Found")
            return HTMLResponse(_render_ui_index(ui_index))

    return app


app = create_app()


def _setup_html() -> str:
    return """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Forex setup</title>
<style>
:root{font-family:system-ui,sans-serif;color:#18251f;background:#eef1e9;--line:#cbd3c8;--panel:#f9faf5;--accent:#d6663f}
*{box-sizing:border-box}body{margin:0}.card{max-width:680px;margin:7vh auto;padding:32px;background:var(--panel);border:1px solid var(--line)}
h1{margin:0 0 8px;font:400 2.4rem Georgia,serif}.intro{color:#66736c;margin:0 0 28px}.grid{display:grid;grid-template-columns:1fr 1fr;gap:16px}label{display:grid;gap:7px;font-size:.85rem;font-weight:700}input,select{width:100%;padding:11px;border:1px solid var(--line);background:#fff;font:inherit}button{margin-top:22px;padding:12px 18px;border:0;background:var(--accent);color:#fff;font-weight:700;cursor:pointer}.message{min-height:24px;margin-top:18px}.error{color:#a44}.success{color:#28724a}@media(max-width:640px){.card{margin:0;min-height:100vh;border:0}.grid{grid-template-columns:1fr}}
</style></head>
<body><main class="card"><h1>Forex setup</h1><p class="intro">Configure the OANDA Practice connection. Credentials are saved on this server.</p>
<form id="setup-form"><div class="grid"><label>OANDA Practice token<input id="token" type="password" autocomplete="new-password" required></label><label>Account ID<input id="accountId" required></label><label>Instruments<input id="instruments" value="EUR_USD,GBP_USD" required></label><label>Execution mode<select id="executionMode"><option value="dry_run">Dry run</option><option value="practice">Practice</option></select></label></div><button type="submit">Save setup</button><p id="message" class="message"></p></form></main>
<script>
const form=document.getElementById('setup-form');const message=document.getElementById('message');
fetch('/api/v1/setup/status').then(response=>response.json()).then(status=>{if(status.tokenConfigured)document.getElementById('token').placeholder='Already configured';if(status.accountIdConfigured)document.getElementById('accountId').placeholder='Already configured';if(status.instruments?.length)document.getElementById('instruments').value=status.instruments.join(',')}).catch(()=>{});
form.addEventListener('submit',async event=>{event.preventDefault();message.className='message';message.textContent='Saving...';const payload={token:document.getElementById('token').value,accountId:document.getElementById('accountId').value,instruments:document.getElementById('instruments').value.split(',').map(value=>value.trim()).filter(Boolean),executionMode:document.getElementById('executionMode').value,environment:'practice'};try{const response=await fetch('/api/v1/setup',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});const result=await response.json();if(!response.ok)throw new Error(result.detail||'Setup failed');message.className='message success';message.textContent='Setup saved. You can return to the dashboard.';form.reset()}catch(error){message.className='message error';message.textContent=error.message}});
</script></body></html>"""


def _dashboard_html() -> str:
    return """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Forex Dry-Run</title>
<style>
:root{font-family:Georgia,serif;color:#18251f;background:#eef1e9;--ink:#18251f;--muted:#66736c;--line:#cbd3c8;--accent:#d6663f;--panel:#f9faf5}
*{box-sizing:border-box}body{margin:0}.shell{max-width:1180px;margin:auto;padding:28px 22px 52px}
header{display:flex;justify-content:space-between;align-items:end;border-bottom:2px solid var(--ink);padding-bottom:18px;margin-bottom:24px}h1{font-size:clamp(2rem,5vw,4.6rem);font-weight:400;letter-spacing:0;margin:0}.eyebrow{font:700 11px/1.2 system-ui,sans-serif;letter-spacing:.12em;text-transform:uppercase;color:var(--accent)}
.stamp{font:12px system-ui,sans-serif;color:var(--muted)}.status{display:inline-flex;align-items:center;gap:8px;font:700 12px system-ui,sans-serif;text-transform:uppercase}.dot{width:10px;height:10px;border-radius:50%;background:#a44}.dot.ok{background:#398a5e}
.grid{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;margin-bottom:28px}.metric{background:var(--panel);border:1px solid var(--line);padding:18px;min-height:105px}.label{font:11px system-ui,sans-serif;text-transform:uppercase;color:var(--muted);letter-spacing:.08em}.value{font-size:1.7rem;margin-top:20px;word-break:break-word}
section{margin-top:28px}h2{font-size:1.4rem;font-weight:400;border-bottom:1px solid var(--line);padding-bottom:10px}.table-wrap{overflow:auto;background:var(--panel);border:1px solid var(--line)}table{width:100%;border-collapse:collapse;font:13px system-ui,sans-serif}th,td{text-align:left;padding:12px 14px;border-bottom:1px solid var(--line);white-space:nowrap}th{color:var(--muted);font-size:10px;text-transform:uppercase;letter-spacing:.08em}td.num{text-align:right;font-variant-numeric:tabular-nums}.empty{padding:25px;color:var(--muted);font:14px system-ui,sans-serif}
@media(max-width:760px){.shell{padding:20px 14px}.grid{grid-template-columns:repeat(2,1fr)}header{display:block}.stamp{margin-top:14px}.value{font-size:1.35rem}}
</style></head>
<body><main class="shell"><header><div><div class="eyebrow">OANDA / Practice</div><h1>Dry-run desk</h1></div><div class="stamp"><span class="status"><i class="dot" id="dot"></i><span id="health">checking</span></span><br><span id="updated">not updated</span></div></header>
<div class="grid"><div class="metric"><div class="label">Account</div><div class="value" id="account">--</div></div><div class="metric"><div class="label">Balance</div><div class="value" id="balance">--</div></div><div class="metric"><div class="label">NAV</div><div class="value" id="nav">--</div></div><div class="metric"><div class="label">Margin available</div><div class="value" id="margin">--</div></div></div>
<section><h2>Market</h2><div class="table-wrap"><table><thead><tr><th>Instrument</th><th>Bid</th><th>Ask</th><th>Spread</th></tr></thead><tbody id="prices"><tr><td colspan="4" class="empty">Loading prices...</td></tr></tbody></table></div></section>
<section><h2>Paper trades</h2><div class="grid"><div class="metric"><div class="label">Realized P/L</div><div class="value" id="realized">--</div></div><div class="metric"><div class="label">Unrealized P/L</div><div class="value" id="unrealized">--</div></div><div class="metric"><div class="label">Open trades</div><div class="value" id="open">--</div></div><div class="metric"><div class="label">Closed trades</div><div class="value" id="closed">--</div></div></div><div class="table-wrap"><table><thead><tr><th>Instrument</th><th>Units</th><th>Entry</th><th>Exit</th><th>Status</th><th>P/L</th></tr></thead><tbody id="trades"><tr><td colspan="6" class="empty">Loading trades...</td></tr></tbody></table></div></section></main>
<script>
const text=(id,value)=>document.getElementById(id).textContent=value;
const row=(values)=>'<tr>'+values.map((v,i)=>'<td class="'+(i===1?'num':'')+'">'+(v??'--')+'</td>').join('')+'</tr>';
async function refresh(){try{const [health,report]=await Promise.all([fetch('/api/v1/health').then(r=>r.json()),fetch('/api/v1/paper/report').then(r=>r.json())]);text('health',health.healthy?'connected':'unhealthy');document.getElementById('dot').className='dot '+(health.healthy?'ok':'');text('account',health.account_id);text('balance',health.balance+' '+health.currency);text('nav',health.nav+' '+health.currency);text('margin',health.margin_available+' '+health.currency);document.getElementById('prices').innerHTML=health.prices.map(p=>row([p.instrument,p.bid,p.ask,p.spread])).join('')||'<tr><td colspan="4" class="empty">No prices</td></tr>';const perf=report.performance;text('realized',perf.realized_pl);text('unrealized',perf.unrealized_pl);text('open',perf.open_trades);text('closed',perf.closed_trades);document.getElementById('trades').innerHTML=report.trades.map(t=>row([t.instrument,t.units,t.entry_price,t.exit_price,t.status,t.realized_pl??t.unrealized_pl])).join('')||'<tr><td colspan="6" class="empty">No paper trades</td></tr>';text('updated',new Date().toLocaleTimeString())}catch(error){text('health','offline');document.getElementById('dot').className='dot';text('updated','API unavailable')}}refresh();setInterval(refresh,10000);
</script></body></html>"""
