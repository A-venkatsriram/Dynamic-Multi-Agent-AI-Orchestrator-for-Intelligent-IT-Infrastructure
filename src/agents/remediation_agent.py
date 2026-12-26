"""Remediation & Deployment Agent with intelligent adaptive remediation.

Features:
- Context-aware action selection (resource-specific, failure-category-specific)
- Allowlisted operations only (no arbitrary shell commands)
- Pre-execution validation (high-impact actions on critical resources require approval)
- Real pre/post metric capture and post-remediation verification
- Verified outcomes only update DecisionPolicy (blocked/unmeasured actions never do)
- Execution / verification / overall / rollback outcomes tracked separately
- Simulated rollback support with explicit rollback events
- Escalation on failed remediation
- Publishes incident lifecycle events for reporting and the dashboard
"""

from __future__ import annotations

import asyncio
import hashlib
import random
import time
from datetime import datetime, timezone
from typing import Any

from agents.base_agent import BaseAgent
from data.cmdb import cmdb
from data.telemetry_store import TelemetryStore
from events.event_bus import (
    Event,
    EVENT_FAILURE_PREDICTED,
    EVENT_INCIDENT_CREATED,
    EVENT_INCIDENT_UPDATED,
    EVENT_REMEDIATION_COMPLETED,
    EVENT_REMEDIATION_FAILED,
    EVENT_REMEDIATION_ROLLBACK,
    EVENT_REMEDIATION_STARTED,
    bus,
)
from incidents.manager import IncidentLifecycleState, IncidentManager, IncidentSeverity
from incidents import ExtendedIncident
from models import (
    RemediationAction,
    RemediationResult,
    ResourceType,
    Severity,
)
from optimization.engine import ResourceOptimizer
from policies.decision_policy import DecisionPolicy
from utils.logging import get_logger
from utils.timestamps import utc_now

logger = get_logger("remediation_agent")

# Allowlisted operations - only these may be executed
ALLOWLISTED_ACTIONS: set[RemediationAction] = {
    RemediationAction.RESTART_SERVICE,
    RemediationAction.SCALE_OUT,
    RemediationAction.SCALE_IN,
    RemediationAction.FAILOVER,
    RemediationAction.CLEAR_CACHE,
    RemediationAction.NO_OP,
}

# High-impact actions that require approval on critical resources
HIGH_IMPACT_ACTIONS: set[RemediationAction] = {
    RemediationAction.FAILOVER,
    RemediationAction.SCALE_IN,
}

# Simulated environment response strength per (action, failure_type).
# This models how strongly the environment reacts to an action; verification
# then measures the actual before/after metrics. Values <= 0.5 produce no
# measurable improvement in the simulated environment.
BASE_SUCCESS = {
    (RemediationAction.RESTART_SERVICE, "service_crash"): 0.92,
    (RemediationAction.RESTART_SERVICE, "service_degradation"): 0.70,
    (RemediationAction.SCALE_OUT, "cpu_exhaustion"): 0.88,
    (RemediationAction.SCALE_OUT, "memory_exhaustion"): 0.75,
    (RemediationAction.FAILOVER, "disk_capacity_failure"): 0.65,
    (RemediationAction.FAILOVER, "network_congestion"): 0.60,
    (RemediationAction.CLEAR_CACHE, "application_degradation"): 0.80,
    (RemediationAction.PATCH, "service_crash"): 0.55,
    (RemediationAction.ROLLBACK, "service_crash"): 0.60,
    (RemediationAction.SCALE_IN, "cpu_exhaustion"): 0.30,
    (RemediationAction.NO_OP, "resource_failure"): 0.05,
}

# Minimum relative improvement (5%) required to call a remediation verified.
IMPROVEMENT_THRESHOLD = 0.05

_METRIC_KEY_TO_FIELD = {
    "cpu_utilization": "cpu_percent",
    "memory_utilization": "memory_percent",
    "disk_utilization": "disk_percent",
    "network_in_bytes": "network_in_bytes",
    "network_out_bytes": "network_out_bytes",
}

_FIELD_TO_METRIC_KEY = {v: k for k, v in _METRIC_KEY_TO_FIELD.items()}


def _ground_truth_success(action: RemediationAction, failure_type: str) -> float:
    return BASE_SUCCESS.get((action, failure_type), 0.40)


class RemediationAgent(BaseAgent):
    def __init__(
        self,
        agent_id: str = "remediation-agent-01",
        interval_seconds: float = 2.0,
        policy: DecisionPolicy | None = None,
        auto_remediate: bool = True,
        incident_manager: IncidentManager | None = None,
        resource_optimizer: ResourceOptimizer | None = None,
        telemetry: TelemetryStore | None = None,
        require_approval_for_high_impact: bool = True,
        execution_delay_range: tuple[float, float] = (2.0, 8.0),
        verification_delay_seconds: float = 0.5,
        rollback_delay_seconds: float = 1.0,
        rollback_probability: float = 0.6,
        rollback_success_probability: float = 0.7,
        **kwargs: Any,
    ) -> None:
        super().__init__(agent_id, "Remediation & Deployment Agent", interval_seconds, **kwargs)
        self.policy = policy or DecisionPolicy()
        self.auto_remediate = auto_remediate
        self.incident_manager = incident_manager
        self.resource_optimizer = resource_optimizer
        self.telemetry = telemetry
        self.require_approval_for_high_impact = require_approval_for_high_impact
        self.execution_delay_range = execution_delay_range
        self.verification_delay_seconds = verification_delay_seconds
        self.rollback_delay_seconds = rollback_delay_seconds
        self.rollback_probability = rollback_probability
        self.rollback_success_probability = rollback_success_probability

        self._pending: dict[str, dict[str, Any]] = {}  # incident_id -> context
        self._pre_remediation_metrics: dict[str, dict[str, Any]] = {}
        self._active: set[str] = set()
        self._seen_prediction_ids: set[str] = set()
        self._published_incidents: set[str] = set()
        self._resource_state: dict[str, dict[str, float]] = {}

        # Outcome counters (kept separate so execution, verification,
        # overall success and rollback are never conflated)
        self._remediation_count = 0
        self._success_count = 0
        self._verified_success_count = 0
        self._execution_attempts = 0
        self._execution_successes = 0
        self._verifications_performed = 0
        self._verification_passed = 0
        self._blocked_count = 0
        self._rollback_count = 0
        self._rollback_success_count = 0
        self._escalation_count = 0

    # ------------------------------------------------------------------ #
    # Event handler
    # ------------------------------------------------------------------ #
    @BaseAgent.subscribe(EVENT_FAILURE_PREDICTED)
    async def _on_failure_predicted(self, event) -> None:
        payload = event.payload
        prediction_id = payload.get("id")
        if prediction_id:
            if prediction_id in self._seen_prediction_ids:
                logger.debug("[%s] duplicate prediction %s ignored", self.agent_id, prediction_id)
                return
            if len(self._seen_prediction_ids) > 5000:
                self._seen_prediction_ids.clear()
            self._seen_prediction_ids.add(prediction_id)

        resource_id = payload.get("resource_id", "")
        failure_type = payload.get("failure_type", "resource_failure")
        probability = float(payload.get("probability", 0))
        resource_type_str = payload.get("resource_type", "server")

        entry = cmdb.get(resource_id)
        criticality = entry.criticality if entry else "tier-2"
        is_critical = criticality in ("tier-1", "tier-0")

        try:
            resource_type_enum = ResourceType(resource_type_str)
        except ValueError:
            resource_type_enum = ResourceType.SERVER

        # Auto-remediate only high-confidence predictions on critical resources
        if self.auto_remediate and probability >= 0.7 and is_critical:
            incident = await self._create_incident(
                resource_id, resource_type_enum, failure_type, probability, criticality,
                prediction_id=prediction_id,
            )
            if incident.id in self._active:
                logger.info(
                    "[%s] incident %s is already being remediated - skipping duplicate",
                    self.agent_id, incident.id,
                )
                return
            self._pending[incident.id] = {
                "failure_type": failure_type,
                "resource_type": resource_type_str,
                "resource_id": resource_id,
                "criticality": criticality,
                "is_critical": is_critical,
            }
            await self._remediate(incident)
        else:
            logger.info(
                "[%s] prediction below auto-remediate threshold (p=%.2f, critical=%s) - queued",
                self.agent_id, probability, is_critical,
            )

    # ------------------------------------------------------------------ #
    # Incident creation / lifecycle events
    # ------------------------------------------------------------------ #
    async def _create_incident(
        self,
        resource_id: str,
        resource_type: ResourceType,
        failure_type: str,
        probability: float,
        criticality: str,
        prediction_id: str | None = None,
    ) -> ExtendedIncident:
        severity = IncidentSeverity.P1 if probability >= 0.85 else IncidentSeverity.P2
        requires_approval = (
            self.require_approval_for_high_impact and criticality in ("tier-1", "tier-0")
        )
        title = f"Predicted {failure_type} on {resource_id}"
        description = (
            f"ML predicts {failure_type} with probability {probability:.0%} "
            f"on {resource_id} (criticality={criticality}). Auto-remediation initiated."
        )

        # Use incident manager if available, otherwise create directly
        if self.incident_manager:
            inc = self.incident_manager.create_incident(
                resource_id=resource_id,
                resource_type=resource_type,
                title=title,
                description=description,
                failure_category=failure_type,
                source_severity=Severity.HIGH if probability >= 0.85 else Severity.MEDIUM,
                tags={
                    "criticality": criticality,
                    "probability": f"{probability:.4f}",
                    **({"prediction_id": str(prediction_id)} if prediction_id else {}),
                },
                requires_approval=requires_approval,
            )
        else:
            inc = ExtendedIncident(
                resource_id=resource_id,
                resource_type=resource_type,
                title=title,
                description=description,
                severity=severity,
                failure_category=failure_type,
                prediction_id=prediction_id,
                requires_approval=requires_approval,
                tags={"criticality": criticality, "probability": f"{probability:.4f}"},
            )
            inc.add_timeline_event(
                IncidentLifecycleState.OPEN, "Incident created", actor="remediation_agent"
            )

        if prediction_id and inc.prediction_id is None:
            inc.prediction_id = prediction_id

        if inc.id not in self._published_incidents:
            self._published_incidents.add(inc.id)
            await bus.publish(
                Event(
                    type=EVENT_INCIDENT_CREATED,
                    source=self.agent_id,
                    payload={
                        "id": inc.id,
                        "resource_id": inc.resource_id,
                        "resource_type": inc.resource_type.value,
                        "title": inc.title,
                        "description": inc.description,
                        "severity": inc.severity.value,
                        "lifecycle_state": inc.lifecycle_state.value,
                        "timestamp": inc.timestamp.isoformat(),
                        "created_at": inc.timestamp.isoformat(),
                        "prediction_id": inc.prediction_id,
                        "failure_category": inc.failure_category,
                        "correlation_id": inc.correlation_id,
                        "requires_approval": inc.requires_approval,
                        "tags": dict(inc.tags),
                    },
                )
            )
        return inc

    async def _publish_incident_update(self, incident: ExtendedIncident, reason: str) -> None:
        await bus.publish(
            Event(
                type=EVENT_INCIDENT_UPDATED,
                source=self.agent_id,
                payload={
                    "id": incident.id,
                    "resource_id": incident.resource_id,
                    "resource_type": incident.resource_type.value,
                    "lifecycle_state": incident.lifecycle_state.value,
                    "severity": incident.severity.value,
                    "resolved_at": (
                        incident.resolved_at.isoformat() if incident.resolved_at else None
                    ),
                    "timestamp": utc_now().isoformat(),
                    "reason": reason,
                    "remediation_action": (
                        incident.remediation_action.value
                        if incident.remediation_action else None
                    ),
                    "escalation_level": incident.escalation_level,
                },
            )
        )

    # ------------------------------------------------------------------ #
    # Remediation execution
    # ------------------------------------------------------------------ #
    async def _remediate(self, incident: ExtendedIncident) -> None:
        context = self._pending.get(incident.id)
        if not context:
            return
        if incident.id in self._active:
            return
        if incident.lifecycle_state in (
            IncidentLifecycleState.RESOLVED,
            IncidentLifecycleState.FAILED,
        ):
            return
        self._active.add(incident.id)

        try:
            failure_type = context["failure_type"]
            resource_type = context["resource_type"]
            is_critical = context["is_critical"]

            # --- Select action via context-aware policy ---
            recommended = self._recommend(failure_type)
            action = self.policy.select_action(
                resource_type, failure_type,
                recommended=recommended,
                resource_id=incident.resource_id,
                is_critical=is_critical,
                allowed_actions=ALLOWLISTED_ACTIONS,
            )
            incident.remediation_action = action

            # --- Safety validation ---
            if action not in ALLOWLISTED_ACTIONS:
                logger.warning(
                    "[%s] action %s not allowlisted - refusing execution",
                    self.agent_id, action.value,
                )
                await self._block_remediation(incident, action, "action_not_allowlisted")
                return

            # High-impact actions on critical resources require approval
            if self.require_approval_for_high_impact and action in HIGH_IMPACT_ACTIONS and is_critical:
                logger.warning(
                    "[%s] high-impact action %s on critical resource %s requires approval",
                    self.agent_id, action.value, incident.resource_id,
                )
                await self._block_remediation(incident, action, "approval_required")
                return

            # --- Capture pre-remediation metrics for verification ---
            pre_metrics = self._capture_metrics(incident.resource_id, failure_type=failure_type)
            self._pre_remediation_metrics[incident.id] = pre_metrics

            await bus.publish(
                Event(
                    type=EVENT_REMEDIATION_STARTED,
                    source=self.agent_id,
                    payload={
                        "incident_id": incident.id,
                        "resource_id": incident.resource_id,
                        "action": action.value,
                        "failure_type": failure_type,
                        "pre_metrics": pre_metrics,
                    },
                )
            )
            logger.info(
                "[%s] starting remediation %s on %s (action=%s, critical=%s)",
                self.agent_id, incident.id, incident.resource_id, action.value, is_critical,
            )

            # --- Simulated execution; elapsed time is measured monotonically ---
            execution_start = time.monotonic()
            await asyncio.sleep(random.uniform(*self.execution_delay_range))
            self._execution_attempts += 1
            execution_ok = True
            execution_error: str | None = None
            try:
                self._apply_action_effect(incident.resource_id, action, failure_type)
                self._execution_successes += 1
            except Exception as exc:  # noqa: BLE001
                execution_ok = False
                execution_error = str(exc)
                logger.exception("[%s] remediation execution failed: %s", self.agent_id, exc)

            # --- Post-remediation verification (measured before/after) ---
            verification = await self._verify_remediation(
                incident, action, failure_type, pre_metrics,
            )
            duration = round(max(0.0, time.monotonic() - execution_start), 3)

            # Separate verification counters
            if verification["verified"]:
                self._verifications_performed += 1
                if verification["improved"]:
                    self._verification_passed += 1

            success = bool(execution_ok and verification["improved"])
            self._remediation_count += 1
            if success:
                self._success_count += 1
                self._verified_success_count += 1
                self._resolve_incident(incident)
            else:
                self._mark_incident_failed(incident)
                recovered = False
                if action != RemediationAction.NO_OP and random.random() < self.rollback_probability:
                    recovered = await self._attempt_rollback(incident, action)
                if not recovered and incident.escalation_level < incident.max_escalation_level:
                    await self._escalate(incident)

            # --- Record outcome: only verified measurements update the policy ---
            self.policy.record_outcome(
                action, success, resource_type, failure_type,
                resource_id=incident.resource_id,
                verified=verification["verified"],
            )

            reason = verification["reason"]
            if not execution_ok:
                reason = f"execution error: {execution_error}"
            result = RemediationResult(
                incident_id=incident.id,
                resource_id=incident.resource_id,
                action=action,
                success=success,
                duration_seconds=duration,
                message=(
                    "remediation verified successful"
                    if success
                    else f"remediation failed - {reason}"
                ),
                tags={
                    "execution_ok": str(execution_ok),
                    "verified": str(verification["verified"]),
                    "improved": str(verification["improved"]),
                },
            )
            event_type = EVENT_REMEDIATION_COMPLETED if success else EVENT_REMEDIATION_FAILED
            await bus.publish(
                Event(
                    type=event_type,
                    source=self.agent_id,
                    payload={
                        **result.model_dump(mode="json"),
                        "failure_type": failure_type,
                        "incident_status": incident.lifecycle_state.value,
                        "execution_ok": execution_ok,
                        "verification": verification,
                    },
                )
            )
            await self._publish_incident_update(
                incident, "remediation_succeeded" if success else "remediation_failed"
            )
            logger.info(
                "[%s] remediation %s %s (action=%s, verified=%s, improved=%s, duration=%.2fs)",
                self.agent_id, incident.id,
                "SUCCEEDED" if success else "FAILED", action.value,
                verification["verified"], verification["improved"], duration,
            )

            # --- Resource optimization feedback (post-remediation measurement) ---
            if self.resource_optimizer and verification["verified"]:
                post = verification["post_metrics"]
                self.resource_optimizer.record_utilization(
                    resource_id=incident.resource_id,
                    cpu_percent=post.get("cpu_percent", 0.0),
                    memory_percent=post.get("memory_percent", 0.0),
                    disk_percent=post.get("disk_percent", 0.0),
                    network_in_bytes=post.get("network_in_bytes", 0.0),
                    network_out_bytes=post.get("network_out_bytes", 0.0),
                    tags={"post_remediation": "true"},
                )
        finally:
            self._active.discard(incident.id)
            self._pending.pop(incident.id, None)
            self._pre_remediation_metrics.pop(incident.id, None)

    # ------------------------------------------------------------------ #
    # Resource state / measurement
    # ------------------------------------------------------------------ #
    def _ensure_state(self, resource_id: str, failure_type: str | None = None) -> dict[str, float]:
        state = self._resource_state.get(resource_id)
        if state is not None:
            return state

        # Seed from the shared telemetry store when it has observations.
        telemetry_values: dict[str, float] = {}
        if self.telemetry is not None:
            for metric_key, field in _METRIC_KEY_TO_FIELD.items():
                point = self.telemetry.latest_for(resource_id).get(metric_key)
                if point is not None:
                    try:
                        telemetry_values[field] = float(point["value"])
                    except (TypeError, ValueError):
                        pass

        # Deterministic per-resource simulated baseline for missing dimensions.
        seed = int(hashlib.sha256(resource_id.encode("utf-8")).hexdigest()[:8], 16)
        rng = random.Random(seed)
        state = {
            "cpu_percent": round(rng.uniform(35.0, 75.0), 2),
            "memory_percent": round(rng.uniform(40.0, 75.0), 2),
            "disk_percent": round(rng.uniform(40.0, 75.0), 2),
            "network_in_bytes": round(rng.uniform(500_000.0, 2_000_000.0), 2),
            "network_out_bytes": round(rng.uniform(400_000.0, 1_500_000.0), 2),
        }
        # Reflect the reported fault pressure in the simulated pre-state.
        if failure_type == "cpu_exhaustion":
            state["cpu_percent"] = round(rng.uniform(86.0, 97.0), 2)
        elif failure_type == "memory_exhaustion":
            state["memory_percent"] = round(rng.uniform(86.0, 97.0), 2)
        elif failure_type == "disk_capacity_failure":
            state["disk_percent"] = round(rng.uniform(88.0, 97.0), 2)
        elif failure_type == "network_congestion":
            state["network_in_bytes"] = round(rng.uniform(5_000_000.0, 8_000_000.0), 2)
        elif failure_type in ("application_degradation", "service_crash", "service_unavailability"):
            state["cpu_percent"] = round(rng.uniform(68.0, 84.0), 2)
            state["memory_percent"] = round(rng.uniform(70.0, 86.0), 2)

        state.update(telemetry_values)
        self._resource_state[resource_id] = state
        return state

    def _apply_action_effect(
        self, resource_id: str, action: RemediationAction, failure_type: str
    ) -> bool:
        """Simulate the environment's response to an executed action.

        The response strength is derived from the action/failure compatibility.
        Verification does not trust this method's return value: it independently
        compares the captured before/after metrics.
        """
        state = self._ensure_state(resource_id, failure_type)
        strength = _ground_truth_success(action, failure_type)

        def clamp_pct(v: float) -> float:
            return max(1.0, min(100.0, v))

        applied = True
        if action == RemediationAction.NO_OP:
            applied = False
        elif action == RemediationAction.SCALE_IN:
            # Scaling in on a pressured resource can make things worse.
            state["cpu_percent"] = clamp_pct(state["cpu_percent"] * 1.15)
            state["memory_percent"] = clamp_pct(state["memory_percent"] * 1.08)
        elif strength < 0.5:
            # Ineffective action/failure pairing: executed cleanly, no effect.
            applied = False
        else:
            factor = 0.35 * strength
            if action == RemediationAction.SCALE_OUT:
                state["cpu_percent"] = clamp_pct(state["cpu_percent"] * (1.0 - factor))
                state["memory_percent"] = clamp_pct(state["memory_percent"] * (1.0 - factor * 0.85))
            elif action == RemediationAction.RESTART_SERVICE:
                state["cpu_percent"] = clamp_pct(state["cpu_percent"] * (1.0 - factor * 0.7))
                state["memory_percent"] = clamp_pct(state["memory_percent"] * (1.0 - factor * 0.9))
            elif action == RemediationAction.CLEAR_CACHE:
                state["cpu_percent"] = clamp_pct(state["cpu_percent"] * (1.0 - factor * 0.8))
                state["memory_percent"] = clamp_pct(state["memory_percent"] * (1.0 - factor))
            elif action == RemediationAction.FAILOVER:
                state["cpu_percent"] = clamp_pct(state["cpu_percent"] * (1.0 - factor * 0.6))
                state["memory_percent"] = clamp_pct(state["memory_percent"] * (1.0 - factor * 0.5))
                state["disk_percent"] = clamp_pct(state["disk_percent"] * (1.0 - factor))
                state["network_in_bytes"] = max(0.0, state["network_in_bytes"] * (1.0 - factor))
                state["network_out_bytes"] = max(0.0, state["network_out_bytes"] * (1.0 - factor))

        if self.telemetry is not None:
            ts = utc_now().isoformat()
            for field, metric_key in _FIELD_TO_METRIC_KEY.items():
                self.telemetry.record(
                    {
                        "resource_id": resource_id,
                        "name": metric_key,
                        "value": state[field],
                        "timestamp": ts,
                        "tags": {"source": "remediation_effect", "action": action.value},
                    }
                )
        return applied

    def _capture_metrics(
        self, resource_id: str, failure_type: str | None = None
    ) -> dict[str, Any]:
        """Capture current infrastructure metrics from telemetry/simulated state."""
        state = self._ensure_state(resource_id, failure_type)
        source = "simulated_state"
        if self.telemetry is not None:
            latest = self.telemetry.latest_for(resource_id)
            found = False
            for metric_key, field in _METRIC_KEY_TO_FIELD.items():
                point = latest.get(metric_key)
                if point is not None:
                    try:
                        state[field] = float(point["value"])
                        found = True
                    except (TypeError, ValueError):
                        pass
            if found:
                source = "telemetry_store"

        entry = cmdb.get(resource_id)
        provider_str = entry.provider.value if (entry and entry.provider) else None
        region_str = entry.region if entry else None
        return {
            "resource_id": resource_id,
            "timestamp": utc_now().isoformat(),
            "cpu_percent": round(state["cpu_percent"], 2),
            "memory_percent": round(state["memory_percent"], 2),
            "disk_percent": round(state["disk_percent"], 2),
            "network_in_bytes": round(state["network_in_bytes"], 2),
            "network_out_bytes": round(state["network_out_bytes"], 2),
            "provider": provider_str,
            "region": region_str,
            "source": source,
        }

    async def _verify_remediation(
        self,
        incident: ExtendedIncident,
        action: RemediationAction,
        failure_type: str,
        pre_metrics: dict[str, Any],
    ) -> dict[str, Any]:
        """Verify remediation by comparing measured pre and post metrics."""
        await asyncio.sleep(self.verification_delay_seconds)
        post_metrics = self._capture_metrics(incident.resource_id)

        def improved(field: str) -> tuple[bool, float]:
            pre = float(pre_metrics.get(field, 0.0) or 0.0)
            post = float(post_metrics.get(field, 0.0) or 0.0)
            if pre <= 0:
                return False, 0.0
            change = (pre - post) / pre
            return post <= pre * (1.0 - IMPROVEMENT_THRESHOLD), (pre - post)

        if failure_type == "cpu_exhaustion":
            ok, _ = improved("cpu_percent")
            relevant = "cpu_percent"
        elif failure_type == "memory_exhaustion":
            ok, _ = improved("memory_percent")
            relevant = "memory_percent"
        elif failure_type == "disk_capacity_failure":
            ok, _ = improved("disk_percent")
            relevant = "disk_percent"
        elif failure_type == "network_congestion":
            ok, _ = improved("network_in_bytes")
            relevant = "network_in_bytes"
        else:
            cpu_ok, _ = improved("cpu_percent")
            mem_ok, _ = improved("memory_percent")
            ok = cpu_ok or mem_ok
            relevant = "cpu_percent or memory_percent"

        pre_val = float(pre_metrics.get(
            "cpu_percent" if "cpu" in relevant else
            "memory_percent" if "memory" in relevant else
            "disk_percent" if "disk" in relevant else "network_in_bytes", 0.0
        ) or 0.0)
        post_val = float(post_metrics.get(
            "cpu_percent" if "cpu" in relevant else
            "memory_percent" if "memory" in relevant else
            "disk_percent" if "disk" in relevant else "network_in_bytes", 0.0
        ) or 0.0)
        change_percent = (
            round((pre_val - post_val) / pre_val * 100.0, 2) if pre_val > 0 else None
        )

        verified = bool(pre_metrics and post_metrics)
        reason = (
            f"measured improvement in {relevant}"
            if ok
            else f"no measurable improvement in {relevant}"
        )
        return {
            "verified": verified,
            "improved": bool(ok),
            "reason": reason,
            "relevant_metric": relevant,
            "change_percent": change_percent,
            "action": action.value,
            "pre_metrics": pre_metrics,
            "post_metrics": post_metrics,
            "post_cpu": post_metrics.get("cpu_percent", 0.0),
            "post_memory": post_metrics.get("memory_percent", 0.0),
            "post_disk": post_metrics.get("disk_percent", 0.0),
            "post_network_in": post_metrics.get("network_in_bytes", 0.0),
            "post_network_out": post_metrics.get("network_out_bytes", 0.0),
        }

    # ------------------------------------------------------------------ #
    # Lifecycle transitions, rollback & escalation
    # ------------------------------------------------------------------ #
    def _resolve_incident(self, incident: ExtendedIncident) -> None:
        if self.incident_manager and self.incident_manager.get_incident(incident.id):
            self.incident_manager.transition_state(
                incident.id, IncidentLifecycleState.RESOLVED,
                actor=self.agent_id, description="Remediation verified successful",
            )
        else:
            incident.add_timeline_event(
                IncidentLifecycleState.RESOLVED,
                "Remediation verified successful",
                actor=self.agent_id,
            )
            incident.resolved_at = utc_now()

    def _mark_incident_failed(self, incident: ExtendedIncident) -> None:
        if self.incident_manager and self.incident_manager.get_incident(incident.id):
            self.incident_manager.transition_state(
                incident.id, IncidentLifecycleState.FAILED,
                actor=self.agent_id, description="Remediation failed verification",
            )
        else:
            incident.add_timeline_event(
                IncidentLifecycleState.FAILED,
                "Remediation failed verification",
                actor=self.agent_id,
            )

    async def _attempt_rollback(
        self, incident: ExtendedIncident, action: RemediationAction
    ) -> bool:
        self._rollback_count += 1
        incident.add_timeline_event(
            IncidentLifecycleState.IN_PROGRESS,
            f"Attempting rollback of {action.value}",
            actor=self.agent_id,
        )
        await asyncio.sleep(self.rollback_delay_seconds)
        rollback_ok = random.random() < self.rollback_success_probability
        if rollback_ok:
            self._rollback_success_count += 1
            incident.add_timeline_event(
                IncidentLifecycleState.RESOLVED,
                f"Rollback of {action.value} succeeded",
                actor=self.agent_id,
            )
            incident.resolved_at = utc_now()
            logger.info("[%s] rollback succeeded for incident %s", self.agent_id, incident.id)
        else:
            logger.warning("[%s] rollback failed for incident %s", self.agent_id, incident.id)

        await bus.publish(
            Event(
                type=EVENT_REMEDIATION_ROLLBACK,
                source=self.agent_id,
                payload={
                    "incident_id": incident.id,
                    "resource_id": incident.resource_id,
                    "action": action.value,
                    "rollback_action": RemediationAction.ROLLBACK.value,
                    "success": rollback_ok,
                    "message": "rollback succeeded" if rollback_ok else "rollback failed",
                    "timestamp": utc_now().isoformat(),
                    "incident_status": incident.lifecycle_state.value,
                },
            )
        )
        await self._publish_incident_update(
            incident, "rollback_succeeded" if rollback_ok else "rollback_failed"
        )
        return rollback_ok

    async def _escalate(self, incident: ExtendedIncident) -> None:
        if self.incident_manager and self.incident_manager.get_incident(incident.id):
            escalated = self.incident_manager.escalate(
                incident.id, actor=self.agent_id
            )
            if not escalated:
                return
        else:
            if incident.escalation_level >= incident.max_escalation_level:
                return
            incident.escalation_level += 1
            incident.add_timeline_event(
                IncidentLifecycleState.ESCALATED,
                f"Escalated to level {incident.escalation_level}",
                actor=self.agent_id,
                metadata={"escalation_level": incident.escalation_level},
            )
        self._escalation_count += 1
        logger.warning(
            "[%s] incident %s escalated to level %d",
            self.agent_id, incident.id, incident.escalation_level,
        )
        await self._publish_incident_update(incident, "escalated")

    async def _block_remediation(
        self, incident: ExtendedIncident, action: RemediationAction, reason: str
    ) -> None:
        """Record a pre-execution block without polluting policy weights."""
        self._blocked_count += 1
        incident.add_timeline_event(
            IncidentLifecycleState.FAILED,
            f"Remediation blocked: {reason}",
            actor=self.agent_id,
            metadata={"action": action.value, "reason": reason},
        )
        context = self._pending.get(incident.id, {})
        # Log as UNVERIFIED outcome: DecisionPolicy ignores it for weight updates.
        self.policy.record_outcome(
            action,
            False,
            context.get("resource_type", "server"),
            context.get("failure_type", "resource_failure"),
            resource_id=incident.resource_id,
            verified=False,
        )
        await bus.publish(
            Event(
                type=EVENT_REMEDIATION_FAILED,
                source=self.agent_id,
                payload={
                    "incident_id": incident.id,
                    "resource_id": incident.resource_id,
                    "action": action.value,
                    "success": False,
                    "duration_seconds": 0.0,
                    "message": reason,
                    "timestamp": utc_now().isoformat(),
                    "incident_status": incident.lifecycle_state.value,
                    "execution_ok": False,
                    "blocked": True,
                    "verification": {
                        "verified": False,
                        "improved": False,
                        "reason": reason,
                    },
                },
            )
        )
        await self._publish_incident_update(incident, f"blocked:{reason}")

    # ------------------------------------------------------------------ #
    # Recommendation helper
    # ------------------------------------------------------------------ #
    @staticmethod
    def _recommend(failure_type: str) -> RemediationAction:
        mapping = {
            "cpu_exhaustion": RemediationAction.SCALE_OUT,
            "memory_exhaustion": RemediationAction.SCALE_OUT,
            "disk_capacity_failure": RemediationAction.FAILOVER,
            "service_crash": RemediationAction.RESTART_SERVICE,
            "application_degradation": RemediationAction.CLEAR_CACHE,
            "network_congestion": RemediationAction.FAILOVER,
            "service_unavailability": RemediationAction.FAILOVER,
        }
        return mapping.get(failure_type, RemediationAction.NO_OP)

    # ------------------------------------------------------------------ #
    # Introspection
    # ------------------------------------------------------------------ #
    def health(self) -> dict:
        h = super().health()
        h.update({
            "remediations": self._remediation_count,
            "successes": self._success_count,
            "verified_successes": self._verified_success_count,
            "success_rate": round(self._success_count / max(self._remediation_count, 1), 3),
            "verified_success_rate": round(
                self._verified_success_count / max(self._remediation_count, 1), 3
            ),
            "execution_attempts": self._execution_attempts,
            "execution_successes": self._execution_successes,
            "verifications_performed": self._verifications_performed,
            "verification_passed": self._verification_passed,
            "blocked": self._blocked_count,
            "active_remediations": len(self._active),
            "rollbacks": self._rollback_count,
            "rollback_successes": self._rollback_success_count,
            "escalations": self._escalation_count,
            "policy": self.policy.summary(),
        })
        return h
