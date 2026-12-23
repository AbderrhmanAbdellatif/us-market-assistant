from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from streamlit.testing.v1 import AppTest

from dashboard.repository import DashboardRepository
from dashboard.settings import DEFAULT_WATCHLISTS
from research_assistant.model import (
    SECTION_NAMES,
    format_research_markdown,
    normalize_research_output,
    validate_research_output,
)
from research_assistant.news import aggregate_news
from research_assistant.parser import parse_research_query
from research_assistant.service import ResearchAssistantWorker, _atomic_json, meaningful_packet_hash
from research_assistant.store import ResearchStore


UNIVERSE = {
    "ai_semiconductors": ["NVDA", "AMD", "AVGO", "TSM", "SMH"],
    "software": ["PLTR", "MSFT", "IGV"],
    "options_symbols": ["NVDA", "AMD", "SPY"],
}


def model_output(reliability: int = 58) -> dict:
    return {
        "data_reliability_score": reliability,
        "analytical_confidence": reliability,
        "suggested_action": "No actionable edge.",
        "direct_answer": "No actionable edge. The evidence does not clear the desk threshold.",
        "probability_assessment": reliability,
        "edge_type": "No demonstrated edge",
        "supporting_evidence": [],
        "contradicting_evidence": [],
        "invalidation_conditions": [],
        "weakest_assumptions": [],
        "alternative_scenario": [],
        "red_team": {
            "strongest_argument_against": "Insufficient evidence.",
            "immediate_invalidation": "New primary-source evidence.",
            "weakest_assumption": "Data completeness.",
            "conclusion_changing_information": "Verified options positioning.",
            "priced_risks": "Data unavailable.",
            "ignored_risks": "Data unavailable.",
            "edge_assessment": "No demonstrated edge.",
            "investment_committee_sufficient": False,
        },
        "sections": {name: [] for name in SECTION_NAMES},
    }


class QueryParserTests(unittest.TestCase):
    def test_company_alias_and_change_intent(self) -> None:
        parsed = parse_research_query("What changed for Nvidia today?", UNIVERSE, DEFAULT_WATCHLISTS)
        self.assertEqual(parsed.kind, "change")
        self.assertEqual(parsed.symbols, ("NVDA",))

    def test_compare_requires_and_preserves_two_tickers(self) -> None:
        parsed = parse_research_query("Compare NVDA vs AVGO", UNIVERSE, DEFAULT_WATCHLISTS)
        self.assertEqual(parsed.kind, "compare")
        self.assertEqual(parsed.symbols, ("NVDA", "AVGO"))

    def test_options_scan_uses_bounded_universe(self) -> None:
        parsed = parse_research_query(
            "Find stocks with unusual options activity", UNIVERSE, DEFAULT_WATCHLISTS, max_symbols=2
        )
        self.assertTrue(parsed.broad_scan)
        self.assertEqual(parsed.symbols, ("NVDA", "AMD"))


class NewsAggregationTests(unittest.TestCase):
    def test_duplicate_stories_are_merged_without_erasing_sources(self) -> None:
        rows = aggregate_news(
            [
                {"title": "Nvidia raises guidance after earnings", "source": "Wire A", "published_at_utc": "2026-08-02T16:00:00Z", "affected_tickers": ["NVDA"]},
                {"title": "Nvidia raises guidance following earnings", "source": "Wire B", "published_at_utc": "2026-08-02T16:01:00Z", "affected_tickers": ["NVDA"]},
            ]
        )
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["similar_story_count"], 2)
        self.assertEqual(rows[0]["sources"], ["Wire A", "Wire B"])

    def test_rumor_is_explicitly_labeled(self) -> None:
        rows = aggregate_news([{"title": "Sources say Nvidia may be considering a deal", "source": "Wire"}])
        self.assertEqual(rows[0]["classification"], "Rumor")


class ResearchStoreTests(unittest.TestCase):
    def test_job_and_response_are_durable(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            store = ResearchStore(Path(directory) / "research.db")
            intent = {"kind": "analyze", "symbols": ["NVDA"], "question": "Analyze NVDA", "broad_scan": False}
            conversation_id, job_id = store.create_job("Analyze NVDA", intent)
            job = store.claim_job()
            self.assertEqual(job["id"], job_id)
            output = model_output()
            store.complete_job(
                job, packet_hash="hash", packet={"data_quality": {"overall_score": 58}},
                output=output, markdown="# Result", sources=[],
            )
            self.assertEqual(len(store.list_messages(conversation_id)), 2)
            self.assertEqual(store.latest_response(conversation_id)["action"], "No actionable edge.")
            self.assertEqual(store.statistics()["responses"], 1)

    def test_retry_preserves_attempt_count(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            store = ResearchStore(Path(directory) / "research.db")
            _, job_id = store.create_job(
                "Analyze NVDA", {"kind": "analyze", "symbols": ["NVDA"], "question": "Analyze NVDA"}
            )
            first = store.claim_job()
            self.assertEqual(first["attempts"], 1)
            store.retry_job(job_id, "temporary")
            second = store.claim_job()
            self.assertEqual(second["attempts"], 2)


class ModelGuardrailTests(unittest.TestCase):
    def test_unsupported_factual_statement_is_discarded(self) -> None:
        packet = {"data_quality": {"overall_score": 58}, "sources": []}
        output = model_output()
        output["sections"]["breaking_news"] = [
            {"type": "Verified Data", "text": "No breaking news exists.", "source_ids": []}
        ]
        normalized = normalize_research_output(output, packet)
        self.assertEqual(normalized["sections"]["breaking_news"], [])

    def test_confidence_cannot_exceed_reliability(self) -> None:
        packet = {"data_quality": {"overall_score": 58}, "sources": []}
        output = model_output()
        output["analytical_confidence"] = 59
        errors = validate_research_output(output, packet, 65)
        self.assertTrue(any("exceeds" in error for error in errors))

    def test_action_requires_independent_fresh_sources(self) -> None:
        packet = {
            "data_quality": {"overall_score": 80},
            "sources": [{"source_id": "S001", "provider": "One", "status": "success", "cache_status": "network"}],
        }
        output = model_output(80)
        output["suggested_action"] = "Buy"
        output["direct_answer"] = "Buy only if the invalidation holds."
        output["supporting_evidence"] = [
            {"type": "Verified Data", "text": "Evidence one", "source_ids": ["S001"]},
            {"type": "Verified Data", "text": "Evidence two", "source_ids": ["S001"]},
        ]
        output["contradicting_evidence"] = [{"type": "Analysis", "text": "Counterpoint", "source_ids": []}]
        output["invalidation_conditions"] = [{"type": "Analysis", "text": "Break of support", "source_ids": []}]
        output["red_team"]["investment_committee_sufficient"] = True
        errors = validate_research_output(output, packet, 65)
        self.assertTrue(any("independent" in error for error in errors))

    def test_formatter_preserves_required_order_and_quality_cap(self) -> None:
        packet = {
            "data_quality": {
                "categories": {"Price Data": "High Reliability", "Dark Pool": "Data Unavailable"},
                "overall_score": 58, "maximum_analytical_confidence": 58,
            }
        }
        markdown = format_research_markdown(model_output(), packet)
        self.assertTrue(markdown.startswith("# Data Quality Assessment"))
        self.assertLess(markdown.index("# Executive Summary"), markdown.index("# Suggested Action"))


class RefreshHashTests(unittest.TestCase):
    def test_fetch_timestamps_do_not_trigger_false_research_updates(self) -> None:
        first = {"price": 100, "fetched_at_utc": "one", "sources": [{"source_id": "S001"}]}
        second = {"price": 100, "fetched_at_utc": "two", "sources": [{"source_id": "S099"}]}
        self.assertEqual(meaningful_packet_hash(first), meaningful_packet_hash(second))


class WorkerReliabilityTests(unittest.TestCase):
    def test_status_file_retries_a_transient_windows_lock(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "status.json"
            real_replace = os.replace
            call_count = 0

            def flaky_replace(source: str | Path, target: str | Path) -> None:
                nonlocal call_count
                call_count += 1
                if call_count == 1:
                    raise PermissionError("temporary reader lock")
                real_replace(source, target)

            with patch("research_assistant.service.os.replace", side_effect=flaky_replace):
                _atomic_json(path, {"status": "Healthy"})

            self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["status"], "Healthy")
            self.assertEqual(call_count, 2)

    def test_status_file_failure_does_not_terminate_worker(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            worker = ResearchAssistantWorker.__new__(ResearchAssistantWorker)
            worker.status_path = Path(directory) / "status.json"
            worker.completed = 0
            worker.failed = 0
            worker.unchanged = 0
            worker.logger = MagicMock()
            worker.store = MagicMock()
            worker.store.pending_jobs.return_value = []

            with patch("research_assistant.service._atomic_json", side_effect=PermissionError("locked")):
                payload = worker._status("Healthy", last_result="Idle")

            self.assertEqual(payload["status"], "Healthy")
            worker.logger.warning.assert_called_once()
            worker.store.set_metadata.assert_called_once_with("worker_status", "Healthy")


@unittest.skipUnless(DashboardRepository().report_paths(), "needs a saved report: run the hourly pipeline once")
class ResearchDashboardTests(unittest.TestCase):
    def test_research_page_renders_without_exceptions(self) -> None:
        app_path = Path(__file__).resolve().parent.parent / "dashboard" / "app.py"
        app = AppTest.from_file(str(app_path), default_timeout=60).run()
        app.radio[0].set_value("Research Assistant").run()
        self.assertEqual(list(app.exception), [])
        labels = [metric.label for metric in app.metric]
        self.assertEqual(labels[:4], ["Research Engine", "Pending", "Responses", "Last Update"])


if __name__ == "__main__":
    unittest.main()
