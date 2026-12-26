"""Unit tests for Intelligent Incident Management."""

from __future__ import annotations

from incidents import (
    IncidentManager,
    IncidentSeverity,
    IncidentLifecycleState,
)
from models import ResourceType, Severity


def test_incident_creation_and_classification():
    mgr = IncidentManager()
    inc = mgr.create_incident(
        resource_id="r1", resource_type=ResourceType.SERVER,
        title="CPU exhaustion", description="CPU at 95%",
        failure_category="cpu_exhaustion",
        source_severity=Severity.CRITICAL,
    )
    assert inc.severity == IncidentSeverity.P1
    assert inc.lifecycle_state == IncidentLifecycleState.OPEN
    assert inc.correlation_id is not None


def test_duplicate_detection():
    mgr = IncidentManager()
    inc1 = mgr.create_incident(
        resource_id="r1", resource_type=ResourceType.SERVER,
        title="CPU high", description="CPU at 90%",
        failure_category="cpu_exhaustion",
        source_severity=Severity.HIGH,
    )
    inc2 = mgr.create_incident(
        resource_id="r1", resource_type=ResourceType.SERVER,
        title="CPU high again", description="CPU at 92%",
        failure_category="cpu_exhaustion",
        source_severity=Severity.HIGH,
    )
    assert inc2.id == inc1.id  # same incident, linked
    assert len(mgr.list_incidents()) == 1


def test_different_category_not_duplicate():
    mgr = IncidentManager()
    inc1 = mgr.create_incident(
        resource_id="r1", resource_type=ResourceType.SERVER,
        title="CPU high", description="CPU",
        failure_category="cpu_exhaustion",
        source_severity=Severity.HIGH,
    )
    inc2 = mgr.create_incident(
        resource_id="r1", resource_type=ResourceType.SERVER,
        title="Disk full", description="Disk",
        failure_category="disk_capacity_failure",
        source_severity=Severity.HIGH,
    )
    assert inc2.id != inc1.id


def test_severity_levels():
    mgr = IncidentManager()
    # P1: critical
    inc = mgr.create_incident("r1", ResourceType.SERVER, "t", "d",
                              failure_category="service_unavailability",
                              source_severity=Severity.CRITICAL)
    assert inc.severity == IncidentSeverity.P1

    # P4: low
    inc = mgr.create_incident("r1", ResourceType.SERVER, "t", "d",
                              failure_category="resource_failure",
                              source_severity=Severity.INFO)
    assert inc.severity == IncidentSeverity.P4


def test_lifecycle_transitions():
    mgr = IncidentManager()
    inc = mgr.create_incident("r1", ResourceType.SERVER, "t", "d",
                              failure_category="cpu_exhaustion",
                              source_severity=Severity.HIGH)
    inc_id = inc.id

    assert mgr.transition_state(inc_id, IncidentLifecycleState.INVESTIGATING,
                                actor="agent-1")
    inc = mgr.get_incident(inc_id)
    assert inc.lifecycle_state == IncidentLifecycleState.INVESTIGATING
    assert len(inc.timeline) == 2  # open + investigating

    assert mgr.transition_state(inc_id, IncidentLifecycleState.RESOLVED,
                                actor="agent-1")
    inc = mgr.get_incident(inc_id)
    assert inc.lifecycle_state == IncidentLifecycleState.RESOLVED
    assert inc.resolved_at is not None


def test_escalation():
    mgr = IncidentManager()
    inc = mgr.create_incident("r1", ResourceType.SERVER, "t", "d",
                              failure_category="cpu_exhaustion",
                              source_severity=Severity.HIGH)
    inc_id = inc.id

    assert mgr.escalate(inc_id, actor="auto")
    inc = mgr.get_incident(inc_id)
    assert inc.escalation_level == 1
    assert inc.lifecycle_state == IncidentLifecycleState.ESCALATED


def test_root_cause_hypothesis():
    mgr = IncidentManager()
    inc = mgr.create_incident("r1", ResourceType.SERVER, "t", "d",
                              failure_category="memory_exhaustion",
                              source_severity=Severity.HIGH)
    inc_id = inc.id

    rca = mgr.add_root_cause_hypothesis(
        inc_id,
        hypothesis="Memory leak in application process",
        supporting_evidence=["memory rising 5% per 10 min", "no restart in 30 days"],
        confidence=0.75,
        is_confirmed=False,
    )
    assert rca.confidence == 0.75
    assert rca.is_confirmed is False
    assert mgr.get_root_cause(inc_id) is not None


def test_summary():
    mgr = IncidentManager()
    mgr.create_incident("r1", ResourceType.SERVER, "t1", "d1",
                        failure_category="cpu_exhaustion",
                        source_severity=Severity.CRITICAL)
    mgr.create_incident("r2", ResourceType.SERVER, "t2", "d2",
                        failure_category="disk_capacity_failure",
                        source_severity=Severity.LOW)
    summary = mgr.summary()
    assert summary["total_incidents"] == 2
    assert "by_severity" in summary
    assert "by_state" in summary
