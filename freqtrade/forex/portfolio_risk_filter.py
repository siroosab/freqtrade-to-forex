"""Account-wide stop-risk calculation for pre-trade entry checks."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

from freqtrade.forex.models import (
    OandaHomeConversion,
    OandaInstrument,
    OandaPrice,
)


class RiskFilterRejected(ValueError):
    """Raised when a new entry cannot pass the account-wide risk policy."""


class RiskFilterUnavailable(ValueError):
    """Raised when broker data is insufficient to evaluate account-wide risk."""


@dataclass(frozen=True)
class CandidateStopRisk:
    instrument: str
    side: str
    units: int
    entry_price: Decimal
    stop_price: Decimal | None
    exclude_pending_order_id: str | None = None


@dataclass(frozen=True)
class AggregateStopRisk:
    risk_amount: Decimal | None
    limit_amount: Decimal
    utilization_percent: Decimal | None
    level: str
    blocked: bool
    reason: str | None
    unprotected_positions: int


def _decimal(value: object, label: str) -> Decimal:
    try:
        parsed = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise RiskFilterUnavailable(f"{label} is invalid") from exc
    if not parsed.is_finite():
        raise RiskFilterUnavailable(f"{label} is invalid")
    return parsed


def _trade_stop_price(trade: Mapping[str, Any]) -> Decimal | None:
    stop_prices: list[Decimal] = []
    for key, price_key in (
        ("stopLossOrder", "price"),
        ("guaranteedStopLossOrder", "price"),
        ("trailingStopLossOrder", "trailingStopValue"),
    ):
        order = trade.get(key)
        if not isinstance(order, Mapping):
            continue
        raw_price = order.get(price_key)
        if raw_price is None and key == "trailingStopLossOrder":
            raw_price = order.get("price")
        if raw_price is None:
            continue
        stop_price = _decimal(raw_price, f"{key} price")
        if stop_price <= 0:
            raise RiskFilterUnavailable(f"{key} price must be positive")
        stop_prices.append(stop_price)
    if not stop_prices:
        return None

    units = _decimal(trade.get("currentUnits"), "open trade units")
    if units > 0:
        return max(stop_prices)
    return min(stop_prices)


def _account_loss_rate(
    quote_currency: str,
    account_currency: str,
    home_conversions: Mapping[str, OandaHomeConversion],
) -> Decimal:
    if quote_currency.upper() == account_currency.upper():
        return Decimal(1)
    conversion = home_conversions.get(quote_currency.upper())
    if conversion is None or not conversion.account_loss.is_finite() or conversion.account_loss <= 0:
        raise RiskFilterUnavailable(
            f"Account-loss conversion is unavailable for {quote_currency}"
        )
    return conversion.account_loss


def assess_aggregate_stop_risk(
    *,
    open_trades: Sequence[Mapping[str, Any]],
    pending_orders: Sequence[Mapping[str, Any]],
    instruments: Mapping[str, OandaInstrument],
    prices: Mapping[str, OandaPrice],
    home_conversions: Mapping[str, OandaHomeConversion],
    account_nav: Decimal,
    account_currency: str,
    max_risk_percent: Decimal,
    candidate: CandidateStopRisk | None = None,
) -> AggregateStopRisk:
    """Measure remaining open-position loss to stops plus a proposed new entry."""
    if not account_nav.is_finite() or account_nav <= 0:
        raise RiskFilterUnavailable("Account NAV must be positive to calculate stop risk")
    if (
        not max_risk_percent.is_finite()
        or max_risk_percent <= 0
        or max_risk_percent > 100
    ):
        raise RiskFilterUnavailable("Aggregate stop-risk limit must be between 0 and 100%")

    account_currency = account_currency.upper()
    limit_amount = account_nav * max_risk_percent / Decimal(100)
    total_risk = Decimal(0)
    unprotected_positions = 0

    for trade in open_trades:
        if not isinstance(trade, Mapping):
            raise RiskFilterUnavailable("Broker returned an invalid open trade")
        instrument_name = str(trade.get("instrument") or "").upper()
        if not instrument_name:
            raise RiskFilterUnavailable("An open trade has no instrument name")
        units = _decimal(trade.get("currentUnits"), "open trade units")
        if units == 0:
            continue

        stop_price = _trade_stop_price(trade)
        if stop_price is None:
            unprotected_positions += 1
            continue

        metadata = instruments.get(instrument_name)
        quote = prices.get(instrument_name)
        if metadata is None or quote is None:
            raise RiskFilterUnavailable(
                f"Broker metadata or current quote is unavailable for {instrument_name}"
            )
        if (
            not quote.bid.is_finite()
            or not quote.ask.is_finite()
            or quote.bid <= 0
            or quote.ask < quote.bid
        ):
            raise RiskFilterUnavailable(f"Current quote is invalid for {instrument_name}")
        quote_currency = metadata.quote_currency
        if not quote_currency:
            raise RiskFilterUnavailable(
                f"Quote currency is unavailable for {instrument_name}"
            )
        conversion = _account_loss_rate(
            quote_currency,
            account_currency,
            home_conversions,
        )

        is_long = units > 0
        mark_price = quote.bid if is_long else quote.ask
        distance = mark_price - stop_price if is_long else stop_price - mark_price
        if distance < 0:
            unprotected_positions += 1
            continue
        total_risk += distance * abs(units) * conversion

    for order in pending_orders:
        if not isinstance(order, Mapping):
            raise RiskFilterUnavailable("Broker returned an invalid pending order")
        if str(order.get("type") or "").upper() not in {
            "LIMIT",
            "STOP",
            "MARKET_IF_TOUCHED",
        }:
            continue
        instrument_name = str(order.get("instrument") or "").upper()
        if not instrument_name:
            raise RiskFilterUnavailable("A pending entry order has no instrument name")
        units = _decimal(order.get("units"), "pending order units")
        if units == 0:
            continue
        stop_order = order.get("stopLossOnFill") or order.get(
            "guaranteedStopLossOnFill"
        )
        stop_price = None
        if isinstance(stop_order, Mapping) and stop_order.get("price") is not None:
            stop_price = _decimal(stop_order["price"], "pending order stop price")
            if stop_price <= 0:
                raise RiskFilterUnavailable("Pending order stop price must be positive")
        if stop_price is None:
            unprotected_positions += 1
            continue

        metadata = instruments.get(instrument_name)
        if metadata is None or not metadata.quote_currency:
            raise RiskFilterUnavailable(
                f"Broker metadata is unavailable for {instrument_name}"
            )
        conversion = _account_loss_rate(
            metadata.quote_currency,
            account_currency,
            home_conversions,
        )
        entry_price = _decimal(order.get("price"), "pending order price")
        if entry_price <= 0:
            raise RiskFilterUnavailable("Pending order price must be positive")
        if (units > 0 and stop_price >= entry_price) or (
            units < 0 and stop_price <= entry_price
        ):
            unprotected_positions += 1
            continue
        total_risk += (
            abs(entry_price - stop_price)
            * abs(units)
            * conversion
        )

    if candidate is not None:
        side = candidate.side.upper()
        if side not in {"BUY", "SELL"}:
            raise RiskFilterUnavailable("Candidate side must be BUY or SELL")
        if candidate.units <= 0:
            raise RiskFilterUnavailable("Candidate units must be positive")
        if candidate.stop_price is None:
            unprotected_positions += 1
        else:
            instrument_name = candidate.instrument.upper()
            metadata = instruments.get(instrument_name)
            if metadata is None:
                raise RiskFilterUnavailable(
                    f"Broker metadata is unavailable for {instrument_name}"
                )
            quote_currency = metadata.quote_currency
            if not quote_currency:
                raise RiskFilterUnavailable(
                    f"Quote currency is unavailable for {instrument_name}"
                )
            conversion = _account_loss_rate(
                quote_currency,
                account_currency,
                home_conversions,
            )
            if not candidate.entry_price.is_finite() or candidate.entry_price <= 0:
                raise RiskFilterUnavailable("Candidate entry price must be positive")
            stop_price = candidate.stop_price
            if not stop_price.is_finite() or stop_price <= 0:
                raise RiskFilterUnavailable("Candidate stop price must be positive")
            if (side == "BUY" and stop_price >= candidate.entry_price) or (
                side == "SELL" and stop_price <= candidate.entry_price
            ):
                unprotected_positions += 1
            else:
                total_risk += (
                    abs(candidate.entry_price - stop_price)
                    * Decimal(candidate.units)
                    * conversion
                )

    if unprotected_positions:
        return AggregateStopRisk(
            risk_amount=None,
            limit_amount=limit_amount,
            utilization_percent=None,
            level="red",
            blocked=True,
            reason=(
                f"Aggregate stop risk cannot be bounded: {unprotected_positions} "
                "open or proposed position(s) have no valid protective stop."
            ),
            unprotected_positions=unprotected_positions,
        )

    utilization_percent = total_risk / limit_amount * Decimal(100)
    if utilization_percent > Decimal(100):
        level = "red"
        blocked = True
        reason = (
            f"Projected stop risk {total_risk:.2f} {account_currency} exceeds "
            f"the {max_risk_percent}% NAV limit of {limit_amount:.2f} {account_currency}."
        )
    elif utilization_percent > Decimal(70):
        level = "orange"
        blocked = False
        reason = None
    else:
        level = "yellow"
        blocked = False
        reason = None

    return AggregateStopRisk(
        risk_amount=total_risk,
        limit_amount=limit_amount,
        utilization_percent=utilization_percent,
        level=level,
        blocked=blocked,
        reason=reason,
        unprotected_positions=0,
    )


async def calculate_live_aggregate_stop_risk(
    client: Any,
    *,
    account_nav: Decimal,
    account_currency: str,
    max_risk_percent: Decimal,
    candidate: CandidateStopRisk | None = None,
) -> AggregateStopRisk:
    """Fetch OANDA open trades, current quotes, and conversions before assessing."""
    open_trades = await client.get_open_trades()
    pending_orders = await client.get_pending_orders()
    if candidate is not None and candidate.exclude_pending_order_id is not None:
        filtered_orders = []
        for order in pending_orders:
            if not isinstance(order, Mapping):
                raise RiskFilterUnavailable(
                    "Broker returned an invalid pending order"
                )
            if str(order.get("id")) != candidate.exclude_pending_order_id:
                filtered_orders.append(order)
        pending_orders = filtered_orders
    instrument_names = {
        str(trade.get("instrument") or "").upper()
        for trade in open_trades
        if isinstance(trade, Mapping) and trade.get("instrument")
    }
    instrument_names.update(
        str(order.get("instrument") or "").upper()
        for order in pending_orders
        if isinstance(order, Mapping)
        and str(order.get("type") or "").upper()
        in {"LIMIT", "STOP", "MARKET_IF_TOUCHED"}
    )
    if candidate is not None:
        instrument_names.add(candidate.instrument.upper())
    if not instrument_names:
        return assess_aggregate_stop_risk(
            open_trades=(),
            pending_orders=(),
            instruments={},
            prices={},
            home_conversions={},
            account_nav=account_nav,
            account_currency=account_currency,
            max_risk_percent=max_risk_percent,
        )

    requested_names = tuple(sorted(instrument_names))
    metadata_items = await client.get_instruments(requested_names)
    instruments = {item.name.upper(): item for item in metadata_items}
    missing_metadata = instrument_names - instruments.keys()
    if missing_metadata:
        raise RiskFilterUnavailable(
            f"Broker instrument metadata is unavailable for {', '.join(sorted(missing_metadata))}"
        )

    pricing = await client.get_pricing(
        requested_names,
        include_home_conversions=True,
    )
    prices = {item.instrument.upper(): item for item in pricing.prices}
    missing_prices = instrument_names - prices.keys()
    if missing_prices:
        raise RiskFilterUnavailable(
            f"Current broker quotes are unavailable for {', '.join(sorted(missing_prices))}"
        )

    return assess_aggregate_stop_risk(
        open_trades=open_trades,
        pending_orders=pending_orders,
        instruments=instruments,
        prices=prices,
        home_conversions=pricing.home_conversions,
        account_nav=account_nav,
        account_currency=account_currency,
        max_risk_percent=max_risk_percent,
        candidate=candidate,
    )
