"""Reporting Agent.

Aggregates the full A2A pipeline (metrics, anomalies, predictions, incidents,
remediation and optimization events) and reads shared state (TelemetryStore,
ResourceOptimizer, IncidentManager) to compute SLA adherence and operational
metrics. Unavailable data is reported as ``None`` (N/A), never fabricated.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any

from agents.base_agent import BaseAgent
from data.cmdb import cmdb
from data.telemetry_store import TelemetryStore
from events.event_bus import (
    Event,
    EVENT_ANOMALY_DETECTED,
    EVENT_FAILURE_PREDICTED,
    EVENT_INCIDENT_CREATED,
    EVENT_INCIDENT_UPDATED,
    EVENT_METRIC_COLLECTED,
    EVENT_OPTIMIZATION_RECOMMENDED,
    EVENT_REMEDIATION_COMPLETED,
    EVENT_REMEDIATION_FAILED,
    EVENT_REMEDIATION_ROLLBACK,
    EVENT_REMEDIATION_STARTED,
    EVENT_REPORT_GENERATED,
    bus,
)
from incidents.manager import IncidentLifecycleState, IncidentManager
from models import SlaReport
from optimization.engine import ResourceOptimizer
from utils.logging import get_logger
from utils.timestamps import parse_utc, to_iso_utc, utc_now

logger = get_logger("reporting_agent")

_ACTIVE_STATES = {"open", "investigating", "in_progress", "escalated"}


def _iso_or_none(value: Any) -> str | None:
    return to_iso_utc(value)


class ReportingAgent(BaseAgent):
    def __init__(
        self,
        agent_id: str = "reporting-agent-01",
        interval_seconds: float = 10.0,
        sla_target_seconds: float = 300.0,
        telemetry: TelemetryStore | None = None,
        optimizer: ResourceOptimizer | None = None,
        incident_manager: IncidentManager | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(agent_id, "Reporting Agent", interval_seconds, **kwargs)
        self.sla_target_seconds = sla_target_seconds
        self.telemetry = telemetry
        self.optimizer = optimizer
        self.incident_manager = incident_manager

        self.incidents: dict[str, dict] = {}
        self.remediations: list[dict] = []
        self.rollbacks: list[dict] = []
        self.optimization_recommendations: list[dict] = []
        self.anomalies: list[dict] = []
        self.predictions: list[dict] = []
        self._event_counts: dict[str, int] = defaultdict(int)
        self._seen_anomalies: set[str] = set()
        self._seen_predictions: set[str] = set()
        self._report_count = 0

    # ------------------------------------------------------------------ #
    # Recording helpers (deduplicated)
    # ------------------------------------------------------------------ #
    def record_anomaly(self, anomaly: dict) -> None:
        payload = dict(anomaly)
        ts = _iso_or_none(payload.get("timestamp")) or utc_now().isoformat()
        payload["timestamp"] = ts
        key = str(payload.get("id") or (
            f"{payload.get('resource_id')}:{payload.get('metric_name')}:"
            f"{ts}:{payload.get('value')}"
        ))
        if key in self._seen_anomalies:
            return
        self._seen_anomalies.add(key)
        payload.setdefault("id", key)
        self.anomalies.append(payload)

    def record_prediction(self, prediction: dict) -> None:
        payload = dict(prediction)
        ts = _iso_or_none(payload.get("timestamp")) or utc_now().isoformat()
        payload["timestamp"] = ts
        key = str(payload.get("id") or (
            f"{payload.get('resource_id')}:{payload.get('failure_type')}:{ts}"
        ))
        if key in self._seen_predictions:
            return
        self._seen_predictions.add(key)
        payload.setdefault("id", key)
        self.predictions.append(payload)

    def record_optimization(self, recommendation: dict) -> None:
        payload = dict(recommendation)
        ts = _iso_or_none(payload.get("timestamp")) or utc_now().isoformat()
        payload["timestamp"] = ts
        rec_id = payload.get("id")
        if rec_id:
            for existing in self.optimization_recommendations:
                if existing.get("id") == rec_id:
                    existing.update(payload)
                    return
        self.optimization_recommendations.append(payload)

    # ------------------------------------------------------------------ #
    # Event handlers
    # ------------------------------------------------------------------ #
    @BaseAgent.subscribe(EVENT_METRIC_COLLECTED)
    async def _on_metric(self, event) -> None:
        self._event_counts[event.type] += 1

    @BaseAgent.subscribe(EVENT_ANOMALY_DETECTED)
    async def _on_anomaly(self, event) -> None:
        self._event_counts[event.type] += 1
        payload = dict(event.payload)
        payload.setdefault("timestamp", event.timestamp.isoformat())
        self.record_anomaly(payload)

    @BaseAgent.subscribe(EVENT_FAILURE_PREDICTED)
    async def _on_prediction(self, event) -> None:
        self._event_counts[event.type] += 1
        payload = dict(event.payload)
        payload.setdefault("timestamp", event.timestamp.isoformat())
        self.record_prediction(payload)

    @BaseAgent.subscribe(EVENT_INCIDENT_CREATED)
    async def _on_incident(self, event) -> None:
        self._event_counts[event.type] += 1
        p = event.payload
        incident_id = p.get("id")
        if not incident_id:
            return
        created = (
            _iso_or_none(p.get("created_at"))
            or _iso_or_none(p.get("timestamp"))
            or event.timestamp.isoformat()
        )
        self.incidents[incident_id] = {
            "id": incident_id,
            "resource_id": p.get("resource_id"),
            "resource_type": p.get("resource_type"),
            "title": p.get("title"),
            "description": p.get("description"),
            "severity": p.get("severity"),
            "lifecycle_state": p.get("lifecycle_state", "open"),
            "created_at": created,
            "resolved_at": _iso_or_none(p.get("resolved_at")),
            "prediction_id": p.get("prediction_id"),
            "failure_category": p.get("failure_category"),
            "correlation_id": p.get("correlation_id"),
            "requires_approval": p.get("requires_approval", False),
            "remediation_action": p.get("remediation_action"),
            "escalation_level": p.get("escalation_level", 0),
        }
        logger.info("[%s] incident tracked %s (%s)", self.agent_id, incident_id, p.get("title"))

    @BaseAgent.subscribe(EVENT_INCIDENT_UPDATED)
    async def _on_incident_updated(self, event) -> None:
        self._event_counts[event.type] += 1
        p = event.payload
        incident_id = p.get("id")
        if not incident_id:
            return
        record = self.incidents.get(incident_id)
        if record is None:
            # Manager may have created an incident without a creation event.
            managed = (
                self.incident_manager.get_incident(incident_id)
                if self.incident_manager is not None else None
            )
            record = {
                "id": incident_id,
                "resource_id": p.get("resource_id"),
                "resource_type": p.get("resource_type"),
                "title": managed.title if managed else f"Incident {incident_id}",
                "severity": p.get("severity"),
                "lifecycle_state": p.get("lifecycle_state", "open"),
                "created_at": (
                    managed.timestamp.isoformat() if managed else event.timestamp.isoformat()
                ),
                "resolved_at": None,
            }
            self.incidents[incident_id] = record
        for key in ("severity", "resource_id", "remediation_action", "escalation_level"):
            if p.get(key) is not None:
                record[key] = p[key]
        incoming_state = p.get("lifecycle_state")
        if incoming_state is not None:
            # A blocked pre-execution remediation is stored as "blocked" even
            # if a follow-up incident update reports the underlying manager
            # state as "failed".
            if record.get("blocked_reason") and incoming_state == "failed":
                record["lifecycle_state"] = "blocked"
            else:
                record["lifecycle_state"] = incoming_state
        resolved_at = _iso_or_none(p.get("resolved_at"))
        if resolved_at:
            record["resolved_at"] = resolved_at
        elif record.get("lifecycle_state") in ("resolved",):
            record["resolved_at"] = record.get("resolved_at") or event.timestamp.isoformat()

    @BaseAgent.subscribe(EVENT_REMEDIATION_STARTED)
    async def _on_remediation_started(self, event) -> None:
        self._event_counts[event.type] += 1

    @BaseAgent.subscribe(EVENT_REMEDIATION_COMPLETED)
    @BaseAgent.subscribe(EVENT_REMEDIATION_FAILED)
    async def _on_remediation(self, event) -> None:
        self._event_counts[event.type] += 1
        p = event.payload
        incident_id = p.get("incident_id")
        ts = _iso_or_none(p.get("timestamp")) or event.timestamp.isoformat()
        record = {
            "incident_id": incident_id,
            "resource_id": p.get("resource_id"),
            "action": p.get("action"),
            "success": bool(p.get("success")),
            "duration_seconds": p.get("duration_seconds"),
            "message": p.get("message"),
            "timestamp": ts,
            "verification": p.get("verification", {}),
            "blocked": bool(p.get("blocked", False)),
            "execution_ok": p.get("execution_ok"),
            "failure_type": p.get("failure_type"),
        }
        self.remediations.append(record)
        incident = self.incidents.get(incident_id) if incident_id else None
        if incident is not None:
            state = p.get("incident_status")
            if not state:
                state = "resolved" if record["success"] else "failed"
            # Blocked pre-execution actions never resolve the incident.
            if record["blocked"]:
                state = "blocked" if state == "failed" else state
            incident["lifecycle_state"] = state
            if state == "resolved":
                incident["resolved_at"] = ts
            if p.get("action"):
                incident["remediation_action"] = p.get("action")
            if record["blocked"]:
                incident["blocked_reason"] = record["message"]
        logger.info(
            "[%s] remediation tracked %s -> %s",
            self.agent_id, incident_id,
            "resolved" if record["success"] else "failed",
        )

    @BaseAgent.subscribe(EVENT_REMEDIATION_ROLLBACK)
    async def _on_rollback(self, event) -> None:
        self._event_counts[event.type] += 1
        p = event.payload
        ts = _iso_or_none(p.get("timestamp")) or event.timestamp.isoformat()
        record = {
            "incident_id": p.get("incident_id"),
            "resource_id": p.get("resource_id"),
            "action": p.get("action"),
            "rollback_action": p.get("rollback_action", "rollback"),
            "success": bool(p.get("success")),
            "message": p.get("message"),
            "timestamp": ts,
        }
        self.rollbacks.append(record)
        incident = self.incidents.get(p.get("incident_id"))
        if incident is not None:
            incident["rollback_attempted"] = True
            incident["rollback_success"] = record["success"]
            state = p.get("incident_status") or ("resolved" if record["success"] else "failed")
            incident["lifecycle_state"] = state
            if state == "resolved":
                incident["resolved_at"] = ts

    @BaseAgent.subscribe(EVENT_OPTIMIZATION_RECOMMENDED)
    async def _on_optimization(self, event) -> None:
        self._event_counts[event.type] += 1
        payload = dict(event.payload)
        payload.setdefault("timestamp", event.timestamp.isoformat())
        self.record_optimization(payload)

    # ------------------------------------------------------------------ #
    # Tick - generate report
    # ------------------------------------------------------------------ #
    async def tick(self) -> None:
        report = self._generate_report()
        await bus.publish(
            Event(
                type=EVENT_REPORT_GENERATED,
                source=self.agent_id,
                payload=report.model_dump(mode="json"),
            )
        )
        self._report_count += 1

    # ------------------------------------------------------------------ #
    # SLA helpers
    # ------------------------------------------------------------------ #
    def _compute_sla(self, incidents: list[dict]) -> dict[str, Any]:
        durations: list[float] = []
        for inc in incidents:
            created = parse_utc(inc.get("created_at"))
            resolved = parse_utc(inc.get("resolved_at"))
            if created and resolved and resolved >= created:
                durations.append((resolved - created).total_seconds())
        if not durations:
            return {
                "mean_time_to_resolve_seconds": None,
                "sla_adherence_percent": None,
                "resolved_sample_size": 0,
                "resolved_within_sla": 0,
                "sla_target_seconds": self.sla_target_seconds,
            }
        within_sla = sum(1 for d in durations if d <= self.sla_target_seconds)
        return {
            "mean_time_to_resolve_seconds": round(sum(durations) / len(durations), 2),
            "sla_adherence_percent": round(within_sla / len(durations) * 100.0, 2),
            "resolved_sample_size": len(durations),
            "resolved_within_sla": within_sla,
            "sla_target_seconds": self.sla_target_seconds,
        }

    # ------------------------------------------------------------------ #
    # Report generation
    # ------------------------------------------------------------------ #
    def _generate_report(self) -> SlaReport:
        now = utc_now()
        period_start = now - timedelta(hours=1)
        relevant = [
            inc for inc in self.incidents.values()
            if (parse_utc(inc.get("created_at")) or now) >= period_start
        ]
        total = len(relevant)
        resolved = sum(
            1 for i in relevant if i.get("lifecycle_state") == "resolved"
        )
        failed = sum(
            1 for i in relevant if i.get("lifecycle_state") == "failed"
        )
        sla = self._compute_sla(relevant)

        by_severity: dict[str, int] = defaultdict(int)
        for i in relevant:
            by_severity[str(i.get("severity") or "unknown")] += 1

        return SlaReport(
            period_start=period_start,
            period_end=now,
            total_incidents=total,
            resolved_incidents=resolved,
            failed_incidents=failed,
            mean_time_to_resolve_seconds=sla["mean_time_to_resolve_seconds"],
            sla_target_seconds=self.sla_target_seconds,
            sla_adherence_percent=sla["sla_adherence_percent"],
            resolved_sample_size=sla["resolved_sample_size"],
            resolved_within_sla=sla["resolved_within_sla"],
            by_severity=dict(by_severity),
        )

    # ------------------------------------------------------------------ #
    # Shared-state views
    # ------------------------------------------------------------------ #
    def _optimizer_recommendations(self) -> list[dict]:
        merged: dict[str, dict] = {}
        for rec in self.optimization_recommendations:
            key = str(rec.get("id") or (
                f"{rec.get('resource_id')}:{rec.get('decision')}:{rec.get('timestamp')}"
            ))
            merged[key] = rec
        if self.optimizer is not None:
            for rec in self.optimizer.get_recommendations():
                data = rec.model_dump(mode="json") if hasattr(rec, "model_dump") else dict(rec)
                decision = data.get("decision")
                if hasattr(decision, "value"):
                    data["decision"] = decision.value
                merged[str(data.get("id"))] = data
        return list(merged.values())

    def _resource_health(self) -> dict[str, Any]:
        now = utc_now()
        recent_cutoff = now - timedelta(minutes=15)
        latest_all = self.telemetry.latest() if self.telemetry is not None else {}

        resource_ids = {r.resource_id for r in cmdb.all()} | set(latest_all.keys())
        statuses: dict[str, str] = {}

        recent_anomaly_resources = set()
        for anomaly in self.anomalies:
            ts = parse_utc(anomaly.get("timestamp"))
            if ts and ts >= recent_cutoff:
                recent_anomaly_resources.add(anomaly.get("resource_id"))

        active_incident_severity: dict[str, str] = {}
        for inc in self.incidents.values():
            if inc.get("lifecycle_state") in _ACTIVE_STATES:
                rid = inc.get("resource_id")
                sev = str(inc.get("severity") or "P3")
                prev = active_incident_severity.get(rid)
                order = {"P1": 4, "P2": 3, "P3": 2, "P4": 1}
                if prev is None or order.get(sev, 0) > order.get(prev, 0):
                    active_incident_severity[rid] = sev

        for rid in resource_ids:
            status = "healthy"
            latest = latest_all.get(rid, {})

            def value(name: str) -> float | None:
                point = latest.get(name)
                if not point:
                    return None
                try:
                    return float(point.get("value"))
                except (TypeError, ValueError):
                    return None

            cpu = value("cpu_utilization")
            mem = value("memory_utilization")
            disk = value("disk_utilization")
            net_in = value("network_in_bytes")

            for reading in (cpu, mem, disk):
                if reading is None:
                    continue
                if reading >= 90.0:
                    status = "unhealthy"
                elif reading >= 80.0 and status == "healthy":
                    status = "warning"
            if net_in is not None:
                if net_in >= 6_000_000.0:
                    status = "unhealthy"
                elif net_in >= 3_000_000.0 and status == "healthy":
                    status = "warning"

            if rid in recent_anomaly_resources and status == "healthy":
                status = "warning"
            incident_sev = active_incident_severity.get(rid)
            if incident_sev == "P1":
                status = "unhealthy"
            elif incident_sev in ("P2", "P3") and status == "healthy":
                status = "warning"

            statuses[rid] = status

        healthy = sum(1 for s in statuses.values() if s == "healthy")
        warning = sum(1 for s in statuses.values() if s == "warning")
        unhealthy = sum(1 for s in statuses.values() if s == "unhealthy")
        return {
            "total_resources": len(statuses),
            "healthy_resources": healthy,
            "warning_resources": warning,
            "unhealthy_resources": unhealthy,
            "resources_by_status": statuses,
        }

    # ------------------------------------------------------------------ #
    # Dashboard
    # ------------------------------------------------------------------ #
    def dashboard(self, include_lists: bool = True) -> dict[str, Any]:
        now = utc_now()
        period_start = now - timedelta(hours=24)

        recent_incidents = [
            i for i in self.incidents.values()
            if (parse_utc(i.get("created_at")) or now) >= period_start
        ]
        incidents_by_severity: dict[str, int] = defaultdict(int)
        for i in recent_incidents:
            incidents_by_severity[str(i.get("severity") or "unknown")] += 1

        infra = self._resource_health()

        by_state: dict[str, int] = defaultdict(int)
        for inc in self.incidents.values():
            by_state[str(inc.get("lifecycle_state") or "open")] += 1

        # --- Anomalies ---
        recent_anomalies = [
            a for a in self.anomalies
            if (parse_utc(a.get("timestamp")) or now) >= period_start
        ]
        anomalies_by_severity: dict[str, int] = defaultdict(int)
        anomalies_by_metric: dict[str, int] = defaultdict(int)
        for a in self.anomalies:
            anomalies_by_severity[str(a.get("severity") or "unknown")] += 1
            anomalies_by_metric[str(a.get("metric_name") or "unknown")] += 1

        # --- Predictions ---
        recent_predictions = [
            p for p in self.predictions
            if (parse_utc(p.get("timestamp")) or now) >= period_start
        ]
        pred_by_failure: dict[str, int] = defaultdict(int)
        pred_probs: list[float] = []
        for p in self.predictions:
            pred_by_failure[str(p.get("failure_type") or "unknown")] += 1
            try:
                pred_probs.append(float(p.get("probability")))
            except (TypeError, ValueError):
                pass

        matched = 0
        successful_after_prediction = 0
        for pred in self.predictions:
            for rem in self.remediations:
                if (
                    pred.get("resource_id") == rem.get("resource_id")
                    and rem.get("failure_type") in (None, pred.get("failure_type"))
                ):
                    matched += 1
                    if rem.get("success"):
                        successful_after_prediction += 1
                    break

        # --- Remediation ---
        total_remediations = len(self.remediations)
        blocked = sum(1 for r in self.remediations if r.get("blocked"))
        executed = total_remediations - blocked
        remediation_successes = sum(1 for r in self.remediations if r.get("success"))
        remediation_failures = sum(
            1 for r in self.remediations if not r.get("success") and not r.get("blocked")
        )
        remediation_success_rate = (
            round(remediation_successes / executed * 100.0, 2) if executed else None
        )
        verified_remediations = sum(
            1 for r in self.remediations
            if isinstance(r.get("verification"), dict) and r["verification"].get("verified")
        )

        # --- Optimization ---
        opt_recs = self._optimizer_recommendations()
        decision_counts: dict[str, int] = defaultdict(int)
        measured_savings = 0.0
        measured_count = 0
        unverified_savings = 0.0
        for rec in opt_recs:
            decision = rec.get("decision")
            if hasattr(decision, "value"):
                decision = decision.value
            decision_counts[str(decision or "unknown")] += 1
            savings = rec.get("estimated_savings_percent")
            try:
                savings_val = float(savings) if savings is not None else None
            except (TypeError, ValueError):
                savings_val = None
            if rec.get("savings_measured") and savings_val is not None:
                measured_savings += savings_val
                measured_count += 1
            elif savings_val is not None:
                unverified_savings += savings_val

        sla = self._compute_sla(list(self.incidents.values()))

        dashboard: dict[str, Any] = {
            "report_count": self._report_count,
            "generated_at": now.isoformat(),
            "data_sources": {
                "telemetry_store": self.telemetry.summary() if self.telemetry else None,
                "optimizer_attached": self.optimizer is not None,
                "incident_manager_attached": self.incident_manager is not None,
                "ground_truth_available": False,
                "ground_truth_note": (
                    "Prediction accuracy against verified failures is unavailable in "
                    "live operation; see the offline evaluation report."
                ),
            },
            "infrastructure": {
                "total_resources": infra["total_resources"],
                "healthy_resources": infra["healthy_resources"],
                "warning_resources": infra["warning_resources"],
                "unhealthy_resources": infra["unhealthy_resources"],
                "resources_by_status": infra["resources_by_status"],
            },
            "anomalies": {
                "total_detected": len(self.anomalies),
                "recent_24h": len(recent_anomalies),
                "by_severity": dict(anomalies_by_severity),
                "by_metric": dict(anomalies_by_metric),
            },
            "failure_predictions": {
                "total": len(self.predictions),
                "recent_24h": len(recent_predictions),
                "by_failure_type": dict(pred_by_failure),
                "probability_mean": (
                    round(sum(pred_probs) / len(pred_probs), 4) if pred_probs else None
                ),
                "matched_with_remediation": matched,
                "successful_remediations_after_prediction": successful_after_prediction,
                "accuracy_when_ground_truth_available": None,
            },
            "incidents": {
                "total": len(self.incidents),
                "recent_24h": len(recent_incidents),
                "by_severity": dict(incidents_by_severity),
                "by_state": dict(by_state),
                "open": by_state.get("open", 0),
                "investigating": by_state.get("investigating", 0),
                "in_progress": by_state.get("in_progress", 0),
                "resolved": by_state.get("resolved", 0),
                "failed": by_state.get("failed", 0),
                "escalated": by_state.get("escalated", 0),
                "blocked": by_state.get("blocked", 0),
            },
            "remediation": {
                "total": total_remediations,
                "executed": executed,
                "successes": remediation_successes,
                "failures": remediation_failures,
                "blocked": blocked,
                "verified": verified_remediations,
                "success_rate_percent": remediation_success_rate,
                "rollbacks": len(self.rollbacks),
                "rollback_successes": sum(1 for r in self.rollbacks if r.get("success")),
                "by_action": self._count_by(self.remediations, "action"),
            },
            "resource_optimization": {
                "total_recommendations": len(opt_recs),
                "by_decision": dict(decision_counts),
                "scale_out": decision_counts.get("scale_out", 0),
                "scale_in": decision_counts.get("scale_in", 0),
                "maintain": decision_counts.get("maintain", 0),
                "estimated_unverified_savings_percent": round(unverified_savings, 2),
                "measured_savings_percent": (
                    round(measured_savings, 2) if measured_count else None
                ),
                "measured_recommendations": measured_count,
                "savings_note": (
                    "Estimated savings are unverified until post-optimization measurement."
                ),
            },
            "sla": {
                "mean_time_to_resolve_seconds": sla["mean_time_to_resolve_seconds"],
                "sla_target_seconds": sla["sla_target_seconds"],
                "sla_adherence_percent": sla["sla_adherence_percent"],
                "resolved_sample_size": sla["resolved_sample_size"],
                "resolved_within_sla": sla["resolved_within_sla"],
            },
            "event_counts": dict(self._event_counts),
        }

        if include_lists:
            dashboard.update({
                "recommendations": opt_recs[-100:],
                "recent_anomalies": self.anomalies[-50:],
                "recent_predictions": self.predictions[-50:],
                "recent_remediations": self.remediations[-50:],
                "rollback_events": self.rollbacks[-50:],
                "incident_list": sorted(
                    self.incidents.values(),
                    key=lambda i: i.get("created_at") or "",
                    reverse=True,
                )[:100],
            })
        return dashboard

    @staticmethod
    def _count_by(records: list[dict], key: str) -> dict[str, int]:
        counts: dict[str, int] = defaultdict(int)
        for rec in records:
            counts[str(rec.get(key) or "unknown")] += 1
        return dict(counts)

    def health(self) -> dict:
        h = super().health()
        dash = self.dashboard(include_lists=False)
        h.update({
            "report_count": dash["report_count"],
            "total_anomalies": dash["anomalies"]["total_detected"],
            "total_predictions": dash["failure_predictions"]["total"],
            "total_incidents": dash["incidents"]["total"],
            "total_remediations": dash["remediation"]["total"],
        })
        return h
