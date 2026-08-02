from __future__ import annotations

import logging
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from alert_engine.dashboard_adapter import alert_fingerprint, load_alerts
from alert_engine.delivery import CriticalEmailRouter
from alert_engine.detectors import detect_macro_events, detect_options_events, detect_price_events
from alert_engine.models import ObservedEvent
from alert_engine.scoring import score_event
from alert_engine.service import event_scope
from alert_engine.store import AlertStore


NOW = "2026-08-02T16:00:00+00:00"


def event(
    identifier: str = "event-1",
    *,
    category: str = "Breaking News",
    reliability: int = 90,
    confidence: int = 85,
    impact: int = 88,
) -> ObservedEvent:
    return ObservedEvent(
        category=category,
        event_type=category.lower().replace(" ", "_"),
        observed_at_utc=NOW,
        affected_assets=("NVDA",),
        reason="Verified test event",
        source="Primary test source",
        source_event_id=identifier,
        data_reliability=reliability,
        evidence_confidence=confidence,
        facts=("Fact one", "Fact two"),
        metrics={"verified": True},
        base_impact=impact,
        dedupe_token=identifier,
    )


class AlertScoringTests(unittest.TestCase):
    def test_confidence_is_capped_by_data_reliability(self) -> None:
        alert = score_event(event(reliability=58, confidence=91), {"NVDA"})
        self.assertEqual(alert.confidence, 58)
        self.assertEqual(alert.data_reliability, 58)
        self.assertNotEqual(alert.priority, "Critical")

    def test_watchlist_boost_does_not_bypass_critical_quality_gate(self) -> None:
        alert = score_event(event(reliability=70, confidence=70, impact=95), {"NVDA"})
        self.assertEqual(alert.priority, "High")
        self.assertTrue(alert.watchlist)

    def test_critical_requires_high_quality_independent_evidence(self) -> None:
        alert = score_event(event(reliability=92, confidence=88, impact=90), {"NVDA"})
        self.assertEqual(alert.priority, "Critical")

    def test_rotating_sec_and_insider_sources_are_baselined_per_ticker(self) -> None:
        sec = event(category="SEC Filing")
        sec = ObservedEvent(**{**sec.as_dict(), "source": "SEC EDGAR submissions"})
        insider = ObservedEvent(**{**sec.as_dict(), "source": "Finnhub / SEC insider transaction"})
        self.assertEqual(event_scope(sec), "SEC EDGAR submissions:v2|NVDA")
        self.assertEqual(event_scope(insider), "Finnhub / SEC insider transaction:v1|NVDA")


class AlertStoreTests(unittest.TestCase):
    def test_exact_duplicate_is_suppressed_and_recorded(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            store = AlertStore(Path(directory) / "alerts.db")
            observed = event()
            alert = score_event(observed, {"NVDA"})
            self.assertEqual(store.ingest(alert, observed).action, "created")
            self.assertEqual(store.ingest(alert, observed).action, "suppressed")
            rows = store.list_alerts()
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["suppressed_duplicates"], 1)

    def test_related_events_merge_inside_window(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            store = AlertStore(Path(directory) / "alerts.db")
            first, second = event("first"), event("second")
            store.ingest(score_event(first, {"NVDA"}), first)
            outcome = store.ingest(score_event(second, {"NVDA"}), second)
            self.assertEqual(outcome.action, "merged")
            self.assertEqual(store.list_alerts()[0]["occurrences"], 2)

    def test_events_far_apart_do_not_merge_when_processed_newest_first(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            store = AlertStore(Path(directory) / "alerts.db")
            newest = event("newest")
            older = ObservedEvent(**{**event("older").as_dict(), "observed_at_utc": "2026-07-31T16:00:00+00:00"})
            store.ingest(score_event(newest, {"NVDA"}), newest)
            outcome = store.ingest(score_event(older, {"NVDA"}), older)
            self.assertEqual(outcome.action, "created")
            self.assertEqual(len(store.list_alerts()), 2)

    def test_first_run_baseline_never_becomes_an_alert(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            store = AlertStore(Path(directory) / "alerts.db")
            observed = event()
            store.mark_baseline(observed)
            outcome = store.ingest(score_event(observed, {"NVDA"}), observed)
            self.assertEqual(outcome.action, "suppressed")
            self.assertEqual(store.list_alerts(), [])


class HistoricalStressTests(unittest.TestCase):
    def test_historical_market_shock_triggers_expected_categories(self) -> None:
        previous = {
            "symbol": "NVDA", "price": 99, "open": 99, "previous_close": 100,
            "relative_volume": 1.1, "realized_volatility_20d_pct": 40,
            "prior_52w_high": 104, "prior_52w_low": 60,
            "ma20": 100, "ma50": 101, "rsi14": 65, "macd": 0, "macd_signal": 0.5,
            "session_date": "2026-08-01", "quote_age_seconds": 0,
            "observed_at_utc": "2026-08-01T16:00:00+00:00", "source": "verified", "data_reliability": 85,
        }
        current = {
            "symbol": "NVDA", "price": 105, "open": 105, "previous_close": 100,
            "relative_volume": 2.5, "realized_volatility_20d_pct": 50,
            "prior_52w_high": 104, "prior_52w_low": 60,
            "ma20": 100, "ma50": 99, "rsi14": 75, "macd": 1, "macd_signal": 0.5,
            "session_date": "2026-08-02", "quote_age_seconds": 0,
            "observed_at_utc": NOW, "source": "verified", "data_reliability": 85,
        }
        categories = {item.category for item in detect_price_events(current, previous)}
        self.assertTrue(
            {"Large Price Gap", "Relative Volume", "High Volatility", "52 Week Breakout", "Trend Reversal",
             "Moving Average Crossover", "RSI Extreme", "MACD Crossover"}.issubset(categories)
        )

    def test_stale_quote_cannot_create_price_gap_urgency(self) -> None:
        previous = {
            "symbol": "AMD", "price": 100, "open": 100, "previous_close": 100,
            "observed_at_utc": "2026-08-01T16:00:00+00:00", "source": "verified", "data_reliability": 80,
        }
        current = {
            "symbol": "AMD", "price": 106, "open": 106, "previous_close": 100,
            "quote_age_seconds": 172800, "session_date": "2026-07-31",
            "observed_at_utc": NOW, "source": "verified", "data_reliability": 80,
        }
        categories = {item.category for item in detect_price_events(current, previous)}
        self.assertNotIn("Large Price Gap", categories)

    def test_first_daily_technical_snapshot_cannot_trigger_volume_alert(self) -> None:
        previous = {
            "symbol": "GOOGL", "price": 100, "relative_volume": None,
            "session_date": "2026-07-31", "observed_at_utc": "2026-08-02T15:00:00+00:00",
            "source": "quote", "data_reliability": 72,
        }
        current = {
            "symbol": "GOOGL", "price": 100, "relative_volume": 1.8,
            "session_date": "2026-07-31", "observed_at_utc": NOW,
            "source": "daily bars", "data_reliability": 76,
        }
        categories = {item.category for item in detect_price_events(current, previous)}
        self.assertNotIn("Unusual Volume", categories)

    def test_options_and_macro_changes_require_two_numeric_snapshots(self) -> None:
        option_previous = {
            "symbol": "SPY", "call_wall": 600, "put_wall": 580, "max_pain": 590,
            "gamma_flip": None, "total_options_volume": 1000, "total_open_interest": 5000,
            "source": "licensed chain", "data_reliability": 90,
        }
        option_current = {
            **option_previous, "call_wall": 605, "gamma_flip": 592,
            "total_options_volume": 2000, "total_open_interest": 9000, "observed_at_utc": NOW,
        }
        option_categories = {item.category for item in detect_options_events(option_current, option_previous)}
        self.assertIn("Call Wall Change", option_categories)
        self.assertIn("Options Volume Spike", option_categories)
        self.assertIn("Open Interest Spike", option_categories)
        self.assertNotIn("Gamma Flip Change", option_categories)

        macro_previous = {"vix": 19, "us10y": 4.1, "dxy": 99, "source": "verified", "data_reliability": 90}
        macro_current = {
            "vix": 31, "us10y": 4.23, "dxy": 102, "dxy_prior_20d_high": 101,
            "observed_at_utc": NOW, "source": "verified", "data_reliability": 90,
        }
        macro_categories = {item.category for item in detect_macro_events(macro_current, macro_previous)}
        self.assertEqual(macro_categories, {"VIX Regime Change", "Treasury Yield Change", "Dollar Index Breakout"})


class AlertEmailRoutingTests(unittest.TestCase):
    def test_only_critical_alerts_are_emailed(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            store = AlertStore(Path(directory) / "alerts.db")
            sender = Mock(return_value={"message_id": "id", "recipients": ["desk@example.com"], "responses": []})
            router = CriticalEmailRouter(
                {"enabled": True}, store, logging.getLogger("test"), sender=sender,
            )
            high_event = event("high", category="Unusual Volume", impact=75)
            high_alert = score_event(high_event, {"NVDA"})
            store.ingest(high_alert, high_event)
            router.route(store.get_alert(high_alert.id))
            sender.assert_not_called()

            critical_event = event("critical", impact=92)
            critical_alert = score_event(critical_event, {"NVDA"})
            store.ingest(critical_alert, critical_event)
            result = router.route(store.get_alert(critical_alert.id))
            self.assertEqual(result["status"], "Accepted")
            sender.assert_called_once()


class DashboardAlertAdapterTests(unittest.TestCase):
    def test_dashboard_reads_durable_alert_history(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            store = AlertStore(root / "state" / "alerts" / "alerts.db")
            observed = event()
            store.ingest(score_event(observed, {"NVDA"}), observed)
            self.assertEqual(load_alerts(root)[0]["affected_assets"], ["NVDA"])
            self.assertNotEqual(alert_fingerprint(root), (0, 0, 0))


if __name__ == "__main__":
    unittest.main()
