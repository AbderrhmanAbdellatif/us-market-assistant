from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any


NOISE = {"a", "an", "and", "at", "by", "for", "from", "in", "of", "on", "the", "to", "with"}


def _tokens(title: str) -> set[str]:
    return {token for token in re.findall(r"[a-z0-9]+", title.lower()) if token not in NOISE and len(token) > 1}


def _similar(left: str, right: str) -> bool:
    a, b = _tokens(left), _tokens(right)
    return bool(a and b and len(a & b) / len(a | b) >= 0.55)


def _parse_time(value: Any) -> datetime:
    text = str(value or "")
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    except ValueError:
        return datetime.min.replace(tzinfo=timezone.utc)


def classify_story(row: dict[str, Any]) -> tuple[str, int]:
    title = str(row.get("title") or "")
    lowered = title.lower()
    source = str(row.get("source") or "")
    if row.get("kind") == "sec_filing" or "sec edgar" in source.lower():
        return "SEC Filing", 80
    if any(term in lowered for term in ("rumor", "reportedly", "sources say", "may be considering")):
        return "Rumor", 45
    if row.get("kind") == "analyst_report":
        return "Analyst Report", 60
    if row.get("official") is True:
        return "Official Company Announcement", 80
    age_hours = (datetime.now(timezone.utc) - _parse_time(row.get("published_at_utc"))).total_seconds() / 3600
    high_impact = any(term in lowered for term in ("earnings", "guidance", "acquire", "merger", "investigation", "offering", "bankrupt", "sanction"))
    if 0 <= age_hours <= 3 and high_impact:
        return "Breaking News", 75
    return "Public Reporting", 50 + (10 if high_impact else 0)


def aggregate_news(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for row in rows:
        title = str(row.get("title") or "").strip()
        if not title:
            continue
        item = {
            "title": title,
            "description": row.get("description") or "Data unavailable.",
            "source": str(row.get("source") or "Data unavailable."),
            "published_at_utc": row.get("published_at_utc") or "Data unavailable.",
            "url": row.get("url") or "Data unavailable.",
            "affected_tickers": sorted(set(row.get("affected_tickers") or [])),
            "source_id": row.get("source_id"),
            "kind": row.get("kind"),
            "official": bool(row.get("official")),
        }
        item["classification"], item["impact_score"] = classify_story(item)
        normalized.append(item)
    normalized.sort(key=lambda row: (_parse_time(row["published_at_utc"]), row["impact_score"]), reverse=True)
    groups: list[dict[str, Any]] = []
    for item in normalized:
        match = next((group for group in groups if _similar(group["title"], item["title"])), None)
        if match is None:
            item["similar_story_count"] = 1
            item["sources"] = [item["source"]]
            groups.append(item)
            continue
        match["similar_story_count"] += 1
        match["sources"] = sorted(set(match["sources"] + [item["source"]]))
        match["affected_tickers"] = sorted(set(match["affected_tickers"] + item["affected_tickers"]))
        match["impact_score"] = max(match["impact_score"], item["impact_score"])
    return groups
