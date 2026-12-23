from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from streamlit.testing.v1 import AppTest

from dashboard.analytics import (
    UNAVAILABLE,
    compare_reports,
    market_overview,
    merged_news,
    opportunity_rows,
    watchlist_rows,
)
from dashboard.repository import DashboardRepository
from dashboard.settings import add_ticker, load_dashboard_settings, remove_ticker, update_api_keys


def fixture_report() -> dict:
    return {
        "generated_at_utc": "2026-08-02T16:00:00+00:00",
        "market_data": {
            "prices": {
                "SPY": {
                    "price": 100.0,
                    "return_1d_pct": 1.0,
                    "return_5d_pct": 2.0,
                    "return_20d_pct": 3.0,
                    "distance_ma20_pct": 1.0,
                    "realized_volatility_20d_pct": 15.0,
                    "volume": 1000,
                    "volume_ratio_20d": 1.2,
                    "as_of_utc": "2026-08-02T16:00:00+00:00",
                    "source": "test",
                },
                "NVDA": {
                    "price": 200.0,
                    "return_1d_pct": -2.0,
                    "return_5d_pct": -4.0,
                    "return_20d_pct": -5.0,
                    "distance_ma20_pct": -2.0,
                    "realized_volatility_20d_pct": 55.0,
                    "volume": 2000,
                    "volume_ratio_20d": 2.1,
                    "as_of_utc": "2026-08-02T16:00:00+00:00",
                    "source": "test",
                },
            },
            "macro": {"series": {}},
            "company_intelligence": {
                "NVDA": {
                    "benzinga_news": [{"id": "1", "title": "Nvidia raises outlook"}],
                    "analyst_ratings": {"mean_rating": "Buy"},
                }
            },
            "news_intelligence": {
                "benzinga": [
                    {"title": "Nvidia raises outlook after results", "author": "Benzinga", "stocks": [{"name": "NVDA"}]}
                ],
                "newsapi": [
                    {"title": "Nvidia raises outlook after strong results", "publisher": "Wire"}
                ],
            },
            "data_quality": {"overall_score": 57, "maximum_analytical_confidence": 57},
            "collection_errors": [],
        },
        "ai": {
            "output": {
                "executive_decision": {"action": "No Trade", "highest_conviction": "None", "invalidation": "Score above 65"},
                "actionable_theses": [],
                "report_markdown": "# Market Regime\n\n**Interpretation:** Mixed and rotational.",
            }
        },
    }


class DashboardAnalyticsTests(unittest.TestCase):
    def test_market_overview_preserves_unavailable_assets(self) -> None:
        rows = market_overview(fixture_report())
        self.assertEqual(len(rows), 11)
        dia = next(row for row in rows if row["Asset"] == "DIA")
        self.assertEqual(dia["Price"], UNAVAILABLE)

    def test_watchlist_scores_are_deterministic(self) -> None:
        rows = watchlist_rows(fixture_report(), ["NVDA"])
        self.assertEqual(rows[0]["News Score"], 20)
        self.assertEqual(rows[0]["Analyst Score"], 75.0)
        self.assertEqual(rows[0]["Risk"], "High")
        self.assertEqual(rows[0]["AI Rating"], "Watch")

    def test_news_groups_similar_headlines(self) -> None:
        rows = merged_news(fixture_report())
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["Similar Stories"], 2)
        self.assertEqual(rows[0]["Impact"], UNAVAILABLE)

    def test_no_trade_is_preserved(self) -> None:
        groups = opportunity_rows(fixture_report())
        self.assertEqual(groups["Top Buy Ideas"], [])
        self.assertEqual(groups["No Trade"][0]["Decision"], "No Trade")

    def test_report_comparison_uses_verified_prices(self) -> None:
        left = fixture_report()
        right = json.loads(json.dumps(left))
        right["market_data"]["prices"]["SPY"]["price"] = 101.0
        comparison = compare_reports(left, right)
        spy = next(row for row in comparison["price_changes"] if row["Ticker"] == "SPY")
        self.assertEqual(spy["Change %"], 1.0)


class DashboardRepositoryTests(unittest.TestCase):
    def test_report_index_excludes_collection_files(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            reports = root / "reports" / "2026" / "08" / "02"
            reports.mkdir(parents=True)
            report = fixture_report()
            (reports / "report_1.json").write_text(json.dumps(report), encoding="utf-8")
            (reports / "report_2_collection.json").write_text(json.dumps(report), encoding="utf-8")
            repository = DashboardRepository(root)
            self.assertEqual(len(repository.report_paths()), 1)
            self.assertEqual(repository.report_index()[0]["reliability"], 57)


class DashboardSettingsTests(unittest.TestCase):
    def test_watchlist_add_remove_round_trip(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "dashboard.json"
            add_ticker("AI", " tsla ", path)
            self.assertIn("TSLA", load_dashboard_settings(path)["watchlists"]["AI"])
            remove_ticker("AI", "TSLA", path)
            self.assertNotIn("TSLA", load_dashboard_settings(path)["watchlists"]["AI"])

    def test_api_key_update_preserves_unsubmitted_values(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / ".env"
            path.write_text("POLYGON_API_KEY=old\nOPENAI_API_KEY=keep\n", encoding="utf-8")
            count = update_api_keys({"POLYGON_API_KEY": "new", "OPENAI_API_KEY": ""}, path)
            self.assertEqual(count, 1)
            self.assertEqual(path.read_text(encoding="utf-8"), "POLYGON_API_KEY=new\nOPENAI_API_KEY=keep\n")


@unittest.skipUnless(DashboardRepository().report_paths(), "needs a saved report: run the hourly pipeline once")
class DashboardRuntimeTests(unittest.TestCase):
    def test_streamlit_home_renders_without_exceptions(self) -> None:
        app_path = Path(__file__).resolve().parent.parent / "dashboard" / "app.py"
        app = AppTest.from_file(str(app_path), default_timeout=60).run()
        self.assertEqual(list(app.exception), [])
        self.assertEqual(
            [metric.label for metric in app.metric],
            ["Data Reliability", "Confidence Cap", "Current Decision", "Scheduler", "Collection Errors"],
        )

    def test_streamlit_alert_center_reads_live_engine_state(self) -> None:
        app_path = Path(__file__).resolve().parent.parent / "dashboard" / "app.py"
        app = AppTest.from_file(str(app_path), default_timeout=60).run()
        app.radio[0].set_value("Alerts").run()
        self.assertEqual(list(app.exception), [])
        labels = [metric.label for metric in app.metric]
        self.assertEqual(labels[:5], ["Engine", "Last Cycle", "Observed", "Created", "Suppressed"])


if __name__ == "__main__":
    unittest.main()
