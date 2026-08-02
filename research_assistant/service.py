from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import logging
import msvcrt
import os
import sys
import time
import uuid
from contextlib import contextmanager
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, Iterator

from trading_desk.config import PROJECT_ROOT, load_json, load_secrets, load_settings
from trading_desk.pipeline import JsonFormatter

from .collector import LiveResearchCollector
from .model import call_research_model, format_research_markdown
from .store import ResearchStore, utc_now


def configure_logging(root: Path = PROJECT_ROOT) -> logging.Logger:
    (root / "logs").mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("usa_market_research_assistant")
    logger.setLevel(logging.INFO)
    logger.handlers.clear()
    formatter = JsonFormatter()
    file_handler = RotatingFileHandler(root / "logs" / "research_assistant.log", maxBytes=10_000_000, backupCount=10, encoding="utf-8")
    file_handler.setFormatter(formatter)
    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setFormatter(formatter)
    logger.addHandler(file_handler)
    logger.addHandler(console_handler)
    return logger


@contextmanager
def single_instance_lock(root: Path = PROJECT_ROOT) -> Iterator[None]:
    path = root / "state" / "research" / "worker.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open("a+")
    try:
        handle.seek(0)
        if not handle.read(1):
            handle.seek(0)
            handle.write("0")
            handle.flush()
        handle.seek(0)
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            raise RuntimeError("Another research assistant worker is already running") from exc
        yield
    finally:
        try:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
        handle.close()


def _atomic_json(path: Path, payload: dict[str, Any], attempts: int = 6) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.parent / f".{path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp"
    temporary.write_text(json.dumps(payload, ensure_ascii=True, indent=2, default=str), encoding="utf-8")
    try:
        for attempt in range(attempts):
            try:
                os.replace(temporary, path)
                return
            except PermissionError:
                if attempt + 1 >= attempts:
                    raise
                time.sleep(0.05 * (2 ** attempt))
    finally:
        temporary.unlink(missing_ok=True)


VOLATILE_KEYS = {
    "collected_at_utc", "fetched_at_utc", "age_seconds", "source_id", "sources", "collection_errors",
    "cache_status", "as_of_epoch", "changes_since_previous",
}


def meaningful_packet_hash(packet: dict[str, Any]) -> str:
    def clean(value: Any) -> Any:
        if isinstance(value, dict):
            return {
                key: clean(item) for key, item in sorted(value.items())
                if key not in VOLATILE_KEYS and "source_id" not in key
            }
        if isinstance(value, list):
            return [clean(item) for item in value]
        return value

    material = json.dumps(clean(packet), ensure_ascii=True, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


class ResearchAssistantWorker:
    def __init__(self, root: Path = PROJECT_ROOT, logger: Any | None = None) -> None:
        self.root = root
        self.logger = logger or configure_logging(root)
        self.config = load_json(root / "config" / "research_assistant.json")
        self.config["prompt_path"] = root / "prompts" / "research_assistant.md"
        self.settings = load_settings()
        self.secrets = load_secrets()
        self.store = ResearchStore(root / "state" / "research" / "research.db")
        self.status_path = root / "state" / "research" / "status.json"
        self.completed = 0
        self.failed = 0
        self.unchanged = 0

    def _status(self, status: str, **extra: Any) -> dict[str, Any]:
        payload = {
            "status": status,
            "pid": os.getpid(),
            "updated_at_utc": utc_now(),
            "completed_jobs": self.completed,
            "failed_jobs": self.failed,
            "unchanged_refreshes": self.unchanged,
            "pending_jobs": len(self.store.pending_jobs()),
            **extra,
        }
        try:
            _atomic_json(self.status_path, payload)
        except OSError as exc:
            # A transient Windows reader lock must not terminate the market worker.
            self.logger.warning(
                "research_status_write_failed",
                extra={"event_data": {"path": str(self.status_path), "error": f"{type(exc).__name__}: {exc}"}},
            )
        self.store.set_metadata("worker_status", status)
        return payload

    async def process_job(self, job: dict[str, Any]) -> dict[str, Any]:
        self._status("Researching", current_job_id=job["id"], current_question=job["question"])
        self.logger.info(
            "research_job_started",
            extra={"event_data": {"job_id": job["id"], "symbols": job["intent"].get("symbols"), "background": bool(job.get("is_background"))}},
        )
        previous = self.store.latest_response(job["conversation_id"])
        collector = LiveResearchCollector(self.root, self.logger)
        packet = await collector.collect(
            job["intent"],
            previous_packet=(previous or {}).get("packet"),
            background=bool(job.get("is_background")),
        )
        packet_hash = meaningful_packet_hash(packet)
        if job.get("is_background") and previous and previous.get("packet_hash") == packet_hash:
            self.store.complete_unchanged(job["id"])
            self.unchanged += 1
            self.logger.info("research_refresh_unchanged", extra={"event_data": {"job_id": job["id"]}})
            return self._status("Healthy", last_job_id=job["id"], last_result="No material change")
        output, model_metadata = await asyncio.to_thread(
            call_research_model, packet, self.config, self.settings, self.secrets, self.logger
        )
        output["model_metadata"] = model_metadata
        markdown = format_research_markdown(output, packet)
        response_id = self.store.complete_job(
            job,
            packet_hash=packet_hash,
            packet=packet,
            output=output,
            markdown=markdown,
            sources=packet["sources"],
        )
        self.completed += 1
        self.logger.info(
            "research_job_completed",
            extra={
                "event_data": {
                    "job_id": job["id"], "response_id": response_id,
                    "reliability": output["data_reliability_score"], "confidence": output["analytical_confidence"],
                    "action": output["suggested_action"], "model": model_metadata.get("returned_model"),
                }
            },
        )
        return self._status("Healthy", last_job_id=job["id"], last_response_id=response_id, last_result=output["suggested_action"])

    async def run_cycle(self) -> dict[str, Any]:
        self.store.enqueue_due_refreshes(
            refresh_seconds=int(self.config["background_refresh_seconds"]),
            active_minutes=int(self.config["active_conversation_minutes"]),
        )
        job = self.store.claim_job()
        if not job:
            return self._status("Healthy", last_result="Idle")
        try:
            return await self.process_job(job)
        except Exception as exc:  # noqa: BLE001
            error = f"{type(exc).__name__}: {exc}"[:2000]
            self.logger.exception("research_job_failed", extra={"event_data": {"job_id": job["id"]}})
            if int(job.get("attempts") or 1) < 3:
                self.store.retry_job(job["id"], error)
                return self._status("Degraded", last_job_id=job["id"], last_result="Retry queued", last_error=error)
            self.store.fail_job(job["id"], error)
            self.failed += 1
            return self._status("Degraded", last_job_id=job["id"], last_result="Failed", last_error=error)

    async def run_forever(self) -> None:
        interval = max(1, int(self.config.get("poll_interval_seconds", 1)))
        self._status("Healthy", last_result="Started")
        self.logger.info("research_worker_started", extra={"event_data": {"poll_interval_seconds": interval}})
        while True:
            await self.run_cycle()
            await asyncio.sleep(interval)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="USA Market live research assistant worker")
    parser.add_argument("--once", action="store_true", help="Process at most one queued job")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    logger = configure_logging()
    try:
        with single_instance_lock():
            worker = ResearchAssistantWorker(logger=logger)
            if args.once:
                asyncio.run(worker.run_cycle())
            else:
                asyncio.run(worker.run_forever())
    except KeyboardInterrupt:
        logger.info("research_worker_stopped")
        return 0
    except Exception:
        logger.exception("research_worker_fatal")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
