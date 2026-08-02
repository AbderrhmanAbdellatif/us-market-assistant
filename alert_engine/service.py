from __future__ import annotations

import argparse
import asyncio
import json
import logging
import msvcrt
import sys
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, Iterator

from trading_desk.config import PROJECT_ROOT, load_json, load_settings
from trading_desk.pipeline import JsonFormatter

from .collector import AlertCollector, CollectionResult
from .delivery import CriticalEmailRouter
from .detectors import detect_macro_events, detect_options_events, detect_price_events
from .models import ObservedEvent, source_scope, stable_hash, utc_now
from .scoring import score_event
from .store import AlertStore


def event_scope(event: ObservedEvent) -> str:
    asset = event.affected_assets[0] if event.affected_assets else None
    return source_scope(event.source, asset)


def configure_logging(root: Path = PROJECT_ROOT) -> logging.Logger:
    (root / "logs").mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("usa_market_alert_engine")
    logger.setLevel(logging.INFO)
    logger.handlers.clear()
    formatter = JsonFormatter()
    file_handler = RotatingFileHandler(root / "logs" / "alert_engine.log", maxBytes=10_000_000, backupCount=10, encoding="utf-8")
    file_handler.setFormatter(formatter)
    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setFormatter(formatter)
    logger.addHandler(file_handler)
    logger.addHandler(console_handler)
    return logger


@contextmanager
def single_instance_lock(root: Path = PROJECT_ROOT) -> Iterator[None]:
    path = root / "state" / "alert_engine.lock"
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
            raise RuntimeError("Another alert engine instance is already running") from exc
        yield
    finally:
        try:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
        handle.close()


def _atomic_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=True, indent=2, default=str), encoding="utf-8")
    temporary.replace(path)


class AlertEngine:
    def __init__(self, root: Path = PROJECT_ROOT, logger: Any | None = None) -> None:
        self.root = root
        self.logger = logger or configure_logging(root)
        self.config = load_json(root / "config" / "alerts.json")
        self.store = AlertStore(root / "state" / "alerts" / "alerts.db")
        self.collector = AlertCollector(root, self.logger)
        smtp = load_settings()["smtp"]
        self.email_router = CriticalEmailRouter(
            smtp,
            self.store,
            self.logger,
            enabled=bool(self.config.get("critical_email_enabled", True)),
        )

    def _snapshot_events(self, collected: CollectionResult) -> list[ObservedEvent]:
        events: list[ObservedEvent] = []
        for symbol, current in collected.price_snapshots.items():
            key = f"price:{symbol}"
            previous = self.store.load_snapshot(key)
            events.extend(detect_price_events(current, previous))
            self.store.save_snapshot(key, current, str(current.get("observed_at_utc") or utc_now()))
        for symbol, current in collected.options_snapshots.items():
            key = f"options:{symbol}"
            previous = self.store.load_snapshot(key)
            events.extend(detect_options_events(current, previous))
            self.store.save_snapshot(key, current, str(current.get("observed_at_utc") or utc_now()))
        if collected.macro_snapshot:
            previous = self.store.load_snapshot("macro")
            events.extend(detect_macro_events(collected.macro_snapshot, previous))
            self.store.save_snapshot("macro", collected.macro_snapshot, str(collected.macro_snapshot.get("observed_at_utc") or utc_now()))
        return events

    async def run_once(self) -> dict[str, Any]:
        started = time.perf_counter()
        started_at = utc_now()
        self.logger.info("alert_cycle_started", extra={"event_data": {"started_at_utc": started_at}})
        collected = await self.collector.collect()
        events = [*collected.events, *self._snapshot_events(collected)]
        source_baselines = {
            scope
            for scope in collected.successful_event_scopes
            if self.store.get_metadata(f"source_baseline:{stable_hash(scope)[:16]}") is None
        } if bool(self.config.get("baseline_existing_events_on_first_run", True)) else set()
        baseline = bool(source_baselines)
        counters = {"observed": len(events), "created": 0, "merged": 0, "suppressed": 0, "critical_emails": 0}
        for event in events:
            if event_scope(event) in source_baselines:
                self.store.mark_baseline(event)
                counters["suppressed"] += 1
                continue
            alert = score_event(event, self.collector.watchlist)
            outcome = self.store.ingest(
                alert, event, merge_window_seconds=int(self.config.get("merge_window_seconds", 600))
            )
            counters[outcome.action] += 1
            if outcome.action != "created" or outcome.alert is None:
                continue
            self.logger.info(
                "alert_created",
                extra={
                    "event_data": {
                        "alert_id": outcome.alert["id"], "priority": outcome.alert["priority"],
                        "category": outcome.alert["category"], "assets": outcome.alert["affected_assets"],
                        "impact_score": outcome.alert["impact_score"], "confidence": outcome.alert["confidence"],
                        "data_reliability": outcome.alert["data_reliability"],
                    }
                },
            )
            if outcome.alert["priority"] == "Critical":
                routed = await asyncio.to_thread(self.email_router.route, outcome.alert)
                if routed.get("status") == "Accepted":
                    counters["critical_emails"] += 1
        for scope in source_baselines:
            self.store.set_metadata(f"source_baseline:{stable_hash(scope)[:16]}", utc_now())
        if source_baselines:
            self.logger.info(
                "alert_source_baselines_completed",
                extra={"event_data": {"sources": sorted(source_baselines)}},
            )

        finished_at = utc_now()
        status = {
            "status": "Healthy" if not collected.errors else "Degraded",
            "pid": __import__("os").getpid(),
            "started_at_utc": started_at,
            "last_cycle_completed_utc": finished_at,
            "duration_ms": round((time.perf_counter() - started) * 1000),
            "poll_interval_seconds": int(self.config["poll_interval_seconds"]),
            "baseline_mode": baseline,
            "counters": counters,
            "provider_health": collected.health,
            "errors": collected.errors,
        }
        _atomic_json(self.root / "state" / "alerts" / "status.json", status)
        self.store.set_metadata("last_cycle_completed_utc", finished_at)
        self.logger.info("alert_cycle_completed", extra={"event_data": status})
        return status

    async def run_forever(self) -> None:
        interval = max(15, int(self.config.get("poll_interval_seconds", 60)))
        self.logger.info("alert_engine_started", extra={"event_data": {"poll_interval_seconds": interval}})
        while True:
            cycle_started = time.monotonic()
            try:
                await self.run_once()
            except asyncio.CancelledError:
                raise
            except Exception:
                self.logger.exception("alert_cycle_failed")
                _atomic_json(
                    self.root / "state" / "alerts" / "status.json",
                    {"status": "Error", "last_failure_utc": utc_now(), "poll_interval_seconds": interval},
                )
            remaining = max(1, interval - (time.monotonic() - cycle_started))
            await asyncio.sleep(remaining)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="USA Market institutional alert engine")
    parser.add_argument("--once", action="store_true", help="Run one collection and alert cycle")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    logger = configure_logging()
    try:
        with single_instance_lock():
            engine = AlertEngine(logger=logger)
            if args.once:
                status = asyncio.run(engine.run_once())
                return 0 if status["status"] in {"Healthy", "Degraded"} else 1
            asyncio.run(engine.run_forever())
    except KeyboardInterrupt:
        logger.info("alert_engine_stopped")
        return 0
    except Exception:
        logger.exception("alert_engine_fatal")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
