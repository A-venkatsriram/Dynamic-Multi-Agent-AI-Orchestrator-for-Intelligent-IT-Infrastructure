"""Enterprise Operations Command Centre for the Dynamic IT Operations Orchestrator.

Run with: streamlit run src/dashboard/app.py
Connects to the FastAPI backend started with: python main.py --api

Pages (8):
  1. Overview
  2. Infrastructure Monitoring
  3. Agent Control Centre
  4. Incident Management
  5. Predictive Intelligence
  6. Remediation Centre
  7. Resource Optimization
  8. Research & Analytics

Every value shown comes from the FastAPI backend (`/api/*`, `/health`,
`/dashboard`). Unavailable data is rendered as N/A. No metrics are hardcoded.
"""

from __future__ import annotations

import html
import json
import os
import time
from collections import Counter
from datetime import datetime, timezone
from typing import Any

import httpx
import pandas as pd
import plotly.graph_objects as go
import streamlit as st

# --------------------------------------------------------------------------- #
# Theme / constants
# --------------------------------------------------------------------------- #
BG_NAVY = "#0b1220"
PANEL = "#111d33"
BORDER = "#22365a"
TEXT = "#e5edf7"
MUTED = "#93a7c4"
BLUE = "#3b82f6"
CYAN = "#22d3ee"
GREEN = "#22c55e"
AMBER = "#f59e0b"
RED = "#ef4444"
ORANGE = "#f97316"

STATUS_COLORS = {
    "healthy": GREEN,
    "resolved": GREEN,
    "closed": GREEN,
    "running": GREEN,
    "active": GREEN,
    "online": GREEN,
    "warning": AMBER,
    "degraded": AMBER,
    "investigating": AMBER,
    "open": AMBER,
    "pending": AMBER,
    "restarting": CYAN,
    "in_progress": CYAN,
    "initializing": CYAN,
    "unhealthy": RED,
    "failed": RED,
    "escalated": RED,
    "critical": RED,
    "blocked": RED,
    "stopped": RED,
    "unknown": MUTED,
}
SEVERITY_COLORS = {
    "P1": RED,
    "P2": ORANGE,
    "P3": AMBER,
    "P4": CYAN,
    "critical": RED,
    "high": ORANGE,
    "medium": AMBER,
    "low": CYAN,
    "unknown": MUTED,
}

st.set_page_config(
    page_title="IT Operations Command Centre",
    page_icon="🛰️",
    layout="wide",
    initial_sidebar_state="expanded",
)

st.markdown(
    """
    <style>
    :root { color-scheme: dark; }
    .stApp {
        background: radial-gradient(1200px 600px at 15% -10%, #132746 0%, rgba(11,18,32,0) 55%),
                    linear-gradient(180deg, #081120 0%, #0b1220 45%, #0c1526 100%);
        color: #e5edf7;
    }
    [data-testid="stSidebar"] {
        background: linear-gradient(180deg, #0a1425 0%, #0c1930 100%);
        border-right: 1px solid #1e2d4a;
    }
    [data-testid="stSidebar"] * { color: #dbe6f5; }
    [data-testid="stMetric"] {
        background: linear-gradient(160deg, #12213a 0%, #0f1a2e 100%);
        border: 1px solid #22365a;
        border-radius: 12px;
        padding: 14px 16px;
        box-shadow: 0 6px 22px rgba(0, 0, 0, 0.28);
    }
    [data-testid="stMetricLabel"] p {
        color: #8fa6c6 !important;
        text-transform: uppercase;
        letter-spacing: 0.05em;
        font-size: 0.70rem !important;
        font-weight: 700;
    }
    [data-testid="stMetricValue"] {
        color: #f0f7ff !important;
        font-weight: 750;
    }
    h1, h2, h3, h4 { color: #f0f7ff !important; letter-spacing: 0.01em; }
    .stMarkdown, p, li, label { color: #dbe6f5; }
    [data-testid="stExpander"] {
        background: #101c30;
        border: 1px solid #22365a;
        border-radius: 10px;
    }
    [data-testid="stDataFrame"] {
        border: 1px solid #22365a;
        border-radius: 10px;
        overflow: hidden;
    }
    hr { border-color: #1e2d4a; }
    .ops-hero {
        border: 1px solid #22365a;
        border-radius: 14px;
        padding: 18px 22px;
        background: linear-gradient(120deg, rgba(17, 32, 58, 0.96), rgba(12, 32, 56, 0.92));
        margin-bottom: 14px;
    }
    .ops-hero h1 { margin: 0; font-size: 1.65rem; }
    .ops-hero p { margin: 6px 0 0 0; color: #9db3d1; font-size: 0.92rem; }
    .ops-badge {
        display: inline-block;
        padding: 2px 10px;
        border-radius: 999px;
        font-size: 0.70rem;
        font-weight: 800;
        letter-spacing: 0.05em;
        border: 1px solid transparent;
        margin-right: 6px;
        white-space: nowrap;
    }
    .ops-good { color: #86efac; background: rgba(34,197,94,0.12); border-color: rgba(34,197,94,0.45); }
    .ops-warn { color: #fcd34d; background: rgba(245,158,11,0.12); border-color: rgba(245,158,11,0.45); }
    .ops-bad { color: #fca5a5; background: rgba(239,68,68,0.12); border-color: rgba(239,68,68,0.45); }
    .ops-muted { color: #cbd5e1; background: rgba(148,163,184,0.12); border-color: rgba(148,163,184,0.40); }
    .ops-meta { color: #8fa6c6; font-size: 0.82rem; }
    code { color: #8be9fd; background: rgba(34,211,238,0.08); }
    </style>
    """,
    unsafe_allow_html=True,
)

API_BASE = os.environ.get("ITOPS_API_URL", "http://127.0.0.1:8000").rstrip("/")
REFRESH_SECONDS = 5
# Auto-refresh is on by default; the environment override exists only so
# automated smoke tests can render a single snapshot without a rerun loop.
_DEFAULT_AUTO_REFRESH = os.environ.get("ITOPS_DISABLE_AUTO_REFRESH", "").strip().lower() not in (
    "1", "true", "yes", "on",
)
AUTO_REFRESH = _DEFAULT_AUTO_REFRESH

PAGES = [
    "Overview",
    "Infrastructure Monitoring",
    "Agent Control Centre",
    "Incident Management",
    "Predictive Intelligence",
    "Remediation Centre",
    "Resource Optimization",
    "Research & Analytics",
]


# --------------------------------------------------------------------------- #
# Formatting / generic helpers
# --------------------------------------------------------------------------- #
def _to_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    if result != result or result in (float("inf"), float("-inf")):
        return None
    return result


def _fmt(value: Any, digits: int = 1, suffix: str = "") -> str:
    number = _to_float(value)
    if number is None:
        return "N/A"
    return f"{number:,.{digits}f}{suffix}"


def _fmt_int(value: Any) -> str:
    if value is None:
        return "N/A"
    try:
        return f"{int(value):,}"
    except (TypeError, ValueError):
        return "N/A"


def _fmt_pct(value: Any, digits: int = 1) -> str:
    """Format a value that is already expressed as percent (0-100)."""
    number = _to_float(value)
    return "N/A" if number is None else f"{number:,.{digits}f}%"


def _fmt_ratio_pct(value: Any, digits: int = 1) -> str:
    """Format a ratio (0-1) as a percentage."""
    number = _to_float(value)
    return "N/A" if number is None else f"{number * 100.0:,.{digits}f}%"


def _fmt_ratio(value: Any, digits: int = 3) -> str:
    number = _to_float(value)
    return "N/A" if number is None else f"{number:.{digits}f}"


def _short_id(value: Any, length: int = 8) -> str:
    if value is None:
        return ""
    text = str(value)
    return text[:length]


def _tags_json(tags: Any) -> str:
    if not tags:
        return ""
    try:
        return json.dumps(tags, sort_keys=True, default=str)
    except Exception:  # noqa: BLE001
        return str(tags)


def _badge_class(value: Any) -> str:
    key = str(value or "unknown").strip().lower()
    if key in {
        "healthy", "resolved", "closed", "running", "active", "online",
        "completed", "success", "measured", "true",
    }:
        return "ops-good"
    if key in {
        "warning", "degraded", "investigating", "open", "pending",
        "in_progress", "restarting", "initializing", "half_open",
    }:
        return "ops-warn"
    if key in {
        "unhealthy", "failed", "escalated", "critical", "blocked",
        "stopped", "error", "open_circuit",
    }:
        return "ops-bad"
    return "ops-muted"


def _badge(value: Any, label: str | None = None) -> str:
    text = str(value if value is not None else "unknown")
    return (
        f'<span class="ops-badge {_badge_class(value)}">'
        f"{html.escape(label if label is not None else text.upper().replace('_', ' '))}"
        f"</span>"
    )


def _status_cell_style(value: Any) -> str:
    color = STATUS_COLORS.get(str(value or "unknown").lower(), MUTED)
    return f"color: {color}; font-weight: 700;"


def _row_status_style(row: pd.Series) -> list[str]:
    styles = [""] * len(row)
    if "Status" in row.index:
        idx = list(row.index).index("Status")
        color = STATUS_COLORS.get(str(row["Status"] or "unknown").lower(), MUTED)
        styles[idx] = f"color: {color}; font-weight: 700;"
    return styles


def _kpi_row(items: list[tuple[Any, ...]]) -> None:
    if not items:
        return
    cols = st.columns(len(items))
    for col, item in zip(cols, items):
        label, value = item[0], item[1]
        help_text = item[2] if len(item) > 2 else None
        with col:
            if help_text:
                st.metric(str(label), str(value), help=str(help_text))
            else:
                st.metric(str(label), str(value))


def _show_table(rows: list[dict[str, Any]], empty_message: str = "No data available") -> None:
    if not rows:
        st.info(empty_message)
        return
    st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True)


def _apply_dark(fig: go.Figure, title: str = "", height: int | None = None) -> go.Figure:
    fig.update_layout(
        template="plotly_dark",
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        font=dict(color=TEXT, family="Inter, system-ui, sans-serif", size=12),
        title=dict(text=title, font=dict(size=15, color=TEXT)),
        margin=dict(l=20, r=20, t=52, b=20),
        legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="right", x=1),
        xaxis=dict(gridcolor="#1e2d4a", linecolor="#2b4064", zerolinecolor="#1e2d4a"),
        yaxis=dict(gridcolor="#1e2d4a", linecolor="#2b4064", zerolinecolor="#1e2d4a"),
    )
    if height is not None:
        fig.update_layout(height=height)
    return fig


def _bar_chart(
    labels: list[Any],
    values: list[Any],
    title: str,
    color_map: dict[str, str] | None = None,
    default_color: str = BLUE,
    horizontal: bool = False,
) -> None:
    clean_labels = [str(l) for l in labels]
    clean_values = [float(_to_float(v) or 0.0) for v in values]
    if not clean_labels or not any(clean_values):
        st.info(f"No data available for {title.lower()}.")
        return
    colors = (
        [color_map.get(label, default_color) for label in clean_labels]
        if color_map
        else default_color
    )
    if horizontal:
        fig = go.Figure(
            go.Bar(
                x=clean_values,
                y=clean_labels,
                orientation="h",
                marker=dict(color=colors),
                text=clean_values,
                textposition="outside",
            )
        )
        fig.update_layout(xaxis_title="Count")
    else:
        fig = go.Figure(
            go.Bar(
                x=clean_labels,
                y=clean_values,
                marker=dict(color=colors),
                text=clean_values,
                textposition="outside",
            )
        )
        fig.update_layout(yaxis_title="Count")
    _apply_dark(fig, title, height=320)
    st.plotly_chart(fig, use_container_width=True)


def _donut_chart(labels: list[str], values: list[Any], title: str, colors: list[str]) -> None:
    clean_values = [float(_to_float(v) or 0.0) for v in values]
    if not any(clean_values):
        st.info(f"No data available for {title.lower()}.")
        return
    fig = go.Figure(
        go.Pie(
            labels=labels,
            values=clean_values,
            hole=0.55,
            marker=dict(colors=colors),
            textinfo="label+percent",
            sort=False,
        )
    )
    _apply_dark(fig, title, height=320)
    fig.update_layout(showlegend=False)
    st.plotly_chart(fig, use_container_width=True)


def _event_rows(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for event in events or []:
        payload = event.get("payload") or {}
        verification = payload.get("verification")
        verified = verification.get("verified") if isinstance(verification, dict) else None
        improved = verification.get("improved") if isinstance(verification, dict) else None
        rows.append({
            "Timestamp (UTC)": event.get("timestamp"),
            "Event Type": event.get("type"),
            "Source": event.get("source"),
            "Incident": _short_id(payload.get("incident_id") or payload.get("id")),
            "Resource": payload.get("resource_id"),
            "Action": payload.get("action") or payload.get("rollback_action"),
            "Success": payload.get("success"),
            "Blocked": payload.get("blocked"),
            "Verified": verified,
            "Improved": improved,
            "Duration (s)": payload.get("duration_seconds"),
            "Message": payload.get("message"),
        })
    return rows


# --------------------------------------------------------------------------- #
# API access
# --------------------------------------------------------------------------- #
def fetch_json(path: str) -> tuple[Any | None, str | None]:
    url = f"{API_BASE}{path}"
    try:
        with httpx.Client(timeout=8.0) as client:
            response = client.get(url)
        if response.status_code != 200:
            return None, f"HTTP {response.status_code} from {path}"
        return response.json(), None
    except Exception as exc:  # noqa: BLE001
        return None, f"{type(exc).__name__}: {exc}"


def _show_api_error(err: str, path: str) -> None:
    st.error(f"Unable to load `{path}` from `{API_BASE}` — {err}")
    st.info(
        "Start the FastAPI backend with `python main.py --api` and confirm the "
        "API Base URL in the sidebar. This page will retry automatically."
    )


# --------------------------------------------------------------------------- #
# Page 1: Overview
# --------------------------------------------------------------------------- #
def page_overview() -> None:
    data, err = fetch_json("/api/overview")
    if err or data is None:
        _show_api_error(err or "empty response", "/api/overview")
        return

    health = data.get("health") or {}
    dash = data.get("dashboard") or {}
    agents = data.get("agents") or []
    infra = dash.get("infrastructure") or {}
    incidents = dash.get("incidents") or {}
    anomalies = dash.get("anomalies") or {}
    predictions = dash.get("failure_predictions") or {}
    remediation = dash.get("remediation") or {}
    opt = dash.get("resource_optimization") or {}
    sla = dash.get("sla") or {}
    event_bus = data.get("event_bus") or {}
    policy = health.get("policy") or {}
    telemetry = health.get("telemetry") or {}

    supervisor_ok = bool(health.get("supervisor_running"))
    st.markdown(
        f"{_badge(health.get('orchestrator', 'unknown'), 'ORCHESTRATOR: ' + str(health.get('orchestrator', 'unknown')).upper())} "
        f"{_badge('running' if supervisor_ok else 'stopped', 'SUPERVISOR: ' + ('RUNNING' if supervisor_ok else 'STOPPED'))} "
        f"{_badge('running' if health.get('tracker_attached') else 'stopped', 'TRACKER: ' + ('ATTACHED' if health.get('tracker_attached') else 'DETACHED'))} "
        f'<span class="ops-meta">Snapshot: {html.escape(str(data.get("generated_at") or "N/A"))}</span>',
        unsafe_allow_html=True,
    )

    _kpi_row([
        ("Total Resources", _fmt_int(infra.get("total_resources"))),
        ("Healthy", _fmt_int(infra.get("healthy_resources"))),
        ("Warning", _fmt_int(infra.get("warning_resources"))),
        ("Unhealthy", _fmt_int(infra.get("unhealthy_resources"))),
        ("Tracked Metric Series", _fmt_int(telemetry.get("series_count"))),
        ("Telemetry Samples", _fmt_int(telemetry.get("sample_count"))),
    ])
    _kpi_row([
        ("Total Incidents", _fmt_int(incidents.get("total"))),
        ("Open", _fmt_int(incidents.get("open"))),
        ("Investigating", _fmt_int(incidents.get("investigating"))),
        ("Resolved", _fmt_int(incidents.get("resolved"))),
        ("Failed", _fmt_int(incidents.get("failed"))),
        ("Escalated", _fmt_int(incidents.get("escalated"))),
    ])
    _kpi_row([
        ("Anomalies Detected", _fmt_int(anomalies.get("total_detected"))),
        ("Predictions", _fmt_int(predictions.get("total"))),
        ("Mean Prediction Probability", _fmt_ratio(predictions.get("probability_mean"))),
        ("Remediation Success Rate", _fmt_pct(remediation.get("success_rate_percent"))),
        ("MTTR", _fmt(sla.get("mean_time_to_resolve_seconds"), 2, " s")),
        ("SLA Adherence", _fmt_pct(sla.get("sla_adherence_percent"))),
    ])
    _kpi_row([
        ("Optimization Recommendations", _fmt_int(opt.get("total_recommendations"))),
        ("Measured Savings", _fmt_pct(opt.get("measured_savings_percent"))),
        ("Estimated Unverified Savings", _fmt_pct(opt.get("estimated_unverified_savings_percent")),
         "Unverified estimates are not measured savings."),
        ("Verified Policy Success Rate", _fmt_ratio_pct(policy.get("verified_success_rate"))),
        ("Event Bus History", _fmt_int(event_bus.get("history_size"))),
        ("Reports Generated", _fmt_int(dash.get("report_count"))),
    ])

    col1, col2, col3 = st.columns(3)
    with col1:
        unknown = max(
            0,
            int(_to_float(infra.get("total_resources")) or 0)
            - sum(
                int(_to_float(infra.get(k)) or 0)
                for k in ("healthy_resources", "warning_resources", "unhealthy_resources")
            ),
        )
        _donut_chart(
            ["Healthy", "Warning", "Unhealthy", "Unknown"],
            [infra.get("healthy_resources"), infra.get("warning_resources"),
             infra.get("unhealthy_resources"), unknown],
            "Infrastructure Health",
            [GREEN, AMBER, RED, MUTED],
        )
    with col2:
        by_state = incidents.get("by_state") or {}
        _bar_chart(
            list(by_state.keys()),
            list(by_state.values()),
            "Incidents by Lifecycle State",
            color_map=STATUS_COLORS,
            default_color=CYAN,
        )
    with col3:
        by_sev = anomalies.get("by_severity") or {}
        _bar_chart(
            list(by_sev.keys()),
            list(by_sev.values()),
            "Anomalies by Severity",
            color_map=SEVERITY_COLORS,
            default_color=AMBER,
        )

    st.subheader("Agent Fleet")
    if agents:
        st.dataframe(
            pd.DataFrame([
                {
                    "Agent": a.get("name"),
                    "Agent ID": a.get("agent_id"),
                    "Status": a.get("status"),
                    "Healthy": a.get("healthy"),
                    "Running": a.get("running"),
                    "Circuit": a.get("circuit_state"),
                    "Consecutive Failures": a.get("consecutive_failures"),
                    "Restarts": a.get("restart_count"),
                    "Events Published": a.get("events_published"),
                    "Events Received": a.get("events_received"),
                    "Seconds Since Last Success": a.get("seconds_since_last_success"),
                    "Last Error": a.get("last_error"),
                }
                for a in agents
            ]),
            use_container_width=True,
            hide_index=True,
        )
    else:
        st.info("No agent health data available.")

    col_a, col_b = st.columns(2)
    with col_a:
        st.subheader("Recent Incidents")
        recent_incidents = data.get("recent_incidents") or []
        _show_table(
            [
                {
                    "ID": _short_id(i.get("id")),
                    "Severity": i.get("severity"),
                    "State": i.get("lifecycle_state"),
                    "Resource": i.get("resource_id"),
                    "Title": i.get("title"),
                    "Created (UTC)": i.get("created_at") or i.get("timestamp"),
                }
                for i in recent_incidents
            ],
            "No incidents recorded yet.",
        )
    with col_b:
        st.subheader("Recent Event Bus Activity")
        _show_table(
            [
                {
                    "Timestamp (UTC)": e.get("timestamp"),
                    "Type": e.get("type"),
                    "Source": e.get("source"),
                    "Summary": e.get("summary"),
                }
                for e in (data.get("recent_events") or [])
            ],
            "No recent events.",
        )

    with st.expander("Data provenance & integrity notes"):
        st.json(dash.get("data_sources") or {})
        st.caption(
            "All figures are computed from live in-memory simulation state exposed by the "
            "FastAPI backend. Prediction accuracy against verified failures is unavailable "
            "live (N/A) and is evaluated only in the offline Research & Analytics report."
        )


# --------------------------------------------------------------------------- #
# Page 2: Infrastructure Monitoring
# --------------------------------------------------------------------------- #
def _latest_point(resource: dict[str, Any], metric_name: str) -> dict[str, Any]:
    latest = resource.get("latest") or {}
    point = latest.get(metric_name)
    return point if isinstance(point, dict) else {}


def page_infrastructure() -> None:
    data, err = fetch_json("/api/infrastructure")
    if err or data is None:
        _show_api_error(err or "empty response", "/api/infrastructure")
        return

    summary = data.get("summary") or {}
    resources = data.get("resources") or []
    telemetry = data.get("telemetry") or {}
    thresholds = data.get("thresholds") or {}
    st.caption(f"Snapshot (UTC): {data.get('generated_at')}")

    _kpi_row([
        ("Total Resources", _fmt_int(summary.get("total_resources"))),
        ("Healthy", _fmt_int(summary.get("healthy_resources"))),
        ("Warning", _fmt_int(summary.get("warning_resources"))),
        ("Unhealthy", _fmt_int(summary.get("unhealthy_resources"))),
        ("Tracked Resources (telemetry)", _fmt_int(telemetry.get("resources_with_metrics"))),
        ("Telemetry Samples", _fmt_int(telemetry.get("sample_count"))),
    ])

    if not resources:
        st.info(
            "No infrastructure resources are registered yet. Ensure the monitoring agent "
            "is running and telemetry has been collected."
        )
        return

    statuses = sorted({str(r.get("status") or "unknown") for r in resources})
    resource_types = sorted({str(r.get("resource_type") or "unknown") for r in resources})
    c1, c2, c3 = st.columns([2, 2, 3])
    sel_status = c1.multiselect("Status", statuses, default=statuses, key="infra_status_filter")
    sel_type = c2.multiselect("Resource type", resource_types, default=resource_types,
                              key="infra_type_filter")
    search = c3.text_input("Search resource ID, region, owner", key="infra_search").strip().lower()

    filtered = []
    for r in resources:
        if sel_status and str(r.get("status") or "unknown") not in sel_status:
            continue
        if sel_type and str(r.get("resource_type") or "unknown") not in sel_type:
            continue
        haystack = " ".join(str(r.get(k) or "") for k in ("resource_id", "region", "owner", "provider")).lower()
        if search and search not in haystack:
            continue
        filtered.append(r)

    rows = []
    for r in filtered:
        latest_times = [
            str(p.get("timestamp")) for p in (r.get("latest") or {}).values()
            if isinstance(p, dict) and p.get("timestamp")
        ]
        rows.append({
            "Resource ID": r.get("resource_id"),
            "Type": r.get("resource_type"),
            "Provider": r.get("provider"),
            "Region": r.get("region"),
            "Owner": r.get("owner"),
            "Criticality": r.get("criticality"),
            "Status": r.get("status"),
            "CPU %": _to_float(_latest_point(r, "cpu_utilization").get("value")),
            "Memory %": _to_float(_latest_point(r, "memory_utilization").get("value")),
            "Disk %": _to_float(_latest_point(r, "disk_utilization").get("value")),
            "Network In (B)": _to_float(_latest_point(r, "network_in_bytes").get("value")),
            "Network Out (B)": _to_float(_latest_point(r, "network_out_bytes").get("value")),
            "Updated (UTC)": max(latest_times) if latest_times else None,
        })

    st.subheader("Resource Inventory & Latest Telemetry")
    if not rows:
        st.info("No resources match the current filters.")
    else:
        df = pd.DataFrame(rows)
        styled = df.style.apply(_row_status_style, axis=1).format(
            {"CPU %": "{:.1f}", "Memory %": "{:.1f}", "Disk %": "{:.1f}",
             "Network In (B)": "{:,.0f}", "Network Out (B)": "{:,.0f}"},
            na_rep="N/A",
        )
        st.dataframe(styled, use_container_width=True, hide_index=True)

    st.subheader("Utilization Comparison")
    if filtered:
        fig = go.Figure()
        for metric_name, label, color in (
            ("cpu_utilization", "CPU %", BLUE),
            ("memory_utilization", "Memory %", CYAN),
            ("disk_utilization", "Disk %", AMBER),
        ):
            values = [_to_float(_latest_point(r, metric_name).get("value")) for r in filtered]
            if any(v is not None for v in values):
                fig.add_bar(
                    name=label,
                    x=[r.get("resource_id") for r in filtered],
                    y=[v if v is not None else 0.0 for v in values],
                    marker_color=color,
                )
        if fig.data:
            fig.update_layout(barmode="group", yaxis_title="Percent")
            _apply_dark(fig, "Latest Resource Utilization", height=360)
            st.plotly_chart(fig, use_container_width=True)
        else:
            st.info("No utilization metrics captured for the filtered resources.")
    else:
        st.info("No resources match the current filters.")

    st.subheader("Metric Time Series")
    metric_options = sorted({
        metric for r in resources for metric in (r.get("series") or {}).keys()
    })
    if not metric_options:
        st.info("No time-series telemetry has been captured yet.")
    else:
        c1, c2 = st.columns(2)
        metric = c1.selectbox("Metric", metric_options, key="infra_metric_ts")
        candidates = [
            r for r in resources if (r.get("series") or {}).get(metric)
        ]
        rid = c2.selectbox(
            "Resource",
            [r.get("resource_id") for r in candidates],
            key="infra_resource_ts",
        )
        resource = next((r for r in candidates if r.get("resource_id") == rid), None)
        points = sorted(
            ((resource or {}).get("series") or {}).get(metric) or [],
            key=lambda p: str(p.get("timestamp") or ""),
        )
        if not points:
            st.info("No series data for this resource/metric.")
        else:
            fig = go.Figure(
                go.Scatter(
                    x=[p.get("timestamp") for p in points],
                    y=[p.get("value") for p in points],
                    mode="lines+markers",
                    line=dict(color=CYAN, width=2),
                    marker=dict(size=4, color=CYAN),
                    name=metric,
                )
            )
            metric_thresholds = thresholds.get(metric) or {}
            for level, color in (("warning", AMBER), ("critical", RED)):
                value = _to_float(metric_thresholds.get(level))
                if value is not None:
                    fig.add_hline(
                        y=value, line_dash="dot", line_color=color,
                        annotation_text=f"{level}: {value:g}", annotation_font_color=color,
                    )
            fig.update_layout(yaxis_title=metric, xaxis_title="Timestamp (UTC)")
            _apply_dark(fig, f"{metric} on {rid}", height=360)
            st.plotly_chart(fig, use_container_width=True)

    with st.expander("Alert thresholds"):
        threshold_rows = [
            {
                "Metric": key,
                "Warning": (val or {}).get("warning"),
                "Critical": (val or {}).get("critical"),
            }
            for key, val in thresholds.items()
            if isinstance(val, dict)
        ]
        _show_table(threshold_rows, "No thresholds configured.")


# --------------------------------------------------------------------------- #
# Page 3: Agent Control Centre
# --------------------------------------------------------------------------- #
def page_agents() -> None:
    data, err = fetch_json("/api/agents")
    if err or data is None:
        _show_api_error(err or "empty response", "/api/agents")
        return

    agents = data.get("agents") or []
    counts = data.get("status_counts") or {}
    event_bus = data.get("event_bus") or {}
    st.caption(
        f"Snapshot (UTC): {data.get('generated_at')} · Orchestrator: "
        f"{data.get('orchestrator')} · Supervisor running: {data.get('supervisor_running')}"
    )

    _kpi_row([
        ("Agents", _fmt_int(len(agents))),
        ("Healthy", _fmt_int(counts.get("healthy"))),
        ("Degraded", _fmt_int(counts.get("degraded"))),
        ("Unhealthy", _fmt_int(counts.get("unhealthy"))),
        ("Stopped", _fmt_int(counts.get("stopped"))),
        ("Restarting", _fmt_int(counts.get("restarting"))),
    ])
    _kpi_row([
        ("Supervisor", "RUNNING" if data.get("supervisor_running") else "STOPPED"),
        ("Event Bus History", _fmt_int(event_bus.get("history_size"))),
        ("Bus Subscribers", _fmt_int(event_bus.get("subscriber_count"))),
        ("Pending Bus Tasks", _fmt_int(event_bus.get("pending_tasks"))),
    ])

    st.subheader("Agent Fleet Status")
    _show_table(
        [
            {
                "Name": a.get("name"),
                "Agent ID": a.get("agent_id"),
                "Status": a.get("status"),
                "Healthy": a.get("healthy"),
                "Running": a.get("running"),
                "Circuit": a.get("circuit_state"),
                "Circuit Failures": a.get("circuit_failures"),
                "Consecutive Failures": a.get("consecutive_failures"),
                "Restarts": a.get("restart_count"),
                "Restart In Progress": a.get("restart_in_progress"),
                "Events Published": a.get("events_published"),
                "Events Received": a.get("events_received"),
                "Seconds Since Last Success": a.get("seconds_since_last_success"),
                "Last Successful Tick (UTC)": a.get("last_successful_tick"),
                "Subscriptions": a.get("subscriptions"),
                "Last Error": a.get("last_error"),
            }
            for a in agents
        ],
        "No agents reported.",
    )

    event_counts = event_bus.get("event_counts") or {}
    st.subheader("Event Bus Throughput by Type")
    if event_counts:
        ordered = sorted(event_counts.items(), key=lambda kv: kv[1])
        _bar_chart(
            [k for k, _ in ordered],
            [v for _, v in ordered],
            "Event Bus Events by Type",
            default_color=CYAN,
            horizontal=True,
        )
    else:
        st.info("No events have been published yet.")

    st.subheader("Agent Detail")
    base_keys = {
        "agent_id", "name", "status", "healthy", "running", "circuit_state",
        "circuit_failures", "consecutive_failures", "restart_count",
        "restart_in_progress", "events_published", "events_received",
        "seconds_since_last_success", "last_successful_tick", "started_at",
        "last_error", "subscriptions", "health_history",
    }
    for agent in agents:
        label = f"{agent.get('name')} · {agent.get('agent_id')} · {str(agent.get('status')).upper()}"
        with st.expander(label):
            st.markdown(
                f"{_badge(agent.get('status'))} "
                f"<span class='ops-meta'>started: {html.escape(str(agent.get('started_at') or 'N/A'))} · "
                f"last success: {html.escape(str(agent.get('last_successful_tick') or 'N/A'))}</span>",
                unsafe_allow_html=True,
            )
            _kpi_row([
                ("Running", str(agent.get("running"))),
                ("Circuit", str(agent.get("circuit_state") or "N/A")),
                ("Consecutive Failures", _fmt_int(agent.get("consecutive_failures"))),
                ("Restart Count", _fmt_int(agent.get("restart_count"))),
                ("Events Published", _fmt_int(agent.get("events_published"))),
                ("Events Received", _fmt_int(agent.get("events_received"))),
            ])
            if agent.get("last_error"):
                st.warning(f"Last error: {agent.get('last_error')}")
            remaining = {
                k: v for k, v in agent.items()
                if k not in base_keys and v not in (None, {}, [])
            }
            if remaining:
                st.json(remaining)
            history = agent.get("health_history") or []
            if history:
                st.caption("Recent health transitions")
                st.dataframe(pd.DataFrame(history), use_container_width=True, hide_index=True)
            else:
                st.caption("No health transitions recorded.")


# --------------------------------------------------------------------------- #
# Page 4: Incident Management
# --------------------------------------------------------------------------- #
def page_incidents() -> None:
    data, err = fetch_json("/api/incidents")
    if err or data is None:
        _show_api_error(err or "empty response", "/api/incidents")
        return

    incidents = data.get("incidents") or []
    summary = data.get("summary") or {}
    sla = data.get("sla") or {}
    st.caption(f"Snapshot (UTC): {data.get('generated_at')}")

    _kpi_row([
        ("Total Incidents", _fmt_int(summary.get("total_incidents"))),
        ("Open", _fmt_int(summary.get("open"))),
        ("Investigating", _fmt_int(summary.get("investigating"))),
        ("In Progress", _fmt_int(summary.get("in_progress"))),
        ("Resolved", _fmt_int(summary.get("resolved"))),
        ("Failed", _fmt_int(summary.get("failed"))),
        ("Escalated", _fmt_int(summary.get("escalated"))),
    ])
    _kpi_row([
        ("MTTR", _fmt(sla.get("mean_time_to_resolve_seconds"), 2, " s")),
        ("SLA Target", _fmt(sla.get("sla_target_seconds"), 2, " s")),
        ("SLA Adherence", _fmt_pct(sla.get("sla_adherence_percent"))),
        ("Resolved Samples", _fmt_int(sla.get("resolved_sample_size"))),
        ("Resolved Within SLA", _fmt_int(sla.get("resolved_within_sla"))),
    ])

    if not incidents:
        st.info(
            "No incidents have been created yet. Incidents are created when high-confidence "
            "failure predictions target critical resources."
        )
        return

    severity_counts = summary.get("by_severity") or dict(Counter(str(i.get("severity")) for i in incidents))
    state_counts = summary.get("by_state") or dict(Counter(str(i.get("lifecycle_state")) for i in incidents))
    c1, c2 = st.columns(2)
    with c1:
        _bar_chart(
            list(severity_counts.keys()), list(severity_counts.values()),
            "Incidents by Severity", color_map=SEVERITY_COLORS, default_color=BLUE,
        )
    with c2:
        _bar_chart(
            list(state_counts.keys()), list(state_counts.values()),
            "Incidents by State", color_map=STATUS_COLORS, default_color=CYAN,
        )

    severities = sorted({str(i.get("severity") or "unknown") for i in incidents})
    states = sorted({str(i.get("lifecycle_state") or "unknown") for i in incidents})
    c1, c2, c3 = st.columns([2, 2, 3])
    sel_sev = c1.multiselect("Severity", severities, default=severities, key="inc_sev_filter")
    sel_state = c2.multiselect("Lifecycle State", states, default=states, key="inc_state_filter")
    search = c3.text_input("Search resource, title, failure category", key="inc_search").strip().lower()

    filtered = []
    for inc in incidents:
        if sel_sev and str(inc.get("severity") or "unknown") not in sel_sev:
            continue
        if sel_state and str(inc.get("lifecycle_state") or "unknown") not in sel_state:
            continue
        haystack = " ".join(
            str(inc.get(k) or "")
            for k in ("resource_id", "title", "failure_category", "description")
        ).lower()
        if search and search not in haystack:
            continue
        filtered.append(inc)

    st.subheader("Incidents")
    _show_table(
        [
            {
                "ID": _short_id(inc.get("id")),
                "Severity": inc.get("severity"),
                "State": inc.get("lifecycle_state"),
                "Resource": inc.get("resource_id"),
                "Failure Category": inc.get("failure_category"),
                "Title": inc.get("title"),
                "Action": inc.get("remediation_action"),
                "Escalation": inc.get("escalation_level"),
                "Approval Required": inc.get("requires_approval"),
                "Created (UTC)": inc.get("created_at") or inc.get("timestamp"),
                "Resolved (UTC)": inc.get("resolved_at"),
                "MTTR (s)": inc.get("mttr_seconds"),
            }
            for inc in filtered
        ],
        "No incidents match the current filters.",
    )

    if filtered:
        st.subheader("Incident Inspector")
        id_map = {inc.get("id"): inc for inc in filtered}
        selected_id = st.selectbox(
            "Select incident",
            list(id_map.keys()),
            format_func=lambda i: f"{_short_id(i)} · {id_map[i].get('severity')} · "
                                  f"{id_map[i].get('lifecycle_state')} · {id_map[i].get('title')}",
            key="inc_selected",
        )
        inc = id_map.get(selected_id) or {}
        st.markdown(
            f"{_badge(inc.get('severity'))} {_badge(inc.get('lifecycle_state'))} "
            f"<span class='ops-meta'>id: {html.escape(str(inc.get('id') or 'N/A'))}</span>",
            unsafe_allow_html=True,
        )
        _kpi_row([
            ("Resource", str(inc.get("resource_id") or "N/A")),
            ("Resource Type", str(inc.get("resource_type") or "N/A")),
            ("Failure Category", str(inc.get("failure_category") or "N/A")),
            ("Remediation Action", str(inc.get("remediation_action") or "N/A")),
            ("Escalation Level", _fmt_int(inc.get("escalation_level"))),
            ("MTTR (s)", _fmt(inc.get("mttr_seconds"), 2)),
        ])
        st.write(f"**Title:** {inc.get('title')}")
        st.write(f"**Description:** {inc.get('description')}")
        st.caption(
            f"Created: {inc.get('created_at') or inc.get('timestamp')} · "
            f"Resolved: {inc.get('resolved_at') or 'N/A'} · "
            f"Requires approval: {inc.get('requires_approval')}"
        )
        timeline = inc.get("timeline") or []
        st.markdown("**Timeline**")
        _show_table(
            [
                {
                    "Timestamp (UTC)": ev.get("timestamp"),
                    "State": ev.get("state"),
                    "Description": ev.get("description"),
                    "Actor": ev.get("actor"),
                    "Metadata": _tags_json(ev.get("metadata")),
                }
                for ev in timeline
            ],
            "No timeline events recorded.",
        )
        with st.expander("Tags & identifiers"):
            st.json({
                "id": inc.get("id"),
                "correlation_id": inc.get("correlation_id"),
                "prediction_id": inc.get("prediction_id"),
                "tags": inc.get("tags") or {},
            })


# --------------------------------------------------------------------------- #
# Page 5: Predictive Intelligence
# --------------------------------------------------------------------------- #
def page_predictions() -> None:
    data, err = fetch_json("/api/predictions")
    if err or data is None:
        _show_api_error(err or "empty response", "/api/predictions")
        return

    anomalies = data.get("anomalies") or {}
    predictions = data.get("predictions") or {}
    model = data.get("model") or {}
    st.caption(f"Snapshot (UTC): {data.get('generated_at')}")

    _kpi_row([
        ("Anomalies Detected", _fmt_int(anomalies.get("total_detected"))),
        ("Anomalies (24h)", _fmt_int(anomalies.get("recent_24h"))),
        ("Predictions", _fmt_int(predictions.get("total"))),
        ("Predictions (24h)", _fmt_int(predictions.get("recent_24h"))),
        ("Mean Prediction Probability", _fmt_ratio(predictions.get("probability_mean"))),
        ("Matched With Remediation", _fmt_int(predictions.get("matched_with_remediation"))),
    ])

    col1, col2, col3 = st.columns(3)
    with col1:
        _bar_chart(
            list((anomalies.get("by_severity") or {}).keys()),
            list((anomalies.get("by_severity") or {}).values()),
            "Anomalies by Severity", color_map=SEVERITY_COLORS, default_color=AMBER,
        )
    with col2:
        _bar_chart(
            list((anomalies.get("by_metric") or {}).keys()),
            list((anomalies.get("by_metric") or {}).values()),
            "Anomalies by Metric", default_color=CYAN,
        )
    with col3:
        _bar_chart(
            list((predictions.get("by_failure_type") or {}).keys()),
            list((predictions.get("by_failure_type") or {}).values()),
            "Predictions by Failure Type", default_color=BLUE,
        )

    st.subheader("Model Status")
    if not model:
        st.info("Predictive model telemetry is unavailable.")
    else:
        _kpi_row([
            ("Agent Status", str(model.get("status") or "N/A")),
            ("Predictions Made", _fmt_int(model.get("predictions_made"))),
            ("Predictions Suppressed", _fmt_int(model.get("predictions_suppressed"))),
            ("Training Samples", _fmt_int(model.get("samples"))),
            ("Classifier Trained", str(model.get("clf_trained"))),
            ("Isolation Forest Trained", str(model.get("iso_forest_trained"))),
        ])
        _kpi_row([
            ("Failure Threshold", _fmt_ratio(model.get("failure_threshold"), 2)),
            ("Prediction Cooldown (s)", _fmt(model.get("prediction_cooldown_seconds"), 1)),
            ("Trained On", _fmt_int(model.get("trained_on"))),
        ])
        if model.get("note"):
            st.caption(str(model.get("note")))

        evaluation = model.get("evaluation") or {}
        st.markdown("**Model Evaluation (temporal hold-out)**")
        if not evaluation:
            st.info(
                "No out-of-sample evaluation yet. It becomes available after enough "
                "samples are collected and the model retrains."
            )
        else:
            _kpi_row([
                ("Accuracy (ratio 0-1)", _fmt_ratio(evaluation.get("accuracy"))),
                ("Precision (ratio 0-1)", _fmt_ratio(evaluation.get("precision"))),
                ("Recall (ratio 0-1)", _fmt_ratio(evaluation.get("recall"))),
                ("F1 Score (ratio 0-1)", _fmt_ratio(evaluation.get("f1_score"))),
                ("ROC-AUC", _fmt_ratio(evaluation.get("roc_auc"))),
                ("Test Samples", _fmt_int(evaluation.get("test_samples"))),
            ])
            cm = evaluation.get("confusion_matrix") or {}
            c1, c2 = st.columns([2, 3])
            with c1:
                st.dataframe(
                    pd.DataFrame([
                        {"Actual": "Fault (1)", "Predicted Normal (0)": cm.get("fn"),
                         "Predicted Fault (1)": cm.get("tp")},
                        {"Actual": "Normal (0)", "Predicted Normal (0)": cm.get("tn"),
                         "Predicted Fault (1)": cm.get("fp")},
                    ]),
                    use_container_width=True,
                    hide_index=True,
                )
            with c2:
                st.caption(
                    f"Samples: {evaluation.get('sample_count')} total · "
                    f"{evaluation.get('train_samples')} train · "
                    f"{evaluation.get('test_samples')} test · "
                    f"label source: {evaluation.get('label_source')} · "
                    f"out-of-sample temporal split (no leakage)"
                )
                st.info(
                    "Live prediction accuracy against verified incident ground truth is "
                    "unavailable (N/A). These model metrics use rule-derived weak labels "
                    "on a time-ordered hold-out split and are not incident outcomes."
                )

        feature_importance = model.get("feature_importance")
        if isinstance(feature_importance, dict) and feature_importance:
            st.markdown("**Feature Importance (normalized |coefficient|)**")
            ordered = sorted(
                feature_importance.items(), key=lambda kv: _to_float(kv[1]) or 0.0, reverse=True
            )[:12][::-1]
            fig = go.Figure(
                go.Bar(
                    x=[_to_float(v) or 0.0 for _, v in ordered],
                    y=[k for k, _ in ordered],
                    orientation="h",
                    marker_color=CYAN,
                )
            )
            fig.update_layout(xaxis_title="Importance")
            _apply_dark(fig, "Logistic Regression Feature Importance", height=360)
            st.plotly_chart(fig, use_container_width=True)

    st.subheader("Recent Anomalies")
    _show_table(
        [
            {
                "Timestamp (UTC)": a.get("timestamp"),
                "Resource": a.get("resource_id"),
                "Metric": a.get("metric_name") or a.get("name"),
                "Value": a.get("value"),
                "Expected": a.get("expected_value"),
                "Severity": a.get("severity"),
                "Description": a.get("description"),
            }
            for a in (data.get("recent_anomalies") or [])
        ],
        "No anomalies recorded yet.",
    )

    st.subheader("Recent Failure Predictions")
    pred_rows = []
    for p in data.get("recent_predictions") or []:
        tags = p.get("tags") if isinstance(p.get("tags"), dict) else {}
        pred_rows.append({
            "Timestamp (UTC)": p.get("timestamp") or tags.get("timestamp"),
            "Resource": p.get("resource_id"),
            "Failure Type": p.get("failure_type"),
            "Probability (calibrated)": _fmt_ratio(p.get("probability")),
            "Confidence": _fmt_ratio(p.get("confidence")),
            "Anomaly Score": tags.get("anomaly_score", "N/A"),
            "Probability Source": tags.get("probability_source"),
            "Severity": tags.get("severity"),
            "Horizon (min)": p.get("horizon_minutes"),
            "Contributing Metrics": ", ".join(p.get("contributing_metrics") or []),
        })
    _show_table(pred_rows, "No failure predictions recorded yet.")
    st.caption(
        "Probability is a calibrated failure probability; confidence is evidence agreement; "
        "anomaly score is the unsupervised Isolation Forest score (0 normal – 1 anomalous)."
    )


# --------------------------------------------------------------------------- #
# Page 6: Remediation Centre
# --------------------------------------------------------------------------- #
def page_remediation() -> None:
    data, err = fetch_json("/api/remediation")
    if err or data is None:
        _show_api_error(err or "empty response", "/api/remediation")
        return

    summary = data.get("summary") or {}
    health = data.get("health") or {}
    policy = data.get("policy") or {}
    st.caption(f"Snapshot (UTC): {data.get('generated_at')}")
    if data.get("note"):
        st.info(str(data.get("note")))

    _kpi_row([
        ("Remediations", _fmt_int(summary.get("total"))),
        ("Executed", _fmt_int(summary.get("executed"))),
        ("Successes", _fmt_int(summary.get("successes"))),
        ("Failures", _fmt_int(summary.get("failures"))),
        ("Blocked", _fmt_int(summary.get("blocked"))),
        ("Verified", _fmt_int(summary.get("verified"))),
        ("Success Rate", _fmt_pct(summary.get("success_rate_percent"))),
    ])
    _kpi_row([
        ("Execution Attempts", _fmt_int(health.get("execution_attempts"))),
        ("Execution Successes", _fmt_int(health.get("execution_successes"))),
        ("Verifications Performed", _fmt_int(health.get("verifications_performed"))),
        ("Verification Passed", _fmt_int(health.get("verification_passed"))),
        ("Active Remediations", _fmt_int(health.get("active_remediations"))),
        ("Escalations", _fmt_int(health.get("escalations"))),
        ("Rollback Events", _fmt_int(summary.get("rollbacks"))),
        ("Rollback Successes", _fmt_int(summary.get("rollback_successes"))),
    ])

    st.markdown("**Approval & Safety Gates**")
    c1, c2 = st.columns(2)
    with c1:
        st.caption("Allowlisted actions")
        actions = data.get("allowlisted_actions") or []
        st.markdown(" ".join(f"`{a}`" for a in actions) if actions else "N/A")
    with c2:
        st.caption("High-impact actions requiring approval on critical resources")
        high = data.get("high_impact_actions") or []
        st.markdown(" ".join(f"`{a}`" for a in high) if high else "N/A")

    st.subheader("Adaptive Decision Policy")
    _kpi_row([
        ("Verified Outcomes", _fmt_int(policy.get("verified_outcomes"))),
        ("Unverified Outcomes", _fmt_int(policy.get("unverified_outcomes"))),
        ("Total Outcomes", _fmt_int(policy.get("total_outcomes"))),
        ("Verified Success Rate", _fmt_ratio_pct(policy.get("verified_success_rate"))),
        ("Overall Success Rate", _fmt_ratio_pct(policy.get("overall_success_rate"))),
        ("Tracked Combinations", _fmt_int(policy.get("tracked_combinations"))),
    ])
    st.caption(
        "Only verified post-remediation outcomes shift policy weights. Blocked actions are "
        "logged as unverified and never affect weights."
    )
    policy_actions = policy.get("by_action") or {}
    if policy_actions:
        st.dataframe(
            pd.DataFrame([
                {
                    "Action": action,
                    "Verified Success Rate": _fmt_ratio_pct(details.get("verified_success_rate")),
                    "Overall Success Rate": _fmt_ratio_pct(details.get("success_rate")),
                }
                for action, details in policy_actions.items()
                if isinstance(details, dict)
            ]),
            use_container_width=True,
            hide_index=True,
        )
    blocked_actions = policy.get("blocked_actions") or {}
    with st.expander("Blocked action contexts"):
        if blocked_actions:
            st.json(blocked_actions)
        else:
            st.caption("No actions are currently blocked.")

    c1, c2 = st.columns(2)
    with c1:
        _bar_chart(
            list((summary.get("by_action") or {}).keys()),
            list((summary.get("by_action") or {}).values()),
            "Remediations by Action", default_color=BLUE,
        )
    with c2:
        _bar_chart(
            ["Successes", "Failures", "Blocked", "Verified"],
            [summary.get("successes"), summary.get("failures"),
             summary.get("blocked"), summary.get("verified")],
            "Remediation Outcomes",
            color_map={"Successes": GREEN, "Failures": RED, "Blocked": AMBER, "Verified": CYAN},
            default_color=CYAN,
        )

    st.subheader("Recent Remediations")
    rem_rows = []
    for r in data.get("recent_remediations") or []:
        verification = r.get("verification") if isinstance(r.get("verification"), dict) else {}
        rem_rows.append({
            "Timestamp (UTC)": r.get("timestamp"),
            "Incident": _short_id(r.get("incident_id")),
            "Resource": r.get("resource_id"),
            "Action": r.get("action"),
            "Success": r.get("success"),
            "Blocked": r.get("blocked", False),
            "Execution OK": r.get("execution_ok"),
            "Verified": verification.get("verified"),
            "Improved": verification.get("improved"),
            "Verification Reason": verification.get("reason"),
            "Duration (s)": r.get("duration_seconds"),
            "Failure Type": r.get("failure_type"),
            "Message": r.get("message"),
        })
    _show_table(rem_rows, "No remediations have been attempted yet.")

    st.subheader("Rollback Events")
    rollback_rows = [
        {
            "Timestamp (UTC)": r.get("timestamp"),
            "Incident": _short_id(r.get("incident_id")),
            "Resource": r.get("resource_id"),
            "Action": r.get("action"),
            "Rollback Action": r.get("rollback_action"),
            "Success": r.get("success"),
            "Message": r.get("message"),
        }
        for r in (data.get("rollback_events") or [])
    ]
    _show_table(rollback_rows, "No rollback events recorded.")

    st.subheader("Recent Remediation Event Stream")
    events = data.get("recent_events") or []
    _show_table(_event_rows(events), "No remediation events recorded.")
    with st.expander("Raw remediation events"):
        st.json(events[-20:])


# --------------------------------------------------------------------------- #
# Page 7: Resource Optimization
# --------------------------------------------------------------------------- #
def page_optimization() -> None:
    data, err = fetch_json("/api/optimization")
    if err or data is None:
        _show_api_error(err or "empty response", "/api/optimization")
        return

    summary = data.get("summary") or {}
    recommendations = data.get("recommendations") or []
    telemetry = data.get("telemetry") or {}
    st.caption(f"Snapshot (UTC): {data.get('generated_at')}")
    if data.get("savings_note"):
        st.warning(str(data.get("savings_note")))

    measured_recommendations = sum(
        1 for r in recommendations if r.get("savings_measured")
    )
    _kpi_row([
        ("Recommendations", _fmt_int(summary.get("total_recommendations"))),
        ("Tracked Resources", _fmt_int(summary.get("tracked_resources"))),
        ("Telemetry Samples", _fmt_int(telemetry.get("sample_count"))),
        ("Measured Recommendations", _fmt_int(measured_recommendations)),
        ("Measured Savings", _fmt_pct(summary.get("measured_savings_percent"))),
        ("Estimated Unverified Savings", _fmt_pct(summary.get("estimated_unverified_savings_percent")),
         "Estimated savings are unverified until measured after optimization."),
    ])

    by_decision = summary.get("by_decision") or {}
    if by_decision:
        _bar_chart(
            list(by_decision.keys()), list(by_decision.values()),
            "Recommendations by Decision", default_color=CYAN,
        )
    else:
        st.info("No optimization recommendations have been generated yet.")

    if not recommendations:
        return

    decisions = sorted({str(r.get("decision") or "unknown") for r in recommendations})
    selected_decisions = st.multiselect(
        "Filter by decision", decisions, default=decisions, key="opt_decision_filter"
    )
    filtered = [
        r for r in recommendations
        if str(r.get("decision") or "unknown") in selected_decisions
    ]

    st.subheader("Optimization Recommendations")
    opt_rows = []
    for r in filtered:
        opt_rows.append({
            "Resource": r.get("resource_id"),
            "Decision": r.get("decision"),
            "Current CPU %": _to_float(r.get("current_cpu")),
            "Current Memory %": _to_float(r.get("current_memory")),
            "Current Disk %": _to_float(r.get("current_disk")),
            "Confidence (ratio 0-1)": _to_float(r.get("confidence")),
            "Estimated Savings %": _to_float(r.get("estimated_savings_percent")),
            "Savings Measured": bool(r.get("savings_measured")),
            "Reason": r.get("reason"),
            "Expected Benefit": r.get("expected_benefit"),
            "Timestamp (UTC)": r.get("timestamp"),
            "Recommendation ID": _short_id(r.get("id")),
        })
    if not opt_rows:
        st.info("No recommendations match the selected decisions.")
        return
    df = pd.DataFrame(opt_rows)
    st.dataframe(
        df.style.format(
            {
                "Current CPU %": "{:.1f}",
                "Current Memory %": "{:.1f}",
                "Current Disk %": "{:.1f}",
                "Confidence (ratio 0-1)": "{:.3f}",
                "Estimated Savings %": "{:.1f}",
            },
            na_rep="N/A",
        ),
        use_container_width=True,
        hide_index=True,
    )
    st.caption(
        "`Savings Measured = True` only when post-optimization measurement verified the "
        "savings; otherwise `Estimated Savings %` is an unverified estimate. Actual cloud "
        "billing impact is unavailable (N/A)."
    )

    st.subheader("Recommendation Inspector")
    rec_map = {str(r.get("id")): r for r in filtered}
    selected = st.selectbox(
        "Select recommendation",
        list(rec_map.keys()),
        format_func=lambda rid: f"{rec_map[rid].get('resource_id')} · "
                                f"{rec_map[rid].get('decision')} · {_short_id(rid)}",
        key="opt_selected",
    )
    rec = rec_map.get(selected) or {}
    st.write(f"**Reason:** {rec.get('reason')}")
    st.write(f"**Expected benefit:** {rec.get('expected_benefit')}")
    c1, c2, c3 = st.columns(3)
    with c1:
        st.metric("Measured Savings %", _fmt_pct(rec.get("estimated_savings_percent"))
                  if rec.get("savings_measured") else "N/A (unverified)")
    with c2:
        st.metric("Confidence (ratio 0-1)", _fmt_ratio(rec.get("confidence")))
    with c3:
        st.metric("Savings Measured Flag", str(bool(rec.get("savings_measured"))))
    with st.expander("Recommendation tags"):
        st.json(rec.get("tags") or {})


# --------------------------------------------------------------------------- #
# Page 8: Research & Analytics
# --------------------------------------------------------------------------- #
def _fmt_eval(value: Any, unit: Any) -> str:
    number = _to_float(value)
    if number is None:
        return "N/A"
    unit_text = str(unit or "")
    if unit_text.startswith("percent"):
        return f"{number:.2f}%"
    if unit_text == "seconds":
        return f"{number:.3f}s"
    return f"{number:.3f}"


def _fmt_eval_ci(ci: Any, unit: Any) -> str:
    if not isinstance(ci, (list, tuple)) or len(ci) != 2:
        return "N/A"
    if ci[0] is None or ci[1] is None:
        return "N/A"
    return f"[{_fmt_eval(ci[0], unit)}, {_fmt_eval(ci[1], unit)}]"


def _render_evaluation_report(report: dict[str, Any]) -> None:
    config = report.get("config") or {}
    comparison = report.get("comparison") or {}
    arms = report.get("arms") or {}

    _kpi_row([
        ("Schema Version", str(report.get("schema_version") or "N/A")),
        ("Trials", _fmt_int(config.get("trials"))),
        ("SLA Target", _fmt(config.get("sla_target_seconds"), 2, " s")),
        ("Observations / Trial", _fmt_int(config.get("scenario_observations_per_trial"))),
        ("Fault Observations / Trial", _fmt_int(config.get("fault_observations_per_trial"))),
        ("Non-Fault Observations / Trial", _fmt_int(config.get("non_fault_observations_per_trial"))),
    ])
    st.caption(
        f"Experiment timestamp (UTC): {report.get('experiment_timestamp')} · "
        f"Report generated by `python main.py --evaluate`"
    )

    metrics = comparison.get("metrics") or {}
    st.subheader("Baseline vs Orchestrator")
    comp_rows = []
    for key, metric in metrics.items():
        unit = metric.get("unit")
        comp_rows.append({
            "Metric": metric.get("label", key),
            "Unit": unit,
            "Direction": metric.get("direction"),
            "Baseline": _fmt_eval(metric.get("baseline"), unit),
            "Orchestrator": _fmt_eval(metric.get("orchestrator"), unit),
            "Delta": _fmt_eval(metric.get("delta"), unit),
            "Delta %": _fmt_pct(metric.get("delta_percent"), 2),
            "Better Arm": metric.get("better_arm") or "N/A",
            "Baseline 95% CI": _fmt_eval_ci(metric.get("baseline_ci95"), unit),
            "Orchestrator 95% CI": _fmt_eval_ci(metric.get("orchestrator_ci95"), unit),
            "Baseline n": metric.get("baseline_n"),
            "Orchestrator n": metric.get("orchestrator_n"),
            "Available": metric.get("available"),
        })
    _show_table(comp_rows, "No comparison metrics in the evaluation report.")

    st.subheader("Classification Quality & Confusion Matrices")
    cm = comparison.get("confusion_matrices") or {}
    cm_col1, cm_col2 = st.columns(2)
    for col, arm_key, arm_label in (
        (cm_col1, "baseline", "Baseline"),
        (cm_col2, "orchestrator", "Orchestrator"),
    ):
        matrix = cm.get(arm_key) or {}
        pooled = ((arms.get(arm_key) or {}).get("aggregate") or {}).get("pooled_classification") or {}
        with col:
            st.markdown(f"**{arm_label}**")
            st.dataframe(
                pd.DataFrame([
                    {"Actual": "Fault (1)", "Predicted Normal (0)": matrix.get("fn", "N/A"),
                     "Predicted Fault (1)": matrix.get("tp", "N/A")},
                    {"Actual": "Normal (0)", "Predicted Normal (0)": matrix.get("tn", "N/A"),
                     "Predicted Fault (1)": matrix.get("fp", "N/A")},
                ]),
                use_container_width=True,
                hide_index=True,
            )
            if pooled:
                st.dataframe(
                    pd.DataFrame([
                        {"Metric": "Precision", "Ratio (0-1)": _fmt_ratio(pooled.get("precision")),
                         "Percent": _fmt_pct(pooled.get("precision_percent"), 2)},
                        {"Metric": "Recall", "Ratio (0-1)": _fmt_ratio(pooled.get("recall")),
                         "Percent": _fmt_pct(pooled.get("recall_percent"), 2)},
                        {"Metric": "F1 Score", "Ratio (0-1)": _fmt_ratio(pooled.get("f1_score")),
                         "Percent": _fmt_pct(pooled.get("f1_score_percent"), 2)},
                        {"Metric": "Accuracy", "Ratio (0-1)": _fmt_ratio(pooled.get("accuracy")),
                         "Percent": _fmt_pct(pooled.get("accuracy_percent"), 2)},
                    ]),
                    use_container_width=True,
                    hide_index=True,
                )

    sample_counts = comparison.get("sample_counts") or {}
    base_counts = sample_counts.get("baseline") or {}
    orch_counts = sample_counts.get("orchestrator") or {}
    keys = list(dict.fromkeys(list(base_counts.keys()) + list(orch_counts.keys())))
    if keys:
        st.markdown("**Sample Counts (pooled across trials)**")
        st.dataframe(
            pd.DataFrame([
                {"Count": key, "Baseline": base_counts.get(key, "N/A"),
                 "Orchestrator": orch_counts.get(key, "N/A")}
                for key in keys
            ]),
            use_container_width=True,
            hide_index=True,
        )

    st.subheader("Repeated-Run Variability")
    units_by_key = {
        key: metric.get("unit") for key, metric in metrics.items()
    }
    variability_rows = []
    for arm_key, arm in arms.items():
        aggregate = arm.get("aggregate") or {}
        for metric_key, stats in (aggregate.get("metrics") or {}).items():
            unit = units_by_key.get(metric_key, "ratio (0-1)")
            variability_rows.append({
                "Arm": arm.get("label", arm_key),
                "Metric": metric_key,
                "Unit": unit,
                "n": stats.get("n"),
                "Mean": _fmt_eval(stats.get("mean"), unit),
                "Std": _fmt_eval(stats.get("std"), unit),
                "95% CI Low": _fmt_eval(stats.get("ci95_low"), unit),
                "95% CI High": _fmt_eval(stats.get("ci95_high"), unit),
                "Min": _fmt_eval(stats.get("min"), unit),
                "Max": _fmt_eval(stats.get("max"), unit),
            })
    _show_table(variability_rows, "No repeated-run metrics available.")

    trial_rows = []
    for arm_key, arm in arms.items():
        for trial in (arm.get("aggregate") or {}).get("trials_detail") or []:
            cls = trial.get("classification") or {}
            trial_rows.append({
                "Arm": arm_key,
                "Trial": trial.get("trial"),
                "Seed": trial.get("seed"),
                "Observations": cls.get("sample_count"),
                "Precision (ratio)": _fmt_ratio(cls.get("precision")),
                "Recall (ratio)": _fmt_ratio(cls.get("recall")),
                "F1 (ratio)": _fmt_ratio(cls.get("f1_score")),
                "Accuracy (ratio)": _fmt_ratio(cls.get("accuracy")),
                "MTTR": _fmt_eval(trial.get("mttr_seconds"), "seconds"),
                "SLA Adherence": _fmt_pct(trial.get("sla_adherence_percent"), 2),
                "Remediation Success": _fmt_ratio_pct(trial.get("remediation_success_rate"), 2),
                "Detection Latency": _fmt_eval(trial.get("detection_latency_seconds"), "seconds"),
                "Wall Duration": _fmt_eval(trial.get("wall_duration_seconds"), "seconds"),
            })
    if trial_rows:
        st.markdown("**Per-Trial Detail**")
        _show_table(trial_rows)

    opt = comparison.get("optimization_before_after") or {}
    st.subheader("Resource Optimization: Before vs After")
    st.caption(str(opt.get("note") or "Savings are unverified estimates until measured."))
    st.info(f"Baseline: {opt.get('baseline_status', 'N/A')}")
    opt_orch = opt.get("orchestrator") or {}
    _kpi_row([
        ("Recommendations Total", _fmt_int(opt_orch.get("recommendations_total"))),
        ("Applied Count", _fmt_int(opt_orch.get("applied_count"))),
        ("Mean Measured Savings", _fmt_pct(opt_orch.get("mean_measured_savings_percent"), 2)),
        ("Estimated Unverified Sum", _fmt_pct(opt_orch.get("estimated_unverified_savings_percent"), 2)),
    ])
    applied_rows = []
    for item in opt_orch.get("before_after") or []:
        before = item.get("before") or {}
        after = item.get("after") or {}
        applied_rows.append({
            "Resource": item.get("resource_id"),
            "Decision": item.get("decision"),
            "Capacity Before": item.get("capacity_before_units"),
            "Capacity After": item.get("capacity_after_units"),
            "CPU Before %": before.get("cpu_percent"),
            "CPU After %": after.get("cpu_percent"),
            "Memory Before %": before.get("memory_percent"),
            "Memory After %": after.get("memory_percent"),
            "Measured Savings %": item.get("measured_savings_percent"),
            "Post Measurement Verified": item.get("post_measurement_verified"),
        })
    _show_table(applied_rows, "No optimization before/after measurements available.")
    if opt_orch.get("before_after"):
        with st.expander("Raw optimization before/after measurements"):
            st.json(opt_orch.get("before_after"))

    st.subheader("Measured Conclusion")
    st.info(str(report.get("conclusion") or "N/A"))

    c1, c2 = st.columns(2)
    with c1:
        st.markdown("**Assumptions**")
        st.markdown("\n".join(f"- {item}" for item in (report.get("assumptions") or ["N/A"])))
    with c2:
        st.markdown("**Limitations**")
        st.markdown("\n".join(f"- {item}" for item in (report.get("limitations") or ["N/A"])))

    with st.expander("Experiment configuration & raw report"):
        st.json(config)
        st.download_button(
            "Download evaluation report JSON",
            data=json.dumps(report, indent=2, default=str),
            file_name="research_evaluation_report.json",
            mime="application/json",
        )


def page_analytics() -> None:
    eval_data, eval_err = fetch_json("/api/evaluation")
    analytics, analytics_err = fetch_json("/api/analytics")

    st.subheader("Controlled Evaluation Report")
    report: dict[str, Any] | None = None
    if eval_err or eval_data is None:
        st.warning(f"Evaluation endpoint unavailable: {eval_err}")
    elif not eval_data.get("available") or not eval_data.get("report"):
        st.warning(
            "No evaluation report is available. "
            f"Path: `{eval_data.get('path')}` · error: `{eval_data.get('error')}`. "
            "Generate one with `python main.py --evaluate`."
        )
    else:
        report = eval_data.get("report")
        _render_evaluation_report(report)

    st.divider()
    st.subheader("Live Operational Analytics")
    if analytics_err or analytics is None:
        st.warning(f"Operational analytics unavailable: {analytics_err}")
        return
    operational = analytics.get("operational") or {}
    event_bus = analytics.get("event_bus") or {}
    st.caption(f"Snapshot (UTC): {analytics.get('generated_at')}")

    _kpi_row([
        ("Event Bus History", _fmt_int(event_bus.get("history_size"))),
        ("Bus Subscribers", _fmt_int(event_bus.get("subscriber_count"))),
        ("Pending Bus Tasks", _fmt_int(event_bus.get("pending_tasks"))),
        ("Anomalies", _fmt_int((operational.get("anomalies") or {}).get("total_detected"))),
        ("Predictions", _fmt_int((operational.get("failure_predictions") or {}).get("total"))),
        ("Incidents", _fmt_int((operational.get("incidents") or {}).get("total"))),
        ("Remediations", _fmt_int((operational.get("remediation") or {}).get("total"))),
        ("Optimization Recs", _fmt_int((operational.get("resource_optimization") or {}).get("total_recommendations"))),
    ])
    st.caption(
        "Live operational counts come from the running simulation state and are separate "
        "from the controlled baseline-vs-orchestrator evaluation above."
    )
    event_counts = event_bus.get("event_counts") or {}
    if event_counts:
        ordered = sorted(event_counts.items(), key=lambda kv: kv[1])
        _bar_chart(
            [k for k, _ in ordered],
            [v for _, v in ordered],
            "Live Event Volume by Type",
            default_color=CYAN,
            horizontal=True,
        )
    else:
        st.info("No event bus history is available yet.")


# --------------------------------------------------------------------------- #
# Sidebar / app shell
# --------------------------------------------------------------------------- #
def main() -> None:
    global API_BASE, REFRESH_SECONDS, AUTO_REFRESH

    with st.sidebar:
        st.markdown("### 🛰️ IT Operations")
        st.caption("Multi-Agent Command Centre")
        API_BASE = st.text_input(
            "API Base URL", value=API_BASE, key="api_base"
        ).strip().rstrip("/") or API_BASE
        AUTO_REFRESH = st.checkbox(
            "Auto-refresh", value=_DEFAULT_AUTO_REFRESH, key="auto_refresh"
        )
        REFRESH_SECONDS = st.slider(
            "Refresh interval (seconds)", min_value=2, max_value=30, value=5, key="refresh_secs"
        )
        if st.button("Refresh now", use_container_width=True):
            st.rerun()
        st.divider()
        page = st.radio("Navigation", PAGES, key="nav_page")
        st.divider()
        st.caption(
            "Data source: FastAPI backend (`/api/*`, `/health`, `/dashboard`). "
            "All values are live; unavailable metrics show N/A."
        )

    st.markdown(
        """
        <div class="ops-hero">
          <h1>Dynamic IT Operations Command Centre</h1>
          <p>Multi-agent infrastructure monitoring, predictive failure intelligence,
          verified auto-remediation, resource optimization and research analytics.</p>
        </div>
        """,
        unsafe_allow_html=True,
    )
    st.markdown(f"## {page}")

    if page == "Overview":
        page_overview()
    elif page == "Infrastructure Monitoring":
        page_infrastructure()
    elif page == "Agent Control Centre":
        page_agents()
    elif page == "Incident Management":
        page_incidents()
    elif page == "Predictive Intelligence":
        page_predictions()
    elif page == "Remediation Centre":
        page_remediation()
    elif page == "Resource Optimization":
        page_optimization()
    elif page == "Research & Analytics":
        page_analytics()

    st.divider()
    st.caption(
        f"Last rendered: {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')} · "
        f"API: {API_BASE} · Auto-refresh: {'ON' if AUTO_REFRESH else 'OFF'} "
        f"({REFRESH_SECONDS}s)"
    )
    if AUTO_REFRESH:
        time.sleep(REFRESH_SECONDS)
        st.rerun()


main()
