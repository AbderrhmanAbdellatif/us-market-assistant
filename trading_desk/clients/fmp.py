from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta, timezone
from typing import Any, Awaitable

from .base import AsyncProviderClient


class FmpClient(AsyncProviderClient):
    provider = "fmp"
    base_url = "https://financialmodelingprep.com"

    def auth_params(self) -> dict[str, str]:
        return {"apikey": self.api_key}

    async def quote(self, symbol: str) -> tuple[dict[str, Any], dict[str, Any]]:
        payload, meta = await self.get_json(
            "/stable/quote",
            params={"symbol": symbol},
            ttl_seconds=600,
            cache_key=f"quote:{symbol}",
        )
        row = payload[0] if isinstance(payload, list) and payload else {}
        price = row.get("price")
        if not isinstance(price, (int, float)) or price <= 0:
            raise ValueError(f"FMP returned no valid quote for {symbol}")
        timestamp = row.get("timestamp")
        as_of = (
            datetime.fromtimestamp(timestamp, timezone.utc).isoformat()
            if isinstance(timestamp, (int, float)) and timestamp > 0
            else None
        )
        return {
            key: value
            for key, value in {
                "symbol": symbol,
                "price": float(price),
                "previous_close": row.get("previousClose"),
                "open": row.get("open"),
                "day_high": row.get("dayHigh"),
                "day_low": row.get("dayLow"),
                "volume": row.get("volume"),
                "change_pct": row.get("changePercentage"),
                "as_of_utc": as_of,
                "provider": self.provider,
                "source": "FMP Basic end-of-day quote",
            }.items()
            if value is not None
        }, meta

    async def earnings_calendar(self, symbols: set[str]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        start = date.today()
        end = start + timedelta(days=3)
        payload, meta = await self.get_json(
            "/stable/earnings-calendar",
            params={"from": start.isoformat(), "to": end.isoformat()},
            ttl_seconds=21600,
            cache_key=f"earnings:{start}:{end}",
        )
        rows = payload if isinstance(payload, list) else []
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
                        "epsActual",
                        "epsEstimated",
                        "revenueActual",
                        "revenueEstimated",
                        "lastUpdated",
                    )
                    if row.get(key) is not None
                }
            )
        return selected, meta

    async def fundamentals(self, symbol: str) -> tuple[dict[str, Any], dict[str, Any]]:
        income_call = self.get_json(
            "/stable/income-statement",
            params={"symbol": symbol, "limit": 4},
            ttl_seconds=86400,
            cache_key=f"income-statement:{symbol}",
        )
        estimates_call = self.get_json(
            "/stable/analyst-estimates",
            params={"symbol": symbol, "period": "annual", "page": 0, "limit": 4},
            ttl_seconds=86400,
            cache_key=f"analyst-estimates:{symbol}",
        )
        (income, income_meta), (estimates, estimates_meta) = await asyncio.gather(income_call, estimates_call)
        income_rows = income if isinstance(income, list) else []
        estimate_rows = estimates if isinstance(estimates, list) else []
        return {
            "income_statements": [
                {
                    key: row.get(key)
                    for key in (
                        "symbol",
                        "date",
                        "filingDate",
                        "acceptedDate",
                        "fiscalYear",
                        "period",
                        "reportedCurrency",
                        "revenue",
                        "grossProfit",
                        "operatingIncome",
                        "netIncome",
                        "epsDiluted",
                        "ebitda",
                        "researchAndDevelopmentExpenses",
                    )
                    if row.get(key) is not None
                }
                for row in income_rows[:4]
                if isinstance(row, dict)
            ],
            "analyst_estimates": [
                {
                    key: row.get(key)
                    for key in (
                        "symbol",
                        "date",
                        "revenueLow",
                        "revenueAvg",
                        "revenueHigh",
                        "epsLow",
                        "epsAvg",
                        "epsHigh",
                        "numAnalystsRevenue",
                        "numAnalystsEps",
                    )
                    if row.get(key) is not None
                }
                for row in estimate_rows[:4]
                if isinstance(row, dict)
            ],
        }, {"income_statement": income_meta, "analyst_estimates": estimates_meta}

    async def intelligence(self, quote_symbols: list[str], company_symbols: list[str]) -> dict[str, Any]:
        semaphore = asyncio.Semaphore(3)

        async def limited(call: Awaitable[tuple[Any, dict[str, Any]]]) -> tuple[Any, dict[str, Any]]:
            async with semaphore:
                return await call

        calls: dict[str, Awaitable[tuple[Any, dict[str, Any]]]] = {
            "earnings": limited(self.earnings_calendar(set(quote_symbols) | set(company_symbols)))
        }
        calls.update({f"quote:{symbol}": limited(self.quote(symbol)) for symbol in quote_symbols})
        calls.update({f"fundamentals:{symbol}": limited(self.fundamentals(symbol)) for symbol in company_symbols})
        names = list(calls)
        outcomes = await asyncio.gather(*calls.values(), return_exceptions=True)
        result: dict[str, Any] = {
            "quotes": {},
            "earnings": [],
            "fundamentals": {},
            "source_metadata": {},
            "errors": [],
        }
        for name, outcome in zip(names, outcomes, strict=True):
            if isinstance(outcome, BaseException):
                result["errors"].append(f"fmp:{name}: {type(outcome).__name__}: {outcome}")
                continue
            data, meta = outcome
            result["source_metadata"][name] = meta
            if name == "earnings":
                result["earnings"] = data
            else:
                kind, symbol = name.split(":", 1)
                result["quotes" if kind == "quote" else "fundamentals"][symbol] = data
        return result
