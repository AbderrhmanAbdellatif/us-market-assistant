from __future__ import annotations

import asyncio
from typing import Any

from .base import AsyncProviderClient, ProviderError


class AlphaVantageClient(AsyncProviderClient):
    provider = "alpha_vantage"
    base_url = "https://www.alphavantage.co"

    def auth_params(self) -> dict[str, str]:
        return {"apikey": self.api_key}

    def validate_payload(self, endpoint: str, payload: Any) -> None:
        super().validate_payload(endpoint, payload)
        if isinstance(payload, dict):
            for key in ("Error Message", "Note", "Information"):
                if payload.get(key):
                    raise ProviderError(f"{self.provider} {endpoint}: {str(payload[key])[:300]}")

    async def quote(self, symbol: str, ttl_seconds: int) -> tuple[dict[str, Any], dict[str, Any]]:
        payload, meta = await self.get_json(
            "/query",
            params={"function": "GLOBAL_QUOTE", "symbol": symbol},
            ttl_seconds=ttl_seconds,
            cache_key=f"quote:{symbol}",
        )
        row = payload.get("Global Quote") or {} if isinstance(payload, dict) else {}
        try:
            price = float(row.get("05. price"))
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Alpha Vantage returned no valid quote for {symbol}") from exc
        return {
            "symbol": symbol,
            "price": price,
            "previous_close": row.get("08. previous close"),
            "volume": row.get("06. volume"),
            "change_pct": row.get("10. change percent"),
            "as_of_date": row.get("07. latest trading day"),
            "provider": self.provider,
            "source": "Alpha Vantage end-of-day global quote",
        }, meta

    async def insider_transactions(
        self, symbol: str, ttl_seconds: int
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        payload, meta = await self.get_json(
            "/query",
            params={"function": "INSIDER_TRANSACTIONS", "symbol": symbol},
            ttl_seconds=ttl_seconds,
            cache_key=f"insider:{symbol}",
        )
        rows = payload.get("data") or [] if isinstance(payload, dict) else []
        selected = []
        for row in rows:
            if str(row.get("ticker") or "").upper() != symbol:
                continue
            selected.append(
                {
                    key: row.get(key)
                    for key in (
                        "ticker",
                        "transaction_date",
                        "executive",
                        "executive_title",
                        "security_type",
                        "acquisition_or_disposal",
                        "shares",
                        "share_price",
                    )
                    if row.get(key) is not None
                }
            )
            if len(selected) >= 100:
                break
        return selected, meta

    async def intelligence(self, quote_symbol: str, insider_symbol: str, ttl_seconds: int) -> dict[str, Any]:
        result: dict[str, Any] = {
            "quotes": {},
            "insider_transactions": {},
            "source_metadata": {},
            "errors": [],
        }
        try:
            quote, meta = await self.quote(quote_symbol, ttl_seconds)
            result["quotes"][quote_symbol] = quote
            result["source_metadata"][f"quote:{quote_symbol}"] = meta
        except Exception as exc:  # noqa: BLE001
            result["errors"].append(f"alpha_vantage:quote:{quote_symbol}: {type(exc).__name__}: {exc}")
        await asyncio.sleep(1.1)
        try:
            rows, meta = await self.insider_transactions(insider_symbol, ttl_seconds)
            result["insider_transactions"][insider_symbol] = rows
            result["source_metadata"][f"insider:{insider_symbol}"] = meta
        except Exception as exc:  # noqa: BLE001
            result["errors"].append(f"alpha_vantage:insider:{insider_symbol}: {type(exc).__name__}: {exc}")
        return result
