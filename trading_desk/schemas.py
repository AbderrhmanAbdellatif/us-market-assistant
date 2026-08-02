from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


Reliability = Literal[
    "High Reliability",
    "Medium Reliability",
    "Low Reliability",
    "Data Unavailable",
]


class SourceMetadata(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: str
    endpoint: str
    fetched_at_utc: datetime
    cache_status: Literal["network", "fresh", "stale"]
    age_seconds: int = 0


class PriceRecord(BaseModel):
    model_config = ConfigDict(extra="allow")

    symbol: str
    price: float = Field(gt=0)
    currency: str = "USD"
    as_of_utc: datetime
    return_1d_pct: float | None = None
    return_5d_pct: float | None = None
    return_20d_pct: float | None = None
    return_60d_pct: float | None = None
    volume: int | None = Field(default=None, ge=0)
    source: str


class DataQuality(BaseModel):
    model_config = ConfigDict(extra="forbid")

    categories: dict[str, Reliability]
    overall_score: int = Field(ge=0, le=100)
    maximum_analytical_confidence: int = Field(ge=0, le=100)
    method: str


class ProviderHealth(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: str
    success: int = 0
    failure: int = 0
    stale_cache: int = 0
    entitlement_failures: int = 0
    last_error: str | None = None


class CollectionPacket(BaseModel):
    model_config = ConfigDict(extra="allow")

    collected_at_utc: datetime
    data_scope: dict[str, Any]
    prices: dict[str, dict[str, Any]]
    options: dict[str, dict[str, Any]]
    company_intelligence: dict[str, dict[str, Any]]
    calendars: dict[str, Any]
    macro: dict[str, Any]
    sector_rotation: list[dict[str, Any]]
    institutional_positioning: dict[str, Any]
    provider_health: dict[str, Any]
    data_quality: DataQuality
    changes_since_previous: dict[str, Any]
    collection_errors: list[str]
