from __future__ import annotations

import html
from datetime import datetime
from typing import Any

import markdown
import nh3


def _sector_tape(rows: list[dict[str, Any]]) -> str:
    cells: list[str] = []
    for row in rows[:3]:
        value = row.get("return_20d_pct")
        color = "#47c98b" if isinstance(value, (int, float)) and value >= 0 else "#ff6b6b"
        text = f"{value:+.2f}%" if isinstance(value, (int, float)) else "N/A"
        cells.append(
            '<td style="padding:10px 12px;border-right:1px solid #2b3440;white-space:nowrap;">'
            f'<div style="font-size:11px;color:#9da9b7;">{html.escape(str(row.get("symbol", "")))}</div>'
            f'<div style="font-size:15px;font-weight:700;color:{color};">{text}</div></td>'
        )
    if not cells:
        return ""
    return (
        '<table class="sector-tape" role="presentation" cellspacing="0" cellpadding="0" border="0" '
        'style="width:100%;margin-top:16px;background:#111820;border:1px solid #2b3440;"><tr>'
        + "".join(cells)
        + "</tr></table>"
    )


def render_html(markdown_report: str, metadata: dict[str, Any]) -> str:
    # The report is a model's text and can carry what a news page told it to write, so only plain formatting stays.
    body = nh3.clean(
        markdown.markdown(
            markdown_report,
            extensions=["tables", "fenced_code", "sane_lists"],
            output_format="html5",
        ),
        attributes={**nh3.ALLOWED_ATTRIBUTES, "th": {"style"}, "td": {"style"}},
        filter_style_properties={"text-align"},
    )
    reliability = int(metadata["data_reliability_score"])
    action = html.escape(metadata["action"].split(".", 1)[0])
    generated = datetime.fromisoformat(metadata["generated_at"].replace("Z", "+00:00"))
    timestamp = html.escape(generated.strftime("%Y-%m-%d %H:%M UTC"))
    score_color = "#47c98b" if reliability >= 65 else "#f4bd50"
    sector_tape = _sector_tape(metadata.get("sector_rotation", []))
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width,initial-scale=1">
  <title>USA Market Institutional Trading Desk</title>
</head>
<body style="margin:0;background:#080c11;color:#dce3ea;font-family:Arial,Helvetica,sans-serif;line-height:1.5;">
  <table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" style="background:#080c11;">
    <tr><td class="outer-cell" align="center" style="padding:24px 12px;">
      <table class="report-shell" role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" style="max-width:960px;background:#0f151c;border:1px solid #2b3440;">
        <tr><td style="background:#121a23;color:#ffffff;padding:24px 30px;border-bottom:3px solid #d74848;">
          <div style="font-size:11px;text-transform:uppercase;color:#95a5b5;">Institutional Trading Desk</div>
          <div style="font-size:25px;font-weight:700;margin-top:4px;">USA Market Report</div>
          <table class="header-meta" role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" style="margin-top:16px;color:#ffffff;font-size:13px;">
            <tr>
              <td class="meta-cell" width="44%" style="padding-right:20px;"><span style="color:#95a5b5;">Decision</span><br><strong>{action}</strong></td>
              <td class="meta-cell" width="24%" style="padding-right:20px;"><span style="color:#95a5b5;">Data Reliability</span><br><strong style="color:{score_color};">{reliability}/100</strong></td>
              <td class="meta-cell" width="32%"><span style="color:#95a5b5;">Generated</span><br><strong>{timestamp}</strong></td>
            </tr>
          </table>
          {sector_tape}
        </td></tr>
        <tr><td class="report" style="padding:26px 30px;font-size:14px;color:#dce3ea;">{body}</td></tr>
        <tr><td style="border-top:1px solid #2b3440;padding:16px 30px;color:#82909e;font-size:11px;">
          Automated research output. Verify source timestamps and executable prices before placing risk.
        </td></tr>
      </table>
    </td></tr>
  </table>
  <style>
    .report h1 {{font-size:20px;line-height:1.25;margin:30px 0 12px;color:#f5f7f9;border-bottom:2px solid #d74848;padding-bottom:7px;}}
    .report h1:first-child {{margin-top:0;}}
    .report h2 {{font-size:16px;line-height:1.3;margin:22px 0 8px;color:#a8c8df;}}
    .report h3 {{font-size:14px;margin:18px 0 6px;color:#dce3ea;}}
    .report p {{margin:8px 0;}}
    .report ul {{margin:8px 0 12px;padding-left:22px;}}
    .report li {{margin:5px 0;}}
    .report a {{color:#7dc4f0;}}
    .report table {{width:100%;border-collapse:collapse;margin:12px 0 18px;font-size:12px;}}
    .report th {{background:#1b2530;text-align:left;color:#f0f3f6;font-weight:700;}}
    .report th,.report td {{border:1px solid #303b47;padding:7px 8px;vertical-align:top;}}
    .report tr:nth-child(even) td {{background:#121a22;}}
    .report code {{font-family:Consolas,monospace;background:#1b2530;color:#f4d486;padding:1px 4px;}}
    .report strong {{color:#f4f6f8;}}
    @media (max-width:640px) {{
      .outer-cell {{padding:0 !important;}}
      .report-shell {{width:100% !important;max-width:100% !important;table-layout:fixed !important;}}
      .header-meta,.header-meta tbody,.header-meta tr {{display:block !important;width:100% !important;}}
      .meta-cell {{display:block !important;width:auto !important;padding:0 0 10px !important;}}
      .sector-tape {{table-layout:fixed !important;width:100% !important;max-width:100% !important;}}
      .sector-tape td {{padding:8px 5px !important;white-space:normal !important;}}
      .report {{padding:18px !important;overflow-wrap:anywhere;}}
      .report table {{display:block !important;max-width:100% !important;overflow-x:auto !important;font-size:10px;}}
    }}
  </style>
</body>
</html>"""
