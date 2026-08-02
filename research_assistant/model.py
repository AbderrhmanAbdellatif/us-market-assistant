from __future__ import annotations

import json
from typing import Any

from jsonschema import Draft202012Validator
from openai import APIError, APITimeoutError, OpenAI

from trading_desk.config import SecretSettings


STATEMENT_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["type", "text", "source_ids"],
    "properties": {
        "type": {"type": "string", "enum": ["Verified Data", "Public Reporting", "Analysis", "Inference"]},
        "text": {"type": "string", "minLength": 1},
        "source_ids": {"type": "array", "items": {"type": "string"}},
    },
}

SECTION_NAMES = [
    "executive_summary",
    "whats_new_since_yesterday",
    "breaking_news",
    "price_action",
    "market_structure",
    "options_analysis",
    "institutional_activity",
    "risk_factors",
    "bull_case",
    "bear_case",
    "catalysts",
    "threats",
    "comparable_companies",
    "analyst_consensus",
    "ai_conclusion",
]

RESEARCH_OUTPUT_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "data_reliability_score", "analytical_confidence", "suggested_action", "direct_answer",
        "probability_assessment", "edge_type", "supporting_evidence", "contradicting_evidence",
        "invalidation_conditions", "weakest_assumptions", "alternative_scenario", "red_team",
        "sections",
    ],
    "properties": {
        "data_reliability_score": {"type": "integer", "minimum": 0, "maximum": 100},
        "analytical_confidence": {"type": "integer", "minimum": 0, "maximum": 100},
        "suggested_action": {"type": "string", "enum": ["Buy", "Sell", "No actionable edge."]},
        "direct_answer": {"type": "string", "minLength": 1},
        "probability_assessment": {"type": "integer", "minimum": 0, "maximum": 100},
        "edge_type": {"type": "string", "enum": ["Information edge", "Analytical edge", "Consensus opinion", "No demonstrated edge"]},
        "supporting_evidence": {"type": "array", "items": STATEMENT_SCHEMA},
        "contradicting_evidence": {"type": "array", "items": STATEMENT_SCHEMA},
        "invalidation_conditions": {"type": "array", "items": STATEMENT_SCHEMA},
        "weakest_assumptions": {"type": "array", "items": STATEMENT_SCHEMA},
        "alternative_scenario": {"type": "array", "items": STATEMENT_SCHEMA},
        "red_team": {
            "type": "object",
            "additionalProperties": False,
            "required": [
                "strongest_argument_against", "immediate_invalidation", "weakest_assumption",
                "conclusion_changing_information", "priced_risks", "ignored_risks", "edge_assessment",
                "investment_committee_sufficient",
            ],
            "properties": {
                "strongest_argument_against": {"type": "string"},
                "immediate_invalidation": {"type": "string"},
                "weakest_assumption": {"type": "string"},
                "conclusion_changing_information": {"type": "string"},
                "priced_risks": {"type": "string"},
                "ignored_risks": {"type": "string"},
                "edge_assessment": {"type": "string"},
                "investment_committee_sufficient": {"type": "boolean"},
            },
        },
        "sections": {
            "type": "object",
            "additionalProperties": False,
            "required": SECTION_NAMES,
            "properties": {
                name: {"type": "array", "maxItems": 8, "items": STATEMENT_SCHEMA}
                for name in SECTION_NAMES
            },
        },
    },
}


def _all_statements(output: dict[str, Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for key in ("supporting_evidence", "contradicting_evidence", "invalidation_conditions", "weakest_assumptions", "alternative_scenario"):
        rows.extend(output.get(key) or [])
    for values in (output.get("sections") or {}).values():
        rows.extend(values or [])
    return rows


def normalize_research_output(output: dict[str, Any], packet: dict[str, Any]) -> dict[str, Any]:
    """Remove unsupported claims; normalization may never add supporting evidence."""
    available_sources = {row["source_id"] for row in packet.get("sources") or []}
    unavailable_fields = ("dealer gamma", "gamma flip", "dealer positioning", "dark pool")

    def normalize_rows(values: list[dict[str, Any]]) -> list[dict[str, Any]]:
        normalized: list[dict[str, Any]] = []
        for row in values or []:
            source_ids = [source_id for source_id in row.get("source_ids") or [] if source_id in available_sources]
            if row.get("type") in {"Verified Data", "Public Reporting"} and not source_ids:
                continue
            text = str(row.get("text") or "")
            lowered = text.lower()
            unavailable = next((field for field in unavailable_fields if field in lowered and "unavailable" not in lowered), None)
            if unavailable:
                row = {"type": "Analysis", "text": f"{unavailable.title()}: Data unavailable.", "source_ids": []}
            else:
                row = {**row, "source_ids": source_ids}
            normalized.append(row)
        return normalized

    for key in ("supporting_evidence", "contradicting_evidence", "invalidation_conditions", "weakest_assumptions", "alternative_scenario"):
        output[key] = normalize_rows(output.get(key) or [])
    for key in SECTION_NAMES:
        output["sections"][key] = normalize_rows(output["sections"].get(key) or [])
    if output.get("suggested_action") == "No actionable edge." and "No actionable edge." not in output.get("direct_answer", ""):
        output["direct_answer"] = "No actionable edge. " + str(output.get("direct_answer") or "").strip()
    return output


def validate_research_output(output: dict[str, Any], packet: dict[str, Any], threshold: int) -> list[str]:
    errors = [error.message for error in Draft202012Validator(RESEARCH_OUTPUT_SCHEMA).iter_errors(output)]
    reliability = int(packet["data_quality"]["overall_score"])
    if output.get("data_reliability_score") != reliability:
        errors.append(f"Data Reliability Score must equal {reliability}.")
    if int(output.get("analytical_confidence", 101)) > reliability:
        errors.append("Analytical confidence exceeds the Data Reliability Score.")
    sources = {row["source_id"]: row for row in packet.get("sources") or []}
    for statement in _all_statements(output):
        source_ids = statement.get("source_ids") or []
        unknown = [source_id for source_id in source_ids if source_id not in sources]
        if unknown:
            errors.append(f"Unknown source IDs: {unknown}.")
        if statement.get("type") in {"Verified Data", "Public Reporting"} and not source_ids:
            errors.append("Verified Data and Public Reporting statements require source IDs.")
    action = output.get("suggested_action")
    if reliability < threshold and action != "No actionable edge.":
        errors.append("Actionable recommendations are prohibited below the reliability threshold.")
    if action in {"Buy", "Sell"}:
        supporting = output.get("supporting_evidence") or []
        providers = {
            sources[source_id]["provider"]
            for row in supporting
            for source_id in row.get("source_ids") or []
            if source_id in sources and sources[source_id].get("status") == "success"
            and sources[source_id].get("cache_status") == "network"
        }
        if len(supporting) < 2 or len(providers) < 2:
            errors.append("Buy/Sell requires multiple evidence items from at least two independent fresh providers.")
        if not output.get("contradicting_evidence"):
            errors.append("Buy/Sell requires contradicting evidence.")
        if not output.get("invalidation_conditions"):
            errors.append("Buy/Sell requires explicit invalidation conditions.")
        if int(output.get("analytical_confidence", 0)) < threshold:
            errors.append("Buy/Sell confidence is below the actionability threshold.")
        if not (output.get("red_team") or {}).get("investment_committee_sufficient"):
            errors.append("The Red Team review does not support an actionable recommendation.")
    if action == "No actionable edge." and "No actionable edge." not in output.get("direct_answer", ""):
        errors.append('The direct answer must contain exactly "No actionable edge." when no action clears the gates.')
    return errors


def _statement_markdown(statement: dict[str, Any]) -> str:
    source_ids = statement.get("source_ids") or []
    citation = f" [Sources: {', '.join(source_ids)}]" if source_ids else ""
    text = str(statement["text"]).replace("$", "\\$")
    return f"- **{statement['type']}:** {text}{citation}"


def _section(values: list[dict[str, Any]]) -> str:
    return "\n".join(_statement_markdown(value) for value in values) if values else "Data unavailable."


def format_research_markdown(output: dict[str, Any], packet: dict[str, Any]) -> str:
    quality = packet["data_quality"]
    sections = output["sections"]
    quality_rows = "\n".join(f"- **{key}:** {value}" for key, value in quality["categories"].items())
    titles = [
        ("Executive Summary", "executive_summary"),
        ("What's New Since Yesterday", "whats_new_since_yesterday"),
        ("Breaking News", "breaking_news"),
        ("Price Action", "price_action"),
        ("Market Structure", "market_structure"),
        ("Options Analysis", "options_analysis"),
        ("Institutional Activity", "institutional_activity"),
        ("Risk Factors", "risk_factors"),
        ("Bull Case", "bull_case"),
        ("Bear Case", "bear_case"),
        ("Catalysts", "catalysts"),
        ("Threats", "threats"),
        ("Comparable Companies", "comparable_companies"),
        ("Analyst Consensus", "analyst_consensus"),
        ("AI Conclusion", "ai_conclusion"),
    ]
    parts = [
        "# Data Quality Assessment",
        quality_rows,
        f"\n**Data Reliability:** {quality['overall_score']}/100  ",
        f"**Maximum Analytical Confidence:** {quality['maximum_analytical_confidence']}/100",
    ]
    for title, key in titles:
        parts.extend([f"\n# {title}", _section(sections[key])])
    parts.extend(
        [
            "\n# Suggested Action",
            f"**{output['suggested_action']}** {str(output['direct_answer']).replace('$', '\\$')}",
            "\n## Supporting Evidence",
            _section(output["supporting_evidence"]),
            "\n## Contradicting Evidence",
            _section(output["contradicting_evidence"]),
            "\n## Invalidation Conditions",
            _section(output["invalidation_conditions"]),
            "\n## Alternative Scenario",
            _section(output["alternative_scenario"]),
            "\n# Confidence",
            f"**Analytical Confidence:** {output['analytical_confidence']}/100  ",
            f"**Probability Assessment:** {output['probability_assessment']}/100  ",
            f"**Edge Classification:** {output['edge_type']}",
            "\n# Data Reliability",
            f"**{output['data_reliability_score']}/100**",
        ]
    )
    return "\n".join(parts)


def call_research_model(
    packet: dict[str, Any],
    config: dict[str, Any],
    settings: dict[str, Any],
    secrets: SecretSettings,
    logger: Any,
) -> tuple[dict[str, Any], dict[str, Any]]:
    prompt = (config["prompt_path"]).read_text(encoding="utf-8")
    threshold = int(config["actionability_threshold"])
    input_payload = {
        "task": "Answer the user's research question using only this newly collected, source-indexed packet.",
        "user_question": packet["question"],
        "verified_research_packet": packet,
        "hard_constraints": {
            "data_reliability_score": packet["data_quality"]["overall_score"],
            "confidence_cap": packet["data_quality"]["maximum_analytical_confidence"],
            "actionability_threshold": threshold,
            "default_action": "No actionable edge.",
        },
    }
    model_config = {**settings["ai"], **(config.get("model") or {})}
    client = OpenAI(
        api_key=secrets.openai_api_key.get_secret_value(),
        timeout=float(model_config["timeout_seconds"]),
        max_retries=0,
    )
    base_input = json.dumps(input_payload, ensure_ascii=True, separators=(",", ":"), default=str)
    feedback = ""
    last_error = "Unknown model error"
    for attempt in range(1, int(model_config["max_attempts"]) + 1):
        try:
            response = client.responses.create(
                model=model_config["model"],
                instructions=prompt,
                input=base_input + feedback,
                reasoning={"effort": model_config.get("effort", "medium")},
                text={
                    "verbosity": model_config.get("verbosity", "low"),
                    "format": {
                        "type": "json_schema", "name": "institutional_research_answer", "strict": True,
                        "schema": RESEARCH_OUTPUT_SCHEMA,
                    },
                },
                store=False,
            )
            output = normalize_research_output(json.loads(response.output_text), packet)
            errors = validate_research_output(output, packet, threshold)
            if errors:
                last_error = "; ".join(errors)
                feedback = "\n\nThe previous answer failed deterministic validation. Regenerate the full object and fix: " + last_error
                logger.warning("research_model_validation_failed", extra={"event_data": {"attempt": attempt, "errors": errors}})
                continue
            return output, {
                "provider": "openai-responses", "configured_model": model_config["model"],
                "returned_model": response.model, "response_id": response.id, "attempts": attempt,
                "usage": response.usage.model_dump(mode="json") if response.usage else None,
            }
        except (APIError, APITimeoutError, ValueError, json.JSONDecodeError) as exc:
            last_error = f"{type(exc).__name__}: {exc}"[:1000]
            logger.exception("research_model_call_failed")
            feedback = f"\n\nPrevious attempt failed: {last_error}. Return the complete schema."
    raise RuntimeError(f"Research model failed after retries: {last_error}")
