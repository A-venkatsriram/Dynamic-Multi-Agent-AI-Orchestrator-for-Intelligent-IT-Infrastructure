"""Intelligent Incident Manager.

Handles incident classification, severity determination, duplicate detection,
correlation, root-cause analysis, prioritization, lifecycle management, and
escalation.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone, timedelta
from typing import Any

from incidents import (
    ExtendedIncident,
    IncidentCorrelation,
    IncidentLifecycleState,
    IncidentSeverity,
    RootCauseAnalysis,
)
from models import FailurePrediction, ResourceType, Severity
from utils.logging import get_logger

logger = get_logger("incident_manager")

# Mapping from legacy Severity to P-severity
_SEVERITY_TO_P = {
    Severity.CRITICAL: IncidentSeverity.P1,
    Severity.HIGH: IncidentSeverity.P2,
    Severity.MEDIUM: IncidentSeverity.P3,
    Severity.LOW: IncidentSeverity.P4,
    Severity.INFO: IncidentSeverity.P4,
}

# Failure category -> default P-severity
_CATEGORY_DEFAULT_SEVERITY = {
    "service_unavailability": IncidentSeverity.P1,
    "cpu_exhaustion": IncidentSeverity.P2,
    "memory_exhaustion": IncidentSeverity.P2,
    "disk_capacity_failure": IncidentSeverity.P2,
    "network_congestion": IncidentSeverity.P3,
    "application_degradation": IncidentSeverity.P3,
    "resource_failure": IncidentSeverity.P3,
}


class IncidentManager:
    """Manages the full incident lifecycle with intelligence."""

    def __init__(
        self,
        correlation_window_minutes: int = 10,
        max_escalation_level: int = 3,
        auto_escalate_after_minutes: int = 30,
    ) -> None:
        self.correlation_window_minutes = correlation_window_minutes
        self.max_escalation_level = max_escalation_level
        self.auto_escalate_after_minutes = auto_escalate_after_minutes

        self._incidents: dict[str, ExtendedIncident] = {}
        self._by_correlation: dict[str, list[str]] = defaultdict(list)
        self._by_resource: dict[str, list[str]] = defaultdict(list)
        self._root_causes: dict[str, RootCauseAnalysis] = {}

    # ------------------------------------------------------------------ #
    # Creation & classification
    # ------------------------------------------------------------------ #
    def create_incident(
        self,
        resource_id: str,
        resource_type: ResourceType,
        title: str,
        description: str,
        failure_category: str | None = None,
        prediction: FailurePrediction | None = None,
        source_severity: Severity | None = None,
        tags: dict[str, str] | None = None,
        requires_approval: bool = False,
    ) -> ExtendedIncident:
        """Create a new incident, checking for duplicates/correlation first."""

        # --- Duplicate detection ---
        existing = self._find_duplicate(
            resource_id, failure_category, prediction
        )
        if existing:
            logger.info(
                "Incident %s correlates with existing %s; linking instead of duplicating",
                title,
                existing.id,
            )
            existing.add_timeline_event(
                IncidentLifecycleState.OPEN,
                f"Related alert received: {title}",
                actor="incident_manager",
                metadata={"related_title": title},
            )
            return existing

        # --- Severity determination ---
        severity = self._determine_severity(
            failure_category, source_severity, resource_type
        )

        # --- Correlation ID ---
        correlation_id = self._compute_correlation_id(
            resource_id, failure_category
        )

        incident = ExtendedIncident(
            resource_id=resource_id,
            resource_type=resource_type,
            title=title,
            description=description,
            severity=severity,
            correlation_id=correlation_id,
            failure_category=failure_category,
            prediction_id=prediction.id if prediction else None,
            requires_approval=requires_approval,
            tags=tags or {},
        )
        incident.add_timeline_event(
            IncidentLifecycleState.OPEN,
            "Incident created",
            actor="incident_manager",
            metadata={"failure_category": failure_category},
        )

        self._incidents[incident.id] = incident
        self._by_correlation[correlation_id].append(incident.id)
        self._by_resource[resource_id].append(incident.id)

        logger.info(
            "Incident %s created (%s) for %s (%s)",
            incident.id,
            severity.value,
            resource_id,
            failure_category or "unknown",
        )
        return incident

    def _find_duplicate(
        self,
        resource_id: str,
        failure_category: str | None,
        prediction: FailurePrediction | None,
    ) -> ExtendedIncident | None:
        """Find an open/incident-related incident for the same resource+category
        within the correlation window."""
        cutoff = datetime.now(timezone.utc) - timedelta(
            minutes=self.correlation_window_minutes
        )
        candidates = self._by_resource.get(resource_id, [])
        for inc_id in candidates:
            inc = self._incidents.get(inc_id)
            if not inc:
                continue
            if inc.lifecycle_state in (
                IncidentLifecycleState.RESOLVED,
                IncidentLifecycleState.FAILED,
            ):
                continue
            # Same failure category within window -> duplicate
            if (
                failure_category
                and inc.failure_category == failure_category
                and inc.timestamp >= cutoff
            ):
                return inc
            # Same prediction -> duplicate
            if (
                prediction
                and inc.prediction_id == prediction.id
            ):
                return inc
        return None

    def _determine_severity(
        self,
        failure_category: str | None,
        source_severity: Severity | None,
        resource_type: ResourceType,
    ) -> IncidentSeverity:
        """Determine P-severity from category, source severity, and criticality."""
        # Start from category default
        severity = _CATEGORY_DEFAULT_SEVERITY.get(
            failure_category or "resource_failure", IncidentSeverity.P3
        )

        # Escalate if source was critical/high
        if source_severity in (Severity.CRITICAL, Severity.HIGH):
            if severity in (IncidentSeverity.P3, IncidentSeverity.P4):
                severity = IncidentSeverity.P2
            elif severity == IncidentSeverity.P2:
                severity = IncidentSeverity.P1

        # De-escalate low/info source severity
        if source_severity in (Severity.LOW, Severity.INFO):
            if severity == IncidentSeverity.P3:
                severity = IncidentSeverity.P4

        return severity

    def _compute_correlation_id(
        self, resource_id: str, failure_category: str | None
    ) -> str:
        """Stable correlation ID for grouping related alerts."""
        cat = failure_category or "unknown"
        return f"corr:{resource_id}:{cat}"

    # ------------------------------------------------------------------ #
    # Lifecycle transitions
    # ------------------------------------------------------------------ #
    def get_incident(self, incident_id: str) -> ExtendedIncident | None:
        return self._incidents.get(incident_id)

    def list_incidents(
        self,
        state: IncidentLifecycleState | None = None,
        resource_id: str | None = None,
    ) -> list[ExtendedIncident]:
        incidents = list(self._incidents.values())
        if state:
            incidents = [i for i in incidents if i.lifecycle_state == state]
        if resource_id:
            incidents = [i for i in incidents if i.resource_id == resource_id]
        return sorted(incidents, key=lambda i: i.timestamp, reverse=True)

    def transition_state(
        self,
        incident_id: str,
        new_state: IncidentLifecycleState,
        actor: str | None = None,
        description: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> bool:
        inc = self._incidents.get(incident_id)
        if not inc:
            return False
        inc.add_timeline_event(
            new_state,
            description or f"Transitioned to {new_state.value}",
            actor=actor,
            metadata=metadata,
        )
        if new_state == IncidentLifecycleState.RESOLVED:
            inc.resolved_at = datetime.now(timezone.utc)
        logger.info(
            "Incident %s -> %s (actor=%s)", incident_id, new_state.value, actor
        )
        return True

    def escalate(self, incident_id: str, actor: str | None = None) -> bool:
        inc = self._incidents.get(incident_id)
        if not inc:
            return False
        if inc.escalation_level >= inc.max_escalation_level:
            logger.warning(
                "Incident %s at max escalation level %d",
                incident_id,
                inc.escalation_level,
            )
            return False
        inc.escalation_level += 1
        inc.add_timeline_event(
            IncidentLifecycleState.ESCALATED,
            f"Escalated to level {inc.escalation_level}",
            actor=actor or "incident_manager",
            metadata={"escalation_level": inc.escalation_level},
        )
        return True

    # ------------------------------------------------------------------ #
    # Root-cause analysis
    # ------------------------------------------------------------------ #
    def add_root_cause_hypothesis(
        self,
        incident_id: str,
        hypothesis: str,
        supporting_evidence: list[str],
        confidence: float,
        is_confirmed: bool = False,
    ) -> RootCauseAnalysis:
        rca = RootCauseAnalysis(
            incident_id=incident_id,
            hypothesis=hypothesis,
            supporting_evidence=supporting_evidence,
            confidence=confidence,
            is_confirmed=is_confirmed,
        )
        self._root_causes[incident_id] = rca
        inc = self._incidents.get(incident_id)
        if inc:
            inc.root_cause = rca
            inc.add_timeline_event(
                IncidentLifecycleState.INVESTIGATING,
                f"Root-cause hypothesis: {hypothesis} (confidence={confidence:.2f})",
                actor="incident_manager",
                metadata={"confidence": confidence, "confirmed": is_confirmed},
            )
        logger.info(
            "RCA for %s: %s (confidence=%.2f, confirmed=%s)",
            incident_id,
            hypothesis,
            confidence,
            is_confirmed,
        )
        return rca

    def get_root_cause(self, incident_id: str) -> RootCauseAnalysis | None:
        return self._root_causes.get(incident_id)

    # ------------------------------------------------------------------ #
    # Auto-escalation check
    # ------------------------------------------------------------------ #
    def check_auto_escalation(self) -> list[str]:
        """Return list of incident IDs that should be auto-escalated."""
        now = datetime.now(timezone.utc)
        escalated: list[str] = []
        for inc in self._incidents.values():
            if inc.lifecycle_state in (
                IncidentLifecycleState.RESOLVED,
                IncidentLifecycleState.FAILED,
                IncidentLifecycleState.ESCALATED,
            ):
                continue
            if inc.escalation_level >= inc.max_escalation_level:
                continue
            if inc.timestamp and (
                now - inc.timestamp
            ).total_seconds() > self.auto_escalate_after_minutes * 60:
                self.escalate(inc.id, actor="auto_escalation")
                escalated.append(inc.id)
        return escalated

    # ------------------------------------------------------------------ #
    # Metrics
    # ------------------------------------------------------------------ #
    def summary(self) -> dict[str, Any]:
        by_state: dict[str, int] = defaultdict(int)
        by_severity: dict[str, int] = defaultdict(int)
        for inc in self._incidents.values():
            by_state[inc.lifecycle_state.value] += 1
            by_severity[inc.severity.value] += 1
        return {
            "total_incidents": len(self._incidents),
            "by_state": dict(by_state),
            "by_severity": dict(by_severity),
            "open": by_state.get(IncidentLifecycleState.OPEN.value, 0),
            "investigating": by_state.get(IncidentLifecycleState.INVESTIGATING.value, 0),
            "in_progress": by_state.get(IncidentLifecycleState.IN_PROGRESS.value, 0),
            "resolved": by_state.get(IncidentLifecycleState.RESOLVED.value, 0),
            "failed": by_state.get(IncidentLifecycleState.FAILED.value, 0),
            "escalated": by_state.get(IncidentLifecycleState.ESCALATED.value, 0),
            "correlation_groups": len(self._by_correlation),
        }
