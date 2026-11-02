"""Backtest reporting helpers for the multi-timeframe filter."""

from __future__ import annotations

from collections.abc import Iterable
from decimal import Decimal

import pandas as pd

from freqtrade.forex.mtf.config import MacroState


def macro_state_breakdown(trades: Iterable[object], mtf_frame: pd.DataFrame) -> list[dict[str, object]]:
    """Group trade results by the MACRO state active on the entry candle.

    ``trades`` need ``entry_time`` and ``net_pl`` attributes (``BacktestTrade``) and
    ``mtf_frame`` is the output of :func:`freqtrade.forex.mtf.strategy.compute_mtf_frame`.
    """
    buckets: dict[MacroState, list[Decimal]] = {state: [] for state in MacroState}
    for trade in trades:
        entry = pd.Timestamp(trade.entry_time)
        entry = entry.tz_localize("UTC") if entry.tzinfo is None else entry.tz_convert("UTC")
        position = mtf_frame.index.searchsorted(entry, side="right") - 1
        state = (
            MacroState(int(mtf_frame["mtf_macro_state"].iloc[position]))
            if position >= 0
            else MacroState.TRANSITION
        )
        buckets[state].append(Decimal(str(trade.net_pl)))
    rows: list[dict[str, object]] = []
    for state, results in buckets.items():
        wins = sum(item > 0 for item in results)
        rows.append(
            {
                "state": state.name,
                "trades": len(results),
                "wins": wins,
                "winRate": f"{(wins / len(results) * 100) if results else 0:.2f}",
                "netPl": f"{sum(results, Decimal('0')):.2f}",
            }
        )
    return rows
