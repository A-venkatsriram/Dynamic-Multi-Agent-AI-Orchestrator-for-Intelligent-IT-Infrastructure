"""Data models for the Resource Optimization Engine."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, Field


class OptimizationDecision(str, Enum):
    SCALE_OUT = "scale_out"
    SCALE_IN = "scale_in"
    MAINTAIN = "maintain"
    REDISTRIBUTE = "redistribute_workload"
    UPGRADE = "recommend_upgrade"
    DOWNSIZE = "recommend_downsizing"
    INVESTIGATE = "investigate_bottleneck"


class ResourceUtilization(BaseModel):
    """Snapshot of resource utilization at a point in time."""

    resource_id: str
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    cpu_percent: float
    memory_percent: float
    disk_percent: float
    network_in_bytes: float
    network_out_bytes: float
    tags: dict[str, str] = Field(default_factory=dict)


class ResourceUsageProfile(BaseModel):
    """Aggregated usage profile over an observation window."""

    resource_id: str
    observation_window_minutes: int
    sample_count: int
    avg_cpu: float
    max_cpu: float
    avg_memory: float
    max_memory: float
    avg_disk: float
    max_disk: float
    avg_network_in: float
    avg_network_out: float
    cpu_trend: float  # slope of linear regression (percent per minute)
    memory_trend: float
    disk_trend: float
    tags: dict[str, str] = Field(default_factory=dict)
    criticality: str = "tier-2"
    provider: str | None = None
    region: str | None = None
    resource_type: str | None = None
    # Dimensions that actually had observations in the window.
    observed_dimensions: list[str] = Field(default_factory=list)


class OptimizationRecommendation(BaseModel):
    """A single resource optimization recommendation."""

    id: str = Field(default_factory=lambda: str(uuid4()))
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    resource_id: str
    decision: OptimizationDecision
    reason: str
    expected_benefit: str
    confidence: float  # 0.0 - 1.0
    current_cpu: float
    current_memory: float
    current_disk: float
    estimated_savings_percent: float | None = None  # only if measured
    savings_measured: bool = False
    tags: dict[str, str] = Field(default_factory=dict)


class OptimizationResult(BaseModel):
    """Outcome of evaluating optimization for a set of resources."""

    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    resources_evaluated: int = 0
    recommendations: list[OptimizationRecommendation] = Field(default_factory=list)
    total_estimated_savings_percent: float = 0.0
