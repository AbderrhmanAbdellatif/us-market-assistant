from __future__ import annotations

import asyncio
import json
import math
import statistics
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any

import httpx

from trading_desk.clients.benzinga import BenzingaClient
from trading_desk.clients.finnhub import FinnhubClient
from trading_desk.clients.polygon import PolygonClient
from trading_desk.config import PROJECT_ROOT, load_json, load_secrets

from .models import ObservedEvent, source_scope, stable_hash, utc_now


@dataclass
class CollectionResult:
    events: list[ObservedEvent] = field(default_factory=list)
    price_snapshots: dict[str, dict[str, Any]] = field(default_factory=dict)
    options_snapshots: dict[str, dict[str, Any]] = field(default_factory=dict)
    macro_snapshot: dict[str, Any] | None = None
    health: dict[str, dict[str, Any]] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)
    successful_event_scopes: set[str] = field(default_factory=set)


def _num(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def _parse_datetime(value: Any) -> str:
    if isinstance(value, (int, float)) and value > 0:
        return datetime.fromtimestamp(value, timezone.utc).isoformat()
    text = str(value or "").strip()
    if not text:
        return utc_now()
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        try:
            parsed = parsedate_to_datetime(text)
        except (TypeError, ValueError, OverflowError):
            return utc_now()
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).isoformat()


def _assets(row: dict[str, Any], fallback: str | None = None) -> tuple[str, ...]:
    values: list[str] = []
    for key in ("ticker", "symbol"):
        if row.get(key):
            values.append(str(row[key]))
    stocks = row.get("stocks") or row.get("securities") or []
    if isinstance(stocks, str):
        values.extend(stocks.split(","))
    elif isinstance(stocks, list):
        for stock in stocks:
            values.append(str(stock.get("name") if isinstance(stock, dict) else stock))
    if fallback:
        values.append(fallback)
    normalized = {value.strip().upper().replace("$", "") for value in values if value and value != "None"}
    return tuple(sorted(normalized))


def _ema(values: list[float], span: int) -> list[float]:
    if not values:
        return []
    alpha = 2 / (span + 1)
    result = [values[0]]
    for value in values[1:]:
        result.append(alpha * value + (1 - alpha) * result[-1])
    return result


def _rsi(values: list[float], period: int = 14) -> float | None:
    if len(values) <= period:
        return None
    changes = [values[index] - values[index - 1] for index in range(1, len(values))]
    gains = [max(change, 0) for change in changes[-period:]]
    losses = [max(-change, 0) for change in changes[-period:]]
    average_gain = sum(gains) / period
    average_loss = sum(losses) / period
    if average_loss == 0:
        return 100.0
    return 100 - 100 / (1 + average_gain / average_loss)


def technical_snapshot(
    symbol: str,
    rows: list[dict[str, Any]],
    quote: dict[str, Any] | None,
    observed_at_utc: str,
) -> dict[str, Any] | None:
    bars = [row for row in rows if _num(row.get("c")) is not None]
    if len(bars) < 50:
        return None
    closes = [float(row["c"]) for row in bars]
    volumes = [float(row["v"]) for row in bars if _num(row.get("v")) is not None]
    current_price = _num((quote or {}).get("c")) or closes[-1]
    ema12, ema26 = _ema(closes, 12), _ema(closes, 26)
    macd_series = [short - long for short, long in zip(ema12, ema26, strict=True)]
    signal_series = _ema(macd_series, 9)
    ma20 = statistics.mean(closes[-20:])
    ma50 = statistics.mean(closes[-50:])
    ma200 = statistics.mean(closes[-200:]) if len(closes) >= 200 else None
    average_volume = statistics.mean(volumes[-20:]) if len(volumes) >= 20 else None
    latest_volume = _num(bars[-1].get("v"))
    returns = [closes[index] / closes[index - 1] - 1 for index in range(1, len(closes)) if closes[index - 1]]
    realized = statistics.stdev(returns[-20:]) * math.sqrt(252) * 100 if len(returns) >= 20 else None
    prior_window = closes[-253:-1] if len(closes) >= 253 else closes[:-1]
    quote_timestamp = _num((quote or {}).get("t"))
    quote_as_of = datetime.fromtimestamp(quote_timestamp, timezone.utc) if quote_timestamp else None
    quote_age_seconds = max(0, (datetime.now(timezone.utc) - quote_as_of).total_seconds()) if quote_as_of else None
    return {
        "symbol": symbol,
        "price": current_price,
        "open": _num((quote or {}).get("o")) or _num(bars[-1].get("o")),
        "previous_close": _num((quote or {}).get("pc")) or (closes[-2] if len(closes) > 1 else None),
        "ma20": round(ma20, 6),
        "ma50": round(ma50, 6),
        "ma200": round(ma200, 6) if ma200 is not None else None,
        "rsi14": round(_rsi(closes) or 0, 4) if _rsi(closes) is not None else None,
        "macd": round(macd_series[-1], 6),
        "macd_signal": round(signal_series[-1], 6),
        "relative_volume": round(latest_volume / average_volume, 3) if latest_volume and average_volume else None,
        "realized_volatility_20d_pct": round(realized, 3) if realized is not None else None,
        "prior_52w_high": max(prior_window) if prior_window else None,
        "prior_52w_low": min(prior_window) if prior_window else None,
        "session_date": datetime.fromtimestamp(float(bars[-1]["t"]) / 1000, timezone.utc).date().isoformat(),
        "observed_at_utc": observed_at_utc,
        "quote_as_of_utc": quote_as_of.isoformat() if quote_as_of else None,
        "quote_age_seconds": round(quote_age_seconds) if quote_age_seconds is not None else None,
        "source": "Finnhub quote + Polygon/Massive adjusted daily aggregates" if quote else "Polygon/Massive adjusted daily aggregates",
        "data_reliability": 78 if quote else 76,
    }


def events_from_news(rows: list[dict[str, Any]]) -> list[ObservedEvent]:
    events: list[ObservedEvent] = []
    high_impact_terms = {
        "bankruptcy", "acquisition", "merger", "guidance", "sec investigation", "contract",
        "sanction", "export ban", "recall", "fda", "cyberattack", "resigns", "offering",
    }
    for row in rows:
        title = str(row.get("title") or row.get("headline") or "").strip()
        assets = _assets(row)
        if not title or not assets:
            continue
        identifier = str(row.get("id") or row.get("url") or stable_hash(title)[:20])
        observed = _parse_datetime(row.get("updated") or row.get("created") or row.get("published"))
        important = any(term in title.lower() for term in high_impact_terms)
        events.append(
            ObservedEvent(
                category="Breaking News",
                event_type="breaking_news",
                observed_at_utc=observed,
                affected_assets=assets,
                reason=title,
                source="Benzinga",
                source_event_id=identifier,
                data_reliability=72,
                evidence_confidence=76,
                facts=(f"Benzinga event ID: {identifier}",),
                metrics={"headline": title, "url": row.get("url"), "provider_timestamp": observed},
                base_impact=70 if important else 54,
                suggested_action="Verify the underlying primary source and price response; no trade on the headline alone.",
                dedupe_token=identifier,
            )
        )
    return events


def events_from_ratings(rows: list[dict[str, Any]]) -> list[ObservedEvent]:
    events: list[ObservedEvent] = []
    for row in rows:
        action = " ".join(
            str(row.get(key) or "") for key in ("action_company", "action_pt", "action")
        ).lower()
        if "upgrade" in action or "raised" in action:
            category, event_type = "Analyst Upgrade", "analyst_upgrade"
        elif "downgrade" in action or "lowered" in action:
            category, event_type = "Analyst Downgrade", "analyst_downgrade"
        else:
            continue
        assets = _assets(row)
        if not assets:
            continue
        firm = str(row.get("analyst") or row.get("firm") or row.get("analyst_name") or "Unspecified firm")
        old_rating = row.get("rating_prior") or row.get("prior_rating")
        new_rating = row.get("rating_current") or row.get("rating")
        observed = _parse_datetime(row.get("date") or row.get("updated"))
        identifier = str(row.get("id") or stable_hash([assets, firm, observed, old_rating, new_rating])[:20])
        reason = f"{firm} {event_type.replace('_', ' ')} for {', '.join(assets)}"
        if old_rating or new_rating:
            reason += f": {old_rating or 'Data unavailable.'} to {new_rating or 'Data unavailable.'}."
        else:
            reason += "."
        events.append(
            ObservedEvent(
                category=category,
                event_type=event_type,
                observed_at_utc=observed,
                affected_assets=assets,
                reason=reason,
                source="Benzinga Ratings Calendar",
                source_event_id=identifier,
                data_reliability=78,
                evidence_confidence=82,
                facts=(f"Firm: {firm}",),
                metrics={"prior_rating": old_rating, "current_rating": new_rating, "price_target": row.get("pt_current")},
                dedupe_token=identifier,
            )
        )
    return events


def events_from_earnings(rows: list[dict[str, Any]]) -> list[ObservedEvent]:
    events: list[ObservedEvent] = []
    for row in rows:
        assets = _assets(row)
        if not assets:
            continue
        event_date = str(row.get("date") or row.get("date_reported") or "")
        if not event_date:
            continue
        identifier = str(row.get("id") or stable_hash([assets, event_date, row.get("period")])[:20])
        actual = row.get("eps") if row.get("eps") is not None else row.get("epsActual")
        estimate = row.get("eps_est") if row.get("eps_est") is not None else row.get("epsEstimate")
        status = "reported" if actual is not None else "scheduled"
        reason = f"{', '.join(assets)} earnings {status} for {event_date}."
        facts = [f"Event date: {event_date}"]
        if actual is not None:
            facts.append(f"Reported EPS: {actual}")
        if estimate is not None:
            facts.append(f"Consensus EPS: {estimate}")
        events.append(
            ObservedEvent(
                category="Earnings Announcement",
                event_type=f"earnings_{status}",
                observed_at_utc=_parse_datetime(row.get("updated") or event_date),
                affected_assets=assets,
                reason=reason,
                source="Benzinga Earnings Calendar",
                source_event_id=identifier,
                data_reliability=80,
                evidence_confidence=84,
                facts=tuple(facts),
                metrics={"event_date": event_date, "eps_actual": actual, "eps_estimate": estimate, "status": status},
                base_impact=75 if status == "reported" else 58,
                dedupe_token=f"{identifier}:{status}",
            )
        )
    return events


def events_from_options_activity(rows: list[dict[str, Any]]) -> list[ObservedEvent]:
    events: list[ObservedEvent] = []
    for row in rows:
        assets = _assets(row)
        if not assets:
            continue
        volume = _num(row.get("volume"))
        open_interest = _num(row.get("open_interest"))
        ratio = volume / open_interest if volume is not None and open_interest not in (None, 0) else None
        if ratio is None or ratio < 2:
            continue
        identifier = str(row.get("id") or stable_hash(row)[:20])
        option_type = str(row.get("put_call") or row.get("option_type") or "option")
        reason = f"{', '.join(assets)} {option_type} volume was {ratio:.2f}x reported open interest in Benzinga activity data."
        events.append(
            ObservedEvent(
                category="Options Volume Spike",
                event_type="options_volume_vs_open_interest",
                observed_at_utc=_parse_datetime(row.get("date") or row.get("time") or row.get("updated")),
                affected_assets=assets,
                reason=reason,
                source="Benzinga Options Activity",
                source_event_id=identifier,
                data_reliability=72,
                evidence_confidence=78,
                facts=(f"Reported volume: {volume:g}", f"Reported open interest: {open_interest:g}"),
                metrics={"volume": volume, "open_interest": open_interest, "volume_oi_ratio": round(ratio, 3), "raw_type": option_type},
                dedupe_token=identifier,
                suggested_action="Review contract, expiry, trade side, and underlying liquidity; flow alone is not directional proof.",
            )
        )
    return events


def events_from_insider(rows: list[dict[str, Any]], symbol: str) -> list[ObservedEvent]:
    events: list[ObservedEvent] = []
    for row in rows:
        code = str(row.get("transactionCode") or "").upper()
        if code == "P":
            category, event_type = "Insider Buying", "insider_buying"
        elif code == "S":
            category, event_type = "Insider Selling", "insider_selling"
        else:
            continue
        transaction_date = str(row.get("transactionDate") or row.get("filingDate") or "")
        shares = _num(row.get("change"))
        price = _num(row.get("transactionPrice"))
        if not transaction_date or shares is None:
            continue
        identifier = stable_hash([symbol, row.get("name"), transaction_date, code, shares, price])[:24]
        side = "purchased" if code == "P" else "sold"
        reason = f"{row.get('name') or 'Reported insider'} {side} {abs(shares):,.0f} {symbol} shares on {transaction_date}."
        events.append(
            ObservedEvent(
                category=category,
                event_type=event_type,
                observed_at_utc=_parse_datetime(row.get("filingDate") or transaction_date),
                affected_assets=(symbol,),
                reason=reason,
                source="Finnhub / SEC insider transaction",
                source_event_id=identifier,
                data_reliability=86,
                evidence_confidence=90,
                facts=(f"Transaction code: {code}", f"Reported shares: {abs(shares):,.0f}"),
                metrics={"name": row.get("name"), "transaction_date": transaction_date, "shares": shares, "price": price, "code": code},
                base_impact=72 if code == "P" else 54,
                dedupe_token=identifier,
                suggested_action="Evaluate transaction size against holdings and compensation history; do not infer motive from one filing.",
            )
        )
    return events


class SecSource:
    def __init__(self, cache_dir: Path, user_agent: str, timeout_seconds: int = 30) -> None:
        self.cache_path = cache_dir / "sec_company_tickers.json"
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        self.user_agent = user_agent
        self.timeout_seconds = timeout_seconds

    async def _ticker_map(self, client: httpx.AsyncClient) -> dict[str, int]:
        try:
            if time.time() - self.cache_path.stat().st_mtime < 86400:
                payload = json.loads(self.cache_path.read_text(encoding="utf-8"))
                return {str(key).upper(): int(value) for key, value in payload.items()}
        except (OSError, ValueError, json.JSONDecodeError):
            pass
        response = await client.get("https://www.sec.gov/files/company_tickers.json")
        response.raise_for_status()
        raw = response.json()
        mapping = {
            str(row.get("ticker") or "").upper(): int(row["cik_str"])
            for row in raw.values()
            if isinstance(row, dict) and row.get("ticker") and row.get("cik_str") is not None
        }
        temporary = self.cache_path.with_suffix(".tmp")
        temporary.write_text(json.dumps(mapping, ensure_ascii=True, separators=(",", ":")), encoding="utf-8")
        temporary.replace(self.cache_path)
        return mapping

    async def filings(self, symbol: str) -> list[ObservedEvent]:
        headers = {"User-Agent": self.user_agent, "Accept-Encoding": "gzip, deflate"}
        async with httpx.AsyncClient(timeout=self.timeout_seconds, headers=headers, follow_redirects=True) as client:
            mapping = await self._ticker_map(client)
            cik = mapping.get(symbol)
            if cik is None:
                return []
            response = await client.get(f"https://data.sec.gov/submissions/CIK{cik:010d}.json")
            response.raise_for_status()
            payload = response.json()
        recent = ((payload.get("filings") or {}).get("recent") or {})
        forms = recent.get("form") or []
        events: list[ObservedEvent] = []
        monitored = {"8-K", "10-Q", "10-K", "6-K", "4", "SC 13D", "SC 13D/A", "SC 13G", "SC 13G/A", "13F-HR"}
        for index, form in enumerate(forms[:100]):
            if form not in monitored:
                continue
            accession = str((recent.get("accessionNumber") or [])[index])
            filed = str((recent.get("filingDate") or [])[index])
            primary = str((recent.get("primaryDocument") or [])[index])
            ownership_filing = form.startswith("SC 13") or form == "13F-HR"
            category = "SEC Filing"
            reason = f"{symbol} filed SEC Form {form} on {filed}; accession {accession}."
            url = f"https://www.sec.gov/Archives/edgar/data/{cik}/{accession.replace('-', '')}/{primary}"
            events.append(
                ObservedEvent(
                    category=category,
                    event_type="institutional_ownership_filing" if ownership_filing else f"sec_{form.lower().replace(' ', '_').replace('-', '_')}",
                    observed_at_utc=_parse_datetime(filed),
                    affected_assets=(symbol,),
                    reason=reason,
                    source="SEC EDGAR submissions",
                    source_event_id=accession,
                    data_reliability=96,
                    evidence_confidence=96,
                    facts=(f"Form: {form}", f"Filing date: {filed}", f"Accession: {accession}"),
                    metrics={"form": form, "filing_date": filed, "accession": accession, "url": url},
                    base_impact=68 if form in {"8-K", "10-Q", "10-K", "6-K"} else 56,
                    dedupe_token=accession,
                    suggested_action="Read the primary filing before changing risk; the filing type alone does not establish direction.",
                )
            )
        return events


class AlertCollector:
    def __init__(self, root: Path = PROJECT_ROOT, logger: Any | None = None) -> None:
        self.root = root
        self.logger = logger
        self.settings = load_json(root / "config" / "alerts.json")
        self.dashboard_settings = load_json(root / "config" / "dashboard.json")
        self.universe = load_json(root / "config" / "universe.json")
        self.secrets = load_secrets()
        self.cycle = 0

    @property
    def watchlist(self) -> set[str]:
        return {
            symbol.upper()
            for symbols in (self.dashboard_settings.get("watchlists") or {}).values()
            for symbol in symbols
        }

    @staticmethod
    def _batch(values: list[str], cycle: int, size: int) -> list[str]:
        if not values or size <= 0:
            return []
        start = (cycle * size) % len(values)
        return [values[(start + offset) % len(values)] for offset in range(min(size, len(values)))]

    def _latest_report(self) -> tuple[dict[str, Any], str | None]:
        paths = sorted(
            (path for path in (self.root / "reports").rglob("report_*_UTC.json") if "_collection" not in path.stem),
            key=lambda path: path.stat().st_mtime,
            reverse=True,
        )
        if not paths:
            return {}, None
        try:
            return json.loads(paths[0].read_text(encoding="utf-8")), str(paths[0])
        except (OSError, json.JSONDecodeError):
            return {}, None

    def _report_snapshots(self, report: dict[str, Any], path: str | None) -> tuple[dict[str, dict[str, Any]], dict[str, Any] | None]:
        if not report or not path:
            return {}, None
        market = report.get("market_data") or {}
        observed = str(report.get("generated_at_utc") or market.get("collected_at_utc") or utc_now())
        options: dict[str, dict[str, Any]] = {}
        for symbol, row in (market.get("options") or {}).items():
            if not isinstance(row, dict):
                continue
            call_volume = _num(row.get("front_expiry_call_volume"))
            put_volume = _num(row.get("front_expiry_put_volume"))
            call_oi = _num(row.get("front_expiry_call_open_interest"))
            put_oi = _num(row.get("front_expiry_put_open_interest"))
            options[symbol] = {
                "symbol": symbol,
                "call_wall": _num(row.get("call_wall")),
                "put_wall": _num(row.get("put_wall")),
                "max_pain": _num(row.get("max_pain")),
                "gamma_flip": _num(row.get("gamma_flip")),
                "total_options_volume": call_volume + put_volume if call_volume is not None and put_volume is not None else None,
                "total_open_interest": call_oi + put_oi if call_oi is not None and put_oi is not None else None,
                "observed_at_utc": observed,
                "report_path": path,
                "source": str(row.get("source") or "Data unavailable."),
                "data_reliability": 62 if "Nasdaq" in str(row.get("source")) else 78,
            }
        prices = market.get("prices") or {}
        def price(symbol: str) -> float | None:
            value = prices.get(symbol) or {}
            return _num(value.get("price")) if isinstance(value, dict) else None
        macro = {
            "vix": price("^VIX"),
            "dxy": price("DX-Y.NYB"),
            "us10y": price("^TNX"),
            "observed_at_utc": observed,
            "report_path": path,
            "source": "Latest verified hourly market packet",
            "data_reliability": 62,
        }
        return options, macro

    async def collect(self) -> CollectionResult:
        result = CollectionResult()
        self.dashboard_settings = load_json(self.root / "config" / "dashboard.json")
        watchlist = sorted(symbol for symbol in self.watchlist if "-USD" not in symbol)
        quote_batch = self._batch(watchlist, self.cycle, int(self.settings["quote_symbols_per_cycle"]))
        technical_batch = self._batch(watchlist, self.cycle, int(self.settings["technical_symbols_per_cycle"]))
        company_batch = self._batch(watchlist, self.cycle, int(self.settings["company_symbols_per_cycle"]))
        ttl = self.settings["source_ttl_seconds"]
        cache_dir = self.root / "state" / "alert_cache"
        started = time.perf_counter()

        report, report_path = self._latest_report()
        result.options_snapshots, result.macro_snapshot = self._report_snapshots(report, report_path)
        if report_path:
            result.health["hourly_packet"] = {"status": "Healthy", "latency_ms": 0, "last_call_utc": utc_now(), "errors": 0}

        benzinga = BenzingaClient(
            self.secrets.benzinga_api_key.get_secret_value(), cache_dir, self.logger,
            timeout_seconds=30, attempts=2, max_connections=6,
        )
        finnhub = FinnhubClient(
            self.secrets.finnhub_api_key.get_secret_value(), cache_dir, self.logger,
            timeout_seconds=30, attempts=2, max_connections=12,
        )
        polygon = PolygonClient(
            self.secrets.polygon_api_key.get_secret_value(), cache_dir, self.logger,
            timeout_seconds=30, attempts=2, max_connections=6,
        )
        try:
            today = date.today()
            ticker_filter = ",".join(watchlist)
            calls: dict[str, Any] = {
                "news": benzinga.get_json(
                    "/api/v2/news",
                    params={"tickers": ticker_filter, "dateFrom": today.isoformat(), "dateTo": today.isoformat(), "pageSize": 100, "displayOutput": "abstract"},
                    ttl_seconds=int(ttl["news"]), cache_key=f"alerts-news:{today}",
                ),
                "ratings": benzinga.get_json(
                    "/api/v2.1/calendar/ratings",
                    params={"parameters[date_from]": (today - timedelta(days=2)).isoformat(), "parameters[date_to]": today.isoformat(), "parameters[tickers]": ticker_filter, "pagesize": 1000},
                    ttl_seconds=int(ttl["ratings"]), cache_key=f"alerts-ratings:{today}",
                ),
                "earnings": benzinga.get_json(
                    "/api/v2.1/calendar/earnings",
                    params={"parameters[date_from]": today.isoformat(), "parameters[date_to]": (today + timedelta(days=1)).isoformat(), "parameters[tickers]": ticker_filter, "pagesize": 1000},
                    ttl_seconds=int(ttl["earnings"]), cache_key=f"alerts-earnings:{today}",
                ),
                "options": benzinga.get_json(
                    "/api/v1/signal/option_activity",
                    params={"parameters[date_from]": today.isoformat(), "parameters[date_to]": today.isoformat(), "parameters[tickers]": ticker_filter, "pageSize": 1000},
                    ttl_seconds=int(ttl["options_activity"]), cache_key=f"alerts-options:{today}",
                ),
            }
            for symbol in quote_batch:
                calls[f"quote:{symbol}"] = finnhub.get_json(
                    "/api/v1/quote", params={"symbol": symbol}, ttl_seconds=int(ttl["quotes"]), cache_key=f"alert-quote:{symbol}"
                )
            for symbol in technical_batch:
                calls[f"bars:{symbol}"] = polygon.bars(symbol)
            for symbol in company_batch:
                calls[f"insider:{symbol}"] = finnhub.get_json(
                    "/api/v1/stock/insider-transactions",
                    params={"symbol": symbol, "from": (today - timedelta(days=30)).isoformat(), "to": today.isoformat()},
                    ttl_seconds=int(ttl["insider_transactions"]), cache_key=f"alert-insider:{symbol}:{today}",
                )
            names = list(calls)
            outcomes = await asyncio.gather(*calls.values(), return_exceptions=True)
            quotes: dict[str, dict[str, Any]] = {}
            bars: dict[str, tuple[list[dict[str, Any]], dict[str, Any]]] = {}
            for name, outcome in zip(names, outcomes, strict=True):
                provider = name.split(":", 1)[0]
                if isinstance(outcome, BaseException):
                    result.errors.append(f"{name}: {type(outcome).__name__}: {outcome}")
                    result.health[provider] = {"status": "Error", "last_call_utc": utc_now(), "errors": 1, "detail": str(outcome)[:300]}
                    continue
                payload, meta = outcome
                result.health[provider] = {
                    "status": "Healthy" if meta.get("cache_status") != "stale" else "Degraded",
                    "last_call_utc": meta.get("fetched_at_utc"), "errors": 0, "cache_status": meta.get("cache_status"),
                }
                if name == "news":
                    result.successful_event_scopes.add("Benzinga")
                    result.events.extend(events_from_news(BenzingaClient.rows(payload, "news")))
                elif name == "ratings":
                    result.successful_event_scopes.add("Benzinga Ratings Calendar")
                    result.events.extend(events_from_ratings(BenzingaClient.rows(payload, "ratings")))
                elif name == "earnings":
                    result.successful_event_scopes.add("Benzinga Earnings Calendar")
                    result.events.extend(events_from_earnings(BenzingaClient.rows(payload, "earnings")))
                elif name == "options":
                    result.successful_event_scopes.add("Benzinga Options Activity")
                    result.events.extend(events_from_options_activity(BenzingaClient.rows(payload, "option_activity")))
                elif name.startswith("quote:"):
                    symbol = name.split(":", 1)[1]
                    if isinstance(payload, dict) and _num(payload.get("c")) not in (None, 0):
                        quotes[symbol] = payload
                elif name.startswith("bars:"):
                    symbol = name.split(":", 1)[1]
                    bars[symbol] = (payload, meta)
                elif name.startswith("insider:"):
                    symbol = name.split(":", 1)[1]
                    rows = payload.get("data") or [] if isinstance(payload, dict) else []
                    result.successful_event_scopes.add(source_scope("Finnhub / SEC insider transaction", symbol))
                    result.events.extend(events_from_insider(rows, symbol))

            report_prices = ((report.get("market_data") or {}).get("prices") or {})
            for symbol, quote in quotes.items():
                baseline = report_prices.get(symbol) or {}
                quote_timestamp = _num(quote.get("t"))
                quote_as_of = datetime.fromtimestamp(quote_timestamp, timezone.utc) if quote_timestamp else None
                quote_age_seconds = max(0, (datetime.now(timezone.utc) - quote_as_of).total_seconds()) if quote_as_of else None
                result.price_snapshots[symbol] = {
                    "symbol": symbol, "price": _num(quote.get("c")), "open": _num(quote.get("o")),
                    "previous_close": _num(quote.get("pc")), "ma20": _num(baseline.get("ma20")),
                    "ma50": _num(baseline.get("ma50")), "ma200": _num(baseline.get("ma200")),
                    "relative_volume": None, "realized_volatility_20d_pct": _num(baseline.get("realized_volatility_20d_pct")),
                    "session_date": datetime.fromtimestamp(quote.get("t"), timezone.utc).date().isoformat() if _num(quote.get("t")) else today.isoformat(),
                    "observed_at_utc": datetime.fromtimestamp(quote.get("t"), timezone.utc).isoformat() if _num(quote.get("t")) else utc_now(),
                    "quote_as_of_utc": quote_as_of.isoformat() if quote_as_of else None,
                    "quote_age_seconds": round(quote_age_seconds) if quote_age_seconds is not None else None,
                    "source": "Finnhub quote; hourly packet technical baseline", "data_reliability": 72,
                }
            for symbol, (rows, meta) in bars.items():
                snapshot = technical_snapshot(symbol, rows, quotes.get(symbol), str(meta.get("fetched_at_utc") or utc_now()))
                if snapshot:
                    result.price_snapshots[symbol] = snapshot

            sec_source = SecSource(cache_dir, str(self.settings["sec_user_agent"]))
            for symbol in company_batch:
                try:
                    result.events.extend(await sec_source.filings(symbol))
                    result.successful_event_scopes.add(source_scope("SEC EDGAR submissions", symbol))
                    result.health["sec"] = {"status": "Healthy", "last_call_utc": utc_now(), "errors": 0}
                except Exception as exc:
                    result.errors.append(f"sec:{symbol}: {type(exc).__name__}: {exc}")
                    result.health["sec"] = {"status": "Error", "last_call_utc": utc_now(), "errors": 1, "detail": str(exc)[:300]}
        finally:
            await benzinga.client.aclose()
            await finnhub.client.aclose()
            await polygon.client.aclose()

        result.health["engine_collection"] = {
            "status": "Healthy" if not result.errors else "Degraded",
            "latency_ms": round((time.perf_counter() - started) * 1000),
            "last_call_utc": utc_now(),
            "errors": len(result.errors),
        }
        self.cycle += 1
        return result
