from __future__ import annotations

import html
import json
from typing import Any, Callable

from trading_desk.emailer import send_report

from .store import AlertStore


def render_critical_alert(alert: dict[str, Any]) -> tuple[str, str, str]:
    assets = ", ".join(alert.get("affected_assets") or []) or "Data unavailable."
    subject = f"[CRITICAL] USA Market Desk: {alert['category']} - {assets}"
    facts = alert.get("facts") or []
    contradictions = alert.get("contradicting_evidence") or []
    markdown = "\n".join(
        [
            f"# Critical Alert: {alert['category']}",
            "",
            f"- **Assets:** {assets}",
            f"- **Impact Score:** {alert['impact_score']}/100",
            f"- **Confidence:** {alert['confidence']}/100",
            f"- **Data Reliability:** {alert['data_reliability']}/100",
            f"- **Source:** {alert['source']}",
            f"- **Observed:** {alert['last_seen_utc']}",
            "",
            f"**Reason:** {alert['reason']}",
            "",
            "**Verified facts:**",
            *[f"- {fact}" for fact in facts],
            "",
            "**Contradicting evidence / limitations:**",
            *([f"- {item}" for item in contradictions] or ["- None recorded."]),
            "",
            f"**Suggested action:** {alert['suggested_action']}",
        ]
    )
    fact_html = "".join(f"<li>{html.escape(str(fact))}</li>" for fact in facts) or "<li>Data unavailable.</li>"
    contradiction_html = "".join(f"<li>{html.escape(str(item))}</li>" for item in contradictions) or "<li>None recorded.</li>"
    body = f"""<!doctype html>
<html><body style="margin:0;background:#f3f4f6;font-family:Arial,sans-serif;color:#17191d">
<div style="max-width:760px;margin:24px auto;background:#fff;border:1px solid #d9dde3">
<div style="padding:18px 24px;background:#8b1e2d;color:#fff"><strong>CRITICAL MARKET ALERT</strong></div>
<div style="padding:24px">
<h1 style="font-size:22px;margin:0 0 16px">{html.escape(alert['category'])}: {html.escape(assets)}</h1>
<table style="border-collapse:collapse;width:100%;font-size:14px">
<tr><td style="padding:7px;border-bottom:1px solid #eee">Impact</td><td>{alert['impact_score']}/100</td></tr>
<tr><td style="padding:7px;border-bottom:1px solid #eee">Confidence</td><td>{alert['confidence']}/100</td></tr>
<tr><td style="padding:7px;border-bottom:1px solid #eee">Data reliability</td><td>{alert['data_reliability']}/100</td></tr>
<tr><td style="padding:7px;border-bottom:1px solid #eee">Source</td><td>{html.escape(str(alert['source']))}</td></tr>
</table>
<h2 style="font-size:16px;margin-top:22px">Reason</h2><p>{html.escape(str(alert['reason']))}</p>
<h2 style="font-size:16px">Verified facts</h2><ul>{fact_html}</ul>
<h2 style="font-size:16px">Contradicting evidence / limitations</h2><ul>{contradiction_html}</ul>
<div style="margin-top:20px;padding:12px;background:#f6f7f8;border-left:4px solid #8b1e2d"><strong>Suggested action:</strong> {html.escape(str(alert['suggested_action']))}</div>
<p style="font-size:12px;color:#666;margin-top:22px">Automated evidence alert. Verify primary data and current liquidity before changing risk.</p>
</div></div></body></html>"""
    return subject, markdown, body


class CriticalEmailRouter:
    def __init__(
        self,
        smtp_config: dict[str, Any],
        store: AlertStore,
        logger: Any,
        *,
        enabled: bool = True,
        sender: Callable[..., dict[str, Any]] = send_report,
    ) -> None:
        self.smtp_config = smtp_config
        self.store = store
        self.logger = logger
        self.enabled = enabled
        self.sender = sender

    def route(self, alert: dict[str, Any]) -> dict[str, Any]:
        if alert.get("priority") != "Critical":
            result = {"status": "Not eligible", "reason": "Only Critical alerts are emailed."}
            self.store.record_delivery(alert["id"], "email", result["status"], result)
            return result
        if not self.enabled or not self.smtp_config.get("enabled"):
            result = {"status": "Disabled", "reason": "Critical alert email delivery is disabled."}
            self.store.record_delivery(alert["id"], "email", result["status"], result)
            return result
        subject, markdown, body = render_critical_alert(alert)
        try:
            response = self.sender(self.smtp_config, subject, markdown, body, self.logger)
        except Exception as exc:
            result = {"status": "Failed", "error": f"{type(exc).__name__}: {exc}"[:500]}
            self.store.record_delivery(alert["id"], "email", result["status"], result)
            self.logger.exception("critical_alert_email_failed", extra={"event_data": {"alert_id": alert["id"]}})
            return result
        result = {
            "status": "Accepted",
            "message_id": response.get("message_id"),
            "recipients": response.get("recipients"),
            "smtp_responses": response.get("responses"),
        }
        self.store.record_delivery(alert["id"], "email", result["status"], result)
        self.logger.info(
            "critical_alert_email_accepted",
            extra={"event_data": {"alert_id": alert["id"], "smtp": json.dumps(result, ensure_ascii=True)}},
        )
        return result
