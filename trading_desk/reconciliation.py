from __future__ import annotations

from collections import defaultdict
from datetime import date, timedelta
from statistics import median
from typing import Any


def _positive_number(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def reconcile_prices(
    primary: dict[str, dict[str, Any]],
    verification_quotes: dict[str, dict[str, dict[str, Any]]],
    symbols: list[str],
    *,
    tolerance_pct: float = 0.5,
) -> dict[str, Any]:
    results: dict[str, Any] = {}
    for symbol in symbols:
        sources: list[dict[str, Any]] = []
        primary_row = primary.get(symbol) or {}
        primary_price = _positive_number(primary_row.get("price"))
        if primary_price is not None:
            sources.append(
                {
                    "provider": primary_row.get("provider") or "primary",
                    "source": primary_row.get("source"),
                    "price": primary_price,
                    "as_of": primary_row.get("as_of_utc"),
                }
            )
        for provider, quotes in verification_quotes.items():
            row = quotes.get(symbol) or {}
            price = _positive_number(row.get("price"))
            if price is None:
                continue
            sources.append(
                {
                    "provider": provider,
                    "source": row.get("source"),
                    "price": price,
                    "as_of": row.get("as_of_utc") or row.get("as_of_date"),
                }
            )

        prices = [row["price"] for row in sources]
        max_divergence = None
        consensus_providers: list[str] = []
        outlier_providers: list[str] = []
        if prices:
            midpoint = median(prices)
            max_divergence = round((max(prices) - min(prices)) / midpoint * 100, 4)
        best_cluster: list[int] = []
        for index, source in enumerate(sources):
            cluster = [
                other_index
                for other_index, other in enumerate(sources)
                if abs(source["price"] - other["price"]) / median([source["price"], other["price"]]) * 100
                <= tolerance_pct
            ]
            if len(cluster) > len(best_cluster):
                best_cluster = cluster
        if len(best_cluster) >= 2:
            consensus_providers = [sources[index]["provider"] for index in best_cluster]
            outlier_providers = [
                row["provider"] for index, row in enumerate(sources) if index not in set(best_cluster)
            ]
            status = "confirmed_with_outlier" if outlier_providers else "confirmed"
        elif len(sources) >= 2:
            status = "conflict"
            outlier_providers = [row["provider"] for row in sources]
        else:
            status = "insufficient_sources"
        results[symbol] = {
            "status": status,
            "tolerance_pct": tolerance_pct,
            "source_count": len(sources),
            "consensus_providers": consensus_providers,
            "outlier_providers": outlier_providers,
            "maximum_divergence_pct": max_divergence,
            "sources": sources,
        }

    status_counts = defaultdict(int)
    for row in results.values():
        status_counts[row["status"]] += 1
    return {
        "method": (
            "At least two independently collected prices must agree within the stated tolerance. "
            "Outliers are retained and never averaged into the primary price."
        ),
        "symbols": results,
        "status_counts": dict(status_counts),
    }


def _earnings_symbol(row: dict[str, Any]) -> str:
    return str(row.get("symbol") or row.get("ticker") or "").upper()


def _earnings_date(row: dict[str, Any]) -> str | None:
    value = row.get("date") or row.get("calendar_date")
    return str(value)[:10] if value else None


def reconcile_earnings(
    source_rows: dict[str, list[dict[str, Any]]],
    active_sources: set[str],
    symbols: set[str],
) -> dict[str, Any]:
    today = date.today()
    valid_dates = {(today + timedelta(days=offset)).isoformat() for offset in range(4)}
    grouped: dict[tuple[str, str], dict[str, Any]] = {}
    dates_by_symbol: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    for source, rows in source_rows.items():
        for row in rows:
            symbol = _earnings_symbol(row)
            event_date = _earnings_date(row)
            if symbol not in symbols or event_date not in valid_dates:
                continue
            dates_by_symbol[symbol][source].add(event_date)
            event = grouped.setdefault(
                (symbol, event_date),
                {"symbol": symbol, "date": event_date, "sources": [], "observations": []},
            )
            if source not in event["sources"]:
                event["sources"].append(source)
            event["observations"].append(
                {
                    "source": source,
                    **{
                        key: row.get(key)
                        for key in (
                            "hour",
                            "time",
                            "period",
                            "quarter",
                            "year",
                            "eps",
                            "eps_est",
                            "epsActual",
                            "epsEstimate",
                            "epsEstimated",
                            "revenue",
                            "revenue_est",
                            "revenueActual",
                            "revenueEstimate",
                            "revenueEstimated",
                            "lastUpdated",
                        )
                        if row.get(key) is not None
                    },
                }
            )

    events = []
    for event in grouped.values():
        event["sources"].sort()
        event["source_count"] = len(event["sources"])
        event["verification_status"] = "confirmed" if event["source_count"] >= 2 else "unconfirmed"
        events.append(event)
    events.sort(key=lambda row: (row["date"], row["symbol"]))

    conflicts = []
    for symbol, sources in dates_by_symbol.items():
        all_dates = sorted({value for values in sources.values() for value in values})
        if len(all_dates) > 1:
            conflicts.append(
                {
                    "symbol": symbol,
                    "conflicting_dates": all_dates,
                    "source_dates": {source: sorted(values) for source, values in sorted(sources.items())},
                }
            )

    confirmed = sum(row["verification_status"] == "confirmed" for row in events)
    if not active_sources:
        rating = "Data Unavailable"
    elif conflicts or len(active_sources) == 1:
        rating = "Low Reliability"
    elif events and confirmed == len(events):
        rating = "High Reliability"
    else:
        rating = "Medium Reliability"
    return {
        "events": events,
        "active_sources": sorted(active_sources),
        "active_source_count": len(active_sources),
        "confirmed_events": confirmed,
        "unconfirmed_events": len(events) - confirmed,
        "conflicts": conflicts,
        "reliability": rating,
        "method": "An earnings date is confirmed only when at least two successful sources report the same symbol and date.",
    }


def reconcile_insider_transactions(
    finnhub_rows: list[dict[str, Any]], alpha_rows: list[dict[str, Any]]
) -> dict[str, Any]:
    def signature(row: dict[str, Any], source: str) -> tuple[str, float | None, float | None]:
        transaction_date = str(
            row.get("transactionDate") if source == "finnhub" else row.get("transaction_date") or ""
        )[:10]
        shares = row.get("change") if source == "finnhub" else row.get("shares")
        price = row.get("transactionPrice") if source == "finnhub" else row.get("share_price")
        try:
            shares_number = abs(float(shares))
        except (TypeError, ValueError):
            shares_number = None
        try:
            price_number = round(float(price), 2)
        except (TypeError, ValueError):
            price_number = None
        return transaction_date, shares_number, price_number

    finnhub_signatures = {signature(row, "finnhub") for row in finnhub_rows}
    alpha_signatures = {signature(row, "alpha_vantage") for row in alpha_rows}
    matches = finnhub_signatures & alpha_signatures
    source_count = int(bool(finnhub_rows)) + int(bool(alpha_rows))
    return {
        "source_count": source_count,
        "finnhub_records": len(finnhub_rows),
        "alpha_vantage_records": len(alpha_rows),
        "exact_date_share_price_matches": len(matches),
        "verification_status": (
            "cross_source_matches_present"
            if matches
            else ("two_sources_no_exact_match" if source_count == 2 else "single_source")
        ),
        "method": "Exact matching uses transaction date, absolute share count, and transaction price; no fuzzy inference is used.",
    }
