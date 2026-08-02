from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from typing import Any

from .analytics import polygon_option_summary, price_metrics_from_polygon
from .clients import (
    AlphaVantageClient,
    BenzingaClient,
    FinnhubClient,
    FmpClient,
    FredClient,
    NewsApiClient,
    PolygonClient,
)
from .config import PROJECT_ROOT, SecretSettings
from .data import DataCollector
from .reconciliation import reconcile_earnings, reconcile_insider_transactions, reconcile_prices
from .schemas import CollectionPacket, DataQuality


RATING_SCORES = {
    "High Reliability": 90,
    "Medium Reliability": 65,
    "Low Reliability": 35,
    "Data Unavailable": 0,
}


class InstitutionalCollector:
    def __init__(
        self,
        settings: dict[str, Any],
        universe: dict[str, list[str]],
        secrets: SecretSettings,
        logger: Any,
    ) -> None:
        self.settings = settings
        self.universe = universe
        self.secrets = secrets
        self.logger = logger
        self.errors: list[str] = []
        self.cache_dir = PROJECT_ROOT / "state" / "cache_v2"
        self.cache_dir.mkdir(parents=True, exist_ok=True)

    def all_symbols(self) -> list[str]:
        excluded = {"sector_etfs", "options_symbols", "etfs", "macro"}
        symbols: set[str] = set()
        for group, values in self.universe.items():
            if group not in excluded:
                symbols.update(values)
        return sorted(symbols)

    def company_symbols(self) -> list[str]:
        excluded = set(self.universe["etfs"])
        return [symbol for symbol in self.all_symbols() if symbol not in excluded and "-USD" not in symbol]

    async def collect_prices(self, client: PolygonClient) -> dict[str, dict[str, Any]]:
        semaphore = asyncio.Semaphore(int(self.settings["providers"]["max_concurrent_price_requests"]))

        async def collect(symbol: str) -> tuple[str, dict[str, Any] | BaseException]:
            async with semaphore:
                try:
                    rows, meta = await client.bars(symbol)
                    return symbol, price_metrics_from_polygon(symbol, rows, meta)
                except Exception as exc:  # noqa: BLE001
                    return symbol, exc

        polygon_targets = [
            symbol
            for symbol in self.settings["providers"].get("polygon_price_symbols", [])
            if symbol in self.all_symbols()
        ]
        outcomes = await asyncio.gather(*(collect(symbol) for symbol in polygon_targets))
        prices: dict[str, dict[str, Any]] = {}
        missing: list[str] = [symbol for symbol in self.all_symbols() if symbol not in polygon_targets]
        for symbol, outcome in outcomes:
            if isinstance(outcome, BaseException):
                missing.append(symbol)
                self.errors.append(f"polygon:price:{symbol}: {type(outcome).__name__}: {outcome}")
            else:
                prices[symbol] = outcome

        if missing:
            self.logger.warning("Polygon price fallback requested for %d symbols", len(missing))
            fallback = DataCollector(self.settings, self.universe, self.logger)

            async def fallback_price(symbol: str) -> tuple[str, dict[str, Any] | BaseException]:
                try:
                    _, record = await asyncio.to_thread(fallback.collect_price, symbol)
                    record["source"] = "Yahoo Finance chart endpoint (fallback)"
                    record["provider"] = "yahoo_fallback"
                    return symbol, record
                except Exception as exc:  # noqa: BLE001
                    return symbol, exc

            fallback_outcomes = await asyncio.gather(*(fallback_price(symbol) for symbol in missing))
            for symbol, outcome in fallback_outcomes:
                if isinstance(outcome, BaseException):
                    self.errors.append(f"fallback:price:{symbol}: {type(outcome).__name__}: {outcome}")
                else:
                    prices[symbol] = outcome

        spy_return = prices.get("SPY", {}).get("return_20d_pct")
        for metrics in prices.values():
            current = metrics.get("return_20d_pct")
            metrics["relative_strength_vs_spy_20d_pct"] = (
                round(current - spy_return, 2)
                if current is not None and spy_return is not None
                else None
            )
        return dict(sorted(prices.items()))

    async def collect_options(self, polygon: PolygonClient) -> tuple[dict[str, Any], str]:
        if self.settings["providers"].get("polygon_options_enabled"):
            outcomes = await asyncio.gather(
                *(polygon.option_chain(symbol) for symbol in self.universe["options_symbols"]),
                return_exceptions=True,
            )
            result: dict[str, Any] = {}
            for symbol, outcome in zip(self.universe["options_symbols"], outcomes, strict=True):
                if isinstance(outcome, BaseException):
                    self.errors.append(f"polygon:options:{symbol}: {type(outcome).__name__}: {outcome}")
                else:
                    rows, metadata = outcome
                    summary = polygon_option_summary(symbol, rows)
                    summary["source_metadata"] = metadata
                    result[symbol] = summary
            if result:
                return result, "polygon"

        if self.settings["providers"].get("nasdaq_options_fallback_enabled"):
            fallback = DataCollector(self.settings, self.universe, self.logger)
            result = await asyncio.to_thread(fallback.collect_options)
            self.errors.extend(fallback.errors)
            return result, "nasdaq_fallback"
        return {}, "unavailable"

    async def collect_company_fallback(self) -> tuple[dict[str, Any], dict[str, Any]]:
        if not self.settings["providers"].get("nasdaq_company_fallback_enabled"):
            return {}, {}
        companies_collector = DataCollector(self.settings, self.universe, self.logger)
        calendar_collector = DataCollector(self.settings, self.universe, self.logger)
        companies, calendars = await asyncio.gather(
            asyncio.to_thread(companies_collector.collect_companies),
            asyncio.to_thread(calendar_collector.collect_calendars),
        )
        self.errors.extend(companies_collector.errors)
        self.errors.extend(calendar_collector.errors)
        return companies, calendars

    @staticmethod
    def _ticker_values(row: dict[str, Any]) -> set[str]:
        values: set[str] = set()
        for key in ("ticker", "symbol", "underlying_symbol"):
            if row.get(key):
                values.add(str(row[key]).upper())
        for item in row.get("stocks") or []:
            if isinstance(item, str):
                values.add(item.upper())
            elif isinstance(item, dict) and (item.get("name") or item.get("ticker")):
                values.add(str(item.get("name") or item.get("ticker")).upper())
        return values

    @staticmethod
    def _selected(row: dict[str, Any], keys: tuple[str, ...]) -> dict[str, Any]:
        return {key: row.get(key) for key in keys if row.get(key) is not None}

    def merge_company_intelligence(
        self,
        fallback: dict[str, Any],
        benzinga: dict[str, Any],
        finnhub: dict[str, Any],
        fmp: dict[str, Any],
        alpha_vantage: dict[str, Any],
    ) -> dict[str, Any]:
        result = {symbol: dict(value) for symbol, value in fallback.items()}
        for symbol in self.company_symbols():
            company = result.setdefault(symbol, {})
            company.setdefault("insider_transactions", "Data unavailable.")
            company.setdefault("institutional_holdings", "Data unavailable.")
            company["benzinga_news"] = [
                self._selected(row, ("id", "author", "created", "updated", "title", "teaser", "url", "channels", "stocks"))
                for row in benzinga.get("news", [])
                if symbol in self._ticker_values(row)
            ][:10]
            company["earnings"] = [
                self._selected(
                    row,
                    (
                        "ticker",
                        "date",
                        "time",
                        "period",
                        "eps",
                        "eps_est",
                        "eps_prior",
                        "revenue",
                        "revenue_est",
                        "importance",
                        "updated",
                    ),
                )
                for row in benzinga.get("earnings", [])
                if symbol in self._ticker_values(row)
            ][:8] or company.get("earnings", "Data unavailable.")
            company["analyst_ratings"] = [
                self._selected(
                    row,
                    (
                        "ticker",
                        "date",
                        "time",
                        "action_pt",
                        "action_company",
                        "rating_current",
                        "rating_prior",
                        "pt_current",
                        "pt_prior",
                        "analyst",
                        "analyst_name",
                        "importance",
                    ),
                )
                for row in benzinga.get("ratings", [])
                if symbol in self._ticker_values(row)
            ][:10] or company.get("analyst_ratings", "Data unavailable.")
            finnhub_insider = finnhub.get("insider_transactions", {}).get(symbol)
            alpha_insider = alpha_vantage.get("insider_transactions", {}).get(symbol)
            if finnhub_insider is not None:
                company["insider_transactions"] = {
                    "source": "Finnhub insider transactions",
                    "lookback_days": 120,
                    "transactions": finnhub_insider,
                    "cross_source_verification": reconcile_insider_transactions(
                        finnhub_insider, alpha_insider or []
                    ),
                    "source_metadata": finnhub.get("source_metadata", {}).get(f"insider:{symbol}"),
                }
            if symbol in finnhub.get("recommendation_trends", {}):
                company["recommendation_trends"] = {
                    "source": "Finnhub recommendation trends",
                    "observations": finnhub["recommendation_trends"][symbol],
                    "source_metadata": finnhub.get("source_metadata", {}).get(f"recommendation:{symbol}"),
                }
            if symbol in fmp.get("fundamentals", {}):
                company["fundamentals"] = {
                    "source": "Financial Modeling Prep",
                    **fmp["fundamentals"][symbol],
                    "source_metadata": fmp.get("source_metadata", {}).get(f"fundamentals:{symbol}"),
                }
        return dict(sorted(result.items()))

    def sector_rotation(self, prices: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
        ranked: list[dict[str, Any]] = []
        for symbol in self.universe["sector_etfs"]:
            metrics = prices.get(symbol)
            if not metrics:
                continue
            score = (metrics.get("return_20d_pct") or 0) + 0.5 * (metrics.get("return_5d_pct") or 0)
            ranked.append(
                {
                    "symbol": symbol,
                    "return_1d_pct": metrics.get("return_1d_pct"),
                    "return_5d_pct": metrics.get("return_5d_pct"),
                    "return_20d_pct": metrics.get("return_20d_pct"),
                    "relative_strength_vs_spy_20d_pct": metrics.get("relative_strength_vs_spy_20d_pct"),
                    "ranking_score": round(score, 2),
                }
            )
        ranked.sort(key=lambda row: row["ranking_score"], reverse=True)
        for rank, row in enumerate(ranked, 1):
            row["rank"] = rank
        return ranked

    def data_quality(
        self,
        prices: dict[str, Any],
        options: dict[str, Any],
        options_source: str,
        companies: dict[str, Any],
        macro: dict[str, Any],
        benzinga: dict[str, Any],
        newsapi: dict[str, Any],
        price_validation: dict[str, Any],
        earnings_validation: dict[str, Any],
        finnhub: dict[str, Any],
        alpha_vantage: dict[str, Any],
    ) -> dict[str, Any]:
        expected_prices = len(self.all_symbols())
        polygon_prices = sum(value.get("provider") == "polygon" for value in prices.values())
        macro_series = macro.get("series", {})
        macro_available = sum(isinstance(value, dict) and value.get("value") is not None for value in macro_series.values())
        benzinga_meta = benzinga.get("source_metadata", {})
        news_sources = int("news" in benzinga_meta) + int(bool(newsapi.get("source_metadata")))
        price_status = price_validation.get("status_counts", {})
        verified_prices = sum(
            price_status.get(status, 0) for status in ("confirmed", "confirmed_with_outlier")
        )
        price_conflicts = price_status.get("conflict", 0)
        insider_metadata_count = sum(
            name.startswith("insider:") for name in finnhub.get("source_metadata", {})
        )
        alpha_insider_available = any(
            name.startswith("insider:") for name in alpha_vantage.get("source_metadata", {})
        )
        institutional_available = any(
            isinstance(value.get("institutional_holdings"), dict)
            for value in companies.values()
        )
        categories = {
            "Price Data": "Medium Reliability"
            if (
                len(prices) >= expected_prices * 0.9
                and polygon_prices > 0
                and verified_prices >= 3
                and price_conflicts == 0
            )
            else "Low Reliability",
            "Options Data": "High Reliability"
            if options_source == "polygon" and options
            else ("Low Reliability" if options else "Data Unavailable"),
            "Open Interest": "High Reliability"
            if options_source == "polygon" and options
            else ("Low Reliability" if options else "Data Unavailable"),
            "Options Flow": "High Reliability"
            if "option_activity" in benzinga_meta
            else "Data Unavailable",
            "Dark Pool": "Data Unavailable",
            "Insider Transactions": "Medium Reliability"
            if insider_metadata_count >= 3 and alpha_insider_available
            else ("Low Reliability" if insider_metadata_count else "Data Unavailable"),
            "Institutional Holdings": "Low Reliability"
            if institutional_available
            else "Data Unavailable",
            "Macro Data": "High Reliability" if macro_available >= 8 else "Low Reliability",
            "News": "High Reliability"
            if news_sources == 2
            else ("Medium Reliability" if news_sources == 1 else "Data Unavailable"),
            "Earnings Data": earnings_validation.get("reliability", "Data Unavailable"),
        }
        score = round(sum(RATING_SCORES[value] for value in categories.values()) / len(categories))
        return DataQuality(
            categories=categories,
            overall_score=score,
            maximum_analytical_confidence=score,
            method="Equal-weight mean: High=90, Medium=65, Low=35, Data Unavailable=0.",
        ).model_dump(mode="json")

    async def collect_all(self, previous: dict[str, Any] | None = None) -> dict[str, Any]:
        collected_at = datetime.now(timezone.utc)
        collection = self.settings["collection"]
        common = {
            "cache_dir": self.cache_dir,
            "logger": self.logger,
            "timeout_seconds": int(collection["request_timeout_seconds"]),
            "attempts": int(collection["request_attempts"]),
        }
        provider_settings = self.settings["providers"]
        verification_symbols = [
            symbol
            for symbol in provider_settings.get("verification_symbols", [])
            if symbol in self.all_symbols()
        ]
        company_targets = [
            symbol
            for symbol in provider_settings.get("company_intelligence_symbols", [])
            if symbol in self.company_symbols()
        ]
        fmp_quote_symbols = [
            symbol
            for symbol in provider_settings.get("fmp_quote_symbols", [])
            if symbol in verification_symbols
        ]
        fmp_company_targets = [
            symbol
            for symbol in provider_settings.get("fmp_fundamentals_symbols", [])
            if symbol in company_targets
        ]
        alpha_ttl = int(provider_settings.get("alpha_vantage_cache_hours", 24)) * 3600
        async with (
            PolygonClient(self.secrets.polygon_api_key.get_secret_value(), **common) as polygon,
            BenzingaClient(self.secrets.benzinga_api_key.get_secret_value(), **common) as benzinga_client,
            NewsApiClient(self.secrets.newsapi_api_key.get_secret_value(), **common) as news_client,
            FredClient(self.secrets.fred_api_key.get_secret_value(), **common) as fred,
            FinnhubClient(self.secrets.finnhub_api_key.get_secret_value(), **common) as finnhub_client,
            FmpClient(self.secrets.fmp_api_key.get_secret_value(), **common) as fmp_client,
            AlphaVantageClient(
                self.secrets.alpha_vantage_api_key.get_secret_value(), **common
            ) as alpha_client,
        ):
            symbols = self.company_symbols()
            outcomes = await asyncio.gather(
                self.collect_prices(polygon),
                self.collect_options(polygon),
                benzinga_client.intelligence(symbols),
                news_client.market_news(),
                fred.macro_snapshot(),
                self.collect_company_fallback(),
                finnhub_client.intelligence(verification_symbols, company_targets),
                fmp_client.intelligence(fmp_quote_symbols, fmp_company_targets),
                alpha_client.intelligence(
                    provider_settings.get("alpha_vantage_quote_symbol", "SPY"),
                    provider_settings.get("alpha_vantage_insider_symbol", "NVDA"),
                    alpha_ttl,
                ),
                return_exceptions=True,
            )
            health = {
                client.provider: client.health.model_dump(mode="json")
                for client in (
                    polygon,
                    benzinga_client,
                    news_client,
                    fred,
                    finnhub_client,
                    fmp_client,
                    alpha_client,
                )
            }

        provider_default = {"errors": [], "source_metadata": {}}
        defaults: list[Any] = [
            {},
            ({}, "unavailable"),
            provider_default,
            {},
            {"series": {}, "errors": []},
            ({}, {}),
            provider_default,
            provider_default,
            provider_default,
        ]
        resolved: list[Any] = []
        for name, outcome, default in zip(
            (
                "prices",
                "options",
                "benzinga",
                "newsapi",
                "fred",
                "fallback",
                "finnhub",
                "fmp",
                "alpha_vantage",
            ),
            outcomes,
            defaults,
            strict=True,
        ):
            if isinstance(outcome, BaseException):
                self.errors.append(f"collection:{name}: {type(outcome).__name__}: {outcome}")
                resolved.append(default)
            else:
                resolved.append(outcome)
        (
            prices,
            option_outcome,
            benzinga,
            newsapi,
            macro,
            fallback_outcome,
            finnhub,
            fmp,
            alpha_vantage,
        ) = resolved
        options, options_source = option_outcome
        fallback_companies, fallback_calendars = fallback_outcome
        self.errors.extend(benzinga.get("errors", []))
        self.errors.extend(macro.get("errors", []))
        self.errors.extend(finnhub.get("errors", []))
        self.errors.extend(fmp.get("errors", []))
        self.errors.extend(alpha_vantage.get("errors", []))
        companies = self.merge_company_intelligence(
            fallback_companies, benzinga, finnhub, fmp, alpha_vantage
        )
        universe_symbols = set(self.all_symbols())
        benzinga_earnings = [
            row for row in benzinga.get("earnings", []) if self._ticker_values(row) & universe_symbols
        ]
        economics = [
            row
            for row in benzinga.get("economics", [])
            if row.get("country") in {"USA", "US", "United States"}
        ][:100]
        fallback_earnings = fallback_calendars.get("earnings_next_72h")
        source_rows = {
            "benzinga": benzinga_earnings,
            "finnhub": finnhub.get("earnings", []),
            "fmp": fmp.get("earnings", []),
            "nasdaq_fallback": fallback_earnings if isinstance(fallback_earnings, list) else [],
        }
        active_earnings_sources: set[str] = set()
        if "earnings" in benzinga.get("source_metadata", {}):
            active_earnings_sources.add("benzinga")
        if "earnings" in finnhub.get("source_metadata", {}):
            active_earnings_sources.add("finnhub")
        if "earnings" in fmp.get("source_metadata", {}):
            active_earnings_sources.add("fmp")
        if any(
            row.get("type") == "earnings"
            for row in fallback_calendars.get("source_metadata", [])
            if isinstance(row, dict)
        ):
            active_earnings_sources.add("nasdaq_fallback")
        earnings_validation = reconcile_earnings(
            source_rows, active_earnings_sources, universe_symbols
        )
        calendars = {
            "earnings_next_72h": (
                earnings_validation["events"]
                if earnings_validation["active_source_count"]
                else "Data unavailable."
            ),
            "economic_events_next_72h": economics or fallback_calendars.get("economic_events_next_72h", "Data unavailable."),
            "central_bank_events_next_72h": [
                row
                for row in economics
                if any(term in json.dumps(row).lower() for term in ("fed", "fomc", "central bank"))
            ] or fallback_calendars.get("central_bank_events_next_72h", "Data unavailable."),
            "source_metadata": {
                "benzinga": benzinga.get("source_metadata", {}),
                "finnhub": finnhub.get("source_metadata", {}).get("earnings"),
                "fmp": fmp.get("source_metadata", {}).get("earnings"),
                "fallback": fallback_calendars.get("source_metadata", []),
            },
            "earnings_validation": earnings_validation,
        }
        option_flow = [
            self._selected(
                row,
                (
                    "ticker",
                    "underlying_symbol",
                    "date",
                    "time",
                    "put_call",
                    "strike_price",
                    "date_expiration",
                    "cost_basis",
                    "trade_count",
                    "volume",
                    "open_interest",
                    "sentiment",
                    "execution_estimate",
                ),
            )
            for row in benzinga.get("option_activity", [])
        ][:250]
        price_validation = reconcile_prices(
            prices,
            {
                "finnhub": finnhub.get("quotes", {}),
                "fmp": fmp.get("quotes", {}),
                "alpha_vantage": alpha_vantage.get("quotes", {}),
            },
            verification_symbols,
        )
        data_conflicts = []
        for symbol, validation in price_validation.get("symbols", {}).items():
            if validation.get("status") not in {"conflict", "confirmed_with_outlier"}:
                continue
            data_conflicts.append(
                {
                    "category": "Price Data",
                    "symbol": symbol,
                    "conflict": (
                        f"Cross-source price validation status is {validation['status']}; "
                        f"maximum divergence is {validation.get('maximum_divergence_pct')}%."
                    ),
                    "reliability_decision": (
                        "The primary price is retained. Outlier sources are disclosed and are not averaged into it."
                    ),
                }
            )
        for conflict in earnings_validation["conflicts"]:
            data_conflicts.append(
                {
                    "category": "Earnings Data",
                    "symbol": conflict["symbol"],
                    "conflict": f"Sources report different dates: {conflict['source_dates']}",
                    "reliability_decision": "The event remains Low Reliability until a second source confirms one date.",
                }
            )
        quality = self.data_quality(
            prices,
            options,
            options_source,
            companies,
            macro,
            benzinga,
            newsapi,
            price_validation,
            earnings_validation,
            finnhub,
            alpha_vantage,
        )
        packet: dict[str, Any] = {
            "collected_at_utc": collected_at.isoformat(),
            "data_scope": {
                "symbols_requested": len(self.all_symbols()),
                "symbols_collected": len(prices),
                "polygon_price_symbols": sum(value.get("provider") == "polygon" for value in prices.values()),
                "options_symbols_requested": len(self.universe["options_symbols"]),
                "options_symbols_collected": len(options),
                "options_source": options_source,
                "price_verification_symbols": verification_symbols,
                "company_intelligence_symbols": company_targets,
                "fmp_quote_symbols": fmp_quote_symbols,
                "fmp_fundamentals_symbols": fmp_company_targets,
                "limitations": [
                    "Polygon option-chain access is not included in the configured subscription.",
                    "Nasdaq options and ownership data are public fallbacks and are rated Low Reliability.",
                    "Dealer gamma, gamma flip, dealer positioning, dark-pool activity, and real-time institutional flows are unavailable.",
                    "FRED macro observations may publish with source-specific delays; observation dates are retained.",
                    "Finnhub and FMP verification coverage is limited to the configured five-symbol validation set.",
                    "FMP Basic is limited to 250 calls per day and end-of-day market data; restricted endpoints are not queried hourly.",
                    "Alpha Vantage free access is limited to 25 calls per day and is cached for 24 hours.",
                    "FMP economic-calendar, insider, batch-quote, and institutional-ownership coverage is unavailable under the configured subscription.",
                ],
            },
            "prices": prices,
            "options": options,
            "company_intelligence": companies,
            "news_intelligence": {
                "benzinga": benzinga.get("news", [])[:100],
                "newsapi": newsapi.get("articles", [])[:100],
            },
            "calendars": calendars,
            "macro": macro,
            "sector_rotation": self.sector_rotation(prices),
            "institutional_positioning": {
                "dealer_gamma": "Data unavailable.",
                "gamma_flip": "Data unavailable.",
                "dealer_positioning": "Data unavailable.",
                "options_flow": option_flow if "option_activity" in benzinga.get("source_metadata", {}) else "Data unavailable.",
                "dark_pool_activity": "Data unavailable.",
                "institutional_flows": "Data unavailable.",
            },
            "provider_health": health,
            "source_validation": {
                "prices": price_validation,
                "earnings": earnings_validation,
                "insider_transactions": {
                    symbol: company.get("insider_transactions", {}).get("cross_source_verification")
                    for symbol, company in companies.items()
                    if isinstance(company.get("insider_transactions"), dict)
                    and company["insider_transactions"].get("cross_source_verification")
                },
            },
            "data_conflicts": data_conflicts,
            "source_status": health,
            "collection_errors": self.errors,
            "data_quality": quality,
        }
        packet["changes_since_previous"] = DataCollector.changes_since_previous(packet, previous)
        return CollectionPacket.model_validate(packet).model_dump(mode="json")
