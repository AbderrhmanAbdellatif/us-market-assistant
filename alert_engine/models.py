from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any


PRIORITIES = ("Critical", "High", "Medium", "Low")
SCOPED_SOURCE_VERSIONS = {
    "Finnhub / SEC insider transaction": 1,
    "SEC EDGAR submissions": 2,
}


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def stable_hash(value: Any) -> str:
    material = json.dumps(value, ensure_ascii=True, sort_keys=True, default=str, separators=(",", ":"))
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def source_scope(source: str, asset: str | None = None) -> str:
    version = SCOPED_SOURCE_VERSIONS.get(source)
    if version is None:
        return source
    return f"{source}:v{version}|{asset or 'UNSCOPED'}"


@dataclass(frozen=True)
class ObservedEvent:
    category: str
    event_type: str
    observed_at_utc: str
    affected_assets: tuple[str, ...]
    reason: str
    source: str
    source_event_id: str
    data_reliability: int
    evidence_confidence: int
    facts: tuple[str, ...] = ()
    contradicting_evidence: tuple[str, ...] = ()
    metrics: dict[str, Any] = field(default_factory=dict)
    base_impact: int | None = None
    suggested_action: str | None = None
    dedupe_token: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "affected_assets", tuple(sorted({asset.upper() for asset in self.affected_assets if asset})))
        object.__setattr__(self, "data_reliability", max(0, min(100, int(self.data_reliability))))
        object.__setattr__(self, "evidence_confidence", max(0, min(100, int(self.evidence_confidence))))

    @property
    def exact_key(self) -> str:
        token = self.dedupe_token or self.source_event_id
        return stable_hash([self.category, self.event_type, self.affected_assets, self.source, token])

    @property
    def merge_key(self) -> str:
        return stable_hash([self.category, self.affected_assets])

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class Alert:
    id: str
    first_seen_utc: str
    last_seen_utc: str
    category: str
    event_type: str
    priority: str
    impact_score: int
    confidence: int
    data_reliability: int
    affected_assets: tuple[str, ...]
    reason: str
    suggested_action: str
    source: str
    source_event_ids: tuple[str, ...]
    facts: tuple[str, ...]
    contradicting_evidence: tuple[str, ...]
    metrics: dict[str, Any]
    watchlist: bool
    exact_key: str
    merge_key: str
    occurrences: int = 1
    outcome: str = "Pending"
    email_status: str = "Not eligible"

    def __post_init__(self) -> None:
        if self.priority not in PRIORITIES:
            raise ValueError(f"Unsupported alert priority: {self.priority}")
        if self.confidence > self.data_reliability:
            raise ValueError("Alert confidence cannot exceed data reliability")

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)
