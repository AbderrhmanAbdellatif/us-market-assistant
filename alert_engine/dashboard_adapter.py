from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from trading_desk.config import PROJECT_ROOT

from .store import AlertStore


def alert_fingerprint(root: Path = PROJECT_ROOT) -> tuple[int, int, int]:
    alert_dir = root / "state" / "alerts"
    paths = [alert_dir / "alerts.db", alert_dir / "alerts.db-wal", alert_dir / "status.json"]
    values = []
    for path in paths:
        try:
            values.append(path.stat().st_mtime_ns)
        except OSError:
            values.append(0)
    return tuple(values)  # type: ignore[return-value]


def load_alerts(root: Path = PROJECT_ROOT, limit: int = 3000) -> list[dict[str, Any]]:
    path = root / "state" / "alerts" / "alerts.db"
    if not path.exists():
        return []
    return AlertStore(path).list_alerts(limit=limit)


def load_engine_status(root: Path = PROJECT_ROOT) -> dict[str, Any]:
    path = root / "state" / "alerts" / "status.json"
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"status": "Not started", "last_cycle_completed_utc": "Data unavailable."}
    return payload if isinstance(payload, dict) else {}
