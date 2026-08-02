from __future__ import annotations

from dataclasses import replace
from uuid import uuid4

from .models import Alert, ObservedEvent


BASE_IMPACT = {
    "Breaking News": 62,
    "Analyst Upgrade": 56,
    "Analyst Downgrade": 58,
    "Earnings Announcement": 68,
    "SEC Filing": 60,
    "Insider Buying": 67,
    "Insider Selling": 54,
    "Institutional Ownership Change": 57,
    "Large Price Gap": 72,
    "Unusual Volume": 56,
    "Relative Volume": 63,
    "High Volatility": 58,
    "52 Week Breakout": 64,
    "52 Week Breakdown": 68,
    "Trend Reversal": 55,
    "Moving Average Crossover": 52,
    "RSI Extreme": 45,
    "MACD Crossover": 48,
    "Options Volume Spike": 64,
    "Open Interest Spike": 65,
    "Gamma Flip Change": 76,
    "Call Wall Change": 58,
    "Put Wall Change": 58,
    "Max Pain Change": 45,
    "VIX Regime Change": 72,
    "Treasury Yield Change": 70,
    "Dollar Index Breakout": 66,
}


def _priority(impact: int, confidence: int, reliability: int, event: ObservedEvent) -> str:
    # Critical is deliberately gated by both source quality and evidence strength.
    critical_category = event.category in {
        "Breaking News",
        "Earnings Announcement",
        "SEC Filing",
        "Large Price Gap",
        "Gamma Flip Change",
        "VIX Regime Change",
        "Treasury Yield Change",
    }
    if critical_category and impact >= 85 and confidence >= 80 and reliability >= 75:
        return "Critical"
    if impact >= 70 and confidence >= 65 and reliability >= 60:
        return "High"
    if impact >= 50 and confidence >= 50 and reliability >= 45:
        return "Medium"
    return "Low"


def _action(priority: str) -> str:
    return {
        "Critical": "Review immediately; verify the primary source and current liquidity before changing risk.",
        "High": "Review promptly; require independent confirmation before any position change.",
        "Medium": "Monitor for confirmation; no trade based on this event alone.",
        "Low": "Log for context; no action without stronger evidence.",
    }[priority]


def score_event(event: ObservedEvent, watchlist_assets: set[str]) -> Alert:
    watchlist = bool(set(event.affected_assets) & watchlist_assets)
    impact = event.base_impact if event.base_impact is not None else BASE_IMPACT.get(event.category, 40)
    if watchlist:
        impact += 7
    if len(event.facts) >= 2:
        impact += 4
    if event.contradicting_evidence:
        impact -= min(10, len(event.contradicting_evidence) * 3)
    impact = max(0, min(100, int(round(impact))))
    confidence = min(event.evidence_confidence, event.data_reliability)
    priority = _priority(impact, confidence, event.data_reliability, event)
    now = event.observed_at_utc
    return Alert(
        id=str(uuid4()),
        first_seen_utc=now,
        last_seen_utc=now,
        category=event.category,
        event_type=event.event_type,
        priority=priority,
        impact_score=impact,
        confidence=confidence,
        data_reliability=event.data_reliability,
        affected_assets=event.affected_assets,
        reason=event.reason,
        suggested_action=event.suggested_action or _action(priority),
        source=event.source,
        source_event_ids=(event.source_event_id,),
        facts=event.facts,
        contradicting_evidence=event.contradicting_evidence,
        metrics=event.metrics,
        watchlist=watchlist,
        exact_key=event.exact_key,
        merge_key=event.merge_key,
        email_status="Pending" if priority == "Critical" else "Not eligible",
    )


def with_email_status(alert: Alert, status: str) -> Alert:
    return replace(alert, email_status=status)
