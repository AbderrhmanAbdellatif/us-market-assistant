from __future__ import annotations

import html
import json
import sys
from datetime import date, timedelta
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pandas as pd
import plotly.express as px
import streamlit as st
import streamlit.components.v1 as components

from alert_engine.dashboard_adapter import alert_fingerprint, load_alerts, load_engine_status
from research_assistant.dashboard_adapter import (
    load_conversations as load_research_conversations,
    load_latest_response as load_latest_research_response,
    load_messages as load_research_messages,
    load_pending as load_pending_research,
    load_research_statistics,
    load_worker_status as load_research_worker_status,
    submit_question,
)
from dashboard.analytics import (
    UNAVAILABLE,
    alerts,
    api_status,
    compare_reports,
    current_regime,
    journal_metrics,
    market_overview,
    merged_news,
    opportunity_rows,
    watchlist_rows,
)
from dashboard.repository import DashboardRepository
from dashboard.settings import (
    API_KEY_FIELDS,
    add_ticker,
    load_dashboard_settings,
    reinstall_scheduler,
    remove_ticker,
    scheduler_status_dict,
    update_api_keys,
    update_runtime_settings,
)
from trading_desk.config import load_settings


st.set_page_config(
    page_title="USA Market Desk",
    page_icon=None,
    layout="wide",
    initial_sidebar_state="expanded",
)

REPOSITORY = DashboardRepository()


@st.cache_data(ttl=30, show_spinner=False)
def cached_latest(fingerprint: tuple[int, int]) -> dict[str, Any]:
    del fingerprint
    return REPOSITORY.latest_report()


@st.cache_data(ttl=30, show_spinner=False)
def cached_index(fingerprint: tuple[int, int]) -> list[dict[str, Any]]:
    del fingerprint
    return REPOSITORY.report_index()


@st.cache_data(ttl=30, show_spinner=False)
def cached_logs(log_mtime: int) -> list[dict[str, Any]]:
    del log_mtime
    return REPOSITORY.logs()


@st.cache_data(ttl=30, show_spinner=False)
def cached_report_bundle(path: str, mtime: int) -> dict[str, Any]:
    del mtime
    return REPOSITORY.report_bundle(path)


@st.cache_data(ttl=15, show_spinner=False)
def cached_scheduler() -> dict[str, Any]:
    return scheduler_status_dict()


@st.cache_data(ttl=60, show_spinner=False)
def cached_journal(journal_mtime: int) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    del journal_mtime
    return REPOSITORY.theses(), REPOSITORY.outcome_events(), REPOSITORY.performance_reviews()


@st.cache_data(ttl=15, show_spinner=False)
def cached_realtime_alerts(fingerprint: tuple[int, int, int]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    del fingerprint
    return load_alerts(), load_engine_status()


def file_mtime(path: Path) -> int:
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return 0


def apply_theme(theme: str) -> None:
    light = theme == "Light"
    background = "#f5f6f8" if light else "#0f1115"
    surface = "#ffffff" if light else "#181b20"
    border = "#d9dde3" if light else "#30343b"
    text = "#15171a" if light else "#f3f4f6"
    muted = "#606873" if light else "#9aa2ad"
    st.markdown(
        f"""
        <style>
        :root {{ --desk-bg:{background}; --desk-surface:{surface}; --desk-border:{border};
                 --desk-text:{text}; --desk-muted:{muted}; --desk-green:#2cb67d;
                 --desk-red:#e45858; --desk-amber:#d5a72d; --desk-blue:#4387d9; }}
        .stApp {{ background:var(--desk-bg); color:var(--desk-text); }}
        [data-testid="stSidebar"] {{ background:var(--desk-surface); border-right:1px solid var(--desk-border); }}
        [data-testid="stMetric"] {{ background:var(--desk-surface); border:1px solid var(--desk-border);
                                    border-radius:6px; padding:14px 16px; min-height:108px; }}
        [data-testid="stMetricLabel"] {{ color:var(--desk-muted); }}
        [data-testid="stMetricValue"] {{ letter-spacing:0; font-size:1.55rem; }}
        [data-testid="stDataFrame"] {{ border:1px solid var(--desk-border); border-radius:5px; overflow:hidden; }}
        .desk-brand {{ font-size:1.25rem; font-weight:700; letter-spacing:0; margin:0 0 2px 0; }}
        .desk-subtle {{ color:var(--desk-muted); font-size:.82rem; margin-bottom:18px; }}
        .desk-header {{ border-bottom:1px solid var(--desk-border); padding-bottom:12px; margin-bottom:18px; }}
        .desk-header h1 {{ font-size:1.65rem; line-height:1.2; margin:0; letter-spacing:0; }}
        .desk-header p {{ color:var(--desk-muted); margin:5px 0 0 0; font-size:.88rem; }}
        .desk-band {{ background:var(--desk-surface); border:1px solid var(--desk-border); border-radius:6px;
                      padding:14px 16px; margin:10px 0 18px 0; }}
        .desk-band strong {{ color:var(--desk-text); }}
        .status-healthy {{ color:var(--desk-green); font-weight:700; }}
        .status-degraded {{ color:var(--desk-amber); font-weight:700; }}
        .status-error {{ color:var(--desk-red); font-weight:700; }}
        h1,h2,h3 {{ letter-spacing:0 !important; }}
        h2 {{ font-size:1.15rem !important; margin-top:1.2rem !important; }}
        h3 {{ font-size:1rem !important; }}
        .block-container {{ max-width:1500px; padding-top:1.4rem; padding-bottom:2rem; }}
        @media (max-width: 760px) {{
          .block-container {{ padding-left:0.8rem; padding-right:0.8rem; }}
          [data-testid="stMetric"] {{ min-height:92px; padding:10px; }}
          [data-testid="stMetricValue"] {{ font-size:1.2rem; }}
          .desk-header h1 {{ font-size:1.35rem; }}
        }}
        </style>
        """,
        unsafe_allow_html=True,
    )


def fmt_number(value: Any, suffix: str = "", decimals: int = 2) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return UNAVAILABLE
    return f"{number:,.{decimals}f}{suffix}"


def page_header(title: str, subtitle: str, report: dict[str, Any]) -> None:
    updated = report.get("generated_at_utc") or UNAVAILABLE
    st.markdown(
        f'<div class="desk-header"><h1>{html.escape(title)}</h1>'
        f'<p>{html.escape(subtitle)} &nbsp; | &nbsp; Last report: {html.escape(str(updated))}</p></div>',
        unsafe_allow_html=True,
    )


def report_data() -> tuple[dict[str, Any], list[dict[str, Any]]]:
    fingerprint = REPOSITORY.fingerprint()
    report = cached_latest(fingerprint)
    logs = cached_logs(file_mtime(ROOT / "logs" / "pipeline.log"))
    return report, logs


def render_home(report: dict[str, Any], logs: list[dict[str, Any]]) -> None:
    page_header("Desk Overview", "Current regime, decision controls, source health, and operational status", report)
    market = report.get("market_data") or {}
    output = ((report.get("ai") or {}).get("output") or {})
    quality = market.get("data_quality") or {}
    decision = output.get("executive_decision") or {}
    decision_action = str(decision.get("action") or UNAVAILABLE)
    decision_label = decision_action.split(".", 1)[0]
    scheduler = cached_scheduler()
    columns = st.columns(5)
    columns[0].metric("Data Reliability", f"{quality.get('overall_score', 0)}/100")
    columns[1].metric("Confidence Cap", f"{quality.get('maximum_analytical_confidence', 0)}/100")
    columns[2].metric("Current Decision", decision_label)
    columns[3].metric("Scheduler", scheduler.get("status", UNAVAILABLE))
    columns[4].metric("Collection Errors", len(market.get("collection_errors") or []))

    st.markdown(
        f'<div class="desk-band"><strong>Current Decision</strong><br>'
        f'{html.escape(decision_action)}</div>',
        unsafe_allow_html=True,
    )

    regime = current_regime(report)
    st.markdown(
        f'<div class="desk-band"><strong>Current Market Regime</strong><br>{html.escape(regime)}</div>',
        unsafe_allow_html=True,
    )

    left, right = st.columns([1.25, 1])
    with left:
        st.subheader("Sector Rotation")
        sectors = pd.DataFrame(market.get("sector_rotation") or [])
        if not sectors.empty:
            figure = px.bar(
                sectors.sort_values("ranking_score"),
                x="return_20d_pct",
                y="symbol",
                orientation="h",
                color="return_20d_pct",
                color_continuous_scale=[[0, "#e45858"], [0.5, "#d5a72d"], [1, "#2cb67d"]],
                labels={"return_20d_pct": "20D return (%)", "symbol": ""},
            )
            figure.update_layout(height=350, margin=dict(l=5, r=5, t=10, b=5), coloraxis_showscale=False)
            st.plotly_chart(figure, use_container_width=True, config={"displayModeBar": False})
        else:
            st.info(UNAVAILABLE)
    with right:
        st.subheader("API Health")
        statuses = api_status(report, logs)
        if statuses:
            compact = pd.DataFrame(statuses)[["API", "Status", "Response Time ms", "Errors"]]
            st.dataframe(compact, use_container_width=True, hide_index=True, height=350)
        else:
            st.info(UNAVAILABLE)

    st.subheader("Active Alerts")
    alert_rows = alerts(report)
    if alert_rows:
        st.dataframe(pd.DataFrame(alert_rows[:12]), use_container_width=True, hide_index=True)
    else:
        st.info("No evidence-triggered alerts in the latest report.")


def render_market(report: dict[str, Any]) -> None:
    page_header("Market Overview", "Cross-asset tape from the latest archived collection", report)
    rows = market_overview(report)
    display = []
    for row in rows:
        change_unit = row["Change Unit"]
        daily_suffix = "%" if change_unit == "%" else ""
        display.append(
            {
                "Asset": row["Asset"],
                "Price": fmt_number(row["Price"]),
                "Daily Change": fmt_number(row["Daily Change"], daily_suffix),
                "Weekly Change": fmt_number(row["Weekly Change"], "%"),
                "Trend": row["Trend"],
            }
        )
    st.dataframe(pd.DataFrame(display), use_container_width=True, hide_index=True, height=430)
    st.caption("* DXY uses the FRED broad dollar index proxy. Gold uses the configured FRED gold-price-index proxy.")
    with st.expander("Source lineage"):
        lineage = pd.DataFrame(
            [{"Asset": row["Asset"], "As Of": row["As Of"], "Source": row["Source"]} for row in rows]
        )
        st.dataframe(lineage, use_container_width=True, hide_index=True, height=430)

    chart_rows = [row for row in rows if row["Change Unit"] == "%" and isinstance(row["Daily Change"], (int, float))]
    if chart_rows:
        frame = pd.DataFrame(chart_rows)
        figure = px.bar(
            frame,
            x="Asset",
            y="Daily Change",
            color="Daily Change",
            color_continuous_scale=[[0, "#e45858"], [0.5, "#d5a72d"], [1, "#2cb67d"]],
            labels={"Daily Change": "Daily change (%)"},
        )
        figure.update_layout(height=320, margin=dict(l=5, r=5, t=15, b=5), coloraxis_showscale=False)
        st.plotly_chart(figure, use_container_width=True, config={"displayModeBar": False})


def render_watchlist(report: dict[str, Any]) -> None:
    page_header("Watchlists", "Ticker-level market, catalyst, analyst, risk, and AI decision state", report)
    dashboard_settings = load_dashboard_settings()
    categories = list(dashboard_settings["watchlists"])
    category = st.radio("Watchlist", categories, horizontal=True)
    symbols = dashboard_settings["watchlists"][category]
    rows = watchlist_rows(report, symbols)
    st.dataframe(
        pd.DataFrame(rows),
        use_container_width=True,
        hide_index=True,
        height=min(620, 38 + 35 * max(1, len(rows))),
        column_config={
            "News Score": st.column_config.NumberColumn(
                help="Deterministic coverage score: 20 points per unique source-stamped company story, capped at 100."
            ),
            "Analyst Score": st.column_config.NumberColumn(
                help="Deterministic 0-100 mapping of supplied recommendation counts or rating labels."
            ),
            "AI Rating": st.column_config.TextColumn(
                help="Derived only from the current report's structured actionable thesis list."
            ),
        },
    )

    with st.expander("Edit watchlist", expanded=False):
        left, right = st.columns(2)
        with left:
            with st.form("add_watchlist_ticker", clear_on_submit=True):
                new_ticker = st.text_input("Ticker", placeholder="DIA")
                if st.form_submit_button("Add", use_container_width=True):
                    try:
                        add_ticker(category, new_ticker)
                        st.cache_data.clear()
                        st.rerun()
                    except ValueError as exc:
                        st.error(str(exc))
        with right:
            with st.form("remove_watchlist_ticker"):
                remove_value = st.selectbox("Ticker to remove", symbols) if symbols else None
                if st.form_submit_button("Remove", use_container_width=True, disabled=not symbols):
                    remove_ticker(category, str(remove_value))
                    st.cache_data.clear()
                    st.rerun()


def render_opportunities(report: dict[str, Any]) -> None:
    page_header("Top Opportunities", "Structured ideas that cleared or failed the desk's actionability gates", report)
    groups = opportunity_rows(report)
    tabs = st.tabs(list(groups))
    for tab, (name, values) in zip(tabs, groups.items(), strict=True):
        with tab:
            if values:
                st.dataframe(pd.DataFrame(values), use_container_width=True, hide_index=True)
            else:
                st.info(f"No entries in {name}.")


def render_news(report: dict[str, Any]) -> None:
    page_header("News Intelligence", "Deduplicated and similarity-grouped stories from every archived source", report)
    rows = merged_news(report)
    frame = pd.DataFrame(rows)
    if frame.empty:
        st.info(UNAVAILABLE)
        return
    controls = st.columns([1, 1, 2])
    sources = sorted({source.strip() for value in frame["Source"] for source in str(value).split(",")})
    source = controls[0].selectbox("Source", ["All"] + sources)
    ticker = controls[1].text_input("Ticker filter").strip().upper()
    search = controls[2].text_input("Headline search").strip()
    filtered = frame
    if source != "All":
        filtered = filtered[filtered["Source"].str.contains(source, case=False, na=False)]
    if ticker:
        filtered = filtered[filtered["Affected Tickers"].str.contains(ticker, case=False, na=False)]
    if search:
        filtered = filtered[filtered["Headline"].str.contains(search, case=False, na=False)]
    st.dataframe(filtered, use_container_width=True, hide_index=True, height=650)


def render_reports(report: dict[str, Any]) -> None:
    page_header("Report Archive", "Search, inspect, download, and compare historical desk reports", report)
    index = cached_index(REPOSITORY.fingerprint())
    if not index:
        st.info("No reports have been archived.")
        return
    frame = pd.DataFrame(index)
    filters = st.columns([2, 1])
    query = filters[0].text_input("Search reports").strip()
    decisions = ["All"] + sorted(frame["decision"].dropna().unique().tolist())
    decision_filter = filters[1].selectbox("Decision", decisions)
    filtered = frame
    if query:
        mask = filtered.astype(str).apply(lambda column: column.str.contains(query, case=False, na=False)).any(axis=1)
        filtered = filtered[mask]
    if decision_filter != "All":
        filtered = filtered[filtered["decision"] == decision_filter]
    st.dataframe(
        filtered[["generated_at_utc", "decision", "reliability", "confidence", "thesis_count", "collection_error_count"]],
        use_container_width=True,
        hide_index=True,
        height=min(360, 38 + 35 * max(1, len(filtered))),
    )

    labels = {f"{row['generated_at_utc']} | {row['decision']}": row for row in index}
    selected_label = st.selectbox("Open report", list(labels))
    selected = labels[selected_label]
    selected_path = Path(selected["path"])
    bundle = cached_report_bundle(selected["path"], file_mtime(selected_path))
    buttons = st.columns(3)
    buttons[0].download_button("Download HTML", bundle["html"], selected_path.with_suffix(".html").name, "text/html", use_container_width=True)
    buttons[1].download_button("Download Markdown", bundle["markdown"], selected_path.with_suffix(".md").name, "text/markdown", use_container_width=True)
    buttons[2].download_button("Download JSON", bundle["json_text"], selected_path.name, "application/json", use_container_width=True)
    html_tab, markdown_tab, json_tab = st.tabs(["HTML", "Markdown", "JSON"])
    with html_tab:
        if bundle["html"]:
            components.html(bundle["html"], height=900, scrolling=True)
        else:
            st.info(UNAVAILABLE)
    with markdown_tab:
        st.markdown(bundle["markdown"] or UNAVAILABLE)
    with json_tab:
        st.json(bundle["json"], expanded=False)

    st.subheader("Compare Reports")
    compare_columns = st.columns(2)
    left_label = compare_columns[0].selectbox("Left report", list(labels), index=min(1, len(labels) - 1))
    right_label = compare_columns[1].selectbox("Right report", list(labels), index=0)
    if left_label != right_label:
        left_row, right_row = labels[left_label], labels[right_label]
        left_bundle = cached_report_bundle(left_row["path"], file_mtime(Path(left_row["path"])))
        right_bundle = cached_report_bundle(right_row["path"], file_mtime(Path(right_row["path"])))
        comparison = compare_reports(left_bundle["json"], right_bundle["json"])
        st.dataframe(pd.DataFrame(comparison["summary"]), use_container_width=True, hide_index=True)
        changed = pd.DataFrame(comparison["price_changes"])
        if not changed.empty:
            changed = changed[changed["Change %"].fillna(0).abs() > 0]
            st.dataframe(changed, use_container_width=True, hide_index=True)
        with st.expander("Markdown diff", expanded=False):
            st.code(comparison["diff"] or "No textual differences.", language="diff")


def render_journal(report: dict[str, Any]) -> None:
    page_header("Decision Journal", "Outcome analytics and confidence calibration from immutable thesis records", report)
    journal_mtime = max(
        file_mtime(ROOT / "decision_journal" / "theses.jsonl"),
        file_mtime(ROOT / "decision_journal" / "outcome_events.jsonl"),
    )
    theses, events, reviews = cached_journal(journal_mtime)
    metrics = journal_metrics(theses, reviews)
    first = st.columns(5)
    for column, key in zip(first, ["Sample Size", "Win Rate", "Average Return", "Average Loss", "Accuracy"], strict=True):
        value = metrics[key]
        suffix = "%" if key != "Sample Size" and value != UNAVAILABLE else ""
        column.metric(key, f"{value}{suffix}")
    second = st.columns(5)
    for column, key in zip(second, ["Best Sector", "Worst Sector", "Largest Winner", "Largest Loser", "Confidence Calibration"], strict=True):
        column.metric(key, metrics[key])
    if theses:
        st.subheader("Thesis Ledger")
        st.dataframe(pd.DataFrame(theses), use_container_width=True, hide_index=True)
    else:
        st.info("No actionable theses have been recorded. The current default remains No Trade.")
    if events:
        st.subheader("Outcome Events")
        st.dataframe(pd.DataFrame(events), use_container_width=True, hide_index=True)


def render_api_status(report: dict[str, Any], logs: list[dict[str, Any]]) -> None:
    page_header("API Status", "Provider health, observed latency, quotas, calls, and errors", report)
    rows = api_status(report, logs)
    if rows:
        st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True, height=560)
        latency = pd.DataFrame([row for row in rows if isinstance(row["Latency ms"], (int, float))])
        if not latency.empty:
            figure = px.bar(latency, x="API", y="Latency ms", color="Status", color_discrete_map={"Healthy": "#2cb67d", "Degraded": "#d5a72d", "Observed": "#4387d9"})
            figure.update_layout(height=320, margin=dict(l=5, r=5, t=15, b=5), showlegend=False)
            st.plotly_chart(figure, use_container_width=True, config={"displayModeBar": False})
    else:
        st.info(UNAVAILABLE)


def render_logs(report: dict[str, Any], logs: list[dict[str, Any]]) -> None:
    page_header("Live Logs", "Structured pipeline events with level and text filtering", report)
    levels = st.multiselect("Levels", ["ERROR", "WARNING", "INFO"], default=["ERROR", "WARNING", "INFO"])
    query = st.text_input("Search logs").strip().lower()
    filtered = [row for row in logs if row.get("level") in levels]
    if query:
        filtered = [row for row in filtered if query in json.dumps(row, ensure_ascii=True).lower()]
    st.dataframe(pd.DataFrame(filtered[::-1]), use_container_width=True, hide_index=True, height=700)


def render_alerts(report: dict[str, Any]) -> None:
    page_header("Alert Center", "Continuously monitored, evidence-scored events with durable history", report)
    rows, status = cached_realtime_alerts(alert_fingerprint())
    counters = status.get("counters") or {}
    last_cycle = str(status.get("last_cycle_completed_utc") or "Data unavailable.")
    last_cycle_display = last_cycle[11:16] if len(last_cycle) >= 16 and "T" in last_cycle else last_cycle
    columns = st.columns(5)
    columns[0].metric("Engine", status.get("status") or "Data unavailable.")
    columns[1].metric("Last Cycle", last_cycle_display)
    columns[2].metric("Observed", counters.get("observed", 0))
    columns[3].metric("Created", counters.get("created", 0))
    columns[4].metric("Suppressed", counters.get("suppressed", 0))
    st.caption(f"Last completed cycle (UTC): {last_cycle}")

    if rows:
        filter_columns = st.columns([1, 1, 1, 1, 1.2])
        priority = filter_columns[0].selectbox("Priority", ["All", "Critical", "High", "Medium", "Low"])
        categories = ["All", *sorted({str(row["category"]) for row in rows})]
        category = filter_columns[1].selectbox("Category", categories)
        outcomes = ["All", *sorted({str(row["outcome"]) for row in rows})]
        outcome = filter_columns[2].selectbox("Outcome", outcomes)
        ticker = filter_columns[3].text_input("Ticker").strip().upper()
        selected_dates = filter_columns[4].date_input(
            "Date range", value=(date.today() - timedelta(days=7), date.today()),
        )
        if isinstance(selected_dates, tuple) and len(selected_dates) == 2:
            start_date, end_date = selected_dates
        else:
            start_date = end_date = selected_dates if isinstance(selected_dates, date) else date.today()
        filtered = []
        for row in rows:
            row_date = str(row.get("last_seen_utc") or "")[:10]
            if priority != "All" and row.get("priority") != priority:
                continue
            if category != "All" and row.get("category") != category:
                continue
            if outcome != "All" and row.get("outcome") != outcome:
                continue
            if ticker and ticker not in (row.get("affected_assets") or []):
                continue
            if row_date and not (start_date.isoformat() <= row_date <= end_date.isoformat()):
                continue
            filtered.append(row)
        display = [
            {
                "Time (UTC)": row["last_seen_utc"],
                "Priority": row["priority"],
                "Category": row["category"],
                "Ticker": ", ".join(row["affected_assets"]),
                "Impact": row["impact_score"],
                "Confidence": row["confidence"],
                "Reliability": row["data_reliability"],
                "Reason": row["reason"],
                "Suggested Action": row["suggested_action"],
                "Source": row["source"],
                "Outcome": row["outcome"],
                "Occurrences": row["occurrences"],
                "Email": row["email_status"],
            }
            for row in filtered
        ]
        st.dataframe(pd.DataFrame(display), use_container_width=True, hide_index=True, height=650)
    else:
        st.info("The alert engine has no new evidence-triggered alerts. Default action: No Trade.")

    packet_rows = alerts(report)
    if packet_rows:
        with st.expander("Latest hourly packet signals"):
            st.dataframe(pd.DataFrame(packet_rows), use_container_width=True, hide_index=True)
    unavailable = []
    positioning = (report.get("market_data") or {}).get("institutional_positioning") or {}
    if positioning.get("gamma_flip") == UNAVAILABLE:
        unavailable.append("Gamma changes")
    if unavailable:
        st.warning("Data unavailable: " + ", ".join(unavailable) + ".")


def render_research_assistant(report: dict[str, Any]) -> None:
    page_header("Research Assistant", "Fresh multi-source research with source-level evidence and deterministic action gates", report)
    worker = load_research_worker_status()
    conversations = load_research_conversations()
    pending_all = load_pending_research()
    research_stats = load_research_statistics()
    metrics = st.columns(4)
    metrics[0].metric("Research Engine", worker.get("status") or "Data unavailable.")
    metrics[1].metric("Pending", len(pending_all))
    metrics[2].metric("Responses", research_stats.get("responses", 0))
    metrics[3].metric("Last Update", str(worker.get("updated_at_utc") or "Data unavailable.")[11:19])

    controls = st.columns([1, 3])
    if controls[0].button("New chat", use_container_width=True):
        st.session_state["research_conversation_id"] = None
        st.session_state["research_new_chat"] = True
        st.rerun()

    conversation_id = st.session_state.get("research_conversation_id")
    new_chat = bool(st.session_state.get("research_new_chat", False))
    if conversations and not new_chat:
        labels = {
            f"{row['title']} | {str(row['last_active_utc'])[5:16]}": row["id"]
            for row in conversations
        }
        values = list(labels)
        selected_index = next(
            (index for index, label in enumerate(values) if labels[label] == conversation_id), 0
        )
        selected_label = controls[1].selectbox("Conversation", values, index=selected_index, label_visibility="collapsed")
        selected_id = labels[selected_label]
        conversation_id = selected_id
        st.session_state["research_conversation_id"] = selected_id
    elif new_chat:
        controls[1].caption("New research conversation")

    if conversation_id:
        for message in load_research_messages(conversation_id):
            role = "user" if message["role"] == "user" else "assistant"
            with st.chat_message(role):
                st.markdown(message["content"])
        pending = load_pending_research(conversation_id)
        if pending:
            active = pending[0]
            state = "Collecting fresh data and running institutional analysis" if active["status"] == "running" else "Queued for live research"
            st.info(f"{state}. The answer will update automatically.")
        latest = load_latest_research_response(conversation_id)
        if latest:
            with st.expander("Evidence ledger", expanded=False):
                source_rows = [
                    {
                        "ID": row.get("source_id"), "Provider": row.get("provider"),
                        "Dataset": row.get("dataset"), "Ticker": row.get("symbol"),
                        "Status": row.get("status"), "Freshness": row.get("cache_status"),
                        "Fetched (UTC)": row.get("fetched_at_utc"), "Reliability": row.get("reliability"),
                    }
                    for row in latest.get("sources") or []
                ]
                st.dataframe(pd.DataFrame(source_rows), use_container_width=True, hide_index=True, height=360)
                errors = (latest.get("packet") or {}).get("collection_errors") or []
                if errors:
                    st.warning(f"{len(errors)} source call(s) failed or degraded. Failed metrics remain unavailable.")
    else:
        st.markdown(
            '<div class="desk-band"><strong>New research session</strong><br>'
            'Awaiting research question.</div>',
            unsafe_allow_html=True,
        )

    question = st.chat_input("Analyze NVDA, compare NVDA vs AVGO, or ask what changed for PLTR")
    if question:
        try:
            conversation_id, _ = submit_question(question, conversation_id)
            st.session_state["research_conversation_id"] = conversation_id
            st.session_state["research_new_chat"] = False
            st.rerun()
        except ValueError as exc:
            st.error(str(exc))


def render_settings(report: dict[str, Any]) -> None:
    page_header("Settings", "Local configuration, watchlists, scheduler cadence, theme, and credentials", report)
    current = load_settings()
    dashboard = load_dashboard_settings()
    st.subheader("Delivery And Runtime")
    with st.form("runtime_settings"):
        email = st.text_input("Report email", value=current["smtp"]["to_addresses"][0])
        interval = st.number_input("Scheduler interval (minutes)", min_value=15, max_value=1440, value=int(current["scheduler"]["interval_minutes"]), step=15)
        theme = st.selectbox("Theme", ["Dark", "Light", "System"], index=["Dark", "Light", "System"].index(dashboard["theme"]))
        apply_task = st.checkbox("Apply scheduler interval immediately", value=True)
        submitted = st.form_submit_button("Save settings", type="primary")
        if submitted:
            try:
                update_runtime_settings(email, int(interval), theme)
                if apply_task:
                    success, detail = reinstall_scheduler()
                    if not success:
                        st.warning(f"Settings saved, but task registration failed: {detail}")
                    else:
                        st.success("Settings saved and scheduler re-registered.")
                else:
                    st.success("Settings saved.")
                st.cache_data.clear()
            except (ValueError, OSError) as exc:
                st.error(str(exc))

    scheduler = cached_scheduler()
    st.subheader("Scheduler Status")
    st.dataframe(pd.DataFrame([scheduler]), use_container_width=True, hide_index=True)

    st.subheader("Watchlists")
    category = st.selectbox("Watchlist category", list(dashboard["watchlists"]), key="settings_watchlist_category")
    st.dataframe(pd.DataFrame({"Ticker": dashboard["watchlists"][category]}), use_container_width=True, hide_index=True, height=260)

    st.subheader("API Keys")
    with st.form("api_keys"):
        replacements = {}
        for label, variable in API_KEY_FIELDS.items():
            replacements[variable] = st.text_input(label, type="password", placeholder="Leave blank to keep current key")
        if st.form_submit_button("Update API keys"):
            try:
                count = update_api_keys(replacements)
                st.success(f"Updated {count} API key(s)." if count else "No API keys changed.")
            except (ValueError, OSError) as exc:
                st.error(str(exc))


PAGES = {
    "Home": render_home,
    "Research Assistant": render_research_assistant,
    "Market Overview": render_market,
    "Watchlists": render_watchlist,
    "Top Opportunities": render_opportunities,
    "News": render_news,
    "Reports": render_reports,
    "Decision Journal": render_journal,
    "API Status": render_api_status,
    "Logs": render_logs,
    "Alerts": render_alerts,
    "Settings": render_settings,
}


def main() -> None:
    dashboard_settings = load_dashboard_settings()
    apply_theme(dashboard_settings["theme"])
    st.sidebar.markdown('<div class="desk-brand">USA Market Desk</div><div class="desk-subtle">Institutional Research Console</div>', unsafe_allow_html=True)
    selected = st.sidebar.radio("Workspace", list(PAGES), label_visibility="collapsed")
    st.sidebar.markdown("---")
    st.sidebar.caption(f"Auto-refresh: {dashboard_settings['refresh_seconds']} seconds")

    if selected == "Settings":
        report, _ = report_data()
        render_settings(report)
        return

    if selected == "Research Assistant":
        @st.fragment(run_every=2)
        def research_content() -> None:
            report, _ = report_data()
            if not report:
                st.error("No completed reports are available.")
                return
            render_research_assistant(report)

        research_content()
        return

    @st.fragment(run_every=dashboard_settings["refresh_seconds"])
    def live_content() -> None:
        report, logs = report_data()
        if not report:
            st.error("No completed reports are available.")
            return
        renderer = PAGES[selected]
        if selected in {"Home", "API Status", "Logs"}:
            renderer(report, logs)
        else:
            renderer(report)

    live_content()


if __name__ == "__main__":
    main()
