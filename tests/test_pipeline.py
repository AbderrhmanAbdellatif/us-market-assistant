from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import patch

from research_assistant import collector as research
from trading_desk.ai import validate_ai_output
from trading_desk.data import DataCollector
from trading_desk.render import render_html


class PriceMetricsTests(unittest.TestCase):
    def test_price_metrics(self) -> None:
        timestamps = [1_700_000_000 + 86_400 * index for index in range(30)]
        closes = [100.0 + index for index in range(30)]
        payload = {
            "chart": {
                "error": None,
                "result": [
                    {
                        "meta": {"currency": "USD", "regularMarketPrice": 129.0, "regularMarketTime": timestamps[-1]},
                        "timestamp": timestamps,
                        "indicators": {
                            "quote": [
                                {
                                    "close": closes,
                                    "high": [value + 1 for value in closes],
                                    "low": [value - 1 for value in closes],
                                    "volume": [1_000_000] * 30,
                                }
                            ],
                            "adjclose": [{"adjclose": closes}],
                        },
                    }
                ],
            }
        }
        metrics = DataCollector.price_metrics_from_chart("TEST", payload)
        self.assertEqual(metrics["price"], 129.0)
        self.assertEqual(metrics["volume_ratio_20d"], 1.0)
        self.assertGreater(metrics["return_20d_pct"], 0)


class OptionSummaryTests(unittest.TestCase):
    def test_option_walls_and_max_pain(self) -> None:
        payload = {
            "data": {
                "lastTrade": "LAST TRADE: $100",
                "table": {
                    "rows": [
                        {"expirygroup": "August 7, 2026"},
                        {"expirygroup": "", "strike": "95", "c_Openinterest": "10", "p_Openinterest": "200", "c_Volume": "5", "p_Volume": "20"},
                        {"expirygroup": "", "strike": "100", "c_Openinterest": "100", "p_Openinterest": "100", "c_Volume": "30", "p_Volume": "30"},
                        {"expirygroup": "", "strike": "105", "c_Openinterest": "300", "p_Openinterest": "10", "c_Volume": "40", "p_Volume": "5"},
                    ]
                },
            }
        }
        summary = DataCollector.options_summary_from_rows(payload)
        self.assertEqual(summary["call_wall"], 105.0)
        self.assertEqual(summary["put_wall"], 95.0)
        self.assertEqual(summary["max_pain"], 100.0)
        self.assertEqual(summary["dealer_gamma"], "Data unavailable.")


class OutageTests(unittest.TestCase):
    """When Nasdaq does not answer, its data must not count as present."""

    def setUp(self) -> None:
        settings = {"collection": {"company_cache_hours": 1, "news_cache_minutes": 1}}
        with patch.object(DataCollector, "__init__", lambda self, *args: None):
            collector = DataCollector()
        collector.collection, collector.errors = settings["collection"], []

        def unreachable(*args: object) -> None:
            raise RuntimeError("no answer")

        collector.get_json = unreachable
        _, self.company = collector.collect_company("AAPL")

    def test_no_section_looks_filled(self) -> None:
        for section in ("insider_transactions", "institutional_holdings", "earnings", "analyst_ratings"):
            self.assertEqual(self.company[section], "Data unavailable.", section)

    def test_the_reliability_score_does_not_rise(self) -> None:
        quality = research.LiveResearchCollector._quality(SimpleNamespace(sources=[]), {"AAPL": {"nasdaq_company": self.company}}, [], {}, {}, {})
        self.assertEqual(quality["overall_score"], 0, quality["categories"])

    def test_it_is_no_source_for_a_recommendation(self) -> None:
        self.assertIsNone(research.company_source(self.company))
        part = {"source": "https://api.nasdaq.com/x", "fetched_at_utc": "2026-08-02T00:00:00+00:00", "cache": "network"}
        old = {**part, "fetched_at_utc": "2026-08-01T00:00:00+00:00", "cache": "stale"}
        self.assertEqual(research.company_source({"source_metadata": {"news": part}})["cache_status"], "network")
        self.assertEqual(research.company_source({"source_metadata": {"news": part, "insider": old}})["cache_status"], "stale")


class ValidationTests(unittest.TestCase):
    def test_low_reliability_rejects_action(self) -> None:
        headings = [
            "# Data Quality Assessment",
            "# Executive Summary",
            "# Market Regime",
            "# Institutional Positioning",
            "# Macro Drivers",
            "# Sector Rotation",
            "# High Conviction Opportunities",
            "# Risk Monitor",
            "# Action Items",
        ]
        report = "\n\n".join(headings) + "\n" + "No actionable edge.\n" + ("x" * 600)
        output = {
            "data_reliability_score": 49,
            "maximum_analytical_confidence": 49,
            "executive_decision": {"action": "No Trade", "highest_conviction": "None", "invalidation": "None"},
            "report_markdown": report,
            "actionable_theses": [],
        }
        packet = {"data_quality": {"overall_score": 49}, "prices": {}}
        self.assertEqual(validate_ai_output(output, packet, 65), [])

    def test_low_reliability_rejects_a_trade_in_the_decision(self) -> None:
        output = {"executive_decision": {"action": "Buy NVDA now"}, "report_markdown": "No actionable edge."}
        packet = {"data_quality": {"overall_score": 49}, "prices": {}}
        self.assertTrue(any("decision" in error.lower() for error in validate_ai_output(output, packet, 65)))
        self.assertFalse(any("decision" in error.lower() for error in validate_ai_output(output, {**packet, "data_quality": {"overall_score": 80}}, 65)))

    def test_html_render_keeps_out_scripts_and_foreign_link_types(self) -> None:
        result = render_html(
            "# Report\n\n<script>alert(1)</script><img src=x onerror=alert(2)>\n\n[open](javascript:alert(3)) [news](https://example.com)\n\n|A|B|\n|---|---:|\n|1|2|",
            {"data_reliability_score": 49, "action": "No Trade", "generated_at": "2026-08-02T00:00:00Z"},
        )
        for forbidden in ("<script", "onerror", "javascript:"):
            self.assertNotIn(forbidden, result)
        self.assertIn('href="https://example.com"', result)
        # Inline, because the rule ".report th {text-align:left}" of the page wins over an align attribute.
        for cell in ("th", "td"):
            self.assertRegex(result, rf'<{cell} style="text-align: ?right;?">')

    def test_html_render_keeps_no_other_style(self) -> None:
        result = render_html(
            '<table><tr><td style="text-align:right;background:url(https://example.com/x);position:fixed">1</td></tr></table>',
            {"data_reliability_score": 49, "action": "No Trade", "generated_at": "2026-08-02T00:00:00Z"},
        )
        self.assertNotIn("example.com/x", result)
        self.assertNotIn("position:fixed", result)

    def test_html_render(self) -> None:
        result = render_html(
            "# Data Quality Assessment\n\n|Metric|Rating|\n|---|---|\n|Price|Medium|",
            {"data_reliability_score": 49, "action": "No Trade", "generated_at": "2026-08-02T00:00:00Z"},
        )
        self.assertIn("<!doctype html>", result)
        self.assertIn("Data Quality Assessment", result)


if __name__ == "__main__":
    unittest.main()

