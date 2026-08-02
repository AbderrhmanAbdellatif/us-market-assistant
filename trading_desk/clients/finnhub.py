from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta, timezone
from typing import Any

from .base import AsyncProviderClient


class FinnhubClient(AsyncProviderClient):
    provider = "finnhub"
    base_url = "https://finnhub.io"

    def auth_params(self) -> dict[str, str]:
        return {"token": self.api_key}

    async def quote(self, symbol: str) -> tuple[dict[str, Any], dict[str, Any]]:
        payload, meta = await self.get_json(
            "/api/v1/quote",
            params={"symbol": symbol},
            ttl_seconds=600,
            cache_key=f"quote:{symbol}",
        )
        price = payload.get("c") if isinstance(payload, dict) else None
        if not isinstance(price, (int, float)) or price <= 0:
            raise ValueError(f"Finnhub returned no valid quote for {symbol}")
        timestamp = payload.get("t")
        as_of = (
            datetime.fromtimestamp(timestamp, timezone.utc).isoformat()
            if isinstance(timestamp, (int, float)) and timestamp > 0
            else None
        )
        return {
            "symbol": symbol,
            "price": float(price),
            "previous_close": payload.get("pc"),
            "open": payload.get("o"),
            "day_high": payload.get("h"),
            "day_low": payload.get("l"),
            "change_pct": payload.get("dp"),
            "as_of_utc": as_of,
            "provider": self.provider,
            "source": "Finnhub quote",
        }, meta

    async def earnings_calendar(self, symbols: set[str]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        start = date.today()
        end = start + timedelta(days=3)
        payload, meta = await self.get_json(
            "/api/v1/calendar/earnings",
            params={"from": start.isoformat(), "to": end.isoformat()},
            ttl_seconds=21600,
            cache_key=f"earnings:{start}:{end}",
        )
        rows = payload.get("earningsCalendar") or [] if isinstance(payload, dict) else []
        selected = []
        for row in rows:
            symbol = str(row.get("symbol") or "").upper()
            if symbol not in symbols:
                continue
            selected.append(
                {
                    key: row.get(key)
                    for key in (
                        "symbol",
                        "date",
                        "hour",
                        "quarter",
                        "year",
                        "epsActual",
                        "epsEstimate",
                        "revenueActual",
                        "revenueEstimate",
                    )
                    if row.get(key) is not None
                }
            )
        return selected, meta

    async def insider_transactions(self, symbol: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        end = date.today()
        start = end - timedelta(days=120)
        payload, meta = await self.get_json(
            "/api/v1/stock/insider-transactions",
            params={"symbol": symbol, "from": start.isoformat(), "to": end.isoformat()},
            ttl_seconds=21600,
            cache_key=f"insider:{symbol}:{start}:{end}",
        )
        rows = payload.get("data") or [] if isinstance(payload, dict) else []
        return [
            {
                key: row.get(key)
                for key in (
                    "symbol",
                    "name",
                    "filingDate",
                    "transactionDate",
                    "transactionCode",
                    "transactionPrice",
                    "change",
                    "share",
                    "isDerivative",
                    "currency",
                    "source",
                )
                if row.get(key) is not None
            }
            for row in rows[:100]
            if isinstance(row, dict)
        ], meta

    async def recommendation_trends(self, symbol: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        payload, meta = await self.get_json(
            "/api/v1/stock/recommendation",
            params={"symbol": symbol},
            ttl_seconds=21600,
            cache_key=f"recommendation:{symbol}",
        )
        rows = payload if isinstance(payload, list) else []
        return [
            {
                key: row.get(key)
                for key in ("symbol", "period", "strongBuy", "buy", "hold", "sell", "strongSell")
                if row.get(key) is not None
            }
            for row in rows[:6]
            if isinstance(row, dict)
        ], meta

    async def intelligence(self, quote_symbols: list[str], company_symbols: list[str]) -> dict[str, Any]:
        calls: dict[str, Any] = {"earnings": self.earnings_calendar(set(quote_symbols) | set(company_symbols))}
        calls.update({f"quote:{symbol}": self.quote(symbol) for symbol in quote_symbols})
        calls.update({f"insider:{symbol}": self.insider_transactions(symbol) for symbol in company_symbols})
        calls.update({f"recommendation:{symbol}": self.recommendation_trends(symbol) for symbol in company_symbols})
        names = list(calls)
        outcomes = await asyncio.gather(*calls.values(), return_exceptions=True)
        result: dict[str, Any] = {
            "quotes": {},
            "earnings": [],
            "insider_transactions": {},
            "recommendation_trends": {},
            "source_metadata": {},
            "errors": [],
        }
        for name, outcome in zip(names, outcomes, strict=True):
            if isinstance(outcome, BaseException):
                result["errors"].append(f"finnhub:{name}: {type(outcome).__name__}: {outcome}")
                continue
            data, meta = outcome
            result["source_metadata"][name] = meta
            if name == "earnings":
                result["earnings"] = data
            else:
                kind, symbol = name.split(":", 1)
                target = "quotes" if kind == "quote" else f"{kind}_transactions" if kind == "insider" else "recommendation_trends"
                result[target][symbol] = data
        return result
