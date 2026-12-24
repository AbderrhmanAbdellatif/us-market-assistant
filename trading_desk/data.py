from __future__ import annotations

import hashlib
import json
import math
import statistics
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote

import requests

from .config import PROJECT_ROOT


YAHOO_CHART = "https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
NASDAQ_API = "https://api.nasdaq.com/api"
NASDAQ_WEB = "https://www.nasdaq.com/api"
USER_AGENT = "USA-Market-Desk/1.0 research-automation"
NASDAQ_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
    "Accept": "application/json, text/plain, */*",
    "Referer": "https://www.nasdaq.com/",
}

RATING_SCORES = {
    "High Reliability": 90,
    "Medium Reliability": 65,
    "Low Reliability": 35,
    "Data Unavailable": 0,
}


class DataCollector:
    def __init__(self, settings: dict[str, Any], universe: dict[str, list[str]], logger: Any):
        self.settings = settings
        self.universe = universe
        self.logger = logger
        self.collection = settings["collection"]
        self.cache_dir = PROJECT_ROOT / "state" / "cache"
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.errors: list[str] = []
        self.source_status: dict[str, dict[str, int]] = defaultdict(
            lambda: {"success": 0, "failure": 0, "stale_cache": 0}
        )

    def _cache_path(self, key: str) -> Path:
        digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:20]
        return self.cache_dir / f"{digest}.json"

    def _read_cache(self, path: Path) -> dict[str, Any] | None:
        try:
            with path.open("r", encoding="utf-8") as handle:
                return json.load(handle)
        except (OSError, json.JSONDecodeError):
            return None

    def _write_cache(self, path: Path, payload: dict[str, Any]) -> None:
        temporary = path.with_suffix(".tmp")
        with temporary.open("w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=True, separators=(",", ":"))
        temporary.replace(path)

    def get_json(
        self,
        url: str,
        cache_key: str,
        ttl_seconds: int,
        source_name: str,
        headers: dict[str, str] | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        cache_path = self._cache_path(cache_key)
        cached = self._read_cache(cache_path)
        now = time.time()
        if cached and now - cached.get("fetched_epoch", 0) <= ttl_seconds:
            self.source_status[source_name]["success"] += 1
            return cached["data"], {
                "source": url,
                "fetched_at_utc": cached["fetched_at_utc"],
                "cache": "fresh",
            }

        attempts = int(self.collection["request_attempts"])
        last_error: Exception | None = None
        request_headers = headers or {"User-Agent": USER_AGENT}
        for attempt in range(attempts):
            try:
                response = requests.get(
                    url,
                    headers=request_headers,
                    timeout=int(self.collection["request_timeout_seconds"]),
                )
                response.raise_for_status()
                data = response.json()
                fetched_at = datetime.now(timezone.utc).isoformat()
                self._write_cache(
                    cache_path,
                    {"fetched_epoch": now, "fetched_at_utc": fetched_at, "data": data},
                )
                self.source_status[source_name]["success"] += 1
                return data, {"source": url, "fetched_at_utc": fetched_at, "cache": "network"}
            except (requests.RequestException, ValueError) as exc:
                last_error = exc
                if attempt + 1 < attempts:
                    time.sleep(1.5 * (attempt + 1))

        if cached:
            self.source_status[source_name]["stale_cache"] += 1
            age = int(now - cached.get("fetched_epoch", 0))
            self.errors.append(f"{source_name}: network failed; stale cache used ({age}s old)")
            return cached["data"], {
                "source": url,
                "fetched_at_utc": cached["fetched_at_utc"],
                "cache": "stale",
                "age_seconds": age,
            }

        self.source_status[source_name]["failure"] += 1
        message = f"{source_name}: {type(last_error).__name__}: {last_error}"
        self.errors.append(message)
        raise RuntimeError(message)

    @staticmethod
    def _number(value: Any) -> float | None:
        if value is None or value == "--":
            return None
        text = str(value).strip().replace("$", "").replace(",", "").replace("%", "")
        negative = text.startswith("(") and text.endswith(")")
        text = text.strip("()")
        try:
            result = float(text)
            return -result if negative else result
        except ValueError:
            return None

    @staticmethod
    def _pct_change(values: list[float], sessions: int) -> float | None:
        if len(values) <= sessions or values[-sessions - 1] == 0:
            return None
        return round((values[-1] / values[-sessions - 1] - 1) * 100, 2)

    @staticmethod
    def _moving_average(values: list[float], sessions: int) -> float | None:
        if len(values) < sessions:
            return None
        return sum(values[-sessions:]) / sessions

    @classmethod
    def price_metrics_from_chart(cls, symbol: str, payload: dict[str, Any]) -> dict[str, Any]:
        chart = payload["chart"]
        if chart.get("error"):
            raise ValueError(str(chart["error"]))
        result = chart["result"][0]
        meta = result["meta"]
        quote_data = result["indicators"]["quote"][0]
        adjusted = result["indicators"].get("adjclose", [{}])[0].get("adjclose")
        timestamps = result.get("timestamp", [])
        closes_raw = adjusted or quote_data.get("close", [])
        bars: list[dict[str, Any]] = []
        for index, timestamp in enumerate(timestamps):
            close = closes_raw[index] if index < len(closes_raw) else None
            if close is None:
                continue
            high = quote_data.get("high", [None] * len(timestamps))[index]
            low = quote_data.get("low", [None] * len(timestamps))[index]
            volume = quote_data.get("volume", [None] * len(timestamps))[index]
            bars.append(
                {
                    "timestamp": int(timestamp),
                    "date": datetime.fromtimestamp(timestamp, timezone.utc).date().isoformat(),
                    "close": float(close),
                    "high": float(high) if high is not None else float(close),
                    "low": float(low) if low is not None else float(close),
                    "volume": int(volume) if volume is not None else None,
                }
            )
        if len(bars) < 2:
            raise ValueError(f"Insufficient chart history for {symbol}")

        closes = [bar["close"] for bar in bars]
        volumes = [bar["volume"] for bar in bars if bar["volume"] is not None]
        daily_returns = [closes[i] / closes[i - 1] - 1 for i in range(1, len(closes)) if closes[i - 1]]
        ma20 = cls._moving_average(closes, 20)
        ma50 = cls._moving_average(closes, 50)
        ma200 = cls._moving_average(closes, 200)
        latest = closes[-1]
        average_volume_20 = sum(volumes[-20:]) / min(20, len(volumes)) if volumes else None
        latest_volume = bars[-1]["volume"]
        volatility = None
        if len(daily_returns) >= 20:
            volatility = statistics.stdev(daily_returns[-20:]) * math.sqrt(252) * 100

        regular_time = meta.get("regularMarketTime") or bars[-1]["timestamp"]
        market_price = meta.get("regularMarketPrice") or latest
        return {
            "symbol": symbol,
            "price": round(float(market_price), 4),
            "currency": meta.get("currency") or "USD",
            "as_of_utc": datetime.fromtimestamp(int(regular_time), timezone.utc).isoformat(),
            "market_state": meta.get("marketState", "UNKNOWN"),
            "exchange": meta.get("exchangeName") or meta.get("fullExchangeName"),
            "return_1d_pct": cls._pct_change(closes, 1),
            "return_5d_pct": cls._pct_change(closes, 5),
            "return_20d_pct": cls._pct_change(closes, 20),
            "return_60d_pct": cls._pct_change(closes, 60),
            "ma20": round(ma20, 4) if ma20 is not None else None,
            "ma50": round(ma50, 4) if ma50 is not None else None,
            "ma200": round(ma200, 4) if ma200 is not None else None,
            "distance_ma20_pct": round((latest / ma20 - 1) * 100, 2) if ma20 else None,
            "distance_ma50_pct": round((latest / ma50 - 1) * 100, 2) if ma50 else None,
            "distance_ma200_pct": round((latest / ma200 - 1) * 100, 2) if ma200 else None,
            "volume": latest_volume,
            "average_volume_20d": round(average_volume_20, 0) if average_volume_20 else None,
            "volume_ratio_20d": round(latest_volume / average_volume_20, 2)
            if latest_volume is not None and average_volume_20
            else None,
            "realized_volatility_20d_pct": round(volatility, 2) if volatility is not None else None,
            "drawdown_from_52w_high_pct": round((latest / max(closes) - 1) * 100, 2),
            "source": "Yahoo Finance chart endpoint",
            "_bars": bars[-260:],
        }

    def collect_price(self, symbol: str) -> tuple[str, dict[str, Any]]:
        encoded = quote(symbol, safe="")
        url = YAHOO_CHART.format(symbol=encoded) + "?range=1y&interval=1d&events=div%2Csplits"
        ttl = int(self.collection["price_cache_minutes"]) * 60
        payload, source_meta = self.get_json(url, f"price:{symbol}", ttl, "yahoo_price")
        metrics = self.price_metrics_from_chart(symbol, payload)
        metrics["source_url"] = url
        metrics["fetched_at_utc"] = source_meta["fetched_at_utc"]
        metrics["cache_status"] = source_meta["cache"]
        return symbol, metrics

    def _all_symbols(self) -> list[str]:
        excluded = {"sector_etfs", "options_symbols", "etfs"}
        symbols: set[str] = set()
        for group, values in self.universe.items():
            if group not in excluded:
                symbols.update(values)
        return sorted(symbols)

    def collect_prices(self) -> dict[str, dict[str, Any]]:
        prices: dict[str, dict[str, Any]] = {}
        with ThreadPoolExecutor(max_workers=int(self.collection["max_workers"])) as executor:
            futures = {executor.submit(self.collect_price, symbol): symbol for symbol in self._all_symbols()}
            for future in as_completed(futures):
                symbol = futures[future]
                try:
                    key, value = future.result()
                    prices[key] = value
                except Exception as exc:  # noqa: BLE001
                    self.errors.append(f"price:{symbol}: {exc}")
                    self.logger.warning("Price collection failed for %s: %s", symbol, exc)

        spy_return = prices.get("SPY", {}).get("return_20d_pct")
        for metrics in prices.values():
            current = metrics.get("return_20d_pct")
            metrics["relative_strength_vs_spy_20d_pct"] = (
                round(current - spy_return, 2)
                if current is not None and spy_return is not None
                else None
            )
        return dict(sorted(prices.items()))

    @classmethod
    def options_summary_from_rows(cls, payload: dict[str, Any]) -> dict[str, Any]:
        data = payload.get("data") or {}
        table = data.get("table") or {}
        rows = table.get("rows") or []
        front_expiry = None
        parsed: list[dict[str, Any]] = []
        current_expiry = None
        for row in rows:
            if row.get("expirygroup"):
                current_expiry = row["expirygroup"]
                if front_expiry is None:
                    front_expiry = current_expiry
                continue
            strike = cls._number(row.get("strike"))
            if strike is None or current_expiry != front_expiry:
                continue
            parsed.append(
                {
                    "strike": strike,
                    "call_oi": cls._number(row.get("c_Openinterest")) or 0,
                    "put_oi": cls._number(row.get("p_Openinterest")) or 0,
                    "call_volume": cls._number(row.get("c_Volume")) or 0,
                    "put_volume": cls._number(row.get("p_Volume")) or 0,
                }
            )
        if not parsed:
            raise ValueError("No front-expiry option rows")

        call_oi = sum(row["call_oi"] for row in parsed)
        put_oi = sum(row["put_oi"] for row in parsed)
        call_volume = sum(row["call_volume"] for row in parsed)
        put_volume = sum(row["put_volume"] for row in parsed)
        call_wall = max(parsed, key=lambda row: row["call_oi"])["strike"]
        put_wall = max(parsed, key=lambda row: row["put_oi"])["strike"]

        pain_by_settlement: dict[float, float] = {}
        for settlement in {row["strike"] for row in parsed}:
            call_payout = sum(max(settlement - row["strike"], 0) * row["call_oi"] for row in parsed)
            put_payout = sum(max(row["strike"] - settlement, 0) * row["put_oi"] for row in parsed)
            pain_by_settlement[settlement] = call_payout + put_payout
        max_pain = min(pain_by_settlement, key=pain_by_settlement.get)

        return {
            "front_expiry": front_expiry,
            "last_trade_label": data.get("lastTrade"),
            "front_expiry_call_open_interest": int(call_oi),
            "front_expiry_put_open_interest": int(put_oi),
            "put_call_open_interest_ratio": round(put_oi / call_oi, 3) if call_oi else None,
            "front_expiry_call_volume": int(call_volume),
            "front_expiry_put_volume": int(put_volume),
            "put_call_volume_ratio": round(put_volume / call_volume, 3) if call_volume else None,
            "call_wall": call_wall,
            "put_wall": put_wall,
            "max_pain": max_pain,
            "calculation_scope": "Front expiry only; derived from displayed Nasdaq open interest",
            "implied_volatility": "Data unavailable.",
            "skew": "Data unavailable.",
            "dealer_gamma": "Data unavailable.",
            "gamma_flip": "Data unavailable.",
            "dealer_positioning": "Data unavailable.",
            "options_flow": "Data unavailable.",
        }

    def collect_option_symbol(self, symbol: str) -> tuple[str, dict[str, Any]]:
        asset_class = "etf" if symbol in set(self.universe["etfs"]) else "stocks"
        url = f"{NASDAQ_API}/quote/{quote(symbol, safe='')}/option-chain?assetclass={asset_class}&limit=5000"
        ttl = int(self.collection["options_cache_minutes"]) * 60
        payload, source_meta = self.get_json(
            url, f"options:{symbol}", ttl, "nasdaq_options", NASDAQ_HEADERS
        )
        summary = self.options_summary_from_rows(payload)
        summary.update(
            {
                "symbol": symbol,
                "source": "Nasdaq option chain",
                "source_url": url,
                "fetched_at_utc": source_meta["fetched_at_utc"],
                "cache_status": source_meta["cache"],
            }
        )
        return symbol, summary

    def collect_options(self) -> dict[str, dict[str, Any]]:
        results: dict[str, dict[str, Any]] = {}
        with ThreadPoolExecutor(max_workers=6) as executor:
            futures = {
                executor.submit(self.collect_option_symbol, symbol): symbol
                for symbol in self.universe["options_symbols"]
            }
            for future in as_completed(futures):
                symbol = futures[future]
                try:
                    key, value = future.result()
                    results[key] = value
                except Exception as exc:  # noqa: BLE001
                    self.errors.append(f"options:{symbol}: {exc}")
                    self.logger.warning("Options collection failed for %s: %s", symbol, exc)
        return dict(sorted(results.items()))

    def _company_symbols(self) -> list[str]:
        excluded = set(self.universe["etfs"]) | set(self.universe["macro"])
        return [symbol for symbol in self._all_symbols() if symbol not in excluded and "-USD" not in symbol]

    @staticmethod
    def _table_rows(section: Any) -> list[dict[str, Any]]:
        if not isinstance(section, dict):
            return []
        table = section.get("table")
        if isinstance(table, dict):
            return table.get("rows") or []
        return section.get("rows") or []

    def collect_company(self, symbol: str) -> tuple[str, dict[str, Any]]:
        daily_ttl = int(self.collection["company_cache_hours"]) * 3600
        news_ttl = int(self.collection["news_cache_minutes"]) * 60
        encoded = quote(symbol, safe="")
        endpoints = {
            "news": (
                f"{NASDAQ_WEB}/news/topic/articlebysymbol?q={encoded}%7Cstocks&offset=0&limit=3",
                news_ttl,
            ),
            "insider": (f"{NASDAQ_API}/company/{encoded}/insider-trades?limit=10", daily_ttl),
            "institutional": (
                f"{NASDAQ_API}/company/{encoded}/institutional-holdings?limit=10",
                daily_ttl,
            ),
            "earnings": (f"{NASDAQ_API}/company/{encoded}/earnings-surprise", daily_ttl),
            "analyst": (f"{NASDAQ_API}/analyst/{encoded}/ratings", daily_ttl),
        }
        raw: dict[str, Any] = {}
        source_meta: dict[str, Any] = {}
        local_errors: list[str] = []
        for name, (url, ttl) in endpoints.items():
            try:
                raw[name], source_meta[name] = self.get_json(
                    url, f"company:{symbol}:{name}", ttl, f"nasdaq_{name}", NASDAQ_HEADERS
                )
            except Exception as exc:  # noqa: BLE001
                local_errors.append(f"{name}: {exc}")

        news_rows = ((raw.get("news") or {}).get("data") or {}).get("rows") or []
        news = [
            {
                "title": row.get("title"),
                "description": row.get("description"),
                "published": row.get("created"),
                "age": row.get("ago"),
                "publisher": row.get("publisher"),
                "url": "https://www.nasdaq.com" + row.get("url", ""),
            }
            for row in news_rows[:3]
        ]

        insider_data = ((raw.get("insider") or {}).get("data") or {})
        insider_trades = {
            row.get("insiderTrade"): {"3_months": row.get("months3"), "12_months": row.get("months12")}
            for row in self._table_rows(insider_data.get("numberOfTrades"))
        }
        insider_shares = {
            row.get("insiderTrade"): {"3_months": row.get("months3"), "12_months": row.get("months12")}
            for row in self._table_rows(insider_data.get("numberOfSharesTraded"))
        }

        institutional_data = ((raw.get("institutional") or {}).get("data") or {})
        ownership = institutional_data.get("ownershipSummary") or {}
        institutional = {
            "institutional_ownership": (ownership.get("SharesOutstandingPCT") or {}).get("value"),
            "total_holdings_value_millions": (ownership.get("TotalHoldingsValue") or {}).get("value"),
            "active_positions": self._table_rows(institutional_data.get("activePositions")),
            "as_of": (institutional_data.get("activePositions") or {}).get("asOf"),
            "reliability_note": "Low reliability for current positioning: holdings are lagged and source as-of may be absent.",
        }

        earnings_data = ((raw.get("earnings") or {}).get("data") or {})
        earnings = {
            "recent_surprises": (earnings_data.get("chart") or [])[-4:],
            "source_as_of": earnings_data.get("asOf"),
        }
        analyst_data = ((raw.get("analyst") or {}).get("data") or {})
        analyst = {
            "mean_rating": analyst_data.get("meanRatingType"),
            "summary": analyst_data.get("ratingsSummary"),
            "upgrades_downgrades": "Data unavailable.",
        }
        return symbol, {
            "news": news,
            # A section without data says so: a filled shell would count as a source in the reliability score.
            "insider_transactions": {
                "trade_counts": insider_trades,
                "share_activity": insider_shares,
                "source": "Nasdaq insider trades",
            } if insider_trades or insider_shares else "Data unavailable.",
            "institutional_holdings": institutional if ownership or institutional["active_positions"] else "Data unavailable.",
            "earnings": earnings if earnings["recent_surprises"] else "Data unavailable.",
            "analyst_ratings": analyst if analyst["mean_rating"] or analyst["summary"] else "Data unavailable.",
            "source_metadata": source_meta,
            "errors": local_errors,
        }

    def collect_companies(self) -> dict[str, dict[str, Any]]:
        results: dict[str, dict[str, Any]] = {}
        with ThreadPoolExecutor(max_workers=int(self.collection["max_workers"])) as executor:
            futures = {
                executor.submit(self.collect_company, symbol): symbol for symbol in self._company_symbols()
            }
            for future in as_completed(futures):
                symbol = futures[future]
                try:
                    key, value = future.result()
                    results[key] = value
                except Exception as exc:  # noqa: BLE001
                    self.errors.append(f"company:{symbol}: {exc}")
                    self.logger.warning("Company data collection failed for %s: %s", symbol, exc)
        return dict(sorted(results.items()))

    def collect_calendars(self) -> dict[str, Any]:
        ttl = int(self.collection["calendar_cache_hours"]) * 3600
        today = datetime.now(timezone.utc).date()
        earnings_rows: list[dict[str, Any]] = []
        economic_rows: list[dict[str, Any]] = []
        source_metadata: list[dict[str, Any]] = []
        universe_symbols = set(self._all_symbols())
        for offset in range(4):
            date_value = today + timedelta(days=offset)
            date_text = date_value.isoformat()
            for name, path in (
                ("earnings", "earnings"),
                ("economic", "economicevents"),
            ):
                url = f"{NASDAQ_API}/calendar/{path}?date={date_text}"
                try:
                    payload, meta = self.get_json(
                        url, f"calendar:{name}:{date_text}", ttl, f"nasdaq_calendar_{name}", NASDAQ_HEADERS
                    )
                    source_metadata.append({"type": name, "date": date_text, **meta})
                    data = payload.get("data") or {}
                    rows = data.get("rows") or []
                    if name == "earnings":
                        earnings_rows.extend(
                            {**row, "calendar_date": date_text}
                            for row in rows
                            if row.get("symbol") in universe_symbols
                        )
                    else:
                        economic_rows.extend({**row, "calendar_date": date_text} for row in rows)
                except Exception as exc:  # noqa: BLE001
                    self.errors.append(f"calendar:{name}:{date_text}: {exc}")
        return {
            "earnings_next_72h": earnings_rows,
            "economic_events_next_72h": economic_rows or "Data unavailable.",
            "central_bank_events_next_72h": [
                row
                for row in economic_rows
                if any(term in json.dumps(row).lower() for term in ("fed", "fomc", "central bank"))
            ]
            or "Data unavailable.",
            "source_metadata": source_metadata,
        }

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
                    "relative_strength_vs_spy_20d_pct": metrics.get(
                        "relative_strength_vs_spy_20d_pct"
                    ),
                    "ranking_score": round(score, 2),
                }
            )
        ranked.sort(key=lambda row: row["ranking_score"], reverse=True)
        for index, row in enumerate(ranked, start=1):
            row["rank"] = index
        return ranked

    def data_quality(
        self,
        prices: dict[str, Any],
        options: dict[str, Any],
        companies: dict[str, Any],
        calendars: dict[str, Any],
    ) -> dict[str, Any]:
        expected_prices = len(self._all_symbols())
        expected_options = len(self.universe["options_symbols"])
        expected_companies = len(self._company_symbols())
        categories = {
            "Price Data": "Medium Reliability" if len(prices) >= expected_prices * 0.9 else "Low Reliability",
            "Options Data": "Medium Reliability" if len(options) >= expected_options * 0.8 else "Low Reliability",
            "Open Interest": "Medium Reliability" if options else "Data Unavailable",
            "Options Flow": "Data Unavailable",
            "Dark Pool": "Data Unavailable",
            "Insider Transactions": "Medium Reliability"
            if sum(isinstance(value.get("insider_transactions"), dict) for value in companies.values()) >= expected_companies * 0.8
            else "Low Reliability",
            "Institutional Holdings": "Low Reliability"
            if any(isinstance(value.get("institutional_holdings"), dict) for value in companies.values())
            else "Data Unavailable",
            "Macro Data": "Medium Reliability"
            if all(symbol in prices for symbol in ("^VIX", "DX-Y.NYB", "CL=F", "GC=F", "^TNX"))
            else "Low Reliability",
            "News": "Medium Reliability"
            if sum(bool(value.get("news")) for value in companies.values()) >= expected_companies * 0.5
            else "Low Reliability",
            "Earnings Data": "Medium Reliability"
            if calendars.get("earnings_next_72h") is not None
            else "Data Unavailable",
        }
        score = round(sum(RATING_SCORES[value] for value in categories.values()) / len(categories))
        return {
            "categories": categories,
            "overall_score": score,
            "maximum_analytical_confidence": score,
            "method": "Equal-weight mean of category reliability scores: High=90, Medium=65, Low=35, Unavailable=0.",
        }

    @staticmethod
    def changes_since_previous(current: dict[str, Any], previous: dict[str, Any] | None) -> dict[str, Any]:
        if not previous:
            return {"baseline": "No previous report; current report establishes the baseline.", "price_changes": []}
        changes: list[dict[str, Any]] = []
        previous_prices = previous.get("prices", {})
        for symbol, metrics in current.get("prices", {}).items():
            old = previous_prices.get(symbol, {}).get("price")
            new = metrics.get("price")
            if old and new:
                changes.append(
                    {
                        "symbol": symbol,
                        "previous_price": old,
                        "current_price": new,
                        "change_pct": round((new / old - 1) * 100, 3),
                    }
                )
        changes.sort(key=lambda row: abs(row["change_pct"]), reverse=True)
        return {
            "previous_collected_at_utc": previous.get("collected_at_utc"),
            "price_changes": changes[:20],
        }

    def collect_all(self, previous: dict[str, Any] | None = None) -> dict[str, Any]:
        collected_at = datetime.now(timezone.utc).isoformat()
        self.logger.info("Collecting prices for %d symbols", len(self._all_symbols()))
        prices = self.collect_prices()
        self.logger.info("Collected %d/%d price records", len(prices), len(self._all_symbols()))
        self.logger.info("Collecting option chains for %d symbols", len(self.universe["options_symbols"]))
        options = self.collect_options()
        self.logger.info("Collected %d option summaries", len(options))
        self.logger.info("Collecting company intelligence")
        companies = self.collect_companies()
        calendars = self.collect_calendars()
        packet = {
            "collected_at_utc": collected_at,
            "data_scope": {
                "symbols_requested": len(self._all_symbols()),
                "symbols_collected": len(prices),
                "options_symbols_requested": len(self.universe["options_symbols"]),
                "options_symbols_collected": len(options),
                "limitations": [
                    "Public web endpoints may be delayed and are not exchange-direct feeds.",
                    "Dealer gamma, gamma flip, directional options flow, dark pool prints, and real-time institutional flows are unavailable.",
                    "Institutional holdings are lagged and may not include a source as-of timestamp.",
                ],
            },
            "prices": prices,
            "options": options,
            "company_intelligence": companies,
            "calendars": calendars,
            "sector_rotation": self.sector_rotation(prices),
            "institutional_positioning": {
                "dealer_gamma": "Data unavailable.",
                "gamma_flip": "Data unavailable.",
                "dealer_positioning": "Data unavailable.",
                "options_flow": "Data unavailable.",
                "dark_pool_activity": "Data unavailable.",
                "institutional_flows": "Data unavailable.",
            },
            "source_status": dict(self.source_status),
            "collection_errors": self.errors,
        }
        packet["data_quality"] = self.data_quality(prices, options, companies, calendars)
        packet["changes_since_previous"] = self.changes_since_previous(packet, previous)
        return packet


def public_packet(packet: dict[str, Any]) -> dict[str, Any]:
    """Remove internal price bars while retaining all report-facing collected data."""
    clone = json.loads(json.dumps(packet))
    for metrics in clone.get("prices", {}).values():
        metrics.pop("_bars", None)
    return clone


def ai_packet(packet: dict[str, Any]) -> dict[str, Any]:
    """Compact archived data into the decision-relevant model payload."""
    def recent_legacy_news(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        cutoff = datetime.now(timezone.utc).date() - timedelta(days=3)
        selected = []
        for row in rows:
            published = row.get("published")
            try:
                published_date = datetime.strptime(str(published), "%b %d, %Y").date()
            except (TypeError, ValueError):
                age = str(row.get("age") or "").lower()
                if not any(term in age for term in ("minute", "hour", "1 day", "2 days", "3 days")):
                    continue
            else:
                if published_date < cutoff:
                    continue
            selected.append(row)
        return selected[:2]

    full = public_packet(packet)
    prices = {
        symbol: {
            key: value
            for key, value in metrics.items()
            if key
            in {
                "symbol",
                "price",
                "currency",
                "as_of_utc",
                "return_1d_pct",
                "return_5d_pct",
                "return_20d_pct",
                "return_60d_pct",
                "distance_ma20_pct",
                "distance_ma50_pct",
                "distance_ma200_pct",
                "volume_ratio_20d",
                "realized_volatility_20d_pct",
                "drawdown_from_52w_high_pct",
                "relative_strength_vs_spy_20d_pct",
                "source",
                "provider",
                "cache_status",
            }
        }
        for symbol, metrics in full.get("prices", {}).items()
    }
    companies: dict[str, Any] = {}
    for symbol, value in full.get("company_intelligence", {}).items():
        legacy_news = recent_legacy_news(value.get("news", []))
        benzinga_news = value.get("benzinga_news", [])
        insider = value.get("insider_transactions")
        analyst_value = value.get("analyst_ratings")
        targeted_insider = isinstance(insider, dict) and isinstance(insider.get("transactions"), list)
        materially_updated = bool(
            benzinga_news
            or legacy_news
            or isinstance(analyst_value, list)
            or value.get("recommendation_trends")
            or value.get("fundamentals")
            or targeted_insider
        )
        if not materially_updated:
            continue
        insider_summary: Any = "Data unavailable."
        if isinstance(insider, dict):
            transactions = insider.get("transactions")
            if isinstance(transactions, list):
                insider_summary = {
                    "source": insider.get("source"),
                    "lookback_days": insider.get("lookback_days"),
                    "record_count": len(transactions),
                    "recent_transactions": transactions[:5],
                    "cross_source_verification": insider.get("cross_source_verification"),
                }
        institutional = value.get("institutional_holdings")
        institutional_summary: Any = "Data unavailable."
        if isinstance(institutional, dict) and targeted_insider:
            positions = {
                row.get("positions"): {"holders": row.get("holders"), "shares": row.get("shares")}
                for row in institutional.get("active_positions") or []
                if row.get("positions")
            }
            institutional_summary = {
                "institutional_ownership": institutional.get("institutional_ownership"),
                "total_holdings_value_millions": institutional.get("total_holdings_value_millions"),
                "increased_positions": positions.get("Increased Positions"),
                "decreased_positions": positions.get("Decreased Positions"),
                "as_of": institutional.get("as_of"),
                "reliability_note": institutional.get("reliability_note"),
            }
        analyst_ratings = analyst_value
        if isinstance(analyst_ratings, list):
            analyst_ratings = analyst_ratings[:3]
        recommendation_trends = value.get("recommendation_trends")
        if isinstance(recommendation_trends, dict):
            recommendation_trends = {
                "source": recommendation_trends.get("source"),
                "observations": (recommendation_trends.get("observations") or [])[:3],
            }
        fundamentals = value.get("fundamentals")
        if isinstance(fundamentals, dict):
            fundamentals = {
                "source": fundamentals.get("source"),
                "income_statements": (fundamentals.get("income_statements") or [])[:2],
                "analyst_estimates": (fundamentals.get("analyst_estimates") or [])[:2],
            }
        companies[symbol] = {
            "news": [
                {
                    "title": item.get("title"),
                    "published": item.get("published") or item.get("created"),
                    "publisher": item.get("publisher") or item.get("author"),
                }
                for item in (benzinga_news[:2] or legacy_news[:1])
            ],
            "insider_transactions": insider_summary,
            "institutional_holdings": institutional_summary,
            "earnings": value.get("earnings"),
            "analyst_ratings": analyst_ratings,
            "recommendation_trends": recommendation_trends or "Data unavailable.",
            "fundamentals": fundamentals or "Data unavailable.",
        }
    calendars = full.get("calendars", {})
    economic_raw = calendars.get("economic_events_next_72h")
    economic: Any = economic_raw
    if isinstance(economic_raw, list):
        economic = []
        for row in economic_raw[:100]:
            country = row.get("country") or row.get("country_name")
            event_name = row.get("eventName") or row.get("name") or row.get("event_name")
            if country and country not in {"United States", "USA", "US", "Euro Zone", "China", "Japan", "United Kingdom"} and "OPEC" not in str(event_name):
                continue
            economic.append(
                {
                    "date": row.get("calendar_date") or row.get("date"),
                    "time": row.get("gmt") or row.get("time"),
                    "country": country,
                    "event": event_name,
                    "actual": row.get("actual"),
                    "consensus": row.get("consensus"),
                    "previous": row.get("previous"),
                    "importance": row.get("importance"),
                }
            )
    global_news = full.get("news_intelligence", {})
    positioning = full.get("institutional_positioning", {})
    raw_flow = positioning.get("options_flow")
    flow_by_ticker: dict[str, dict[str, Any]] = {}
    if isinstance(raw_flow, list):
        for row in raw_flow:
            ticker = str(row.get("ticker") or row.get("underlying_symbol") or "").upper()
            if not ticker:
                continue
            aggregate = flow_by_ticker.setdefault(
                ticker,
                {
                    "ticker": ticker,
                    "trade_records": 0,
                    "call_records": 0,
                    "put_records": 0,
                    "bullish_records": 0,
                    "bearish_records": 0,
                    "reported_cost_basis_total": 0.0,
                    "largest_reported_trade": None,
                },
            )
            aggregate["trade_records"] += 1
            put_call = str(row.get("put_call") or "").upper()
            if put_call == "CALL":
                aggregate["call_records"] += 1
            elif put_call == "PUT":
                aggregate["put_records"] += 1
            sentiment = str(row.get("sentiment") or "").upper()
            if sentiment == "BULLISH":
                aggregate["bullish_records"] += 1
            elif sentiment == "BEARISH":
                aggregate["bearish_records"] += 1
            try:
                cost_basis = float(row.get("cost_basis") or 0)
            except (TypeError, ValueError):
                cost_basis = 0.0
            aggregate["reported_cost_basis_total"] += cost_basis
            largest = aggregate["largest_reported_trade"]
            if largest is None or cost_basis > largest["reported_cost_basis"]:
                aggregate["largest_reported_trade"] = {
                    "date": row.get("date"),
                    "time": row.get("time"),
                    "put_call": row.get("put_call"),
                    "strike_price": row.get("strike_price"),
                    "expiration": row.get("expiration") or row.get("date_expiration"),
                    "reported_cost_basis": cost_basis,
                    "volume": row.get("volume"),
                    "open_interest": row.get("open_interest"),
                    "sentiment": row.get("sentiment"),
                    "execution_estimate": row.get("execution_estimate"),
                }
        aggregated_flow = sorted(
            flow_by_ticker.values(),
            key=lambda row: row["reported_cost_basis_total"],
            reverse=True,
        )[:25]
        for row in aggregated_flow:
            row["reported_cost_basis_total"] = round(row["reported_cost_basis_total"], 2)
        compact_positioning = {
            **positioning,
            "options_flow": {
                "source": "Benzinga unusual options activity",
                "calculation_scope": "Aggregated from supplied trade records; no dealer-side inference.",
                "raw_trade_records": len(raw_flow),
                "by_ticker": aggregated_flow,
            },
        }
    else:
        compact_positioning = positioning
    compact = {
        "collected_at_utc": full["collected_at_utc"],
        "data_scope": full["data_scope"],
        "prices": prices,
        "options": full["options"],
        "company_intelligence": companies,
        "news_intelligence": {
            "benzinga": [
                {
                    key: row.get(key)
                    for key in ("id", "created", "updated", "title", "teaser", "author", "stocks", "channels")
                    if row.get(key) is not None
                }
                for row in global_news.get("benzinga", [])[:10]
            ],
            "newsapi": [
                {
                    key: row.get(key)
                    for key in ("title", "published_at_utc", "publisher")
                    if row.get(key) is not None
                }
                for row in global_news.get("newsapi", [])[:10]
            ],
        },
        "calendars": {
            "earnings_next_72h": calendars.get("earnings_next_72h"),
            "economic_events_next_72h": economic or "Data unavailable.",
            "central_bank_events_next_72h": calendars.get("central_bank_events_next_72h"),
        },
        "sector_rotation": full["sector_rotation"],
        "macro": full.get("macro", "Data unavailable."),
        "institutional_positioning": compact_positioning,
        "provider_health": full.get("provider_health", {}),
        "source_validation": full.get("source_validation", {}),
        "data_conflicts": full.get("data_conflicts", []),
        "data_quality": full["data_quality"],
        "changes_since_previous": full["changes_since_previous"],
        "collection_errors": full["collection_errors"],
    }
    return compact


def load_previous_snapshot() -> dict[str, Any] | None:
    path = PROJECT_ROOT / "state" / "latest_snapshot.json"
    try:
        with path.open("r", encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, json.JSONDecodeError):
        return None


def save_latest_snapshot(packet: dict[str, Any]) -> None:
    path = PROJECT_ROOT / "state" / "latest_snapshot.json"
    temporary = path.with_suffix(".tmp")
    with temporary.open("w", encoding="utf-8") as handle:
        json.dump(public_packet(packet), handle, ensure_ascii=True, indent=2)
    temporary.replace(path)
