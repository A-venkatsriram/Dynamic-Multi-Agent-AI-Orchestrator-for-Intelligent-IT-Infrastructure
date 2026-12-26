"""Extended incident data models for intelligent incident management."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, Field

from models import Incident, IncidentStatus, ResourceType, Severity, RemediationAction


class IncidentSeverity(str, Enum):
    P1 = "P1"  # Critical
    P2 = "P2"  # High
    P3 = "P3"  # Medium
    P4 = "P4"  # Low


class IncidentLifecycleState(str, Enum):
    OPEN = "open"
    INVESTIGATING = "investigating"
    IN_PROGRESS = "in_progress"
    RESOLVED = "resolved"
    FAILED = "failed"
    ESCALATED = "escalated"


class IncidentTimelineEvent(BaseModel):
    """A single timestamped event in an incident's timeline."""

    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    state: IncidentLifecycleState
    description: str
    actor: str | None = None  # agent or system that caused the transition
    metadata: dict[str, Any] = Field(default_factory=dict)


class IncidentCorrelation(BaseModel):
    """Evidence for correlating multiple alerts into one incident."""

    resource_id: str
    failure_category: str | None = None
    time_window_minutes: int = 10
    related_telemetry: list[str] = Field(default_factory=list)
    confidence: float = 0.0


class RootCauseAnalysis(BaseModel):
    """Evidence-based root-cause hypothesis (never claimed as confirmed unless verified)."""

    id: str = Field(default_factory=lambda: str(uuid4()))
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    incident_id: str
    hypothesis: str
    supporting_evidence: list[str] = Field(default_factory=list)
    confidence: float = 0.0  # 0.0 - 1.0
    is_confirmed: bool = False
    related_incident_ids: list[str] = Field(default_factory=list)


class ExtendedIncident(BaseModel):
    """Extended incident model preserving the original Incident where possible."""

    id: str = Field(default_factory=lambda: str(uuid4()))
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    resource_id: str
    resource_type: ResourceType
    title: str
    description: str
    severity: IncidentSeverity = IncidentSeverity.P3
    lifecycle_state: IncidentLifecycleState = IncidentLifecycleState.OPEN
    correlation_id: str | None = None  # links duplicate/related alerts
    failure_category: str | None = None
    prediction_id: str | None = None
    root_cause: RootCauseAnalysis | None = None
    timeline: list[IncidentTimelineEvent] = Field(default_factory=list)
    escalation_level: int = 0
    max_escalation_level: int = 3
    resolved_at: datetime | None = None
    requires_approval: bool = False
    tags: dict[str, str] = Field(default_factory=dict)
    remediation_action: RemediationAction | None = None

    def add_timeline_event(
        self,
        state: IncidentLifecycleState,
        description: str,
        actor: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        self.timeline.append(
            IncidentTimelineEvent(
                state=state,
                description=description,
                actor=actor,
                metadata=metadata or {},
            )
        )
        self.lifecycle_state = state

    def to_legacy_incident(self) -> Incident:
        """Convert to the legacy Incident model for backward compatibility."""
        return Incident(
            id=self.id,
            resource_id=self.resource_id,
            resource_type=self.resource_type,
            title=self.title,
            description=self.description,
            severity=Severity(self.severity.value),
            status=IncidentStatus(self.lifecycle_state.value),
            prediction_id=self.prediction_id,
            resolved_at=self.resolved_at,
            tags=self.tags,
        )


# Re-export manager for convenience
from incidents.manager import IncidentManager  # noqa: E402

__all__ = [
    "IncidentSeverity",
    "IncidentLifecycleState",
    "IncidentTimelineEvent",
    "IncidentCorrelation",
    "RootCauseAnalysis",
    "ExtendedIncident",
    "IncidentManager",
]
