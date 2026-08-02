from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from trading_desk.config import PROJECT_ROOT


@dataclass(frozen=True)
class ReportSummary:
    path: str
    filename: str
    generated_at_utc: str
    decision: str
    reliability: int | None
    confidence: int | None
    thesis_count: int
    collection_error_count: int


def read_json(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as handle:
        value = json.load(handle)
    return value if isinstance(value, dict) else {}


def read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return ""


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for line in read_text(path).splitlines():
        try:
            value = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            rows.append(value)
    return rows


class DashboardRepository:
    def __init__(self, root: Path = PROJECT_ROOT) -> None:
        self.root = root
        self.reports_dir = root / "reports"

    def report_paths(self) -> list[Path]:
        return sorted(
            (
                path
                for path in self.reports_dir.rglob("report_*.json")
                if "_collection" not in path.stem
            ),
            key=lambda path: path.stat().st_mtime,
            reverse=True,
        )

    def fingerprint(self) -> tuple[int, int]:
        paths = self.report_paths()
        if not paths:
            return (0, 0)
        return (len(paths), max(path.stat().st_mtime_ns for path in paths))

    def latest_report(self) -> dict[str, Any]:
        paths = self.report_paths()
        return read_json(paths[0]) if paths else {}

    @staticmethod
    def _summary(path: Path) -> ReportSummary:
        try:
            report = read_json(path)
            market = report.get("market_data") or {}
            output = (report.get("ai") or {}).get("output") or {}
            decision = output.get("executive_decision") or {}
            quality = market.get("data_quality") or {}
            return ReportSummary(
                path=str(path),
                filename=path.name,
                generated_at_utc=str(report.get("generated_at_utc") or "Data unavailable."),
                decision=str(decision.get("action") or "Data unavailable."),
                reliability=quality.get("overall_score"),
                confidence=quality.get("maximum_analytical_confidence"),
                thesis_count=len(output.get("actionable_theses") or []),
                collection_error_count=len(market.get("collection_errors") or []),
            )
        except (OSError, json.JSONDecodeError, TypeError, ValueError):
            return ReportSummary(
                path=str(path),
                filename=path.name,
                generated_at_utc="Data unavailable.",
                decision="Unreadable report",
                reliability=None,
                confidence=None,
                thesis_count=0,
                collection_error_count=1,
            )

    def report_index(self) -> list[dict[str, Any]]:
        paths = self.report_paths()
        with ThreadPoolExecutor(max_workers=min(8, max(1, len(paths)))) as executor:
            return [asdict(row) for row in executor.map(self._summary, paths)]

    def report_bundle(self, path_text: str) -> dict[str, Any]:
        path = Path(path_text).resolve()
        reports_root = self.reports_dir.resolve()
        if reports_root not in path.parents or not path.name.endswith(".json"):
            raise ValueError("Report path is outside the report archive")
        return {
            "json": read_json(path),
            "json_text": read_text(path),
            "markdown": read_text(path.with_suffix(".md")),
            "html": read_text(path.with_suffix(".html")),
            "path": str(path),
        }

    def logs(self, limit: int = 5000) -> list[dict[str, Any]]:
        rows = read_jsonl(self.root / "logs" / "pipeline.log")
        return rows[-limit:]

    def theses(self) -> list[dict[str, Any]]:
        return read_jsonl(self.root / "decision_journal" / "theses.jsonl")

    def outcome_events(self) -> list[dict[str, Any]]:
        return read_jsonl(self.root / "decision_journal" / "outcome_events.jsonl")

    def performance_reviews(self) -> list[dict[str, Any]]:
        paths = sorted((self.reports_dir / "performance").rglob("performance_review_*.json"))
        reviews = []
        for path in paths:
            try:
                reviews.append({**read_json(path), "path": str(path)})
            except (OSError, json.JSONDecodeError):
                continue
        return reviews

