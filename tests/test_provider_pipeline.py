from __future__ import annotations

import logging
import tempfile
import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from unittest.mock import Mock

import httpx

from trading_desk.analytics import polygon_option_summary, price_metrics_from_polygon
from trading_desk.clients.base import AsyncProviderClient
from trading_desk.clients.benzinga import BenzingaClient
from trading_desk.collector import InstitutionalCollector
from trading_desk.reconciliation import reconcile_earnings, reconcile_prices


class PolygonAnalyticsTests(unittest.TestCase):
    def test_price_metrics_validate_and_preserve_source(self) -> None:
        start = int(datetime(2026, 1, 1, tzinfo=timezone.utc).timestamp() * 1000)
        rows = [
            {"t": start + index * 86_400_000, "c": 100 + index, "h": 101 + index, "l": 99 + index, "v": 1_000_000}
            for index in range(220)
        ]
        metrics = price_metrics_from_polygon(
            "TEST",
            rows,
            {"fetched_at_utc": "2026-08-02T00:00:00+00:00", "cache_status": "network"},
        )
        self.assertEqual(metrics["price"], 319.0)
        self.assertEqual(metrics["provider"], "polygon")
        self.assertEqual(metrics["volume_ratio_20d"], 1.0)
        self.assertEqual(len(metrics["_bars"]), 220)

    def test_option_metrics_do_not_infer_dealer_positioning(self) -> None:
        rows = [
            {"details": {"expiration_date": "2026-08-07", "strike_price": 95, "contract_type": "put"}, "open_interest": 200, "day": {"volume": 20}, "implied_volatility": 0.3},
            {"details": {"expiration_date": "2026-08-07", "strike_price": 100, "contract_type": "call"}, "open_interest": 100, "day": {"volume": 30}, "implied_volatility": 0.2},
            {"details": {"expiration_date": "2026-08-07", "strike_price": 100, "contract_type": "put"}, "open_interest": 100, "day": {"volume": 30}, "implied_volatility": 0.3},
            {"details": {"expiration_date": "2026-08-07", "strike_price": 105, "contract_type": "call"}, "open_interest": 300, "day": {"volume": 40}, "implied_volatility": 0.2},
        ]
        summary = polygon_option_summary("TEST", rows)
        self.assertEqual(summary["call_wall"], 105.0)
        self.assertEqual(summary["put_wall"], 95.0)
        self.assertEqual(summary["max_pain"], 100.0)
        self.assertEqual(summary["dealer_gamma"], "Data unavailable.")


class BenzingaShapeTests(unittest.TestCase):
    def test_rows_accept_list_and_envelope(self) -> None:
        rows = [{"ticker": "NVDA"}]
        self.assertEqual(BenzingaClient.rows(rows, "ratings"), rows)
        self.assertEqual(BenzingaClient.rows({"ratings": rows}, "ratings"), rows)


class ReliabilityTests(unittest.TestCase):
    def test_earnings_conflict_is_downgraded(self) -> None:
        settings = {"providers": {}, "collection": {}}
        universe = {
            "benchmarks": ["SPY"],
            "options_symbols": ["SPY"],
            "etfs": ["SPY"],
            "macro": [],
            "sector_etfs": ["SPY"],
        }
        collector = InstitutionalCollector(settings, universe, Mock(), logging.getLogger("test"))
        quality = collector.data_quality(
            prices={"SPY": {"provider": "polygon"}},
            options={"SPY": {}},
            options_source="nasdaq_fallback",
            companies={"SPY": {}},
            macro={"series": {str(index): {"value": index} for index in range(9)}},
            benzinga={"source_metadata": {"news": {}, "earnings": {}, "option_activity": {}}},
            newsapi={"source_metadata": {}},
            price_validation={"status_counts": {"confirmed": 1}},
            earnings_validation={"reliability": "Low Reliability"},
            finnhub={"source_metadata": {}},
            alpha_vantage={"source_metadata": {}},
        )
        self.assertEqual(quality["categories"]["Earnings Data"], "Low Reliability")
        self.assertEqual(quality["maximum_analytical_confidence"], quality["overall_score"])


class ReconciliationTests(unittest.TestCase):
    def test_price_consensus_keeps_outlier_visible(self) -> None:
        result = reconcile_prices(
            {"SPY": {"price": 100.0, "provider": "polygon", "source": "Polygon"}},
            {
                "finnhub": {"SPY": {"price": 100.1, "source": "Finnhub"}},
                "fmp": {"SPY": {"price": 97.0, "source": "FMP"}},
            },
            ["SPY"],
        )
        row = result["symbols"]["SPY"]
        self.assertEqual(row["status"], "confirmed_with_outlier")
        self.assertEqual(set(row["consensus_providers"]), {"polygon", "finnhub"})
        self.assertEqual(row["outlier_providers"], ["fmp"])

    def test_earnings_requires_two_matching_sources(self) -> None:
        event_date = date.today().isoformat()
        result = reconcile_earnings(
            {
                "benzinga": [{"ticker": "NVDA", "date": event_date}],
                "finnhub": [{"symbol": "NVDA", "date": event_date}],
            },
            {"benzinga", "finnhub"},
            {"NVDA"},
        )
        self.assertEqual(result["confirmed_events"], 1)
        self.assertEqual(result["reliability"], "High Reliability")


class CacheTests(unittest.IsolatedAsyncioTestCase):
    async def test_cache_prevents_second_network_request(self) -> None:
        calls = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            return httpx.Response(200, json={"ok": True})

        with tempfile.TemporaryDirectory() as directory:
            client = AsyncProviderClient(
                "secret",
                Path(directory),
                logging.getLogger("test"),
                attempts=1,
            )
            await client.client.aclose()
            client.client = httpx.AsyncClient(
                base_url="https://example.test",
                transport=httpx.MockTransport(handler),
            )
            first, first_meta = await client.get_json("/data", params={"apiKey": "secret"}, ttl_seconds=60)
            second, second_meta = await client.get_json("/data", params={"apiKey": "secret"}, ttl_seconds=60)
            await client.client.aclose()
        self.assertEqual(first, second)
        self.assertEqual(calls, 1)
        self.assertEqual(first_meta["cache_status"], "network")
        self.assertEqual(second_meta["cache_status"], "fresh")


if __name__ == "__main__":
    unittest.main()
