from __future__ import annotations

from datetime import date, timedelta
from typing import Any
from urllib.parse import quote

from .base import AsyncProviderClient


class PolygonClient(AsyncProviderClient):
    provider = "polygon"
    base_url = "https://api.polygon.io"

    def auth_params(self) -> dict[str, str]:
        return {"apiKey": self.api_key}

    @staticmethod
    def provider_symbol(symbol: str) -> str:
        return {"BTC-USD": "X:BTCUSD", "ETH-USD": "X:ETHUSD"}.get(symbol, symbol)

    async def bars(self, symbol: str, *, lookback_days: int = 430) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        end = date.today()
        start = end - timedelta(days=lookback_days)
        polygon_symbol = quote(self.provider_symbol(symbol), safe=":")
        endpoint = f"/v2/aggs/ticker/{polygon_symbol}/range/1/day/{start.isoformat()}/{end.isoformat()}"
        payload, meta = await self.get_json(
            endpoint,
            params={"adjusted": "true", "sort": "asc", "limit": 50000},
            ttl_seconds=600,
            cache_key=f"bars:{symbol}",
        )
        results = payload.get("results") or []
        if len(results) < 2:
            raise ValueError(f"Polygon returned insufficient history for {symbol}")
        return results, meta

    async def option_chain(
        self, symbol: str, *, max_pages: int = 4
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        endpoint = f"/v3/snapshot/options/{quote(symbol, safe='')}"
        params: dict[str, Any] = {"limit": 250}
        rows: list[dict[str, Any]] = []
        metadata: list[dict[str, Any]] = []
        for page in range(max_pages):
            payload, meta = await self.get_json(
                endpoint,
                params=params,
                ttl_seconds=1800,
                cache_key=f"option-chain:{symbol}:page:{page}",
            )
            rows.extend(payload.get("results") or [])
            metadata.append(meta)
            next_url = payload.get("next_url")
            if not next_url:
                break
            endpoint = next_url.replace(self.base_url, "").split("?", 1)[0]
            params = {"limit": 250, "cursor": next_url.split("cursor=", 1)[-1].split("&", 1)[0]}
        return rows, metadata
