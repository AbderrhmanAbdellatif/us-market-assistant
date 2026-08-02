from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class ResearchStore:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA busy_timeout=30000")
        connection.execute("PRAGMA foreign_keys=ON")
        return connection

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        connection = self._connect()
        try:
            yield connection
        finally:
            connection.close()

    def _initialize(self) -> None:
        with self._connection() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS conversations (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    symbols_json TEXT NOT NULL,
                    created_at_utc TEXT NOT NULL,
                    last_active_utc TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS messages (
                    id TEXT PRIMARY KEY,
                    conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
                    role TEXT NOT NULL CHECK(role IN ('user','assistant','system')),
                    created_at_utc TEXT NOT NULL,
                    content TEXT NOT NULL,
                    status TEXT NOT NULL,
                    metadata_json TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_messages_conversation ON messages(conversation_id, created_at_utc);
                CREATE TABLE IF NOT EXISTS jobs (
                    id TEXT PRIMARY KEY,
                    conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
                    question TEXT NOT NULL,
                    intent_json TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('queued','running','completed','failed')),
                    created_at_utc TEXT NOT NULL,
                    started_at_utc TEXT,
                    completed_at_utc TEXT,
                    error TEXT,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    is_background INTEGER NOT NULL DEFAULT 0,
                    base_response_id TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status, created_at_utc);
                CREATE TABLE IF NOT EXISTS responses (
                    id TEXT PRIMARY KEY,
                    job_id TEXT NOT NULL UNIQUE REFERENCES jobs(id) ON DELETE CASCADE,
                    conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
                    generated_at_utc TEXT NOT NULL,
                    packet_hash TEXT NOT NULL,
                    reliability INTEGER NOT NULL,
                    confidence INTEGER NOT NULL,
                    action TEXT NOT NULL,
                    markdown TEXT NOT NULL,
                    output_json TEXT NOT NULL,
                    packet_json TEXT NOT NULL,
                    sources_json TEXT NOT NULL,
                    is_background INTEGER NOT NULL DEFAULT 0
                );
                CREATE INDEX IF NOT EXISTS idx_responses_conversation ON responses(conversation_id, generated_at_utc);
                CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                """
            )

    @staticmethod
    def _load(value: str | None, default: Any) -> Any:
        try:
            return json.loads(value) if value else default
        except json.JSONDecodeError:
            return default

    def create_job(self, question: str, intent: dict[str, Any], conversation_id: str | None = None) -> tuple[str, str]:
        now = utc_now()
        conversation_id = conversation_id or uuid.uuid4().hex
        job_id = uuid.uuid4().hex
        message_id = uuid.uuid4().hex
        symbols = list(intent.get("symbols") or [])
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            existing = connection.execute("SELECT id FROM conversations WHERE id=?", (conversation_id,)).fetchone()
            if existing is None:
                title = question[:72] + ("..." if len(question) > 72 else "")
                connection.execute(
                    "INSERT INTO conversations VALUES(?,?,?,?,?)",
                    (conversation_id, title, json.dumps(symbols), now, now),
                )
            else:
                connection.execute(
                    "UPDATE conversations SET symbols_json=?, last_active_utc=? WHERE id=?",
                    (json.dumps(symbols), now, conversation_id),
                )
            connection.execute(
                "INSERT INTO messages VALUES(?,?,?,?,?,?,?)",
                (message_id, conversation_id, "user", now, question, "complete", json.dumps({"job_id": job_id})),
            )
            connection.execute(
                "INSERT INTO jobs(id,conversation_id,question,intent_json,status,created_at_utc,is_background) VALUES(?,?,?,?,?,?,0)",
                (job_id, conversation_id, question, json.dumps(intent), "queued", now),
            )
            connection.commit()
        return conversation_id, job_id

    def claim_job(self) -> dict[str, Any] | None:
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT * FROM jobs WHERE status='queued' ORDER BY is_background ASC, created_at_utc ASC LIMIT 1"
            ).fetchone()
            if row is None:
                connection.commit()
                return None
            now = utc_now()
            updated = connection.execute(
                "UPDATE jobs SET status='running', started_at_utc=?, attempts=attempts+1 WHERE id=? AND status='queued'",
                (now, row["id"]),
            ).rowcount
            connection.commit()
        if not updated:
            return None
        result = dict(row)
        result["attempts"] = int(result.get("attempts") or 0) + 1
        result["intent"] = self._load(result.pop("intent_json"), {})
        return result

    def complete_job(
        self,
        job: dict[str, Any],
        *,
        packet_hash: str,
        packet: dict[str, Any],
        output: dict[str, Any],
        markdown: str,
        sources: list[dict[str, Any]],
    ) -> str:
        now = utc_now()
        response_id = uuid.uuid4().hex
        is_background = int(bool(job.get("is_background")))
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                """INSERT INTO responses VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    response_id, job["id"], job["conversation_id"], now, packet_hash,
                    int(output["data_reliability_score"]), int(output["analytical_confidence"]),
                    output["suggested_action"], markdown, json.dumps(output, ensure_ascii=True),
                    json.dumps(packet, ensure_ascii=True, default=str), json.dumps(sources, ensure_ascii=True),
                    is_background,
                ),
            )
            prefix = "**Research update**\n\n" if is_background else ""
            connection.execute(
                "INSERT INTO messages VALUES(?,?,?,?,?,?,?)",
                (
                    uuid.uuid4().hex, job["conversation_id"], "assistant", now, prefix + markdown,
                    "complete", json.dumps({"job_id": job["id"], "response_id": response_id, "background": bool(is_background)}),
                ),
            )
            connection.execute("UPDATE jobs SET status='completed', completed_at_utc=?, error=NULL WHERE id=?", (now, job["id"]))
            if not is_background:
                connection.execute("UPDATE conversations SET last_active_utc=? WHERE id=?", (now, job["conversation_id"]))
            connection.commit()
        return response_id

    def complete_unchanged(self, job_id: str) -> None:
        with self._connection() as connection:
            connection.execute(
                "UPDATE jobs SET status='completed', completed_at_utc=?, error='No material packet change; model call suppressed.' WHERE id=?",
                (utc_now(), job_id),
            )

    def retry_job(self, job_id: str, error: str) -> None:
        with self._connection() as connection:
            connection.execute(
                "UPDATE jobs SET status='queued', started_at_utc=NULL, error=? WHERE id=?",
                (error[:2000], job_id),
            )

    def fail_job(self, job_id: str, error: str) -> None:
        now = utc_now()
        with self._connection() as connection:
            row = connection.execute("SELECT conversation_id,is_background FROM jobs WHERE id=?", (job_id,)).fetchone()
            connection.execute(
                "UPDATE jobs SET status='failed', completed_at_utc=?, error=? WHERE id=?",
                (now, error[:2000], job_id),
            )
            if row is not None and not row["is_background"]:
                connection.execute(
                    "INSERT INTO messages VALUES(?,?,?,?,?,?,?)",
                    (uuid.uuid4().hex, row["conversation_id"], "system", now, f"Research failed: {error[:500]}", "failed", json.dumps({"job_id": job_id})),
                )

    def latest_response(self, conversation_id: str) -> dict[str, Any] | None:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT * FROM responses WHERE conversation_id=? ORDER BY generated_at_utc DESC LIMIT 1",
                (conversation_id,),
            ).fetchone()
        if row is None:
            return None
        result = dict(row)
        for key, default in (("output_json", {}), ("packet_json", {}), ("sources_json", [])):
            result[key.removesuffix("_json")] = self._load(result.pop(key), default)
        return result

    def update_response_markdown(self, response_id: str, markdown: str) -> None:
        with self._connection() as connection:
            row = connection.execute("SELECT conversation_id FROM responses WHERE id=?", (response_id,)).fetchone()
            if row is None:
                raise ValueError("Unknown response")
            connection.execute("UPDATE responses SET markdown=? WHERE id=?", (markdown, response_id))
            messages = connection.execute(
                "SELECT id,metadata_json FROM messages WHERE conversation_id=? AND role='assistant'",
                (row["conversation_id"],),
            ).fetchall()
            for message in messages:
                metadata = self._load(message["metadata_json"], {})
                if metadata.get("response_id") == response_id:
                    prefix = "**Research update**\n\n" if metadata.get("background") else ""
                    connection.execute("UPDATE messages SET content=? WHERE id=?", (prefix + markdown, message["id"]))
                    break

    def enqueue_due_refreshes(self, *, refresh_seconds: int, active_minutes: int, limit: int = 2) -> int:
        now = datetime.now(timezone.utc)
        active_after = (now - timedelta(minutes=active_minutes)).isoformat()
        refresh_before = (now - timedelta(seconds=refresh_seconds)).isoformat()
        queued = 0
        with self._connection() as connection:
            rows = connection.execute(
                """
                SELECT c.id, j.question, j.intent_json, r.id AS response_id, r.generated_at_utc
                FROM conversations c
                JOIN jobs j ON j.id=(SELECT j2.id FROM jobs j2 WHERE j2.conversation_id=c.id AND j2.is_background=0 AND j2.status='completed' ORDER BY j2.completed_at_utc DESC LIMIT 1)
                JOIN responses r ON r.conversation_id=c.id
                WHERE c.last_active_utc>=?
                  AND r.generated_at_utc=(SELECT MAX(r2.generated_at_utc) FROM responses r2 WHERE r2.conversation_id=c.id)
                  AND r.generated_at_utc<=?
                  AND NOT EXISTS(SELECT 1 FROM jobs q WHERE q.conversation_id=c.id AND q.status IN ('queued','running'))
                ORDER BY r.generated_at_utc ASC LIMIT ?
                """,
                (active_after, refresh_before, limit),
            ).fetchall()
            for row in rows:
                connection.execute(
                    "INSERT INTO jobs(id,conversation_id,question,intent_json,status,created_at_utc,is_background,base_response_id) VALUES(?,?,?,?,?,?,1,?)",
                    (uuid.uuid4().hex, row["id"], row["question"], row["intent_json"], "queued", utc_now(), row["response_id"]),
                )
                queued += 1
        return queued

    def list_conversations(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT * FROM conversations ORDER BY last_active_utc DESC LIMIT ?", (limit,)
            ).fetchall()
        return [{**dict(row), "symbols": self._load(row["symbols_json"], [])} for row in rows]

    def list_messages(self, conversation_id: str) -> list[dict[str, Any]]:
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT * FROM messages WHERE conversation_id=? ORDER BY created_at_utc ASC", (conversation_id,)
            ).fetchall()
        return [{**dict(row), "metadata": self._load(row["metadata_json"], {})} for row in rows]

    def pending_jobs(self, conversation_id: str | None = None) -> list[dict[str, Any]]:
        query = "SELECT * FROM jobs WHERE status IN ('queued','running')"
        params: tuple[Any, ...] = ()
        if conversation_id:
            query += " AND conversation_id=?"
            params = (conversation_id,)
        query += " ORDER BY created_at_utc"
        with self._connection() as connection:
            return [dict(row) for row in connection.execute(query, params).fetchall()]

    def statistics(self) -> dict[str, int]:
        with self._connection() as connection:
            return {
                "conversations": int(connection.execute("SELECT COUNT(*) FROM conversations").fetchone()[0]),
                "responses": int(connection.execute("SELECT COUNT(*) FROM responses").fetchone()[0]),
                "failed_jobs": int(connection.execute("SELECT COUNT(*) FROM jobs WHERE status='failed'").fetchone()[0]),
            }

    def set_metadata(self, key: str, value: str) -> None:
        with self._connection() as connection:
            connection.execute(
                "INSERT INTO metadata(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, value),
            )

    def get_metadata(self, key: str) -> str | None:
        with self._connection() as connection:
            row = connection.execute("SELECT value FROM metadata WHERE key=?", (key,)).fetchone()
        return str(row["value"]) if row else None
