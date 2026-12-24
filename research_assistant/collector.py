from __future__ import annotations

import asyncio
import copy
import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Awaitable
from urllib.parse import quote

from alert_engine.collector import SecSource
from alert_engine.dashboard_adapter import load_alerts
from dashboard.settings import load_dashboard_settings
from trading_desk.analytics import price_metrics_from_polygon
from trading_desk.clients import (
    AlphaVantageClient,
    BenzingaClient,
    FinnhubClient,
    FmpClient,
    FredClient,
    NewsApiClient,
    PolygonClient,
)
from trading_desk.clients.fred import SERIES
from trading_desk.config import PROJECT_ROOT, load_secrets, load_settings, load_universe
from trading_desk.data import DataCollector

from .news import aggregate_news


UNAVAILABLE = "Data unavailable."
RATING_SCORES = {
    "High Reliability": 90,
    "Medium Reliability": 65,
    "Low Reliability": 35,
    "Data Unavailable": 0,
}

SECTOR_ETFS = {
    "ai_semiconductors": "SMH",
    "software": "IGV",
    "defense": "ITA",
    "robotics": "BOTZ",
    "nuclear": "URA",
    "energy": "XLE",
    "crypto": "BTC-USD",
    "us_equity_indices": "SPY",
}


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _ticker_values(row: dict[str, Any]) -> list[str]:
    values: set[str] = set()
    for key in ("ticker", "symbol", "underlying_symbol"):
        if row.get(key):
            values.add(str(row[key]).upper())
    for stock in row.get("stocks") or []:
        if isinstance(stock, str):
            values.add(stock.upper())
        elif isinstance(stock, dict) and (stock.get("name") or stock.get("ticker")):
            values.add(str(stock.get("name") or stock.get("ticker")).upper())
    return sorted(values)


def company_source(company: Any) -> dict[str, Any] | None:
    """Where the Nasdaq company data came from, by its oldest part. None when no part of it arrived."""
    parts = list(company["source_metadata"].values()) if isinstance(company, dict) else []
    if not parts:
        return None
    oldest = min(parts, key=lambda part: part["fetched_at_utc"])
    return {"fetched_at_utc": oldest["fetched_at_utc"], "cache_status": oldest["cache"], "source": oldest["source"]}


class LiveResearchCollector:
    def __init__(self, root: Path = PROJECT_ROOT, logger: Any | None = None) -> None:
        self.root = root
        self.logger = logger
        self.settings = load_settings()
        self.universe = load_universe()
        self.dashboard = load_dashboard_settings()
        self.secrets = load_secrets()
        self.errors: list[str] = []
        self.sources: list[dict[str, Any]] = []
        self.cache_dir = root / "state" / "research" / "cache"
        self.cache_dir.mkdir(parents=True, exist_ok=True)

    def _source(
        self,
        provider: str,
        dataset: str,
        *,
        symbol: str | None = None,
        metadata: dict[str, Any] | None = None,
        reliability: str = "Medium Reliability",
        status: str = "success",
        error: str | None = None,
    ) -> str:
        source_id = f"S{len(self.sources) + 1:03d}"
        meta = metadata or {}
        self.sources.append(
            {
                "source_id": source_id,
                "provider": provider,
                "dataset": dataset,
                "symbol": symbol,
                "status": status,
                "reliability": reliability,
                "fetched_at_utc": meta.get("fetched_at_utc", _utc_now() if status == "success" else UNAVAILABLE),
                "cache_status": meta.get("cache_status", "network" if status == "success" else UNAVAILABLE),
                "age_seconds": meta.get("age_seconds", 0 if status == "success" else None),
                "endpoint": meta.get("endpoint") or meta.get("source") or UNAVAILABLE,
                "error": error or None,
            }
        )
        return source_id

    async def _safe(self, label: str, call: Awaitable[Any]) -> Any:
        try:
            return await call
        except Exception as exc:  # noqa: BLE001
            message = f"{label}: {type(exc).__name__}: {exc}"[:1000]
            self.errors.append(message)
            if self.logger:
                self.logger.warning("research_source_failed", extra={"event_data": {"source": label, "error": message}})
            return None

    def _sector_symbols(self, symbols: list[str]) -> list[str]:
        result = ["SPY"]
        for symbol in symbols:
            for group, values in self.universe.items():
                if symbol in values and group in SECTOR_ETFS:
                    result.append(SECTOR_ETFS[group])
        return list(dict.fromkeys(result))

    async def _polygon_price(self, client: PolygonClient, symbol: str) -> tuple[dict[str, Any], str] | None:
        end = date.today()
        start = end - timedelta(days=430)
        endpoint = f"/v2/aggs/ticker/{quote(client.provider_symbol(symbol), safe=':')}/range/1/day/{start}/{end}"
        outcome = await self._safe(
            f"polygon:price:{symbol}",
            client.get_json(
                endpoint,
                params={"adjusted": "true", "sort": "asc", "limit": 50000},
                ttl_seconds=0,
                cache_key=f"research-bars:{symbol}",
            ),
        )
        if not outcome:
            self._source("Polygon", "Price Data", symbol=symbol, status="failed", reliability="Data Unavailable")
            return None
        payload, meta = outcome
        try:
            metrics = price_metrics_from_polygon(symbol, payload.get("results") or [], meta)
        except Exception as exc:  # noqa: BLE001
            self.errors.append(f"polygon:price:{symbol}: {exc}")
            return None
        metrics.pop("_bars", None)
        return metrics, self._source("Polygon", "Price Data", symbol=symbol, metadata=meta, reliability="High Reliability")

    async def _finnhub_company(self, client: FinnhubClient, symbol: str) -> dict[str, Any]:
        end = date.today()
        start = end - timedelta(days=120)
        calls = {
            "quote": client.get_json("/api/v1/quote", params={"symbol": symbol}, ttl_seconds=0, cache_key=f"research-quote:{symbol}"),
            "insider": client.get_json(
                "/api/v1/stock/insider-transactions",
                params={"symbol": symbol, "from": start.isoformat(), "to": end.isoformat()},
                ttl_seconds=0,
                cache_key=f"research-insider:{symbol}:{start}:{end}",
            ),
            "recommendations": client.get_json(
                "/api/v1/stock/recommendation", params={"symbol": symbol}, ttl_seconds=0,
                cache_key=f"research-recommendation:{symbol}",
            ),
        }
        names = list(calls)
        results = await asyncio.gather(*(self._safe(f"finnhub:{name}:{symbol}", call) for name, call in calls.items()))
        output: dict[str, Any] = {"source_ids": {}}
        for name, result in zip(names, results, strict=True):
            if not result:
                self._source("Finnhub", name, symbol=symbol, status="failed", reliability="Data Unavailable")
                output[name] = UNAVAILABLE
                continue
            payload, meta = result
            if name == "quote" and not isinstance(payload.get("c") if isinstance(payload, dict) else None, (int, float)):
                self.errors.append(f"finnhub:quote:{symbol}: no valid quote")
                self._source("Finnhub", name, symbol=symbol, status="failed", reliability="Data Unavailable")
                output[name] = UNAVAILABLE
                continue
            output["source_ids"][name] = self._source("Finnhub", name, symbol=symbol, metadata=meta, reliability="High Reliability")
            if name == "quote":
                output[name] = {
                    "price": payload.get("c"), "change_pct": payload.get("dp"), "open": payload.get("o"),
                    "day_high": payload.get("h"), "day_low": payload.get("l"), "previous_close": payload.get("pc"),
                    "as_of_epoch": payload.get("t"),
                }
            elif name == "insider":
                output[name] = (payload.get("data") or [])[:50] if isinstance(payload, dict) else []
            else:
                output[name] = payload[:6] if isinstance(payload, list) else []
        return output

    async def _fmp_company(self, client: FmpClient, symbol: str) -> dict[str, Any]:
        calls = {
            "quote": client.get_json("/stable/quote", params={"symbol": symbol}, ttl_seconds=0, cache_key=f"research-quote:{symbol}"),
            "income_statements": client.get_json(
                "/stable/income-statement", params={"symbol": symbol, "limit": 4}, ttl_seconds=0,
                cache_key=f"research-income:{symbol}",
            ),
            "analyst_estimates": client.get_json(
                "/stable/analyst-estimates", params={"symbol": symbol, "period": "annual", "page": 0, "limit": 4},
                ttl_seconds=0, cache_key=f"research-estimates:{symbol}",
            ),
        }
        names = list(calls)
        results = await asyncio.gather(*(self._safe(f"fmp:{name}:{symbol}", call) for name, call in calls.items()))
        output: dict[str, Any] = {"source_ids": {}}
        for name, result in zip(names, results, strict=True):
            if not result:
                self._source("Financial Modeling Prep", name, symbol=symbol, status="failed", reliability="Data Unavailable")
                output[name] = UNAVAILABLE
                continue
            payload, meta = result
            if name == "quote" and not (isinstance(payload, list) and payload and isinstance(payload[0].get("price"), (int, float))):
                self.errors.append(f"fmp:quote:{symbol}: no valid quote")
                self._source("Financial Modeling Prep", name, symbol=symbol, status="failed", reliability="Data Unavailable")
                output[name] = UNAVAILABLE
                continue
            output["source_ids"][name] = self._source("Financial Modeling Prep", name, symbol=symbol, metadata=meta, reliability="Medium Reliability")
            output[name] = payload[:4] if isinstance(payload, list) else payload
        return output

    async def _alpha_vantage(self, client: AlphaVantageClient, symbol: str) -> dict[str, Any]:
        quote_result = await self._safe("alpha_vantage:quote", client.quote(symbol, 0))
        await asyncio.sleep(1.1)
        insider_result = await self._safe("alpha_vantage:insider", client.insider_transactions(symbol, 0))
        output: dict[str, Any] = {"source_ids": {}}
        for name, result in (("quote", quote_result), ("insider", insider_result)):
            if not result:
                self._source("Alpha Vantage", name, symbol=symbol, status="failed", reliability="Data Unavailable")
                output[name] = UNAVAILABLE
                continue
            payload, meta = result
            output["source_ids"][name] = self._source("Alpha Vantage", name, symbol=symbol, metadata=meta, reliability="Medium Reliability")
            output[name] = payload[:50] if isinstance(payload, list) else payload
        return output

    async def _benzinga(self, client: BenzingaClient, symbols: list[str]) -> dict[str, Any]:
        today = date.today()
        start = today - timedelta(days=7)
        end = today + timedelta(days=3)
        tickers = ",".join(symbols)
        calls = {
            "news": client.get_json(
                "/api/v2/news", params={"tickers": tickers, "dateFrom": start, "dateTo": today, "pageSize": 100, "displayOutput": "abstract"},
                ttl_seconds=0, cache_key=f"research-news:{tickers}",
            ),
            "ratings": client.get_json(
                "/api/v2.1/calendar/ratings", params={"parameters[date_from]": start, "parameters[date_to]": today, "parameters[tickers]": tickers, "pagesize": 1000},
                ttl_seconds=0, cache_key=f"research-ratings:{tickers}:{today}",
            ),
            "earnings": client.get_json(
                "/api/v2.1/calendar/earnings", params={"parameters[date_from]": start, "parameters[date_to]": end, "parameters[tickers]": tickers, "pagesize": 1000},
                ttl_seconds=0, cache_key=f"research-earnings:{tickers}:{today}",
            ),
            "option_activity": client.get_json(
                "/api/v1/signal/option_activity", params={"parameters[date_from]": start, "parameters[date_to]": today, "parameters[tickers]": tickers, "pageSize": 1000},
                ttl_seconds=0, cache_key=f"research-options:{tickers}:{today}",
            ),
            "economics": client.get_json(
                "/api/v2.1/calendar/economics", params={"parameters[date_from]": today, "parameters[date_to]": end, "parameters[importance]": 2, "country": "USA", "pagesize": 1000},
                ttl_seconds=0, cache_key=f"research-economics:{today}:{end}",
            ),
        }
        names = list(calls)
        results = await asyncio.gather(*(self._safe(f"benzinga:{name}", call) for name, call in calls.items()))
        output: dict[str, Any] = {"source_ids": {}}
        for name, result in zip(names, results, strict=True):
            if not result:
                self._source("Benzinga", name, status="failed", reliability="Data Unavailable")
                output[name] = UNAVAILABLE
                continue
            payload, meta = result
            output["source_ids"][name] = self._source("Benzinga", name, metadata=meta, reliability="High Reliability")
            output[name] = BenzingaClient.rows(payload, name)[:100]
        return output

    async def _newsapi(self, client: NewsApiClient, symbols: list[str]) -> dict[str, Any]:
        query_text = " OR ".join(f'"{symbol}"' for symbol in symbols)
        result = await self._safe(
            "newsapi:everything",
            client.get_json(
                "/v2/everything", params={"q": query_text, "language": "en", "sortBy": "publishedAt", "pageSize": 100},
                ttl_seconds=0, cache_key=f"research-news:{','.join(symbols)}",
            ),
        )
        if not result:
            self._source("NewsAPI", "news", status="failed", reliability="Data Unavailable")
            return {"articles": UNAVAILABLE, "source_id": None}
        payload, meta = result
        source_id = self._source("NewsAPI", "news", metadata=meta, reliability="Medium Reliability")
        return {"articles": (payload.get("articles") or [])[:100], "source_id": source_id}

    async def _earnings_calendars(self, finnhub: FinnhubClient, fmp: FmpClient, symbols: list[str]) -> dict[str, Any]:
        start = date.today() - timedelta(days=7)
        end = date.today() + timedelta(days=3)
        calls = {
            "finnhub": finnhub.get_json(
                "/api/v1/calendar/earnings", params={"from": start, "to": end}, ttl_seconds=0,
                cache_key=f"research-earnings:{start}:{end}",
            ),
            "fmp": fmp.get_json(
                "/stable/earnings-calendar", params={"from": start, "to": end}, ttl_seconds=0,
                cache_key=f"research-earnings:{start}:{end}",
            ),
        }
        output: dict[str, Any] = {"source_ids": {}}
        results = await asyncio.gather(*(self._safe(f"{name}:earnings", call) for name, call in calls.items()))
        for name, result in zip(calls, results, strict=True):
            if not result:
                self._source("Financial Modeling Prep" if name == "fmp" else "Finnhub", "earnings", status="failed", reliability="Data Unavailable")
                output[name] = UNAVAILABLE
                continue
            payload, meta = result
            rows = payload.get("earningsCalendar") or [] if isinstance(payload, dict) else payload if isinstance(payload, list) else []
            output[name] = [row for row in rows if str(row.get("symbol") or "").upper() in symbols][:100]
            output["source_ids"][name] = self._source("Financial Modeling Prep" if name == "fmp" else "Finnhub", "earnings", metadata=meta, reliability="High Reliability")
        return output

    async def _macro(self, client: FredClient) -> dict[str, Any]:
        async def collect(label: str, series_id: str) -> tuple[str, Any]:
            outcome = await self._safe(
                f"fred:{label}",
                client.get_json(
                    "/fred/series/observations",
                    params={"series_id": series_id, "sort_order": "desc", "limit": 10},
                    ttl_seconds=0,
                    cache_key=f"research-series:{series_id}",
                ),
            )
            return label, outcome

        outcomes = await asyncio.gather(*(collect(label, series_id) for label, series_id in SERIES.items()))
        result: dict[str, Any] = {}
        for label, outcome in outcomes:
            if not outcome:
                self._source("FRED", label, status="failed", reliability="Data Unavailable")
                result[label] = UNAVAILABLE
                continue
            payload, meta = outcome
            rows = [row for row in payload.get("observations") or [] if row.get("value") not in {None, "."}]
            latest, previous = (rows + [None, None])[:2]
            value = float(latest["value"]) if latest else None
            prior = float(previous["value"]) if previous else None
            result[label] = {
                "value": value, "previous_value": prior,
                "change": round(value - prior, 4) if value is not None and prior is not None else None,
                "observation_date": latest.get("date") if latest else None,
                "source_id": self._source("FRED", label, metadata=meta, reliability="High Reliability"),
            }
        return result

    def _nasdaq_symbol(self, symbol: str) -> dict[str, Any]:
        settings = copy.deepcopy(self.settings)
        settings["collection"].update(
            {"price_cache_minutes": 0, "options_cache_minutes": 0, "news_cache_minutes": 0, "company_cache_hours": 0}
        )
        universe = copy.deepcopy(self.universe)
        universe["options_symbols"] = [symbol]
        if symbol not in universe["etfs"] and symbol in {"SPY", "QQQ", "IWM", "SMH", "IGV", "ITA", "BOTZ", "URA", "XLE"}:
            universe["etfs"].append(symbol)
        collector = DataCollector(settings, universe, self.logger)
        output: dict[str, Any] = {}
        try:
            _, price = collector.collect_price(symbol)
            price.pop("_bars", None)
            output["yahoo_price"] = price
        except Exception as exc:  # noqa: BLE001
            output["yahoo_price"] = UNAVAILABLE
            collector.errors.append(f"yahoo_price:{symbol}: {exc}")
        if "-USD" not in symbol and not symbol.startswith("^") and "=" not in symbol:
            try:
                _, options = collector.collect_option_symbol(symbol)
                output["options"] = options
            except Exception as exc:  # noqa: BLE001
                output["options"] = UNAVAILABLE
                collector.errors.append(f"nasdaq_options:{symbol}: {exc}")
            try:
                _, company = collector.collect_company(symbol)
                output["company"] = company
            except Exception as exc:  # noqa: BLE001
                output["company"] = UNAVAILABLE
                collector.errors.append(f"nasdaq_company:{symbol}: {exc}")
        else:
            output["options"] = UNAVAILABLE
            output["company"] = UNAVAILABLE
        output["errors"] = collector.errors
        return output

    async def _sec(self, symbol: str) -> list[dict[str, Any]]:
        source = SecSource(
            self.cache_dir,
            str(json.loads((self.root / "config" / "research_assistant.json").read_text(encoding="utf-8"))["sec_user_agent"]),
            timeout_seconds=int(self.settings["collection"]["request_timeout_seconds"]),
        )
        outcome = await self._safe(f"sec:{symbol}", source.filings(symbol))
        if outcome is None:
            self._source("SEC EDGAR", "filings", symbol=symbol, status="failed", reliability="Data Unavailable")
            return []
        source_id = self._source("SEC EDGAR", "filings", symbol=symbol, reliability="High Reliability")
        rows = []
        for event in outcome[:20]:
            value = event.as_dict()
            value["source_id"] = source_id
            rows.append(value)
        return rows

    @staticmethod
    def _latest_report(root: Path) -> dict[str, Any] | None:
        paths = sorted(
            (path for path in (root / "reports").glob("**/report_*.json") if not path.name.endswith("_collection.json")),
            key=lambda path: path.stat().st_mtime,
            reverse=True,
        )
        try:
            return json.loads(paths[0].read_text(encoding="utf-8")) if paths else None
        except (OSError, json.JSONDecodeError):
            return None

    def _changes(self, symbols: list[str], companies: dict[str, Any], previous: dict[str, Any] | None) -> dict[str, Any]:
        baseline = previous
        baseline_type = "Previous live research response"
        if not baseline:
            report = self._latest_report(self.root) or {}
            baseline = report.get("market_data") or {}
            baseline_type = "Latest completed hourly report"
        old_prices = baseline.get("companies") or baseline.get("prices") or {}
        changes = []
        for symbol in symbols:
            current = ((companies.get(symbol) or {}).get("price") or {}).get("price")
            old_row = old_prices.get(symbol) or {}
            old = ((old_row.get("price") or {}).get("price") if isinstance(old_row.get("price"), dict) else old_row.get("price"))
            if isinstance(current, (int, float)) and isinstance(old, (int, float)) and old:
                changes.append({"symbol": symbol, "previous_price": old, "current_price": current, "change_pct": round((current / old - 1) * 100, 3)})
        return {
            "baseline": baseline_type if baseline else "No prior verified packet; baseline established.",
            "previous_collected_at_utc": baseline.get("collected_at_utc") if baseline else None,
            "price_changes": changes,
        }

    def _quality(
        self, companies: dict[str, Any], news: list[dict[str, Any]], macro: dict[str, Any],
        benzinga: dict[str, Any], earnings_calendars: dict[str, Any],
    ) -> dict[str, Any]:
        price_providers = set()
        for row in self.sources:
            if row["dataset"] in {"Price Data", "quote"} and row["status"] == "success" and row["cache_status"] == "network":
                price_providers.add(row["provider"])
        options_count = sum(isinstance(row.get("options"), dict) for row in companies.values())
        insider_sources = sum(
            any(value not in (UNAVAILABLE, [], None) for value in (row.get("finnhub", {}).get("insider"), row.get("alpha_vantage", {}).get("insider"), row.get("nasdaq_company", {}).get("insider_transactions") if isinstance(row.get("nasdaq_company"), dict) else None))
            for row in companies.values()
        )
        institution_count = sum(
            isinstance(row.get("nasdaq_company"), dict) and isinstance(row["nasdaq_company"].get("institutional_holdings"), dict)
            for row in companies.values()
        )
        news_providers = {source for story in news for source in story.get("sources", [])}
        macro_count = sum(isinstance(value, dict) and value.get("value") is not None for value in macro.values())
        earnings_sources = sum((
            isinstance(benzinga.get("earnings"), list),
            any(isinstance(row.get("nasdaq_company"), dict) and isinstance(row["nasdaq_company"].get("earnings"), dict) for row in companies.values()),
            isinstance(earnings_calendars.get("finnhub"), list),
            isinstance(earnings_calendars.get("fmp"), list),
        ))
        categories = {
            "Price Data": "High Reliability" if len(price_providers) >= 2 else "Medium Reliability" if price_providers else "Data Unavailable",
            "Options Data": "Medium Reliability" if options_count else "Data Unavailable",
            "Open Interest": "Medium Reliability" if options_count else "Data Unavailable",
            "Options Flow": "Medium Reliability" if isinstance(benzinga.get("option_activity"), list) else "Data Unavailable",
            "Dark Pool": "Data Unavailable",
            "Insider Transactions": "Medium Reliability" if insider_sources else "Data Unavailable",
            "Institutional Holdings": "Low Reliability" if institution_count else "Data Unavailable",
            "Macro Data": "High Reliability" if macro_count >= 7 else "Medium Reliability" if macro_count >= 3 else "Low Reliability" if macro_count else "Data Unavailable",
            "News": "High Reliability" if len(news_providers) >= 2 else "Medium Reliability" if news_providers else "Data Unavailable",
            "Earnings Data": "High Reliability" if earnings_sources >= 2 else "Medium Reliability" if earnings_sources else "Data Unavailable",
        }
        score = round(sum(RATING_SCORES[value] for value in categories.values()) / len(categories))
        return {
            "categories": categories,
            "overall_score": score,
            "maximum_analytical_confidence": score,
            "method": "Equal-weight verified coverage score: High=90, Medium=65, Low=35, Data Unavailable=0.",
        }

    async def collect(self, intent: dict[str, Any], *, previous_packet: dict[str, Any] | None = None, background: bool = False) -> dict[str, Any]:
        started = _utc_now()
        symbols = list(intent["symbols"])
        market_symbols = list(dict.fromkeys(symbols + self._sector_symbols(symbols)))
        collection = self.settings["collection"]
        common = {
            "cache_dir": self.cache_dir,
            "logger": self.logger,
            "timeout_seconds": int(collection["request_timeout_seconds"]),
            "attempts": int(collection["request_attempts"]),
        }
        async with (
            PolygonClient(self.secrets.polygon_api_key.get_secret_value(), **common) as polygon,
            BenzingaClient(self.secrets.benzinga_api_key.get_secret_value(), **common) as benzinga_client,
            NewsApiClient(self.secrets.newsapi_api_key.get_secret_value(), **common) as news_client,
            FredClient(self.secrets.fred_api_key.get_secret_value(), **common) as fred,
            FinnhubClient(self.secrets.finnhub_api_key.get_secret_value(), **common) as finnhub,
            FmpClient(self.secrets.fmp_api_key.get_secret_value(), **common) as fmp,
            AlphaVantageClient(self.secrets.alpha_vantage_api_key.get_secret_value(), **common) as alpha,
        ):
            polygon_results, finnhub_results, fmp_results, benzinga, newsapi, macro, earnings_calendars, nasdaq_results, sec_results, alpha_result = await asyncio.gather(
                asyncio.gather(*(self._polygon_price(polygon, symbol) for symbol in market_symbols)),
                asyncio.gather(*(self._finnhub_company(finnhub, symbol) for symbol in symbols)),
                asyncio.gather(*(self._fmp_company(fmp, symbol) for symbol in symbols)),
                self._benzinga(benzinga_client, symbols),
                self._newsapi(news_client, symbols),
                self._macro(fred),
                self._earnings_calendars(finnhub, fmp, symbols),
                asyncio.gather(*(asyncio.to_thread(self._nasdaq_symbol, symbol) for symbol in market_symbols)),
                asyncio.gather(*(self._sec(symbol) for symbol in symbols)),
                self._alpha_vantage(alpha, symbols[0]) if not background else asyncio.sleep(0, result={"quote": "Skipped during background refresh to preserve daily quota.", "insider": "Skipped during background refresh to preserve daily quota.", "source_ids": {}}),
            )

        polygon_map = {symbol: value for symbol, value in zip(market_symbols, polygon_results, strict=True)}
        nasdaq_map = {symbol: value for symbol, value in zip(market_symbols, nasdaq_results, strict=True)}
        companies: dict[str, Any] = {}
        for index, symbol in enumerate(symbols):
            polygon_value = polygon_map.get(symbol)
            yahoo = nasdaq_map.get(symbol, {}).get("yahoo_price")
            if isinstance(yahoo, dict):
                self._source("Yahoo Finance", "Price Data", symbol=symbol, metadata={"fetched_at_utc": yahoo.get("fetched_at_utc"), "cache_status": yahoo.get("cache_status"), "source": yahoo.get("source_url")}, reliability="Medium Reliability")
            nasdaq_company = nasdaq_map.get(symbol, {}).get("company")
            options = nasdaq_map.get(symbol, {}).get("options")
            if isinstance(options, dict):
                self._source("Nasdaq", "Options Data", symbol=symbol, metadata={"fetched_at_utc": options.get("fetched_at_utc"), "cache_status": options.get("cache_status"), "source": options.get("source_url")}, reliability="Medium Reliability")
            company_meta = company_source(nasdaq_company)
            if company_meta:
                self._source("Nasdaq", "Company Data", symbol=symbol, metadata=company_meta, reliability="Medium Reliability")
            primary = polygon_value[0] if polygon_value else yahoo if isinstance(yahoo, dict) else {}
            companies[symbol] = {
                "price": primary or UNAVAILABLE,
                "polygon_source_id": polygon_value[1] if polygon_value else None,
                "yahoo_price": yahoo,
                "finnhub": finnhub_results[index],
                "fmp": fmp_results[index],
                "alpha_vantage": (
                    alpha_result if index == 0 and not background
                    else (((previous_packet or {}).get("companies") or {}).get(symbol) or {}).get("alpha_vantage", {"coverage": "Not queried: Alpha Vantage daily quota reserved for the primary requested ticker."})
                ),
                "options": options,
                "nasdaq_company": nasdaq_company,
                "sec_filings": sec_results[index],
            }
            self.errors.extend(nasdaq_map.get(symbol, {}).get("errors") or [])

        news_rows: list[dict[str, Any]] = []
        if isinstance(benzinga.get("news"), list):
            sid = benzinga["source_ids"].get("news")
            for row in benzinga["news"]:
                news_rows.append({
                    "title": row.get("title"), "description": row.get("teaser") or row.get("body"),
                    "source": "Benzinga", "published_at_utc": row.get("created") or row.get("updated"),
                    "url": row.get("url"), "affected_tickers": _ticker_values(row) or symbols,
                    "source_id": sid,
                })
        if isinstance(newsapi.get("articles"), list):
            for row in newsapi["articles"]:
                news_rows.append({
                    "title": row.get("title"), "description": row.get("description"),
                    "source": (row.get("source") or {}).get("name") or "NewsAPI",
                    "published_at_utc": row.get("publishedAt"), "url": row.get("url"),
                    "affected_tickers": [symbol for symbol in symbols if symbol.lower() in json.dumps(row).lower()] or symbols,
                    "source_id": newsapi.get("source_id"),
                })
        for symbol, company in companies.items():
            nasdaq_company = company.get("nasdaq_company")
            if isinstance(nasdaq_company, dict):
                for row in nasdaq_company.get("news") or []:
                    news_rows.append({
                        "title": row.get("title"), "description": row.get("description"), "source": row.get("publisher") or "Nasdaq",
                        "published_at_utc": row.get("published"), "url": row.get("url"), "affected_tickers": [symbol],
                    })
            for filing in company.get("sec_filings") or []:
                news_rows.append({
                    "title": filing.get("reason"), "description": "; ".join(filing.get("facts") or []),
                    "source": "SEC EDGAR", "published_at_utc": filing.get("observed_at_utc"),
                    "url": (filing.get("metrics") or {}).get("url"), "affected_tickers": [symbol],
                    "source_id": filing.get("source_id"), "kind": "sec_filing", "official": True,
                })
        merged_news = aggregate_news(news_rows)[:75]

        sector_prices = {}
        for symbol in market_symbols:
            if symbol in symbols:
                continue
            polygon_value = polygon_map.get(symbol)
            yahoo = nasdaq_map.get(symbol, {}).get("yahoo_price")
            sector_prices[symbol] = polygon_value[0] if polygon_value else yahoo if isinstance(yahoo, dict) else UNAVAILABLE

        current_alerts = [
            row for row in load_alerts(self.root, limit=500)
            if set(row.get("affected_assets") or []) & set(symbols)
        ][:50]
        packet = {
            "question": intent["question"],
            "intent": intent,
            "collected_at_utc": started,
            "freshness_policy": "Network requested with zero TTL for every foreground query. Stale fallback is explicitly source-labeled.",
            "companies": companies,
            "news": merged_news,
            "analyst_events": benzinga.get("ratings", UNAVAILABLE),
            "earnings_events": benzinga.get("earnings", UNAVAILABLE),
            "earnings_calendars": earnings_calendars,
            "options_activity": benzinga.get("option_activity", UNAVAILABLE),
            "economic_calendar": benzinga.get("economics", UNAVAILABLE),
            "macro": macro,
            "sector_performance": sector_prices,
            "related_companies": {
                symbol: next(
                    ([peer for peer in values if peer != symbol and not peer.startswith("^")][:6]
                     for group, values in self.universe.items() if symbol in values and group not in {"macro", "etfs", "sector_etfs", "options_symbols"}),
                    [peer for peer in symbols if peer != symbol],
                )
                for symbol in symbols
            },
            "active_alerts": current_alerts,
            "changes_since_previous": self._changes(symbols, companies, previous_packet),
            "known_limitations": [
                "Dealer gamma, gamma flip, dealer positioning, and dark-pool prints are not available from current entitlements.",
                "Nasdaq option-chain walls and max pain are front-expiry calculations, not dealer positioning.",
                "Institutional holdings are lagged disclosures and are not real-time institutional flow.",
                "Public and vendor feeds may be delayed outside regular market hours.",
            ],
            "collection_errors": self.errors,
            "sources": self.sources,
        }
        packet["data_quality"] = self._quality(companies, merged_news, macro, benzinga, earnings_calendars)
        return packet
