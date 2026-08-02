from __future__ import annotations

import argparse
import asyncio
import json
import logging
import msvcrt
import os
import sys
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, Iterator

from .ai import call_model
from .collector import InstitutionalCollector
from .config import PROJECT_ROOT, ensure_runtime_directories, load_secrets, load_settings, load_universe
from .data import ai_packet, load_previous_snapshot, public_packet, save_latest_snapshot
from .emailer import send_report
from .journal import generate_monthly_review, record_theses, update_outcomes
from .render import render_html


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp_utc": datetime.fromtimestamp(record.created, timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        event_data = getattr(record, "event_data", None)
        if isinstance(event_data, dict):
            payload.update(event_data)
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=True, separators=(",", ":"))


def configure_logging() -> logging.Logger:
    log_path = PROJECT_ROOT / "logs" / "pipeline.log"
    logger = logging.getLogger("usa_market_desk")
    logger.setLevel(logging.INFO)
    logger.handlers.clear()
    formatter = JsonFormatter()
    file_handler = RotatingFileHandler(log_path, maxBytes=10_000_000, backupCount=10, encoding="utf-8")
    file_handler.setFormatter(formatter)
    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setFormatter(formatter)
    logger.addHandler(file_handler)
    logger.addHandler(console_handler)
    return logger


@contextmanager
def single_instance_lock() -> Iterator[None]:
    path = PROJECT_ROOT / "state" / "pipeline.lock"
    handle = path.open("a+")
    try:
        handle.seek(0)
        if handle.tell() == 0:
            handle.write("0")
            handle.flush()
        handle.seek(0)
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            raise RuntimeError("Another pipeline instance is already running") from exc
        yield
    finally:
        try:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
        handle.close()


def load_previous_report() -> str | None:
    path = PROJECT_ROOT / "state" / "latest_report.md"
    try:
        return path.read_text(encoding="utf-8")[-30_000:]
    except OSError:
        return None


def write_text_atomic(path: Path, text: str) -> None:
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(text, encoding="utf-8")
    temporary.replace(path)


def write_json_atomic(path: Path, value: dict[str, Any]) -> None:
    temporary = path.with_suffix(path.suffix + ".tmp")
    with temporary.open("w", encoding="utf-8") as handle:
        json.dump(value, handle, ensure_ascii=True, indent=2)
    temporary.replace(path)


def artifact_paths(now: datetime) -> dict[str, Path]:
    directory = PROJECT_ROOT / "reports" / now.strftime("%Y") / now.strftime("%m") / now.strftime("%d")
    directory.mkdir(parents=True, exist_ok=True)
    stem = "report_" + now.strftime("%Y%m%d_%H%M%S_UTC")
    return {
        "markdown": directory / f"{stem}.md",
        "html": directory / f"{stem}.html",
        "json": directory / f"{stem}.json",
    }


def run_pipeline(collect_only: bool = False, no_email: bool = False) -> dict[str, Any]:
    ensure_runtime_directories()
    settings = load_settings()
    universe = load_universe()
    secrets = load_secrets()
    logger = configure_logging()
    started = datetime.now(timezone.utc)
    logger.info("Pipeline started pid=%d", os.getpid())
    with single_instance_lock():
        previous_snapshot = load_previous_snapshot()
        collector = InstitutionalCollector(settings, universe, secrets, logger)
        packet = asyncio.run(collector.collect_all(previous_snapshot))
        paths = artifact_paths(started)
        if collect_only:
            collection_path = paths["json"].with_name(paths["json"].stem + "_collection.json")
            write_json_atomic(collection_path, public_packet(packet))
            save_latest_snapshot(packet)
            result = {
                "success": True,
                "mode": "collect_only",
                "data_reliability_score": packet["data_quality"]["overall_score"],
                "collection_path": str(collection_path),
                "errors": packet["collection_errors"],
            }
            logger.info("Collection-only run completed: %s", collection_path)
            print(json.dumps(result, ensure_ascii=True, indent=2))
            return result

        model_packet = ai_packet(packet)
        ai_output, ai_metadata = call_model(
            model_packet, settings, secrets, load_previous_report(), logger
        )
        generated_at = datetime.now(timezone.utc).isoformat()
        report_markdown = ai_output["report_markdown"].strip() + "\n"
        html_report = render_html(
            report_markdown,
            {
                "data_reliability_score": packet["data_quality"]["overall_score"],
                "action": ai_output["executive_decision"]["action"],
                "generated_at": generated_at,
                "sector_rotation": packet.get("sector_rotation", []),
            },
        )
        write_text_atomic(paths["markdown"], report_markdown)
        write_text_atomic(paths["html"], html_report)
        write_json_atomic(
            paths["json"],
            {
                "schema_version": "2.0.0",
                "generated_at_utc": generated_at,
                "market_data": public_packet(packet),
                "model_input_data": model_packet,
                "ai": {"output": ai_output, "metadata": ai_metadata},
                "email": {"status": "pending"},
                "artifacts": {key: str(value) for key, value in paths.items()},
            },
        )
        logger.info("Saved Markdown and HTML report artifacts")

        journal_ids = record_theses(ai_output, packet, logger)
        outcome_events = update_outcomes(packet, logger)
        monthly_review = generate_monthly_review(started, universe, logger)
        email_result: dict[str, Any] = {"accepted_for_delivery": False, "skipped": True}
        if settings["smtp"]["enabled"] and not no_email:
            subject = (
                f"USA Market Desk | {started.strftime('%Y-%m-%d %H:%M UTC')} | "
                f"{ai_output['executive_decision']['action']}"
            )
            delivery_error: Exception | None = None
            for delivery_attempt in range(1, int(settings["smtp"].get("delivery_attempts", 3)) + 1):
                try:
                    logger.info("Sending report email (attempt %d)", delivery_attempt)
                    email_result = send_report(
                        settings["smtp"], subject, report_markdown, html_report, logger
                    )
                    email_result["attempts"] = delivery_attempt
                    delivery_error = None
                    break
                except Exception as exc:  # noqa: BLE001
                    delivery_error = exc
                    logger.exception("SMTP delivery attempt %d failed", delivery_attempt)
                    if delivery_attempt < int(settings["smtp"].get("delivery_attempts", 3)):
                        time.sleep(5 * delivery_attempt)
            if delivery_error is not None:
                raise RuntimeError(
                    f"SMTP delivery failed after {settings['smtp'].get('delivery_attempts', 3)} attempts: {delivery_error}"
                ) from delivery_error
        report_record = {
            "schema_version": "2.0.0",
            "generated_at_utc": generated_at,
            "pipeline_started_at_utc": started.isoformat(),
            "market_data": public_packet(packet),
            "model_input_data": model_packet,
            "ai": {"output": ai_output, "metadata": ai_metadata},
            "decision_journal": {
                "new_thesis_ids": journal_ids,
                "new_outcome_events": outcome_events,
                "monthly_review": monthly_review,
            },
            "email": email_result,
            "artifacts": {key: str(value) for key, value in paths.items()},
        }
        write_json_atomic(paths["json"], report_record)
        write_text_atomic(PROJECT_ROOT / "state" / "latest_report.md", report_markdown)
        save_latest_snapshot(packet)
        result = {
            "success": True,
            "data_reliability_score": packet["data_quality"]["overall_score"],
            "analytical_confidence_cap": packet["data_quality"]["maximum_analytical_confidence"],
            "decision": ai_output["executive_decision"],
            "ai": ai_metadata,
            "email": email_result,
            "artifacts": {key: str(value) for key, value in paths.items()},
            "log": str(PROJECT_ROOT / "logs" / "pipeline.log"),
            "collection_errors": packet["collection_errors"],
        }
        logger.info("Pipeline completed successfully")
        print("PIPELINE_RESULT=" + json.dumps(result, ensure_ascii=True, separators=(",", ":")))
        return result


def main() -> int:
    parser = argparse.ArgumentParser(description="Run the USA market institutional desk pipeline")
    parser.add_argument("--collect-only", action="store_true", help="Collect and archive data without AI or email")
    parser.add_argument("--no-email", action="store_true", help="Run analysis and save reports without sending email")
    arguments = parser.parse_args()
    try:
        run_pipeline(collect_only=arguments.collect_only, no_email=arguments.no_email)
        return 0
    except Exception:  # noqa: BLE001
        logger = logging.getLogger("usa_market_desk")
        logger.exception("Pipeline failed")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
