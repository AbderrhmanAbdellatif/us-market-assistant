from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .models import Alert, ObservedEvent, utc_now


@dataclass(frozen=True)
class IngestResult:
    action: str
    alert: dict[str, Any] | None


class AlertStore:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=15)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA synchronous=NORMAL")
        connection.execute("PRAGMA busy_timeout=15000")
        return connection

    @contextmanager
    def _connection(self) -> Any:
        connection = self._connect()
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def _initialize(self) -> None:
        with self._connection() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS alerts (
                    id TEXT PRIMARY KEY,
                    first_seen_utc TEXT NOT NULL,
                    last_seen_utc TEXT NOT NULL,
                    category TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    priority TEXT NOT NULL,
                    impact_score INTEGER NOT NULL,
                    confidence INTEGER NOT NULL,
                    data_reliability INTEGER NOT NULL,
                    affected_assets_json TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    suggested_action TEXT NOT NULL,
                    source TEXT NOT NULL,
                    source_event_ids_json TEXT NOT NULL,
                    facts_json TEXT NOT NULL,
                    contradicting_evidence_json TEXT NOT NULL,
                    metrics_json TEXT NOT NULL,
                    watchlist INTEGER NOT NULL,
                    merge_key TEXT NOT NULL,
                    occurrences INTEGER NOT NULL DEFAULT 1,
                    suppressed_duplicates INTEGER NOT NULL DEFAULT 0,
                    outcome TEXT NOT NULL DEFAULT 'Pending',
                    email_status TEXT NOT NULL DEFAULT 'Not eligible'
                );
                CREATE INDEX IF NOT EXISTS idx_alerts_last_seen ON alerts(last_seen_utc DESC);
                CREATE INDEX IF NOT EXISTS idx_alerts_priority ON alerts(priority);
                CREATE INDEX IF NOT EXISTS idx_alerts_category ON alerts(category);
                CREATE INDEX IF NOT EXISTS idx_alerts_merge ON alerts(merge_key, last_seen_utc DESC);
                CREATE TABLE IF NOT EXISTS event_keys (
                    exact_key TEXT PRIMARY KEY,
                    alert_id TEXT,
                    first_seen_utc TEXT NOT NULL,
                    last_seen_utc TEXT NOT NULL,
                    source_event_id TEXT NOT NULL,
                    baseline_only INTEGER NOT NULL DEFAULT 0,
                    FOREIGN KEY(alert_id) REFERENCES alerts(id)
                );
                CREATE TABLE IF NOT EXISTS alert_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    alert_id TEXT NOT NULL,
                    observed_at_utc TEXT NOT NULL,
                    exact_key TEXT NOT NULL,
                    event_json TEXT NOT NULL,
                    disposition TEXT NOT NULL,
                    FOREIGN KEY(alert_id) REFERENCES alerts(id)
                );
                CREATE TABLE IF NOT EXISTS snapshots (
                    snapshot_key TEXT PRIMARY KEY,
                    observed_at_utc TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS deliveries (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    alert_id TEXT NOT NULL,
                    attempted_at_utc TEXT NOT NULL,
                    channel TEXT NOT NULL,
                    status TEXT NOT NULL,
                    detail_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS metadata (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                """
            )

    @staticmethod
    def _dump(value: Any) -> str:
        return json.dumps(value, ensure_ascii=True, sort_keys=True, default=str, separators=(",", ":"))

    @staticmethod
    def _alert_values(alert: Alert) -> tuple[Any, ...]:
        return (
            alert.id,
            alert.first_seen_utc,
            alert.last_seen_utc,
            alert.category,
            alert.event_type,
            alert.priority,
            alert.impact_score,
            alert.confidence,
            alert.data_reliability,
            AlertStore._dump(alert.affected_assets),
            alert.reason,
            alert.suggested_action,
            alert.source,
            AlertStore._dump(alert.source_event_ids),
            AlertStore._dump(alert.facts),
            AlertStore._dump(alert.contradicting_evidence),
            AlertStore._dump(alert.metrics),
            int(alert.watchlist),
            alert.merge_key,
            alert.occurrences,
            alert.outcome,
            alert.email_status,
        )

    def mark_baseline(self, event: ObservedEvent) -> None:
        with self._connection() as connection:
            connection.execute(
                """INSERT INTO event_keys(exact_key, alert_id, first_seen_utc, last_seen_utc, source_event_id, baseline_only)
                   VALUES (?, NULL, ?, ?, ?, 1)
                   ON CONFLICT(exact_key) DO UPDATE SET last_seen_utc=excluded.last_seen_utc""",
                (event.exact_key, event.observed_at_utc, event.observed_at_utc, event.source_event_id),
            )

    def ingest(self, alert: Alert, event: ObservedEvent, *, merge_window_seconds: int = 600) -> IngestResult:
        try:
            event_time = datetime.fromisoformat(alert.last_seen_utc.replace("Z", "+00:00"))
        except ValueError:
            event_time = datetime.now(timezone.utc)
        cutoff = (event_time - timedelta(seconds=merge_window_seconds)).isoformat()
        upper = (event_time + timedelta(seconds=merge_window_seconds)).isoformat()
        with self._connection() as connection:
            exact = connection.execute(
                "SELECT alert_id FROM event_keys WHERE exact_key=?", (alert.exact_key,)
            ).fetchone()
            if exact is not None:
                if exact["alert_id"]:
                    connection.execute(
                        """UPDATE alerts SET last_seen_utc=?, suppressed_duplicates=suppressed_duplicates+1
                           WHERE id=?""",
                        (alert.last_seen_utc, exact["alert_id"]),
                    )
                connection.execute(
                    "UPDATE event_keys SET last_seen_utc=? WHERE exact_key=?",
                    (alert.last_seen_utc, alert.exact_key),
                )
                return IngestResult("suppressed", None)

            merge = connection.execute(
                """SELECT * FROM alerts WHERE merge_key=? AND last_seen_utc>=? AND last_seen_utc<=?
                   ORDER BY last_seen_utc DESC LIMIT 1""",
                (alert.merge_key, cutoff, upper),
            ).fetchone()
            if merge is not None:
                sources = list(json.loads(merge["source_event_ids_json"]))
                if event.source_event_id not in sources:
                    sources.append(event.source_event_id)
                facts = list(dict.fromkeys([*json.loads(merge["facts_json"]), *event.facts]))
                connection.execute(
                    """UPDATE alerts SET last_seen_utc=MAX(last_seen_utc, ?), first_seen_utc=MIN(first_seen_utc, ?),
                       occurrences=occurrences+1,
                       impact_score=MAX(impact_score, ?), confidence=MAX(confidence, ?),
                       data_reliability=MAX(data_reliability, ?), source_event_ids_json=?, facts_json=?
                       WHERE id=?""",
                    (
                        alert.last_seen_utc,
                        alert.first_seen_utc,
                        alert.impact_score,
                        alert.confidence,
                        alert.data_reliability,
                        self._dump(sources),
                        self._dump(facts),
                        merge["id"],
                    ),
                )
                connection.execute(
                    "INSERT INTO event_keys VALUES (?, ?, ?, ?, ?, 0)",
                    (alert.exact_key, merge["id"], alert.first_seen_utc, alert.last_seen_utc, event.source_event_id),
                )
                connection.execute(
                    "INSERT INTO alert_events(alert_id, observed_at_utc, exact_key, event_json, disposition) VALUES (?, ?, ?, ?, 'merged')",
                    (merge["id"], event.observed_at_utc, event.exact_key, self._dump(event.as_dict())),
                )
                return IngestResult("merged", self.get_alert(merge["id"], connection=connection))

            connection.execute(
                """INSERT INTO alerts(
                    id,first_seen_utc,last_seen_utc,category,event_type,priority,impact_score,confidence,
                    data_reliability,affected_assets_json,reason,suggested_action,source,source_event_ids_json,
                    facts_json,contradicting_evidence_json,metrics_json,watchlist,merge_key,occurrences,outcome,email_status
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                self._alert_values(alert),
            )
            connection.execute(
                "INSERT INTO event_keys VALUES (?, ?, ?, ?, ?, 0)",
                (alert.exact_key, alert.id, alert.first_seen_utc, alert.last_seen_utc, event.source_event_id),
            )
            connection.execute(
                "INSERT INTO alert_events(alert_id, observed_at_utc, exact_key, event_json, disposition) VALUES (?, ?, ?, ?, 'created')",
                (alert.id, event.observed_at_utc, event.exact_key, self._dump(event.as_dict())),
            )
            return IngestResult("created", self.get_alert(alert.id, connection=connection))

    def save_snapshot(self, key: str, payload: dict[str, Any], observed_at_utc: str | None = None) -> None:
        with self._connection() as connection:
            connection.execute(
                """INSERT INTO snapshots(snapshot_key, observed_at_utc, payload_json) VALUES (?, ?, ?)
                   ON CONFLICT(snapshot_key) DO UPDATE SET observed_at_utc=excluded.observed_at_utc,
                   payload_json=excluded.payload_json""",
                (key, observed_at_utc or utc_now(), self._dump(payload)),
            )

    def load_snapshot(self, key: str) -> dict[str, Any] | None:
        with self._connection() as connection:
            row = connection.execute("SELECT payload_json FROM snapshots WHERE snapshot_key=?", (key,)).fetchone()
        return json.loads(row["payload_json"]) if row else None

    def set_metadata(self, key: str, value: str) -> None:
        with self._connection() as connection:
            connection.execute(
                "INSERT INTO metadata(key,value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, value),
            )

    def get_metadata(self, key: str) -> str | None:
        with self._connection() as connection:
            row = connection.execute("SELECT value FROM metadata WHERE key=?", (key,)).fetchone()
        return str(row["value"]) if row else None

    def record_delivery(self, alert_id: str, channel: str, status: str, detail: dict[str, Any]) -> None:
        with self._connection() as connection:
            connection.execute(
                "INSERT INTO deliveries(alert_id,attempted_at_utc,channel,status,detail_json) VALUES (?,?,?,?,?)",
                (alert_id, utc_now(), channel, status, self._dump(detail)),
            )
            if channel == "email":
                connection.execute("UPDATE alerts SET email_status=? WHERE id=?", (status, alert_id))

    @staticmethod
    def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
        result = dict(row)
        for column in (
            "affected_assets_json",
            "source_event_ids_json",
            "facts_json",
            "contradicting_evidence_json",
            "metrics_json",
        ):
            result[column.removesuffix("_json")] = json.loads(result.pop(column))
        result["watchlist"] = bool(result["watchlist"])
        return result

    def get_alert(self, alert_id: str, *, connection: sqlite3.Connection | None = None) -> dict[str, Any] | None:
        if connection is not None:
            row = connection.execute("SELECT * FROM alerts WHERE id=?", (alert_id,)).fetchone()
            return self._row_to_dict(row) if row else None
        with self._connection() as opened:
            row = opened.execute("SELECT * FROM alerts WHERE id=?", (alert_id,)).fetchone()
        return self._row_to_dict(row) if row else None

    def list_alerts(
        self,
        *,
        ticker: str | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
        priority: str | None = None,
        category: str | None = None,
        outcome: str | None = None,
        limit: int = 1000,
    ) -> list[dict[str, Any]]:
        where: list[str] = []
        params: list[Any] = []
        if date_from:
            where.append("last_seen_utc>=?")
            params.append(date_from)
        if date_to:
            where.append("last_seen_utc<=?")
            params.append(date_to)
        if priority and priority != "All":
            where.append("priority=?")
            params.append(priority)
        if category and category != "All":
            where.append("category=?")
            params.append(category)
        if outcome and outcome != "All":
            where.append("outcome=?")
            params.append(outcome)
        clause = " WHERE " + " AND ".join(where) if where else ""
        params.append(max(1, min(limit, 10000)))
        with self._connection() as connection:
            rows = connection.execute(
                f"SELECT * FROM alerts{clause} ORDER BY last_seen_utc DESC LIMIT ?", params
            ).fetchall()
        result = [self._row_to_dict(row) for row in rows]
        if ticker:
            normalized = ticker.upper()
            result = [row for row in result if normalized in row["affected_assets"]]
        return result

    def update_outcome(self, alert_id: str, outcome: str) -> None:
        with self._connection() as connection:
            connection.execute("UPDATE alerts SET outcome=? WHERE id=?", (outcome, alert_id))
