"""Shared data models for the orchestrator domain."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, Field


class ResourceType(str, Enum):
    SERVER = "server"
    CLOUD_INSTANCE = "cloud_instance"
    NETWORK = "network"
    APPLICATION = "application"
    DATABASE = "database"


class CloudProvider(str, Enum):
    AWS = "aws"
    AZURE = "azure"
    GCP = "gcp"


class Severity(str, Enum):
    INFO = "info"
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class IncidentStatus(str, Enum):
    OPEN = "open"
    IN_PROGRESS = "in_progress"
    RESOLVED = "resolved"
    FAILED = "failed"


class RemediationAction(str, Enum):
    RESTART_SERVICE = "restart_service"
    SCALE_OUT = "scale_out"
    SCALE_IN = "scale_in"
    FAILOVER = "failover"
    PATCH = "patch"
    ROLLBACK = "rollback"
    CLEAR_CACHE = "clear_cache"
    NO_OP = "no_op"


class Metric(BaseModel):
    """A single telemetry/monitoring metric sample."""

    id: str = Field(default_factory=lambda: str(uuid4()))
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    resource_id: str
    resource_type: ResourceType
    provider: CloudProvider | None = None
    region: str | None = None
    name: str  # e.g. cpu_utilization, memory_usage, latency_ms, error_rate
    value: float
    unit: str | None = None
    tags: dict[str, str] = Field(default_factory=dict)


class Anomaly(BaseModel):
    """An anomaly detected by the monitoring agent."""

    id: str = Field(default_factory=lambda: str(uuid4()))
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    resource_id: str
    resource_type: ResourceType
    metric_name: str
    value: float
    expected_value: float
    severity: Severity
    description: str
    tags: dict[str, str] = Field(default_factory=dict)


class FailurePrediction(BaseModel):
    """A failure prediction produced by the predictive agent."""

    id: str = Field(default_factory=lambda: str(uuid4()))
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    resource_id: str
    resource_type: ResourceType
    failure_type: str  # e.g. cpu_exhaustion, memory_leak, disk_full, service_crash
    probability: float  # 0.0 - 1.0
    horizon_minutes: int
    confidence: float
    contributing_metrics: list[str] = Field(default_factory=list)
    recommended_action: RemediationAction | None = None
    tags: dict[str, str] = Field(default_factory=dict)


class Incident(BaseModel):
    """An incident created from a failure prediction or anomaly."""

    id: str = Field(default_factory=lambda: str(uuid4()))
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    resource_id: str
    resource_type: ResourceType
    title: str
    description: str
    severity: Severity
    status: IncidentStatus = IncidentStatus.OPEN
    prediction_id: str | None = None
    remediation_action: RemediationAction | None = None
    resolved_at: datetime | None = None
    tags: dict[str, str] = Field(default_factory=dict)


class RemediationResult(BaseModel):
    """Outcome of a remediation action."""

    id: str = Field(default_factory=lambda: str(uuid4()))
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    incident_id: str
    resource_id: str
    action: RemediationAction
    success: bool
    duration_seconds: float
    message: str
    tags: dict[str, str] = Field(default_factory=dict)


class SlaReport(BaseModel):
    """SLA adherence snapshot.

    ``mean_time_to_resolve_seconds`` and ``sla_adherence_percent`` are ``None``
    when no resolved incident timestamps are available (reported as N/A).
    """

    period_start: datetime
    period_end: datetime
    total_incidents: int
    resolved_incidents: int
    failed_incidents: int
    mean_time_to_resolve_seconds: float | None = None
    sla_target_seconds: float = 300.0
    sla_adherence_percent: float | None = None
    resolved_sample_size: int = 0
    resolved_within_sla: int = 0
    by_severity: dict[str, int] = Field(default_factory=dict)
