from __future__ import annotations

from typing import Any

from .base import AsyncProviderClient


class NewsApiClient(AsyncProviderClient):
    provider = "newsapi"
    base_url = "https://newsapi.org"

    def auth_headers(self) -> dict[str, str]:
        return {"X-Api-Key": self.api_key}

    async def market_news(self) -> dict[str, Any]:
        query = (
            '("artificial intelligence" OR semiconductor OR defense OR robotics OR nuclear '
            'OR energy OR "US stocks")'
        )
        payload, meta = await self.get_json(
            "/v2/everything",
            params={"q": query, "language": "en", "sortBy": "publishedAt", "pageSize": 100},
            ttl_seconds=900,
            cache_key="thematic-market-news",
        )
        articles = []
        for row in payload.get("articles") or []:
            articles.append(
                {
                    "title": row.get("title"),
                    "description": row.get("description"),
                    "published_at_utc": row.get("publishedAt"),
                    "publisher": (row.get("source") or {}).get("name"),
                    "url": row.get("url"),
                }
            )
        return {"articles": articles, "source_metadata": meta}
