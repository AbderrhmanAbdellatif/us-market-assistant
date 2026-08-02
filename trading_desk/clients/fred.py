from __future__ import annotations

import asyncio
from typing import Any

from .base import AsyncProviderClient


SERIES = {
    "treasury_10y": "DGS10",
    "treasury_5y": "DGS5",
    "treasury_2y": "DGS2",
    "treasury_3m": "DTB3",
    "dollar_index_broad": "DTWEXBGS",
    "oil_wti": "DCOILWTICO",
    "gold_price_index_proxy": "NASDAQQGLDI",
    "vix": "VIXCLS",
    "high_yield_spread": "BAMLH0A0HYM2",
}


class FredClient(AsyncProviderClient):
    provider = "fred"
    base_url = "https://api.stlouisfed.org"

    def auth_params(self) -> dict[str, str]:
        return {"api_key": self.api_key, "file_type": "json"}

    async def series(self, label: str, series_id: str) -> dict[str, Any]:
        payload, meta = await self.get_json(
            "/fred/series/observations",
            params={"series_id": series_id, "sort_order": "desc", "limit": 10},
            ttl_seconds=21600,
            cache_key=f"series:{series_id}",
        )
        observations = [row for row in payload.get("observations") or [] if row.get("value") not in {None, "."}]
        latest = observations[0] if observations else None
        previous = observations[1] if len(observations) > 1 else None
        value = float(latest["value"]) if latest else None
        previous_value = float(previous["value"]) if previous else None
        return {
            "label": label,
            "series_id": series_id,
            "value": value,
            "previous_value": previous_value,
            "change": round(value - previous_value, 4) if value is not None and previous_value is not None else None,
            "observation_date": latest.get("date") if latest else None,
            "source": "Federal Reserve Bank of St. Louis FRED",
            "source_metadata": meta,
        }

    async def macro_snapshot(self) -> dict[str, Any]:
        labels = list(SERIES)
        outcomes = await asyncio.gather(
            *(self.series(label, SERIES[label]) for label in labels), return_exceptions=True
        )
        result: dict[str, Any] = {}
        errors: list[str] = []
        for label, outcome in zip(labels, outcomes, strict=True):
            if isinstance(outcome, BaseException):
                result[label] = "Data unavailable."
                errors.append(f"fred:{label}: {type(outcome).__name__}: {outcome}")
            else:
                result[label] = outcome
        return {"series": result, "errors": errors}
