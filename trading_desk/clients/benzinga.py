from __future__ import annotations

import asyncio
from datetime import date, timedelta
from typing import Any

from .base import AsyncProviderClient


class BenzingaClient(AsyncProviderClient):
    provider = "benzinga"
    base_url = "https://api.benzinga.com"

    def auth_params(self) -> dict[str, str]:
        return {"token": self.api_key}

    @staticmethod
    def rows(payload: Any, key: str) -> list[dict[str, Any]]:
        if isinstance(payload, list):
            return [row for row in payload if isinstance(row, dict)]
        if isinstance(payload, dict):
            value = payload.get(key) or payload.get("data") or []
            if isinstance(value, list):
                return [row for row in value if isinstance(row, dict)]
        return []

    async def intelligence(self, symbols: list[str]) -> dict[str, Any]:
        today = date.today()
        start = today - timedelta(days=7)
        end = today + timedelta(days=3)
        ticker_filter = ",".join(symbols)
        calls = {
            "news": self.get_json(
                "/api/v2/news",
                params={
                    "tickers": ticker_filter,
                    "dateFrom": start.isoformat(),
                    "dateTo": today.isoformat(),
                    "pageSize": 100,
                    "displayOutput": "abstract",
                },
                ttl_seconds=900,
                cache_key="market-news",
            ),
            "earnings": self.get_json(
                "/api/v2.1/calendar/earnings",
                params={
                    "parameters[date_from]": today.isoformat(),
                    "parameters[date_to]": end.isoformat(),
                    "parameters[tickers]": ticker_filter,
                    "pagesize": 1000,
                },
                ttl_seconds=21600,
                cache_key=f"earnings:{today}",
            ),
            "ratings": self.get_json(
                "/api/v2.1/calendar/ratings",
                params={
                    "parameters[date_from]": start.isoformat(),
                    "parameters[date_to]": today.isoformat(),
                    "parameters[tickers]": ticker_filter,
                    "pagesize": 1000,
                },
                ttl_seconds=21600,
                cache_key=f"ratings:{start}:{today}",
            ),
            "option_activity": self.get_json(
                "/api/v1/signal/option_activity",
                params={
                    "parameters[date_from]": start.isoformat(),
                    "parameters[date_to]": today.isoformat(),
                    "parameters[tickers]": ticker_filter,
                    "pageSize": 1000,
                },
                ttl_seconds=900,
                cache_key=f"option-activity:{start}:{today}",
            ),
            "economics": self.get_json(
                "/api/v2.1/calendar/economics",
                params={
                    "parameters[date_from]": today.isoformat(),
                    "parameters[date_to]": end.isoformat(),
                    "parameters[importance]": 2,
                    "country": "USA",
                    "pagesize": 1000,
                },
                ttl_seconds=21600,
                cache_key=f"economics:{today}:{end}",
            ),
        }
        names = list(calls)
        outcomes = await asyncio.gather(*calls.values(), return_exceptions=True)
        result: dict[str, Any] = {"errors": [], "source_metadata": {}}
        key_map = {
            "news": "news",
            "earnings": "earnings",
            "ratings": "ratings",
            "option_activity": "option_activity",
            "economics": "economics",
        }
        for name, outcome in zip(names, outcomes, strict=True):
            if isinstance(outcome, BaseException):
                result[name] = []
                result["errors"].append(f"benzinga:{name}: {type(outcome).__name__}: {outcome}")
                continue
            payload, meta = outcome
            result[name] = self.rows(payload, key_map[name])
            result["source_metadata"][name] = meta
        return result
