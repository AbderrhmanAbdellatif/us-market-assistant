from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from dashboard.settings import load_dashboard_settings
from trading_desk.config import PROJECT_ROOT, load_json, load_universe

from .parser import parse_research_query
from .store import ResearchStore


def _store(root: Path = PROJECT_ROOT) -> ResearchStore:
    return ResearchStore(root / "state" / "research" / "research.db")


def submit_question(question: str, conversation_id: str | None = None, root: Path = PROJECT_ROOT) -> tuple[str, str]:
    config = load_json(root / "config" / "research_assistant.json")
    intent = parse_research_query(
        question,
        load_universe(),
        load_dashboard_settings()["watchlists"],
        max_symbols=int(config["max_symbols_per_query"]),
    )
    return _store(root).create_job(intent.question, intent.as_dict(), conversation_id)


def load_conversations(root: Path = PROJECT_ROOT) -> list[dict[str, Any]]:
    return _store(root).list_conversations()


def load_messages(conversation_id: str, root: Path = PROJECT_ROOT) -> list[dict[str, Any]]:
    return _store(root).list_messages(conversation_id)


def load_pending(conversation_id: str | None = None, root: Path = PROJECT_ROOT) -> list[dict[str, Any]]:
    return _store(root).pending_jobs(conversation_id)


def load_research_statistics(root: Path = PROJECT_ROOT) -> dict[str, int]:
    return _store(root).statistics()


def load_latest_response(conversation_id: str, root: Path = PROJECT_ROOT) -> dict[str, Any] | None:
    return _store(root).latest_response(conversation_id)


def load_worker_status(root: Path = PROJECT_ROOT) -> dict[str, Any]:
    path = root / "state" / "research" / "status.json"
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {"status": "Not started", "updated_at_utc": "Data unavailable."}


def research_fingerprint(root: Path = PROJECT_ROOT) -> tuple[int, int]:
    values = []
    for path in (root / "state" / "research" / "research.db", root / "state" / "research" / "status.json"):
        try:
            values.append(path.stat().st_mtime_ns)
        except OSError:
            values.append(0)
    return tuple(values)  # type: ignore[return-value]
