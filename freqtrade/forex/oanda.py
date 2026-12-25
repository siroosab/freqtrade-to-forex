"""Small async client for the OANDA REST-v20 API."""

import asyncio
import json
from collections.abc import AsyncIterator, Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

import httpx

from freqtrade.forex.models import (
    OandaCandle,
    OandaEnvironment,
    OandaHomeConversion,
    OandaInstrument,
    OandaOrderActionResult,
    OandaOrderResult,
    OandaPrice,
    OandaPricing,
)
from freqtrade.forex.order_validation import BrokerOrderValidator
from freqtrade.forex.state import OandaAccountState, OandaPosition
from freqtrade.forex.transactions import (
    ORDER_REJECTION_TRANSACTION_TYPES,
    OandaTransaction,
)


class OandaAPIError(RuntimeError):
    """Raised when OANDA rejects an API request."""


class OandaMarketNotTradeableError(OandaAPIError):
    """Raised when OANDA marks the instrument as non-tradeable or halted."""


_SUPPORTED_ACCOUNT_TAGS = {
    "CFD": ("003", "CFD"),
    "SPREAD_BETTING": ("002", "Spread Betting"),
}
ORDER_TRANSACTION_FILTERS = (
    "ORDER_FILL",
    "ORDER_CANCEL",
    *ORDER_REJECTION_TRANSACTION_TYPES,
)
PERFORMANCE_TRANSACTION_FILTERS = ("ORDER_FILL", "DAILY_FINANCING")
ORDER_STREAM_FILTER = "ORDER"


def _validated_trailing_stop_distance(
    stop_loss_price: str | None,
    distance: str | None,
    instrument: OandaInstrument,
) -> Decimal | None:
    if stop_loss_price is not None and distance is not None:
        raise ValueError("A fixed stop loss and a trailing stop loss cannot be set simultaneously")
    if distance is None:
        return None
    try:
        return instrument.round_trailing_stop_distance(Decimal(distance))
    except InvalidOperation as exc:
        raise ValueError("trailing_stop_loss_distance must be a positive number") from exc


def classify_oanda_account(tags: Any) -> dict[str, str] | None:
    """Return the supported bot account class for OANDA's account tags."""
    if isinstance(tags, str):
        normalized_tags = {tags.strip().upper()}
    elif isinstance(tags, Sequence | set | frozenset):
        normalized_tags = {str(tag).strip().upper() for tag in tags}
    else:
        normalized_tags = set()

    for tag, (code, label) in _SUPPORTED_ACCOUNT_TAGS.items():
        if tag in normalized_tags:
            return {"code": code, "label": label}
    return None


async def discover_oanda_accounts(
    token: str,
    environment: OandaEnvironment,
    *,
    http_client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    """Discover supported accounts using read-only OANDA GET endpoints."""
    if not token.strip():
        raise ValueError("OANDA token is required")

    client = http_client or httpx.AsyncClient(
        base_url=environment.rest_url,
        headers={"Authorization": f"Bearer {token.strip()}", "Accept": "application/json"},
        timeout=20.0,
    )
    owns_client = http_client is None
    try:
        response = await client.get("/v3/accounts")
        if response.is_error:
            raise OandaAPIError(f"OANDA account discovery failed with HTTP {response.status_code}")
        payload = response.json()
        accounts: list[dict[str, Any]] = []
        excluded_count = 0
        for account in payload.get("accounts", []):
            account_id = str(account.get("id", "")).strip()
            tags = classify_tags(account.get("tags", []))
            account_type = classify_oanda_account(tags)
            practice_v20_candidate = (
                environment is OandaEnvironment.PRACTICE and not tags
            )
            if not account_id or (account_type is None and not practice_v20_candidate):
                excluded_count += 1
                continue

            summary: dict[str, Any] | None = None
            summary_response = await client.get(f"/v3/accounts/{account_id}/summary")
            if not summary_response.is_error:
                summary_payload = summary_response.json().get("account", {})
                summary = {
                    key: summary_payload[key]
                    for key in (
                        "alias",
                        "currency",
                        "balance",
                        "NAV",
                        "marginAvailable",
                    )
                    if key in summary_payload
                }

            instrument_count: int | None = None
            if practice_v20_candidate:
                instruments_response = await client.get(
                    f"/v3/accounts/{account_id}/instruments"
                )
                if not instruments_response.is_error:
                    instruments = instruments_response.json().get("instruments", [])
                    instrument_count = len(instruments)
                if summary is not None and instrument_count:
                    account_type = {"code": "PRACTICE", "label": "Practice / V20"}
                else:
                    excluded_count += 1
                    continue

            if account_type is None:
                excluded_count += 1
                continue

            accounts.append(
                {
                    "accountId": account_id,
                    "accountTypeCode": account_type["code"],
                    "accountType": account_type["label"],
                    "tags": sorted(tags),
                    "summary": summary,
                    "summaryAccessible": summary is not None,
                    "instrumentCount": instrument_count,
                }
            )
        return {"accounts": accounts, "excludedAccountCount": excluded_count}
    except httpx.RequestError as exc:
        raise OandaAPIError("Could not connect to the selected OANDA environment") from exc
    except (ValueError, KeyError) as exc:
        raise OandaAPIError("OANDA returned an invalid account discovery response") from exc
    finally:
        if owns_client:
            await client.aclose()


def classify_tags(tags: Any) -> set[str]:
    if isinstance(tags, str):
        return {tags.strip().upper()}
    if isinstance(tags, Sequence):
        return {str(tag).strip().upper() for tag in tags}
    return set()


class OandaClient:
    def __init__(
        self,
        token: str,
        account_id: str,
        environment: OandaEnvironment = OandaEnvironment.PRACTICE,
        *,
        http_client: httpx.AsyncClient | None = None,
        timeout: float = 10.0,
        max_retries: int = 3,
        retry_backoff: float = 0.25,
    ) -> None:
        if not token:
            raise ValueError("OANDA API token is required")
        if not account_id:
            raise ValueError("OANDA account ID is required")
        self.account_id = account_id
        self.environment = environment
        self.max_retries = max_retries
        self.retry_backoff = retry_backoff
        self._client = http_client or httpx.AsyncClient(
            base_url=environment.rest_url,
            headers={"Authorization": f"Bearer {token}"},
            timeout=timeout,
        )
        self._owns_client = http_client is None
        self._instrument_cache: dict[str, OandaInstrument] = {}
        self._all_instruments_cached = False

    async def __aenter__(self) -> "OandaClient":
        return self

    async def __aexit__(self, exc_type, exc_value, traceback) -> None:
        await self.close()

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def get_instruments(
        self, instruments: Sequence[str] | None = None
    ) -> list[OandaInstrument]:
        if instruments:
            requested = tuple(dict.fromkeys(instrument.upper() for instrument in instruments))
            missing = tuple(
                instrument for instrument in requested if instrument not in self._instrument_cache
            )
            if missing:
                payload = await self._request(
                    "GET",
                    f"/v3/accounts/{self.account_id}/instruments",
                    params={"instruments": ",".join(missing)},
                )
                for item in payload["instruments"]:
                    instrument = OandaInstrument.from_payload(item)
                    self._instrument_cache[instrument.name.upper()] = instrument
            return [
                self._instrument_cache[instrument]
                for instrument in requested
                if instrument in self._instrument_cache
            ]

        if not self._all_instruments_cached:
            payload = await self._request(
                "GET", f"/v3/accounts/{self.account_id}/instruments"
            )
            for item in payload["instruments"]:
                instrument = OandaInstrument.from_payload(item)
                self._instrument_cache[instrument.name.upper()] = instrument
            self._all_instruments_cached = True
        return list(self._instrument_cache.values())

    @staticmethod
    def _normalize_time(value: str) -> str:
        return value.replace(".000000000Z", "Z").replace(".000000Z", "Z")

    async def get_candles(
        self,
        instrument: str,
        granularity: str,
        *,
        count: int | None = None,
        from_time: str | None = None,
        to_time: str | None = None,
        price: str = "M",
    ) -> list[OandaCandle]:
        if count is None:
            count = 500

        bounded_range = from_time is not None and to_time is not None
        if bounded_range or count <= 5000:
            params: dict[str, Any] = {"granularity": granularity, "price": price}
            if count is not None and not bounded_range:
                params["count"] = count
            if from_time is not None:
                params["from"] = self._normalize_time(from_time)
            if to_time is not None:
                params["to"] = self._normalize_time(to_time)
            payload = await self._request(
                "GET", f"/v3/instruments/{instrument}/candles", params=params
            )
            return [OandaCandle.from_payload(item) for item in payload["candles"]]

        collected: list[OandaCandle] = []
        seen_times: set[str] = set()
        remaining = count
        page_from = from_time
        page_to = to_time
        fetch_older = from_time is None
        while remaining > 0:
            page_count = min(remaining + int(fetch_older and bool(collected)), 5000)
            params = {"granularity": granularity, "price": price, "count": page_count}
            if page_from is not None:
                params["from"] = self._normalize_time(page_from)
            if page_to is not None:
                params["to"] = self._normalize_time(page_to)
            payload = await self._request(
                "GET", f"/v3/instruments/{instrument}/candles", params=params
            )
            page = [OandaCandle.from_payload(item) for item in payload["candles"]]
            if not page:
                break
            filtered: list[OandaCandle] = []
            for candle in page:
                if candle.time in seen_times:
                    continue
                seen_times.add(candle.time)
                filtered.append(candle)
            if not filtered:
                break
            if fetch_older:
                collected = filtered + collected
            else:
                collected.extend(filtered)
            remaining -= len(filtered)
            if remaining <= 0:
                break
            if fetch_older:
                page_to = self._normalize_time(collected[0].time)
            elif to_time is not None:
                break
            else:
                page_from = self._normalize_time(filtered[-1].time)
        return sorted(collected, key=lambda candle: candle.time)[-count:]

    async def get_prices(
        self,
        instruments: Sequence[str],
        *,
        include_units_available: bool = False,
    ) -> list[OandaPrice]:
        pricing = await self.get_pricing(
            instruments,
            include_units_available=include_units_available,
        )
        return list(pricing.prices)

    async def get_pricing(
        self,
        instruments: Sequence[str],
        *,
        include_home_conversions: bool = False,
        include_units_available: bool = False,
    ) -> OandaPricing:
        params = {"instruments": ",".join(instruments)}
        if include_home_conversions:
            params["includeHomeConversions"] = "true"
        if include_units_available:
            params["includeUnitsAvailable"] = "true"
        payload = await self._request(
            "GET",
            f"/v3/accounts/{self.account_id}/pricing",
            params=params,
        )
        conversions = {
            item["currency"].upper(): OandaHomeConversion.from_payload(item)
            for item in payload.get("homeConversions", [])
        }
        return OandaPricing(
            prices=tuple(OandaPrice.from_payload(item) for item in payload["prices"]),
            home_conversions=conversions,
        )

    async def ensure_tradeable(self, instrument: str) -> OandaPrice:
        prices = await self.get_prices((instrument,))
        if not prices:
            raise OandaMarketNotTradeableError(f"OANDA pricing is unavailable for {instrument}.")
        price = prices[0]
        if not price.tradeable:
            raise OandaMarketNotTradeableError(
                f"Order rejected: instrument {instrument} is not tradeable right now "
                "(OANDA market halted, closed, or otherwise non-tradeable)."
            )
        return price

    async def get_account_summary(self) -> OandaAccountState:
        payload = await self._request(
            "GET", f"/v3/accounts/{self.account_id}/summary"
        )
        return OandaAccountState.from_payload(payload)

    async def get_open_positions(self) -> list[OandaPosition]:
        payload = await self._request(
            "GET", f"/v3/accounts/{self.account_id}/openPositions"
        )
        return [OandaPosition.from_payload(item) for item in payload["positions"]]

    async def get_open_trades(self) -> list[dict[str, Any]]:
        payload = await self._request(
            "GET", f"/v3/accounts/{self.account_id}/openTrades"
        )
        return payload.get("trades", [])

    async def get_closed_trades(self, *, count: int = 100) -> list[dict[str, Any]]:
        payload = await self._request(
            "GET",
            f"/v3/accounts/{self.account_id}/trades",
            params={"state": "CLOSED", "pageSize": max(1, min(count, 500))},
        )
        return payload.get("trades", [])

    async def get_pending_orders(self) -> list[dict[str, Any]]:
        payload = await self._request(
            "GET", f"/v3/accounts/{self.account_id}/pendingOrders"
        )
        return payload.get("orders", [])

    async def get_order_transactions(
        self,
        *,
        count: int = 100,
        transaction_types: Sequence[str] = ORDER_TRANSACTION_FILTERS,
    ) -> list[dict[str, Any]]:
        bounded_count = max(1, min(count, 1000))
        if not transaction_types or not set(transaction_types).issubset(ORDER_TRANSACTION_FILTERS):
            raise ValueError("Unsupported OANDA order transaction type")
        transaction_type_filter = ",".join(transaction_types)
        now = datetime.now(UTC)
        end_time = now.isoformat().replace("+00:00", "Z")
        params = {
            "from": (now - timedelta(days=365)).isoformat().replace("+00:00", "Z"),
            "to": end_time,
            "pageSize": str(bounded_count),
            "type": transaction_type_filter,
        }
        account_path = f"/v3/accounts/{self.account_id}/transactions"
        payload = await self._request("GET", account_path, params=params)
        pages = payload.get("pages", [])
        if not pages:
            return []

        page_url = httpx.URL(pages[-1])
        if page_url.host != self._client.base_url.host:
            raise OandaAPIError("OANDA returned an unexpected transaction page URL")
        page_path = f"{account_path}/idrange"
        page_payload = await self._request(
            "GET",
            page_path,
            params={
                **dict(page_url.params),
                "type": transaction_type_filter,
            },
        )
        return page_payload.get("transactions", [])[-bounded_count:]

    async def get_performance_transactions(
        self,
        *,
        start_time: datetime,
        end_time: datetime,
    ) -> list[dict[str, Any]]:
        if (
            start_time.tzinfo is None
            or end_time.tzinfo is None
            or start_time >= end_time
            or end_time - start_time > timedelta(days=365)
        ):
            raise ValueError("Performance transaction range must be aware and within 365 days")

        start = start_time.astimezone(UTC).isoformat().replace("+00:00", "Z")
        end = end_time.astimezone(UTC).isoformat().replace("+00:00", "Z")
        transaction_type_filter = ",".join(PERFORMANCE_TRANSACTION_FILTERS)
        account_path = f"/v3/accounts/{self.account_id}/transactions"
        payload = await self._request(
            "GET",
            account_path,
            params={
                "from": start,
                "to": end,
                "pageSize": "1000",
                "type": transaction_type_filter,
            },
        )

        transactions: list[dict[str, Any]] = []
        expected_page_path = f"{account_path}/idrange"
        for page in payload.get("pages", []):
            page_url = httpx.URL(page)
            if (
                page_url.scheme != self._client.base_url.scheme
                or page_url.host != self._client.base_url.host
                or page_url.path != expected_page_path
            ):
                raise OandaAPIError("OANDA returned an unexpected performance transaction page URL")
            page_from = page_url.params.get("from")
            page_to = page_url.params.get("to")
            if not page_from or not page_to:
                raise OandaAPIError("OANDA returned an incomplete performance transaction page URL")
            page_payload = await self._request(
                "GET",
                expected_page_path,
                params={
                    "from": page_from,
                    "to": page_to,
                    "type": transaction_type_filter,
                },
            )
            transactions.extend(page_payload.get("transactions", []))
        return transactions

    async def close_trade(self, trade_id: str) -> dict[str, Any]:
        return await self._request(
            "PUT",
            f"/v3/accounts/{self.account_id}/trades/{trade_id}/close",
            json={"units": "ALL"},
        )

    async def modify_trade_orders(
        self,
        trade_id: str,
        *,
        stop_loss_price: str | None = None,
        take_profit_price: str | None = None,
        trailing_stop_loss_distance: str | None = None,
        instrument: str | None = None,
    ) -> dict[str, Any]:
        if not trade_id:
            raise ValueError("trade_id is required")
        if stop_loss_price is not None and trailing_stop_loss_distance is not None:
            raise ValueError(
                "A fixed stop loss and a trailing stop loss cannot be set simultaneously"
            )
        if stop_loss_price is not None:
            try:
                fixed_stop = Decimal(stop_loss_price)
            except (InvalidOperation, TypeError, ValueError) as exc:
                raise ValueError("stop_loss_price must be a positive number") from exc
            if not fixed_stop.is_finite() or fixed_stop <= 0:
                raise ValueError("stop_loss_price must be a positive number")
            if instrument:
                metadata_values = await self.get_instruments((instrument,))
                if not metadata_values:
                    raise OandaAPIError(
                        f"OANDA instrument metadata is unavailable for {instrument}"
                    )
                precision = Decimal(1).scaleb(-metadata_values[0].display_precision)
                rounded_stop = fixed_stop.quantize(precision)
                if rounded_stop != fixed_stop:
                    raise ValueError(
                        "stop_loss_price exceeds OANDA display precision"
                    )
        formatted_trailing_distance: str | None = None
        if trailing_stop_loss_distance is not None:
            try:
                distance = Decimal(trailing_stop_loss_distance)
            except (InvalidOperation, TypeError, ValueError) as exc:
                raise ValueError(
                    "trailing_stop_loss_distance must be a positive number"
                ) from exc
            if not distance.is_finite() or distance <= 0:
                raise ValueError(
                    "trailing_stop_loss_distance must be a positive number"
                )
            if not instrument:
                raise ValueError("instrument is required to set a trailing stop loss")
            metadata_values = await self.get_instruments((instrument,))
            if not metadata_values:
                raise OandaAPIError(f"OANDA instrument metadata is unavailable for {instrument}")
            formatted_trailing_distance = metadata_values[0].format_trailing_stop_distance(
                distance
            )
        orders: dict[str, Any] = {}
        if stop_loss_price is not None:
            orders["stopLoss"] = {"timeInForce": "GTC", "price": stop_loss_price}
            orders["trailingStopLoss"] = None
        if take_profit_price is not None:
            orders["takeProfit"] = {"timeInForce": "GTC", "price": take_profit_price}
        if trailing_stop_loss_distance is not None:
            if formatted_trailing_distance is None:
                raise ValueError("trailing stop distance could not be formatted")
            orders["stopLoss"] = None
            orders["trailingStopLoss"] = {"distance": formatted_trailing_distance}
        if not orders:
            raise ValueError("at least one protective order is required")
        return await self._request(
            "PUT",
            f"/v3/accounts/{self.account_id}/trades/{trade_id}/orders",
            json=orders,
        )

    async def iter_transactions(
        self, *, since_transaction_id: str | None = None
    ) -> AsyncIterator[OandaTransaction]:
        params: dict[str, str] = {"type": ORDER_STREAM_FILTER}
        if since_transaction_id is not None:
            params["sinceTransactionID"] = since_transaction_id
        path = f"/v3/accounts/{self.account_id}/transactions/stream"
        async with self._client.stream("GET", path, params=params) as response:
            if response.is_error:
                raise OandaAPIError(f"OANDA {response.status_code}: {response.text}")
            async for line in response.aiter_lines():
                if not line:
                    continue
                payload = json.loads(line)
                if payload.get("type") in {"HEARTBEAT", "DISCONNECTED"}:
                    continue
                yield OandaTransaction.from_payload(payload)

    async def create_market_order(
        self,
        instrument: str,
        units: int | Decimal,
        *,
        stop_loss_price: str | None = None,
        trailing_stop_loss_distance: str | None = None,
        take_profit_price: str | None = None,
        client_order_id: str | None = None,
        trade_client_extensions: dict[str, str] | None = None,
    ) -> OandaOrderResult:
        if units == 0:
            raise ValueError("OANDA order units cannot be zero")
        instruments = await self.get_instruments((instrument,))
        if not instruments:
            raise ValueError(f"Instrument {instrument} is not available on this OANDA account")
        broker_instrument = instruments[0]
        quote = await self.ensure_tradeable(instrument)
        validator = BrokerOrderValidator(
            broker_instrument,
            minimum_stop_distance=Decimal("0"),
        )
        if not isinstance(units, int | Decimal):
            raise ValueError("OANDA order units must be an integer or Decimal")
        formatted_units = broker_instrument.format_units(units)
        normalized_units = Decimal(formatted_units)
        validator.validate_units(abs(normalized_units))
        order_side = "long" if normalized_units > 0 else "short"
        entry_price = quote.price_for_side(order_side)
        try:
            trailing_distance = _validated_trailing_stop_distance(
                stop_loss_price,
                trailing_stop_loss_distance,
                broker_instrument,
            )
            if stop_loss_price is not None:
                validator.validate_stop(
                    side=order_side,
                    entry_price=entry_price,
                    stop_price=Decimal(stop_loss_price),
                )
            if take_profit_price is not None:
                validator.validate_take_profit(
                    side=order_side,
                    entry_price=entry_price,
                    take_profit_price=Decimal(take_profit_price),
                )
        except InvalidOperation as exc:
            raise ValueError("Protective order prices must be valid decimal numbers") from exc
        order: dict[str, Any] = {
            "type": "MARKET",
            "instrument": instrument,
            "units": formatted_units,
            "timeInForce": "FOK",
            "positionFill": "DEFAULT",
        }
        if stop_loss_price is not None:
            order["stopLossOnFill"] = {"timeInForce": "GTC", "price": stop_loss_price}
        if trailing_stop_loss_distance is not None:
            if trailing_distance is None:
                raise ValueError("trailing_stop_loss_distance must be a positive number")
            order["trailingStopLossOnFill"] = {
                "timeInForce": "GTC",
                "distance": broker_instrument.format_trailing_stop_distance(trailing_distance),
            }
        if take_profit_price is not None:
            order["takeProfitOnFill"] = {"timeInForce": "GTC", "price": take_profit_price}
        if client_order_id is not None:
            order["clientExtensions"] = {"id": client_order_id}
        if trade_client_extensions is not None:
            order["tradeClientExtensions"] = trade_client_extensions
        payload = await self._request(
            "POST", f"/v3/accounts/{self.account_id}/orders", json={"order": order}
        )
        return OandaOrderResult.from_payload(payload)

    async def create_stop_order(
        self,
        instrument: str,
        units: int,
        price: str,
        *,
        client_order_id: str | None = None,
    ) -> OandaOrderResult:
        return await self._create_pending_order(
            "STOP", instrument, units, price, client_order_id=client_order_id
        )

    async def create_take_profit_order(
        self,
        instrument: str,
        units: int,
        price: str,
        *,
        client_order_id: str | None = None,
    ) -> OandaOrderResult:
        return await self._create_pending_order(
            "TAKE_PROFIT", instrument, units, price, client_order_id=client_order_id
        )

    async def create_limit_order(
        self,
        instrument: str,
        units: int,
        price: str,
        *,
        stop_loss_price: str | None = None,
        take_profit_price: str | None = None,
        client_order_id: str | None = None,
        trade_client_extensions: dict[str, str] | None = None,
    ) -> OandaOrderResult:
        if units == 0:
            raise ValueError("OANDA order units cannot be zero")
        try:
            limit_price = Decimal(price)
        except (InvalidOperation, TypeError, ValueError) as exc:
            raise ValueError("OANDA limit price must be a valid decimal number") from exc
        if not limit_price.is_finite() or limit_price <= 0:
            raise ValueError("OANDA limit price must be positive")
        instruments = await self.get_instruments((instrument,))
        if not instruments:
            raise ValueError(f"Instrument {instrument} is not available on this OANDA account")
        validator = BrokerOrderValidator(
            instruments[0],
            minimum_stop_distance=Decimal("0"),
        )
        validator.validate_units(abs(units))
        validator.validate_price(limit_price, "limit price")
        order_side = "long" if units > 0 else "short"
        try:
            if stop_loss_price is not None:
                validator.validate_stop(
                    side=order_side,
                    entry_price=limit_price,
                    stop_price=Decimal(stop_loss_price),
                )
            if take_profit_price is not None:
                validator.validate_take_profit(
                    side=order_side,
                    entry_price=limit_price,
                    take_profit_price=Decimal(take_profit_price),
                )
        except InvalidOperation as exc:
            raise ValueError("Protective order prices must be valid decimal numbers") from exc
        order: dict[str, Any] = {
            "type": "LIMIT",
            "instrument": instrument,
            "units": str(units),
            "price": price,
            "timeInForce": "GTC",
            "positionFill": "DEFAULT",
        }
        if stop_loss_price is not None:
            order["stopLossOnFill"] = {"timeInForce": "GTC", "price": stop_loss_price}
        if take_profit_price is not None:
            order["takeProfitOnFill"] = {"timeInForce": "GTC", "price": take_profit_price}
        if client_order_id is not None:
            order["clientExtensions"] = {"id": client_order_id}
        if trade_client_extensions is not None:
            order["tradeClientExtensions"] = trade_client_extensions
        payload = await self._request(
            "POST", f"/v3/accounts/{self.account_id}/orders", json={"order": order}
        )
        return OandaOrderResult.from_payload(payload)

    async def _create_pending_order(
        self,
        order_type: str,
        instrument: str,
        units: int,
        price: str,
        *,
        client_order_id: str | None,
    ) -> OandaOrderResult:
        if units == 0:
            raise ValueError("OANDA order units cannot be zero")
        order: dict[str, Any] = {
            "type": order_type,
            "instrument": instrument,
            "units": str(units),
            "price": price,
            "timeInForce": "GTC",
            "positionFill": "DEFAULT",
        }
        if client_order_id is not None:
            order["clientExtensions"] = {"id": client_order_id}
        payload = await self._request(
            "POST", f"/v3/accounts/{self.account_id}/orders", json={"order": order}
        )
        return OandaOrderResult.from_payload(payload)

    async def modify_order(
        self,
        order_id: str,
        *,
        existing_order: dict[str, Any],
        price: str | None = None,
        units: int | None = None,
        stop_loss_price: str | None = None,
        take_profit_price: str | None = None,
        trade_client_extensions: dict[str, str] | None = None,
    ) -> OandaOrderActionResult:
        if not order_id:
            raise ValueError("order_id is required")
        if all(
            value is None
            for value in (
                price,
                units,
                stop_loss_price,
                take_profit_price,
                trade_client_extensions,
            )
        ):
            raise ValueError("at least one order field is required")
        order = {
            field: existing_order[field]
            for field in (
                "type",
                "instrument",
                "units",
                "price",
                "priceBound",
                "timeInForce",
                "positionFill",
                "triggerCondition",
                "gtdTime",
                "tradeID",
                "clientTradeID",
                "tradeClientExtensions",
                "stopLossOnFill",
                "takeProfitOnFill",
                "trailingStopLossOnFill",
                "guaranteedStopLossOnFill",
            )
            if field in existing_order
        }
        if not isinstance(order.get("type"), str) or not order["type"]:
            raise ValueError("existing_order must include its OANDA order type")
        if price is not None:
            order["price"] = price
        if units is not None:
            if units == 0:
                raise ValueError("OANDA order units cannot be zero")
            order["units"] = str(units)
        if stop_loss_price is not None:
            order["stopLossOnFill"] = {"timeInForce": "GTC", "price": stop_loss_price}
        if take_profit_price is not None:
            order["takeProfitOnFill"] = {"timeInForce": "GTC", "price": take_profit_price}
        if trade_client_extensions is not None:
            order["tradeClientExtensions"] = dict(trade_client_extensions)
        payload = await self._request(
            "PUT", f"/v3/accounts/{self.account_id}/orders/{order_id}", json={"order": order}
        )
        return OandaOrderActionResult.from_payload(payload)

    async def cancel_order(self, order_id: str) -> OandaOrderActionResult:
        if not order_id:
            raise ValueError("order_id is required")
        payload = await self._request(
            "PUT", f"/v3/accounts/{self.account_id}/orders/{order_id}/cancel"
        )
        return OandaOrderActionResult.from_payload(payload)

    @staticmethod
    def _is_retryable(status_code: int, detail: Any) -> bool:
        if status_code in {408, 429, 500, 502, 503, 504, 520}:
            return True
        if status_code == 401 and isinstance(detail, dict):
            return (
                detail.get("errorMessage")
                == "Insufficient authorization to perform request."
            )
        if isinstance(detail, dict):
            code = detail.get("errorCode") or detail.get("code")
            return str(code).upper() in {
                "RATE_LIMITED",
                "TIMEOUT",
                "SERVER_ERROR",
                "TOO_MANY_REQUESTS",
            }
        return False

    def _retry_delay(self, status_code: int, attempt: int) -> float:
        if status_code == 401:
            return max(self.retry_backoff * 4, 1.0) * (2**attempt)
        if status_code == 429:
            retry_after = self._client.headers.get("Retry-After") if self._client else None
            if retry_after is not None:
                try:
                    return float(retry_after)
                except ValueError:
                    pass
        return self.retry_backoff * (2**attempt)

    async def _request(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        attempt = 0
        while True:
            try:
                response = await self._client.request(method, path, **kwargs)
            except httpx.RequestError as exc:
                if attempt >= self.max_retries:
                    raise OandaAPIError(f"OANDA transport error: {exc}") from exc
                await asyncio.sleep(self._retry_delay(0, attempt))
                attempt += 1
                continue
            if not response.is_error:
                return response.json()
            try:
                detail = response.json()
            except ValueError:
                response_text = response.text.strip()
                content_type = response.headers.get("content-type", "").lower()
                if "html" in content_type or response_text.lower().startswith(
                    ("<!doctype html", "<html")
                ):
                    detail = f"{response.reason_phrase} (HTML response body omitted)"
                else:
                    detail = (
                        f"{response_text[:1000]}..."
                        if len(response_text) > 1000
                        else response_text
                    )
            if not self._is_retryable(response.status_code, detail) or attempt >= self.max_retries:
                raise OandaAPIError(f"OANDA {response.status_code}: {detail}")
            await asyncio.sleep(self._retry_delay(response.status_code, attempt))
            attempt += 1
