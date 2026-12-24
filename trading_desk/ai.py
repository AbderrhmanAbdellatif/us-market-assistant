from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator
from openai import APIError, APITimeoutError, OpenAI

from .config import PROJECT_ROOT, SecretSettings


THESIS_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "ticker",
        "recommendation",
        "thesis",
        "supporting_evidence",
        "contradicting_evidence",
        "probability_assessment",
        "confidence",
        "catalysts",
        "risk_level",
        "time_horizon",
        "trading_days",
        "entry_zone",
        "invalidation_level",
        "key_risks",
    ],
    "properties": {
        "ticker": {"type": "string"},
        "recommendation": {"type": "string", "enum": ["buy", "sell"]},
        "thesis": {"type": "string"},
        "supporting_evidence": {"type": "array", "minItems": 2, "items": {"type": "string"}},
        "contradicting_evidence": {"type": "array", "minItems": 1, "items": {"type": "string"}},
        "probability_assessment": {"type": "string"},
        "confidence": {"type": "integer", "minimum": 0, "maximum": 100},
        "catalysts": {"type": "array", "items": {"type": "string"}},
        "risk_level": {"type": "string", "enum": ["Low", "Medium", "High"]},
        "time_horizon": {"type": "string"},
        "trading_days": {"type": "integer", "minimum": 1, "maximum": 252},
        "entry_zone": {"type": "string"},
        "invalidation_level": {"type": "string"},
        "key_risks": {"type": "array", "items": {"type": "string"}},
    },
}

AI_OUTPUT_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "data_reliability_score",
        "maximum_analytical_confidence",
        "executive_decision",
        "report_markdown",
        "actionable_theses",
    ],
    "properties": {
        "data_reliability_score": {"type": "integer", "minimum": 0, "maximum": 100},
        "maximum_analytical_confidence": {"type": "integer", "minimum": 0, "maximum": 100},
        "executive_decision": {
            "type": "object",
            "additionalProperties": False,
            "required": ["action", "highest_conviction", "invalidation"],
            "properties": {
                "action": {"type": "string"},
                "highest_conviction": {"type": "string"},
                "invalidation": {"type": "string"},
            },
        },
        "report_markdown": {"type": "string", "minLength": 500},
        "actionable_theses": {"type": "array", "items": THESIS_SCHEMA},
    },
}

REQUIRED_HEADINGS = [
    "# Data Quality Assessment",
    "# Executive Summary",
    "# Market Regime",
    "# Institutional Positioning",
    "# Macro Drivers",
    "# Sector Rotation",
    "# High Conviction Opportunities",
    "# Risk Monitor",
    "# Action Items",
]


def validate_ai_output(
    output: dict[str, Any], packet: dict[str, Any], actionability_threshold: int
) -> list[str]:
    errors = [error.message for error in Draft202012Validator(AI_OUTPUT_SCHEMA).iter_errors(output)]
    score = packet["data_quality"]["overall_score"]
    if output.get("data_reliability_score") != score:
        errors.append(f"Data Reliability Score must equal verified packet score {score}.")
    if output.get("maximum_analytical_confidence") != score:
        errors.append(f"Maximum Analytical Confidence must equal {score}.")
    report = output.get("report_markdown", "")
    positions = [report.find(heading) for heading in REQUIRED_HEADINGS]
    if any(position < 0 for position in positions):
        errors.append("One or more required report headings are missing.")
    elif positions != sorted(positions):
        errors.append("Required report headings are not in the specified order.")
    if not report.lstrip().startswith("# Data Quality Assessment"):
        errors.append("The report must begin with Data Quality Assessment.")

    available_tickers = set(packet.get("prices", {}))
    theses = output.get("actionable_theses", [])
    if score < actionability_threshold and theses:
        errors.append("Actionable theses are prohibited because data reliability is below threshold.")
    if score < actionability_threshold and "No actionable edge." not in report:
        errors.append('Report must contain exactly "No actionable edge." below threshold.')
    action = (output.get("executive_decision") or {}).get("action", "")
    if score < actionability_threshold and not action.lower().startswith("no "):
        errors.append('The executive decision must be "No actionable edge." below threshold.')
    for thesis in theses:
        confidence = thesis.get("confidence", 101)
        if confidence > score:
            errors.append(f"{thesis.get('ticker')}: confidence exceeds data reliability.")
        if confidence < actionability_threshold:
            errors.append(f"{thesis.get('ticker')}: confidence is below actionability threshold.")
        if thesis.get("ticker") not in available_tickers:
            errors.append(f"{thesis.get('ticker')}: no verified price data is available.")
    return errors


def call_model(
    packet: dict[str, Any],
    settings: dict[str, Any],
    secrets: SecretSettings,
    previous_report: str | None,
    logger: Any,
) -> tuple[dict[str, Any], dict[str, Any]]:
    ai_config = settings["ai"]
    system_prompt = (PROJECT_ROOT / "prompts" / "institutional_desk.md").read_text(encoding="utf-8")
    threshold = int(settings["reporting"]["actionability_threshold"])
    input_payload = {
        "task": "Produce the institutional trading desk report and structured thesis ledger fields.",
        "verified_market_data": packet,
        "previous_report": previous_report or "No previous report; establish a baseline.",
        "hard_constraints": {
            "actionability_threshold": threshold,
            "data_reliability_score": packet["data_quality"]["overall_score"],
            "confidence_cap": packet["data_quality"]["maximum_analytical_confidence"],
            "unavailable_data_rule": "Do not infer unavailable data.",
        },
    }
    base_input = json.dumps(input_payload, ensure_ascii=True, separators=(",", ":"))
    input_character_count = len(base_input)
    logger.info(
        "ai_input_prepared",
        extra={
            "event_data": {
                "input_character_count": input_character_count,
                "verified_packet_character_count": len(
                    json.dumps(packet, ensure_ascii=True, separators=(",", ":"))
                ),
                "previous_report_character_count": len(previous_report or ""),
            }
        },
    )
    client = OpenAI(
        api_key=secrets.openai_api_key.get_secret_value(),
        timeout=float(ai_config["timeout_seconds"]),
        max_retries=0,
    )
    validation_feedback = ""
    last_error = "Unknown model error"
    max_attempts = int(ai_config["max_attempts"])
    for attempt in range(1, max_attempts + 1):
        logger.info(
            "ai_request",
            extra={
                "event_data": {
                    "provider": "openai",
                    "model": ai_config["model"],
                    "attempt": attempt,
                }
            },
        )
        try:
            response = client.responses.create(
                model=ai_config["model"],
                instructions=system_prompt,
                input=base_input + validation_feedback,
                reasoning={"effort": ai_config["effort"]},
                text={
                    "verbosity": ai_config.get("verbosity", "low"),
                    "format": {
                        "type": "json_schema",
                        "name": "institutional_trading_desk_report",
                        "strict": True,
                        "schema": AI_OUTPUT_SCHEMA,
                    },
                },
                store=False,
            )
            output = json.loads(response.output_text)
            validation_errors = validate_ai_output(output, packet, threshold)
            if validation_errors:
                last_error = "; ".join(validation_errors)
                logger.warning("Model output validation failed: %s", last_error)
                validation_feedback = (
                    "\n\nThe previous output failed deterministic validation. Regenerate the complete object and correct: "
                    + last_error
                )
                continue
            usage = response.usage.model_dump(mode="json") if response.usage else None
            metadata = {
                "provider": "openai-responses",
                "configured_model": ai_config["model"],
                "returned_model": response.model,
                "response_id": response.id,
                "usage": usage,
                "input_character_count": input_character_count,
                "attempts": attempt,
                "cost_usd": "Data unavailable.",
            }
            logger.info("AI model returned a validated structured response")
            return output, metadata
        except (APIError, APITimeoutError, ValueError, json.JSONDecodeError) as exc:
            last_error = f"{type(exc).__name__}: {exc}"[:1000]
            logger.exception("AI call failed on attempt %d", attempt)
            validation_feedback = f"\n\nPrevious attempt failed: {last_error}. Return valid structured output."
    raise RuntimeError(f"AI model failed after {max_attempts} attempts: {last_error}")
