"""Multi-agent orchestrator.

Starts/stops all agents, manages the shared event bus, wires together the
shared TelemetryStore, Resource Optimization Engine, Incident Manager and
Reporting Agent, and runs a supervisor loop for agent health monitoring and
automatic recovery (fault tolerance).

All public snapshot methods return JSON-safe structures consumed by the REST
API and the Streamlit dashboard. Existing attributes/methods are preserved.
"""

from __future__ import annotations

import asyncio
import json
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from agents.base_agent import BaseAgent, HealthStatus
from agents.monitoring_agent import MonitoringAgent
from agents.predictive_agent import PredictiveAgent
from agents.remediation_agent import (
    ALLOWLISTED_ACTIONS,
    HIGH_IMPACT_ACTIONS,
    RemediationAgent,
)
from agents.reporting_agent import ReportingAgent
from data.telemetry_store import TelemetryStore
from events.event_bus import (
    Event,
    EVENT_OPTIMIZATION_RECOMMENDED,
    EVENT_REMEDIATION_COMPLETED,
    EVENT_REMEDIATION_FAILED,
    EVENT_REMEDIATION_ROLLBACK,
    EVENT_REMEDIATION_STARTED,
    bus,
)
from incidents.manager import IncidentManager
from optimization.engine import ResourceOptimizer
from policies.decision_policy import DecisionPolicy
from state.tracker import SystemTracker
from utils.config import get_settings
from utils.logging import get_logger, setup_logging
from utils.serialization import to_jsonable
from utils.timestamps import parse_utc, utc_now

logger = get_logger("orchestrator")

PROJECT_ROOT = Path(__file__).resolve().parents[1]
EVALUATION_REPORT_PATH = PROJECT_ROOT / "research_evaluation_report.json"


class Orchestrator:
    def __init__(
        self,
        supervisor_interval_seconds: float = 2.0,
        optimization_interval_seconds: float = 5.0,
    ) -> None:
        self.settings = get_settings()
        self._agents: list[BaseAgent] = []
        self._started = False
        self._supervisor_task: asyncio.Task | None = None
        self._supervisor_tasks: set[asyncio.Task] = set()
        self._supervisor_interval_seconds = supervisor_interval_seconds
        self._optimization_interval_seconds = optimization_interval_seconds
        self._optimization_task: asyncio.Task | None = None

        # Shared state (single source of truth for agents, API and dashboard)
        self._telemetry = TelemetryStore()
        self._policy = DecisionPolicy()
        self._optimizer = ResourceOptimizer()
        self._incident_manager = IncidentManager()
        self._tracker = SystemTracker(self._telemetry, self._optimizer)
        self._reporting: ReportingAgent | None = None

        self.build_agents()

    # ------------------------------------------------------------------ #
    # Wiring
    # ------------------------------------------------------------------ #
    def build_agents(self) -> list[BaseAgent]:
        cfg = self.settings.agents

        def interval(key: str, default: float) -> float:
            entry = cfg.get(key)
            return entry.interval_seconds if entry else default

        monitoring = MonitoringAgent(
            agent_id="monitoring-agent-01",
            interval_seconds=interval("monitoring", 3.0),
        )
        predictive = PredictiveAgent(
            agent_id="predictive-agent-01",
            interval_seconds=interval("predictive", 4.0),
            failure_threshold=self.settings.ml.failure_threshold,
        )
        remediation = RemediationAgent(
            agent_id="remediation-agent-01",
            interval_seconds=interval("remediation", 2.0),
            policy=self._policy,
            auto_remediate=True,
            incident_manager=self._incident_manager,
            resource_optimizer=self._optimizer,
            telemetry=self._telemetry,
        )
        reporting = ReportingAgent(
            agent_id="reporting-agent-01",
            interval_seconds=interval("reporting", 10.0),
            telemetry=self._telemetry,
            optimizer=self._optimizer,
            incident_manager=self._incident_manager,
        )
        self._reporting = reporting
        self._agents = [monitoring, predictive, remediation, reporting]
        return self._agents

    # Backwards-compatible/accessor helpers
    @property
    def agents(self) -> list[BaseAgent]:
        return list(self._agents)

    @property
    def telemetry(self) -> TelemetryStore:
        return self._telemetry

    @property
    def optimizer(self) -> ResourceOptimizer:
        return self._optimizer

    @property
    def incident_manager(self) -> IncidentManager:
        return self._incident_manager

    @property
    def policy(self) -> DecisionPolicy:
        return self._policy

    @property
    def reporting(self) -> ReportingAgent | None:
        return self._reporting

    def _agent_of_type(self, cls: type) -> Any | None:
        for agent in self._agents:
            if isinstance(agent, cls):
                return agent
        return None

    # ------------------------------------------------------------------ #
    # Lifecycle
    # ------------------------------------------------------------------ #
    async def start(self) -> None:
        setup_logging(self.settings.log_level)
        await bus.start()
        # Attach the shared metric tracker before the monitoring agent emits.
        self._tracker.attach()
        for agent in self._agents:
            await agent.start()
        self._started = True
        # Start supervisor loop for fault tolerance
        self._supervisor_task = asyncio.create_task(self._supervisor_loop())
        # Periodically analyze resource usage and publish optimization recommendations.
        self._optimization_task = asyncio.create_task(self._optimization_loop())
        logger.info("Orchestrator started with %d agents + supervisor", len(self._agents))

    async def stop(self) -> None:
        self._started = False
        if self._optimization_task:
            self._optimization_task.cancel()
            try:
                await self._optimization_task
            except asyncio.CancelledError:
                pass
            self._optimization_task = None
        if self._supervisor_task:
            self._supervisor_task.cancel()
            try:
                await self._supervisor_task
            except asyncio.CancelledError:
                pass
            self._supervisor_task = None
        # Cancel any restart tasks the supervisor scheduled.
        pending = [t for t in self._supervisor_tasks if not t.done()]
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        self._supervisor_tasks.clear()

        for agent in reversed(self._agents):
            await agent.stop()
        self._tracker.detach()
        await bus.stop()
        logger.info("Orchestrator stopped")

    async def _supervisor_loop(self) -> None:
        """Periodically checks agent health and recovers unhealthy agents.

        Self-restarting agents normally recover on their own; the supervisor
        acts as the safety net for agents that have stopped running or have
        exhausted their self-restart budget.
        """
        while self._started:
            try:
                await asyncio.sleep(self._supervisor_interval_seconds)
                if not self._started:
                    break
                for agent in list(self._agents):
                    h = agent.health()
                    status = h.get("status")
                    if not h.get("running", False) and status in (
                        HealthStatus.UNHEALTHY.value,
                        HealthStatus.STOPPED.value,
                        HealthStatus.DEGRADED.value,
                    ):
                        logger.warning(
                            "Supervisor: agent %s is %s and not running - requesting restart",
                            agent.agent_id, status,
                        )
                        scheduled = agent.request_restart(reset_attempts=True)
                        restart_task = agent._restart_task
                        if scheduled and restart_task is not None:
                            self._supervisor_tasks.add(restart_task)
                            restart_task.add_done_callback(self._supervisor_tasks.discard)
                    elif h.get("circuit_state") == "open":
                        logger.warning(
                            "Supervisor: agent %s circuit breaker is OPEN",
                            agent.agent_id,
                        )
            except asyncio.CancelledError:
                break
            except Exception as exc:  # noqa: BLE001
                logger.exception("Supervisor loop error: %s", exc)

    async def _optimization_loop(self) -> None:
        """Periodically evaluate resource usage and publish changed recommendations."""
        while self._started:
            try:
                await asyncio.sleep(self._optimization_interval_seconds)
                if not self._started:
                    break
                previous = {
                    rec.resource_id: (rec.id, rec.decision)
                    for rec in self._optimizer.get_recommendations()
                }
                result = self._optimizer.optimize_all()
                for rec in result.recommendations:
                    # Stable recommendation IDs let us publish only new or changed
                    # recommendations instead of repeating the whole fleet each cycle.
                    if previous.get(rec.resource_id) == (rec.id, rec.decision):
                        continue
                    await bus.publish(
                        Event(
                            type=EVENT_OPTIMIZATION_RECOMMENDED,
                            source="resource-optimizer",
                            payload=rec.model_dump(mode="json"),
                        )
                    )
            except asyncio.CancelledError:
                break
            except Exception as exc:  # noqa: BLE001
                logger.exception("Optimization loop error: %s", exc)

    # ------------------------------------------------------------------ #
    # Event / state helpers
    # ------------------------------------------------------------------ #
    def _event_counts(self) -> dict[str, int]:
        return dict(Counter(e.type for e in bus.get_history(limit=100_000)))

    def _bus_stats(self) -> dict[str, Any]:
        return {
            "history_size": bus.history_size,
            "subscriber_count": bus.subscriber_count,
            "pending_tasks": bus.pending_task_count,
            "event_counts": self._event_counts(),
        }

    # ------------------------------------------------------------------ #
    # Snapshots for API / dashboard
    # ------------------------------------------------------------------ #
    def health(self) -> dict[str, Any]:
        return {
            "orchestrator": "running" if self._started else "stopped",
            "timestamp": utc_now().isoformat(),
            "event_bus_history": bus.history_size,
            "agents": [a.health() for a in self._agents],
            "supervisor_running": (
                self._supervisor_task is not None and not self._supervisor_task.done()
            ),
            "policy": self._policy.summary(),
            "optimization": {
                "total_recommendations": len(self._optimizer.get_recommendations()),
                "summary": self._optimizer.summary(),
            },
            "incidents": self._incident_manager.summary(),
            "telemetry": self._telemetry.summary(),
            "tracker_attached": bool(self._tracker._subscriptions),
        }

    def agents_snapshot(self) -> dict[str, Any]:
        agents = []
        status_counts: dict[str, int] = defaultdict(int)
        for agent in self._agents:
            h = agent.health()
            status_counts[h.get("status", "unknown")] += 1
            entry = {
                "agent_id": h.get("agent_id"),
                "name": h.get("name"),
                "status": h.get("status"),
                "healthy": h.get("healthy"),
                "running": h.get("running"),
                "circuit_state": h.get("circuit_state"),
                "circuit_failures": h.get("circuit_failures"),
                "consecutive_failures": h.get("consecutive_failures"),
                "restart_count": h.get("restart_count"),
                "restart_in_progress": h.get("restart_in_progress"),
                "events_published": h.get("events_published"),
                "events_received": h.get("events_received"),
                "seconds_since_last_success": h.get("seconds_since_last_success"),
                "last_successful_tick": h.get("last_successful_tick"),
                "started_at": h.get("started_at"),
                "last_error": h.get("last_error"),
                "subscriptions": h.get("subscriptions"),
                "health_history": h.get("health_history", []),
            }
            # Preserve useful agent-specific health fields.
            for key in (
                "anomalies_detected", "tracked_windows", "predictions_made",
                "predictions_suppressed", "samples", "clf_trained",
                "iso_forest_trained", "trained_on", "failure_threshold",
                "evaluation", "remediations", "successes", "verified_successes",
                "success_rate", "verified_success_rate", "blocked", "rollbacks",
                "escalations", "execution_attempts", "execution_successes",
                "verifications_performed", "verification_passed",
                "report_count", "total_anomalies", "total_predictions",
                "total_incidents", "total_remediations",
            ):
                if key in h:
                    entry[key] = h[key]
            agents.append(entry)
        return {
            "generated_at": utc_now().isoformat(),
            "orchestrator": "running" if self._started else "stopped",
            "supervisor_running": (
                self._supervisor_task is not None and not self._supervisor_task.done()
            ),
            "status_counts": dict(status_counts),
            "agents": to_jsonable(agents),
            "event_bus": self._bus_stats(),
        }

    def infrastructure_snapshot(self) -> dict[str, Any]:
        dash = self._reporting.dashboard(include_lists=False) if self._reporting else {}
        statuses = dash.get("infrastructure", {}).get("resources_by_status", {})
        latest_all = self._telemetry.latest()
        resources = []
        seen: set[str] = set()

        for entry in cmdb_all():
            rid = entry.resource_id
            seen.add(rid)
            resources.append(
                self._resource_entry(
                    rid,
                    latest_all.get(rid, {}),
                    statuses.get(rid, "unknown"),
                    {
                        "resource_type": entry.resource_type.value,
                        "provider": entry.provider.value if entry.provider else None,
                        "region": entry.region,
                        "owner": entry.owner,
                        "criticality": entry.criticality,
                        "tags": dict(entry.tags),
                    },
                )
            )
        for rid in latest_all:
            if rid in seen:
                continue
            meta = self._telemetry.meta(rid)
            resources.append(
                self._resource_entry(
                    rid,
                    latest_all.get(rid, {}),
                    statuses.get(rid, "unknown"),
                    {
                        "resource_type": meta.get("resource_type", "unknown"),
                        "provider": meta.get("provider"),
                        "region": meta.get("region"),
                        "owner": None,
                        "criticality": "unknown",
                        "tags": meta.get("tags", {}),
                    },
                )
            )
        resources.sort(key=lambda r: r["resource_id"])
        summary = dict(dash.get("infrastructure", {}))
        if "total_resources" not in summary:
            counts = Counter(r["status"] for r in resources)
            summary = {
                "total_resources": len(resources),
                "healthy_resources": counts.get("healthy", 0),
                "warning_resources": counts.get("warning", 0),
                "unhealthy_resources": counts.get("unhealthy", 0),
            }
        return to_jsonable({
            "generated_at": utc_now().isoformat(),
            "summary": summary,
            "thresholds": {
                "cpu_utilization": {"warning": 80.0, "critical": 90.0},
                "memory_utilization": {"warning": 80.0, "critical": 90.0},
                "disk_utilization": {"warning": 80.0, "critical": 90.0},
                "network_in_bytes": {"warning": 3_000_000.0, "critical": 6_000_000.0},
            },
            "telemetry": self._telemetry.summary(),
            "resources": resources,
        })

    def _resource_entry(
        self,
        resource_id: str,
        latest: dict[str, dict[str, Any]],
        status: str,
        meta: dict[str, Any],
    ) -> dict[str, Any]:
        series: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for point in self._telemetry.history(resource_id=resource_id, limit=600):
            series[point["metric_name"]].append(
                {"timestamp": point["timestamp"], "value": point["value"]}
            )
        return {
            "resource_id": resource_id,
            **meta,
            "status": status,
            "latest": latest,
            "series": dict(series),
        }

    def incidents_snapshot(self) -> dict[str, Any]:
        dash = self._reporting.dashboard(include_lists=False) if self._reporting else {}
        reported = dict(self._reporting.incidents) if self._reporting else {}
        incidents = []
        severity_counts: dict[str, int] = defaultdict(int)
        state_counts: dict[str, int] = defaultdict(int)
        for inc in self._incident_manager.list_incidents():
            severity_counts[inc.severity.value] += 1
            created = inc.timestamp
            resolved = inc.resolved_at
            mttr_seconds = None
            if created and resolved:
                mttr_seconds = round(max(0.0, (resolved - created).total_seconds()), 2)
            reported_inc = reported.get(inc.id) or {}
            reported_state = str(
                reported_inc.get("lifecycle_state") or inc.lifecycle_state.value
            )
            state_counts[reported_state] += 1
            incidents.append({
                "id": inc.id,
                "timestamp": created.isoformat() if created else None,
                "created_at": created.isoformat() if created else None,
                "resource_id": inc.resource_id,
                "resource_type": inc.resource_type.value,
                "title": inc.title,
                "description": inc.description,
                "severity": inc.severity.value,
                "lifecycle_state": reported_state,
                "blocked_reason": reported_inc.get("blocked_reason"),
                "failure_category": inc.failure_category,
                "prediction_id": inc.prediction_id,
                "remediation_action": (
                    inc.remediation_action.value if inc.remediation_action else None
                ),
                "escalation_level": inc.escalation_level,
                "max_escalation_level": inc.max_escalation_level,
                "resolved_at": resolved.isoformat() if resolved else None,
                "mttr_seconds": mttr_seconds,
                "requires_approval": inc.requires_approval,
                "correlation_id": inc.correlation_id,
                "tags": dict(inc.tags),
                "timeline": [
                    {
                        "timestamp": ev.timestamp.isoformat(),
                        "state": ev.state.value,
                        "description": ev.description,
                        "actor": ev.actor,
                        "metadata": dict(ev.metadata),
                    }
                    for ev in inc.timeline
                ],
            })
        summary = self._incident_manager.summary()
        summary["by_severity"] = dict(severity_counts)
        summary["by_state"] = dict(state_counts)
        for key in (
            "open", "investigating", "in_progress", "resolved", "failed",
            "escalated", "blocked",
        ):
            summary[key] = state_counts.get(key, 0)
        return to_jsonable({
            "generated_at": utc_now().isoformat(),
            "summary": summary,
            "sla": dash.get("sla", {}),
            "incidents": incidents,
        })

    def predictions_snapshot(self) -> dict[str, Any]:
        dash = self._reporting.dashboard(include_lists=True) if self._reporting else {}
        predictor = self._agent_of_type(PredictiveAgent)
        model: dict[str, Any] = {}
        if predictor is not None:
            h = predictor.health()
            model = {
                "agent_id": h.get("agent_id"),
                "status": h.get("status"),
                "predictions_made": h.get("predictions_made"),
                "predictions_suppressed": h.get("predictions_suppressed"),
                "prediction_cooldown_seconds": h.get("prediction_cooldown_seconds"),
                "samples": h.get("samples"),
                "clf_trained": h.get("clf_trained"),
                "iso_forest_trained": h.get("iso_forest_trained"),
                "trained_on": h.get("trained_on"),
                "failure_threshold": h.get("failure_threshold"),
                "evaluation": h.get("evaluation", {}),
                "feature_importance": predictor.feature_importance(),
                "note": (
                    "Model metrics use rule-derived weak labels on an out-of-sample "
                    "time split; they are not verified incident outcomes."
                ),
            }
        return to_jsonable({
            "generated_at": utc_now().isoformat(),
            "anomalies": dash.get("anomalies", {}),
            "predictions": dash.get("failure_predictions", {}),
            "recent_anomalies": dash.get("recent_anomalies", []),
            "recent_predictions": dash.get("recent_predictions", []),
            "model": model,
            "event_counts": self._event_counts(),
        })

    def remediation_snapshot(self) -> dict[str, Any]:
        dash = self._reporting.dashboard(include_lists=True) if self._reporting else {}
        remediation = self._agent_of_type(RemediationAgent)
        events = []
        for event_type in (
            EVENT_REMEDIATION_STARTED,
            EVENT_REMEDIATION_COMPLETED,
            EVENT_REMEDIATION_FAILED,
            EVENT_REMEDIATION_ROLLBACK,
        ):
            for event in bus.get_history(event_type=event_type, limit=500):
                events.append({
                    "type": event.type,
                    "timestamp": event.timestamp.isoformat(),
                    "source": event.source,
                    "payload": event.payload,
                })
        events.sort(key=lambda e: e["timestamp"])
        return to_jsonable({
            "generated_at": utc_now().isoformat(),
            "health": remediation.health() if remediation else None,
            "policy": self._policy.summary(),
            "allowlisted_actions": sorted(a.value for a in ALLOWLISTED_ACTIONS),
            "high_impact_actions": sorted(a.value for a in HIGH_IMPACT_ACTIONS),
            "summary": {
                **dash.get("remediation", {}),
                "rollback_events": len(dash.get("rollback_events", [])),
            },
            "recent_events": events[-100:],
            "recent_remediations": dash.get("recent_remediations", []),
            "rollback_events": dash.get("rollback_events", []),
            "note": (
                "Success counts only verified post-remediation improvement. "
                "Blocked/unverified actions never shift policy weights."
            ),
        })

    def optimization_snapshot(self) -> dict[str, Any]:
        recs = [
            rec.model_dump(mode="json")
            for rec in self._optimizer.get_recommendations()
        ]
        for rec in recs:
            decision = rec.get("decision")
            if hasattr(decision, "value"):
                rec["decision"] = decision.value
        return to_jsonable({
            "generated_at": utc_now().isoformat(),
            "summary": self._optimizer.summary(),
            "recommendations": recs,
            "telemetry": self._telemetry.summary(),
            "savings_note": (
                "estimated_savings_percent is unverified until savings_measured=True "
                "after a post-optimization measurement."
            ),
        })

    def analytics_snapshot(self) -> dict[str, Any]:
        dash = self._reporting.dashboard(include_lists=False) if self._reporting else {}
        report: dict[str, Any] | None = None
        error: str | None = None
        if EVALUATION_REPORT_PATH.exists():
            try:
                with open(EVALUATION_REPORT_PATH, "r", encoding="utf-8") as fh:
                    report = json.load(fh)
            except Exception as exc:  # noqa: BLE001
                error = str(exc)
        return to_jsonable({
            "generated_at": utc_now().isoformat(),
            "operational": dash,
            "event_bus": self._bus_stats(),
            "evaluation_report_available": report is not None,
            "evaluation_report_path": str(EVALUATION_REPORT_PATH),
            "evaluation_report_error": error,
            "evaluation_report": report,
        })

    def overview_snapshot(self) -> dict[str, Any]:
        dash = self._reporting.dashboard(include_lists=False) if self._reporting else {}
        incidents = self.incidents_snapshot()["incidents"][:10]
        return to_jsonable({
            "generated_at": utc_now().isoformat(),
            "health": self.health(),
            "dashboard": dash,
            "agents": self.agents_snapshot()["agents"],
            "event_bus": self._bus_stats(),
            "recent_incidents": incidents,
            "recent_events": [
                {
                    "type": e.type,
                    "source": e.source,
                    "timestamp": e.timestamp.isoformat(),
                    "summary": _event_summary(e),
                }
                for e in bus.get_history(limit=25)
            ],
        })

    def run_forever(self) -> None:
        async def _main() -> None:
            await self.start()
            try:
                while True:
                    await asyncio.sleep(3600)
            except asyncio.CancelledError:
                pass
            finally:
                await self.stop()

        try:
            asyncio.run(_main())
        except KeyboardInterrupt:
            pass


def _event_summary(event: Any) -> str:
    p = event.payload or {}
    if event.type in ("metric_collected",):
        return f"{p.get('resource_id')} {p.get('name')}={p.get('value')}"
    if event.type == "anomaly_detected":
        return f"{p.get('resource_id')} {p.get('metric_name')} ({p.get('severity')})"
    if event.type == "failure_predicted":
        return f"{p.get('resource_id')} {p.get('failure_type')} p={p.get('probability')}"
    if event.type in ("remediation_completed", "remediation_failed", "remediation_started"):
        return f"{p.get('incident_id')} {p.get('action')} success={p.get('success')}"
    if event.type in ("incident_created", "incident_updated"):
        return f"{p.get('id')} {p.get('lifecycle_state')}"
    return str(p.get("message") or "")


def cmdb_all() -> list[Any]:
    """Small indirection so the inventory source is explicit and patchable."""
    from data.cmdb import cmdb

    return cmdb.all()


async def run_simulation(duration_seconds: float = 60.0) -> dict[str, Any]:
    """Run the orchestration pipeline for a fixed duration and return health."""
    orch = Orchestrator()
    await orch.start()
    try:
        await asyncio.sleep(duration_seconds)
    finally:
        await orch.stop()
    return orch.health()


__all__ = ["Orchestrator", "run_simulation"]
