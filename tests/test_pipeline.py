from __future__ import annotations

import unittest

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

    def test_html_render(self) -> None:
        result = render_html(
            "# Data Quality Assessment\n\n|Metric|Rating|\n|---|---|\n|Price|Medium|",
            {"data_reliability_score": 49, "action": "No Trade", "generated_at": "2026-08-02T00:00:00Z"},
        )
        self.assertIn("<!doctype html>", result)
        self.assertIn("Data Quality Assessment", result)


if __name__ == "__main__":
    unittest.main()

