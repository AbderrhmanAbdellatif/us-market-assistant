from __future__ import annotations

import difflib
import math
import re
from collections import Counter, defaultdict
from datetime import datetime, timezone
from statistics import mean
from typing import Any


UNAVAILABLE = "Data unavailable."


def _number(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def markdown_section(markdown: str, heading: str) -> str:
    start = markdown.find(heading)
    if start < 0:
        return ""
    start += len(heading)
    next_heading = markdown.find("\n# ", start)
    return markdown[start : next_heading if next_heading >= 0 else len(markdown)].strip()


def current_regime(report: dict[str, Any]) -> str:
    markdown = ((report.get("ai") or {}).get("output") or {}).get("report_markdown") or ""
    section = markdown_section(markdown, "# Market Regime")
    match = re.search(r"\*\*Interpretation:\*\*\s*([^\n]+)", section)
    if match:
        return match.group(1).strip()
    return UNAVAILABLE


def trend_label(metrics: dict[str, Any]) -> str:
    return_20d = _number(metrics.get("return_20d_pct"))
    distance_ma20 = _number(metrics.get("distance_ma20_pct"))
    if return_20d is None or distance_ma20 is None:
        return "Unknown"
    if return_20d > 0 and distance_ma20 > 0:
        return "Up"
    if return_20d < 0 and distance_ma20 < 0:
        return "Down"
    return "Mixed"


def market_overview(report: dict[str, Any]) -> list[dict[str, Any]]:
    market = report.get("market_data") or {}
    prices = market.get("prices") or {}
    macro = (market.get("macro") or {}).get("series") or {}
    rows: list[dict[str, Any]] = []
    direct = [
        ("SPY", "SPY"),
        ("QQQ", "QQQ"),
        ("DIA", "DIA"),
        ("IWM", "IWM"),
        ("Bitcoin", "BTC-USD"),
        ("Ethereum", "ETH-USD"),
    ]
    for label, symbol in direct:
        value = prices.get(symbol) or {}
        rows.append(
            {
                "Asset": label,
                "Symbol": symbol,
                "Price": value.get("price", UNAVAILABLE),
                "Daily Change": value.get("return_1d_pct", UNAVAILABLE),
                "Weekly Change": value.get("return_5d_pct", UNAVAILABLE),
                "Trend": trend_label(value),
                "Change Unit": "%",
                "As Of": value.get("as_of_utc", UNAVAILABLE),
                "Source": value.get("source", UNAVAILABLE),
            }
        )
    macro_assets = [
        ("VIX", "vix", "index points"),
        ("DXY*", "dollar_index_broad", "index points"),
        ("US10Y", "treasury_10y", "percentage points"),
        ("Gold*", "gold_price_index_proxy", "index points"),
        ("Oil", "oil_wti", "USD"),
    ]
    for label, key, unit in macro_assets:
        value = macro.get(key)
        if not isinstance(value, dict):
            value = {}
        change = value.get("change", UNAVAILABLE)
        trend = "Unknown"
        numeric_change = _number(change)
        if numeric_change is not None:
            trend = "Rising" if numeric_change > 0 else ("Falling" if numeric_change < 0 else "Flat")
        rows.append(
            {
                "Asset": label,
                "Symbol": key,
                "Price": value.get("value", UNAVAILABLE),
                "Daily Change": change,
                "Weekly Change": UNAVAILABLE,
                "Trend": trend,
                "Change Unit": unit,
                "As Of": value.get("observation_date", UNAVAILABLE),
                "Source": value.get("source", UNAVAILABLE),
            }
        )
    order = ["SPY", "QQQ", "DIA", "IWM", "VIX", "DXY*", "US10Y", "Gold*", "Oil", "Bitcoin", "Ethereum"]
    by_asset = {row["Asset"]: row for row in rows}
    return [by_asset[name] for name in order]


def _analyst_score(company: dict[str, Any]) -> float | None:
    trends = company.get("recommendation_trends")
    if isinstance(trends, dict):
        observations = trends.get("observations") or []
        if observations:
            latest = observations[0]
            weights = {"strongBuy": 100, "buy": 75, "hold": 50, "sell": 25, "strongSell": 0}
            total = sum(_number(latest.get(key)) or 0 for key in weights)
            if total:
                return round(sum((_number(latest.get(key)) or 0) * weight for key, weight in weights.items()) / total, 1)
    ratings = company.get("analyst_ratings")
    if isinstance(ratings, list) and ratings:
        scores = []
        for row in ratings:
            value = str(row.get("rating_current") or "").lower()
            if any(term in value for term in ("buy", "outperform", "overweight")):
                scores.append(75)
            elif any(term in value for term in ("sell", "underperform", "underweight")):
                scores.append(25)
            elif value:
                scores.append(50)
        return round(mean(scores), 1) if scores else None
    if isinstance(ratings, dict):
        value = str(ratings.get("mean_rating") or "").lower()
        if any(term in value for term in ("buy", "outperform", "overweight")):
            return 75.0
        if any(term in value for term in ("sell", "underperform", "underweight")):
            return 25.0
        if value:
            return 50.0
    return None


def _news_score(company: dict[str, Any]) -> int:
    source_ids = set()
    for row in company.get("benzinga_news") or []:
        source_ids.add(str(row.get("id") or row.get("title") or ""))
    for row in company.get("news") or []:
        source_ids.add(str(row.get("url") or row.get("title") or ""))
    source_ids.discard("")
    return min(100, len(source_ids) * 20)


def _risk_label(metrics: dict[str, Any]) -> str:
    volatility = _number(metrics.get("realized_volatility_20d_pct"))
    if volatility is None:
        return UNAVAILABLE
    if volatility < 25:
        return "Low"
    if volatility < 45:
        return "Medium"
    return "High"


def watchlist_rows(report: dict[str, Any], symbols: list[str]) -> list[dict[str, Any]]:
    market = report.get("market_data") or {}
    prices = market.get("prices") or {}
    companies = market.get("company_intelligence") or {}
    theses = ((report.get("ai") or {}).get("output") or {}).get("actionable_theses") or []
    thesis_by_ticker = {str(row.get("ticker") or "").upper(): row for row in theses}
    rows = []
    for symbol in symbols:
        metrics = prices.get(symbol) or {}
        company = companies.get(symbol) or {}
        thesis = thesis_by_ticker.get(symbol)
        rows.append(
            {
                "Ticker": symbol,
                "Price": metrics.get("price", UNAVAILABLE),
                "Daily %": metrics.get("return_1d_pct", UNAVAILABLE),
                "Volume": metrics.get("volume", UNAVAILABLE),
                "Volume / 20D": metrics.get("volume_ratio_20d", UNAVAILABLE),
                "Trend": trend_label(metrics),
                "News Score": _news_score(company),
                "Analyst Score": _analyst_score(company) if company else None,
                "Risk": _risk_label(metrics),
                "AI Rating": str(thesis.get("recommendation") or "Watch").upper() if thesis else "Watch",
                "AI Confidence": thesis.get("confidence", UNAVAILABLE) if thesis else UNAVAILABLE,
                "As Of": metrics.get("as_of_utc", UNAVAILABLE),
            }
        )
    return rows


def opportunity_rows(report: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    output = ((report.get("ai") or {}).get("output") or {})
    groups: dict[str, list[dict[str, Any]]] = {"Top Buy Ideas": [], "Top Sell Ideas": [], "Watch Only": [], "No Trade": []}
    for thesis in output.get("actionable_theses") or []:
        row = {
            "Ticker": thesis.get("ticker"),
            "Confidence": thesis.get("confidence"),
            "Expected Return": UNAVAILABLE,
            "Risk": thesis.get("risk_level", UNAVAILABLE),
            "Time Horizon": thesis.get("time_horizon", UNAVAILABLE),
            "Entry Zone": thesis.get("entry_zone", UNAVAILABLE),
            "Invalidation": thesis.get("invalidation_level", UNAVAILABLE),
            "Thesis": thesis.get("thesis", UNAVAILABLE),
        }
        group = "Top Buy Ideas" if thesis.get("recommendation") == "buy" else "Top Sell Ideas"
        groups[group].append(row)
    for values in groups.values():
        values.sort(key=lambda row: (row.get("Confidence") or -1), reverse=True)
    if not groups["Top Buy Ideas"] and not groups["Top Sell Ideas"]:
        decision = output.get("executive_decision") or {}
        groups["No Trade"].append(
            {
                "Decision": decision.get("action", "No Trade"),
                "Highest Conviction": decision.get("highest_conviction", "None"),
                "Invalidation": decision.get("invalidation", UNAVAILABLE),
            }
        )
    return groups


def _headline_tokens(value: str) -> set[str]:
    stop = {"the", "a", "an", "and", "or", "to", "of", "for", "in", "on", "with", "as", "is"}
    return {token for token in re.findall(r"[a-z0-9]+", value.lower()) if token not in stop and len(token) > 1}


def merged_news(report: dict[str, Any]) -> list[dict[str, Any]]:
    market = report.get("market_data") or {}
    rows: list[dict[str, Any]] = []
    global_news = market.get("news_intelligence") or {}
    for item in global_news.get("benzinga") or []:
        stocks = item.get("stocks") or []
        tickers = [str(row.get("name") or row.get("ticker") or row) for row in stocks]
        rows.append(
            {
                "Headline": item.get("title"),
                "Source": item.get("author") or "Benzinga",
                "Time": item.get("created") or item.get("updated") or UNAVAILABLE,
                "Impact": UNAVAILABLE,
                "Affected Tickers": ", ".join(filter(None, tickers)) or UNAVAILABLE,
                "AI Summary": UNAVAILABLE,
            }
        )
    for item in global_news.get("newsapi") or []:
        rows.append(
            {
                "Headline": item.get("title"),
                "Source": item.get("publisher") or "NewsAPI",
                "Time": item.get("published_at_utc") or UNAVAILABLE,
                "Impact": UNAVAILABLE,
                "Affected Tickers": UNAVAILABLE,
                "AI Summary": UNAVAILABLE,
            }
        )
    for symbol, company in (market.get("company_intelligence") or {}).items():
        for item in company.get("news") or []:
            rows.append(
                {
                    "Headline": item.get("title"),
                    "Source": item.get("publisher") or "Nasdaq",
                    "Time": item.get("published") or UNAVAILABLE,
                    "Impact": UNAVAILABLE,
                    "Affected Tickers": symbol,
                    "AI Summary": UNAVAILABLE,
                }
            )

    groups: list[dict[str, Any]] = []
    for row in rows:
        headline = str(row.get("Headline") or "").strip()
        if not headline:
            continue
        tokens = _headline_tokens(headline)
        match = None
        for group in groups:
            denominator = len(tokens | group["_tokens"])
            similarity = len(tokens & group["_tokens"]) / denominator if denominator else 0
            if similarity >= 0.72:
                match = group
                break
        if match:
            match["Similar Stories"] += 1
            if row["Source"] not in match["Source"].split(", "):
                match["Source"] += ", " + row["Source"]
            if row["Affected Tickers"] != UNAVAILABLE:
                existing = set(match["Affected Tickers"].split(", ")) if match["Affected Tickers"] != UNAVAILABLE else set()
                existing.update(row["Affected Tickers"].split(", "))
                match["Affected Tickers"] = ", ".join(sorted(existing))
        else:
            groups.append({**row, "Similar Stories": 1, "_tokens": tokens})
    for group in groups:
        group.pop("_tokens", None)
    return groups


PROVIDER_QUOTAS = {
    "alpha_vantage": "25 calls/day",
    "fmp": "250 calls/day",
}


def api_status(report: dict[str, Any], logs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    health = (report.get("market_data") or {}).get("provider_health") or {}
    requests: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in logs:
        if row.get("message") == "provider_request" and row.get("provider"):
            requests[str(row["provider"])].append(row)
    providers = sorted(set(health) | set(requests))
    result = []
    for provider in providers:
        provider_health = health.get(provider) or {}
        provider_requests = requests.get(provider) or []
        durations = [_number(row.get("duration_ms")) for row in provider_requests]
        durations = [value for value in durations if value is not None]
        errors = int(provider_health.get("failure") or 0) + int(provider_health.get("entitlement_failures") or 0)
        status = "Healthy" if provider_health.get("success", 0) and not errors else ("Degraded" if provider_health else "Observed")
        result.append(
            {
                "API": provider,
                "Status": status,
                "Latency ms": round(mean(durations), 1) if durations else UNAVAILABLE,
                "Quota": PROVIDER_QUOTAS.get(provider, UNAVAILABLE),
                "Last Call": provider_requests[-1].get("timestamp_utc", UNAVAILABLE) if provider_requests else UNAVAILABLE,
                "Errors": errors,
                "Response Time ms": provider_requests[-1].get("duration_ms", UNAVAILABLE) if provider_requests else UNAVAILABLE,
                "Cache Hits": provider_health.get("success", 0),
                "Last Error": provider_health.get("last_error") or "None",
            }
        )
    return result


def alerts(report: dict[str, Any]) -> list[dict[str, Any]]:
    market = report.get("market_data") or {}
    output: list[dict[str, Any]] = []
    for symbol, metrics in (market.get("prices") or {}).items():
        daily = _number(metrics.get("return_1d_pct"))
        volume_ratio = _number(metrics.get("volume_ratio_20d"))
        if daily is not None and abs(daily) >= 3:
            output.append(
                {
                    "Severity": "High" if abs(daily) >= 5 else "Medium",
                    "Type": "Large Price Move",
                    "Ticker": symbol,
                    "Detail": f"Daily move {daily:+.2f}%",
                    "As Of": metrics.get("as_of_utc", UNAVAILABLE),
                }
            )
        if volume_ratio is not None and volume_ratio >= 2:
            output.append(
                {
                    "Severity": "Medium",
                    "Type": "High Volume",
                    "Ticker": symbol,
                    "Detail": f"Volume is {volume_ratio:.2f}x the 20-day average",
                    "As Of": metrics.get("as_of_utc", UNAVAILABLE),
                }
            )
    for symbol, company in (market.get("company_intelligence") or {}).items():
        ratings = company.get("analyst_ratings")
        if not isinstance(ratings, list):
            continue
        for rating in ratings[:3]:
            action = str(rating.get("action_company") or "")
            if any(term in action.lower() for term in ("upgrade", "downgrade", "initiates")):
                output.append(
                    {
                        "Severity": "Medium",
                        "Type": "Analyst Rating",
                        "Ticker": symbol,
                        "Detail": f"{action}: {rating.get('rating_prior')} to {rating.get('rating_current')}",
                        "As Of": rating.get("date", UNAVAILABLE),
                    }
                )
    flow = (market.get("institutional_positioning") or {}).get("options_flow")
    if isinstance(flow, list):
        for row in flow[:5]:
            output.append(
                {
                    "Severity": "Medium",
                    "Type": "Options Activity",
                    "Ticker": row.get("ticker") or row.get("underlying_symbol") or UNAVAILABLE,
                    "Detail": f"{row.get('put_call', UNAVAILABLE)} activity; reported cost basis {row.get('cost_basis', UNAVAILABLE)}",
                    "As Of": row.get("date", UNAVAILABLE),
                }
            )
    severity_order = {"High": 0, "Medium": 1, "Low": 2}
    output.sort(key=lambda row: severity_order.get(row["Severity"], 9))
    return output


def journal_metrics(
    theses: list[dict[str, Any]], reviews: list[dict[str, Any]]
) -> dict[str, Any]:
    latest = reviews[-1] if reviews else {}
    metrics = {
        "Sample Size": latest.get("sample_size", len(theses)),
        "Win Rate": latest.get("win_rate_pct"),
        "Average Return": latest.get("average_return_pct"),
        "Average Loss": latest.get("average_loss_pct"),
        "Accuracy": latest.get("win_rate_pct"),
        "Best Sector": UNAVAILABLE,
        "Worst Sector": UNAVAILABLE,
        "Largest Winner": UNAVAILABLE,
        "Largest Loser": UNAVAILABLE,
        "Confidence Calibration": latest.get("confidence_calibration_brier_score"),
        "Risk Adjusted": latest.get("risk_adjusted_performance_mean_over_std"),
    }
    return {key: (UNAVAILABLE if value is None else value) for key, value in metrics.items()}


def compare_reports(left: dict[str, Any], right: dict[str, Any]) -> dict[str, Any]:
    left_market = left.get("market_data") or {}
    right_market = right.get("market_data") or {}
    left_output = ((left.get("ai") or {}).get("output") or {})
    right_output = ((right.get("ai") or {}).get("output") or {})
    symbols = sorted(set(left_market.get("prices") or {}) | set(right_market.get("prices") or {}))
    price_changes = []
    for symbol in symbols:
        left_price = _number((left_market.get("prices") or {}).get(symbol, {}).get("price"))
        right_price = _number((right_market.get("prices") or {}).get(symbol, {}).get("price"))
        change = None
        if left_price and right_price:
            change = round((right_price / left_price - 1) * 100, 4)
        price_changes.append(
            {"Ticker": symbol, "Left Price": left_price, "Right Price": right_price, "Change %": change}
        )
    left_markdown = left_output.get("report_markdown") or ""
    right_markdown = right_output.get("report_markdown") or ""
    diff = "\n".join(
        difflib.unified_diff(
            left_markdown.splitlines(),
            right_markdown.splitlines(),
            fromfile=str(left.get("generated_at_utc") or "left"),
            tofile=str(right.get("generated_at_utc") or "right"),
            lineterm="",
        )
    )
    return {
        "summary": [
            {
                "Metric": "Data Reliability",
                "Left": (left_market.get("data_quality") or {}).get("overall_score", UNAVAILABLE),
                "Right": (right_market.get("data_quality") or {}).get("overall_score", UNAVAILABLE),
            },
            {
                "Metric": "Decision",
                "Left": (left_output.get("executive_decision") or {}).get("action", UNAVAILABLE),
                "Right": (right_output.get("executive_decision") or {}).get("action", UNAVAILABLE),
            },
            {
                "Metric": "Actionable Theses",
                "Left": len(left_output.get("actionable_theses") or []),
                "Right": len(right_output.get("actionable_theses") or []),
            },
        ],
        "price_changes": price_changes,
        "diff": diff,
    }

