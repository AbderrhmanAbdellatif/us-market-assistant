from __future__ import annotations

import json
import statistics
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .config import PROJECT_ROOT


def _append_json_line(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(value, ensure_ascii=True, separators=(",", ":")) + "\n")


def _read_json_lines(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    records: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as handle:
        for line in handle:
            if line.strip():
                records.append(json.loads(line))
    return records


def record_theses(
    ai_output: dict[str, Any], packet: dict[str, Any], logger: Any
) -> list[str]:
    path = PROJECT_ROOT / "decision_journal" / "theses.jsonl"
    recorded: list[str] = []
    timestamp = packet["collected_at_utc"]
    score = packet["data_quality"]["overall_score"]
    for thesis in ai_output.get("actionable_theses", []):
        ticker = thesis["ticker"]
        price = packet["prices"].get(ticker)
        if not price:
            logger.warning("Thesis not journaled because price data is unavailable: %s", ticker)
            continue
        thesis_id = str(uuid.uuid4())
        review_date = (datetime.fromisoformat(timestamp) + timedelta(days=thesis["trading_days"] * 2)).date()
        evidence_time = price.get("as_of_utc") or timestamp
        record = {
            "id": thesis_id,
            "methodology_version": "1.0.0",
            "timestamp_utc": timestamp,
            "ticker": ticker,
            "recommendation": thesis["recommendation"],
            "thesis": thesis["thesis"],
            "supporting_evidence": [
                {
                    "fact": fact,
                    "source": "AI synthesis of source-stamped report packet",
                    "as_of_utc": evidence_time,
                    "reliability": "medium",
                }
                for fact in thesis["supporting_evidence"]
            ],
            "contradicting_evidence": [
                {
                    "fact": fact,
                    "source": "AI synthesis of source-stamped report packet",
                    "as_of_utc": evidence_time,
                    "reliability": "medium",
                }
                for fact in thesis["contradicting_evidence"]
            ],
            "entry_price": {
                "value": price["price"],
                "currency": price.get("currency", "USD"),
                "as_of_utc": price["as_of_utc"],
                "source": price["source"],
            },
            "initial_confidence": thesis["confidence"],
            "data_reliability_score": score,
            "key_risks": thesis["key_risks"],
            "expected_time_horizon": {
                "trading_days": thesis["trading_days"],
                "review_date": review_date.isoformat(),
            },
            "invalidation_conditions": [thesis["invalidation_level"]],
            "outcomes": {
                "performance_1d": None,
                "performance_1w": None,
                "performance_1m": None,
                "maximum_gain": None,
                "maximum_drawdown": None,
                "thesis_result": None,
                "attribution": None,
            },
        }
        _append_json_line(path, record)
        recorded.append(thesis_id)
    if recorded:
        logger.info("Recorded %d actionable theses in Decision Journal", len(recorded))
    return recorded


def update_outcomes(packet: dict[str, Any], logger: Any) -> int:
    thesis_path = PROJECT_ROOT / "decision_journal" / "theses.jsonl"
    event_path = PROJECT_ROOT / "decision_journal" / "outcome_events.jsonl"
    theses = _read_json_lines(thesis_path)
    events = _read_json_lines(event_path)
    existing = {(event["thesis_id"], event["window"]) for event in events}
    recorded = 0
    windows = {"1d": 1, "1w": 5, "1m": 21}
    for thesis in theses:
        metrics = packet.get("prices", {}).get(thesis["ticker"])
        if not metrics:
            continue
        entry_time = datetime.fromisoformat(thesis["entry_price"]["as_of_utc"])
        bars = [
            bar
            for bar in metrics.get("_bars", [])
            if datetime.fromtimestamp(bar["timestamp"], timezone.utc) > entry_time
        ]
        entry = thesis["entry_price"]["value"]
        direction = 1 if thesis["recommendation"] == "buy" else -1
        for window, sessions in windows.items():
            if (thesis["id"], window) in existing or len(bars) < sessions:
                continue
            observed = bars[sessions - 1]
            directional_return = direction * (observed["close"] / entry - 1) * 100
            observed_bars = bars[:sessions]
            directional_highs = [direction * (bar["high"] / entry - 1) * 100 for bar in observed_bars]
            directional_lows = [direction * (bar["low"] / entry - 1) * 100 for bar in observed_bars]
            event = {
                "event_id": str(uuid.uuid4()),
                "thesis_id": thesis["id"],
                "ticker": thesis["ticker"],
                "window": window,
                "sessions_elapsed": sessions,
                "observed_at_utc": datetime.fromtimestamp(observed["timestamp"], timezone.utc).isoformat(),
                "directional_return_pct": round(directional_return, 4),
                "maximum_gain_pct": round(max(directional_highs), 4),
                "maximum_drawdown_pct": round(min(directional_lows), 4),
                "price_direction_correct": directional_return > 0,
                "semantic_thesis_result": "Data unavailable.",
                "attribution": "Pending evidence-based monthly review.",
                "source": metrics["source"],
            }
            _append_json_line(event_path, event)
            existing.add((thesis["id"], window))
            recorded += 1
    if recorded:
        logger.info("Recorded %d Decision Journal outcome events", recorded)
    return recorded


def generate_monthly_review(now: datetime, universe: dict[str, list[str]], logger: Any) -> dict[str, Any]:
    first_this_month = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    last_previous_month = first_this_month - timedelta(days=1)
    period = last_previous_month.strftime("%Y-%m")
    output_dir = PROJECT_ROOT / "reports" / "performance" / period
    output_dir.mkdir(parents=True, exist_ok=True)
    json_path = output_dir / f"performance_review_{period}.json"
    markdown_path = output_dir / f"performance_review_{period}.md"
    if json_path.exists() and markdown_path.exists():
        return {"period": period, "status": "existing", "json": str(json_path), "markdown": str(markdown_path)}

    theses = _read_json_lines(PROJECT_ROOT / "decision_journal" / "theses.jsonl")
    events = _read_json_lines(PROJECT_ROOT / "decision_journal" / "outcome_events.jsonl")
    thesis_by_id = {thesis["id"]: thesis for thesis in theses}
    month_events = [
        event
        for event in events
        if event["window"] == "1m" and event["observed_at_utc"][:7] == period
    ]
    returns = [event["directional_return_pct"] for event in month_events]
    wins = [value for value in returns if value > 0]
    losses = [value for value in returns if value <= 0]
    risk_adjusted: float | None = None
    if len(returns) >= 2 and statistics.stdev(returns) > 0:
        risk_adjusted = statistics.mean(returns) / statistics.stdev(returns)

    brier_values: list[float] = []
    group_returns: dict[str, list[float]] = {}
    false_positives: list[str] = []
    for event in month_events:
        thesis = thesis_by_id.get(event["thesis_id"])
        if not thesis:
            continue
        probability = thesis["initial_confidence"] / 100
        outcome = 1.0 if event["price_direction_correct"] else 0.0
        brier_values.append((probability - outcome) ** 2)
        sector = next(
            (name for name, symbols in universe.items() if event["ticker"] in symbols and name not in {"etfs", "options_symbols"}),
            "unclassified",
        )
        thesis_type = f"{thesis['recommendation']}:{sector}"
        group_returns.setdefault(thesis_type, []).append(event["directional_return_pct"])
        if not event["price_direction_correct"]:
            false_positives.append(event["ticker"])

    ranked_groups = sorted(
        (
            {"thesis_type": group, "count": len(values), "average_return_pct": round(statistics.mean(values), 4)}
            for group, values in group_returns.items()
        ),
        key=lambda row: row["average_return_pct"],
        reverse=True,
    )
    proposals: list[dict[str, Any]] = []
    if len(brier_values) >= 20 and statistics.mean(brier_values) > 0.25:
        proposals.append(
            {
                "problem": "Confidence scores are poorly calibrated against 1-month directional outcomes.",
                "why_it_matters": "Overconfidence increases position size without a corresponding hit-rate advantage.",
                "proposed_solution": "Recalibrate confidence by empirical outcome bucket and market regime.",
                "expected_benefit": "Lower sizing error and improved downside control.",
                "estimated_effort": "Medium",
                "required_infrastructure": "Versioned calibration table and out-of-sample validation.",
                "priority": "High",
                "evidence": {"sample_size": len(brier_values), "brier_score": round(statistics.mean(brier_values), 4)},
            }
        )

    review = {
        "period": period,
        "generated_at_utc": now.astimezone(timezone.utc).isoformat(),
        "sample_size": len(returns),
        "win_rate_pct": round(len(wins) / len(returns) * 100, 2) if returns else None,
        "average_return_pct": round(statistics.mean(returns), 4) if returns else None,
        "average_loss_pct": round(statistics.mean(losses), 4) if losses else None,
        "risk_adjusted_performance_mean_over_std": round(risk_adjusted, 4) if risk_adjusted is not None else None,
        "confidence_calibration_brier_score": round(statistics.mean(brier_values), 4) if brier_values else None,
        "most_successful_thesis_type": ranked_groups[0] if ranked_groups else None,
        "least_successful_thesis_type": ranked_groups[-1] if ranked_groups else None,
        "all_thesis_types": ranked_groups,
        "most_common_analytical_mistakes": "Data unavailable.",
        "false_positives": sorted(false_positives),
        "false_negatives": "Data unavailable.",
        "improvement_proposals": proposals,
        "methodology_notes": [
            "Win rate uses 21-trading-session directional return, not semantic thesis correctness.",
            "Risk-adjusted performance is mean return divided by sample standard deviation; it is not an annualized Sharpe ratio.",
            "No methodology change is proposed without a minimum measured sample and explicit trigger.",
        ],
    }
    lines = [
        f"# Monthly Performance Review: {period}",
        "",
        f"- Sample size: {review['sample_size']}",
        f"- Win rate: {review['win_rate_pct'] if review['win_rate_pct'] is not None else 'Data unavailable.'}",
        f"- Average return: {review['average_return_pct'] if review['average_return_pct'] is not None else 'Data unavailable.'}",
        f"- Average loss: {review['average_loss_pct'] if review['average_loss_pct'] is not None else 'Data unavailable.'}",
        f"- Risk-adjusted performance: {review['risk_adjusted_performance_mean_over_std'] if review['risk_adjusted_performance_mean_over_std'] is not None else 'Data unavailable.'}",
        f"- Confidence calibration: {review['confidence_calibration_brier_score'] if review['confidence_calibration_brier_score'] is not None else 'Data unavailable.'}",
        "",
        "## Thesis Types",
        "",
        json.dumps(ranked_groups, ensure_ascii=True, indent=2) if ranked_groups else "Data unavailable.",
        "",
        "## Analytical Errors",
        "",
        "Data unavailable." if not returns else "Semantic error attribution requires evidence-based review.",
        "",
        "## Improvement Proposals",
        "",
        json.dumps(proposals, ensure_ascii=True, indent=2) if proposals else "No evidence-supported methodology changes.",
        "",
    ]
    json_path.write_text(json.dumps(review, ensure_ascii=True, indent=2), encoding="utf-8")
    markdown_path.write_text("\n".join(lines), encoding="utf-8")
    logger.info("Generated monthly performance review for %s with sample size %d", period, len(returns))
    return {"period": period, "status": "created", "json": str(json_path), "markdown": str(markdown_path)}
