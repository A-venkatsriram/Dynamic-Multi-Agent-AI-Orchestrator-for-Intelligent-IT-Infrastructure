"""Unit tests for the Reporting Agent."""

from __future__ import annotations

import asyncio

import pytest

from agents.reporting_agent import ReportingAgent
from events.event_bus import Event, bus
from incidents import IncidentSeverity, IncidentLifecycleState


@pytest.fixture(autouse=True)
def clear_bus():
    bus._history.clear()
    for subs in bus._subscribers.values():
        subs.clear()
    bus._pattern_subscribers.clear()
    yield


@pytest.mark.asyncio
async def test_reporting_tracks_incident_and_remediation():
    agent = ReportingAgent(agent_id="rep-test", interval_seconds=0.1)
    await agent.start()

    await bus.publish(Event(type="incident_created", source="rem", payload={
        "id": "inc-1", "resource_id": "r1", "resource_type": "server",
        "title": "CPU high", "severity": "P2",
        "lifecycle_state": "open", "timestamp": "2026-12-22T10:00:00+00:00",
        "prediction_id": "pred-1",
    }))
    await bus.publish(Event(type="remediation_completed", source="rem", payload={
        "incident_id": "inc-1", "resource_id": "r1", "action": "scale_out",
        "success": True, "duration_seconds": 5.0,
        "timestamp": "2026-12-22T10:05:00+00:00",
        "verification": {"verified": True, "improved": True},
    }))
    await asyncio.sleep(0.2)
    await agent.tick()
    await agent.stop()

    reports = bus.get_history(event_type="report_generated")
    assert len(reports) >= 1


@pytest.mark.asyncio
async def test_reporting_dashboard_metrics():
    agent = ReportingAgent(agent_id="rep-test", interval_seconds=0.1)
    await agent.start()

    # Add an incident
    agent.incidents["inc-1"] = {
        "id": "inc-1", "resource_id": "r1", "resource_type": "server",
        "title": "t", "severity": "P2", "lifecycle_state": "open",
        "created_at": "2026-12-22T10:00:00+00:00",
        "resolved_at": None,
    }
    # Add remediation
    agent.remediations.append({
        "incident_id": "inc-1", "resource_id": "r1", "action": "scale_out",
        "success": True, "duration_seconds": 5.0,
        "timestamp": "2026-12-22T10:05:00+00:00",
    })

    dash = agent.dashboard()
    assert "infrastructure" in dash
    assert "incidents" in dash
    assert "remediation" in dash
    assert "sla" in dash
    assert dash["incidents"]["total"] >= 1

    await agent.stop()


@pytest.mark.asyncio
async def test_reporting_records_anomalies_and_predictions():
    agent = ReportingAgent(agent_id="rep-test", interval_seconds=0.1)
    await agent.start()

    agent.record_anomaly({
        "resource_id": "r1", "metric_name": "cpu_utilization",
        "value": 95.0, "severity": "high",
    })
    agent.record_prediction({
        "resource_id": "r1", "failure_type": "cpu_exhaustion",
        "probability": 0.9,
    })
    agent.record_optimization({
        "resource_id": "r1", "decision": "scale_out",
        "reason": "high cpu", "confidence": 0.9,
    })

    dash = agent.dashboard()
    assert dash["anomalies"]["total_detected"] >= 1
    assert dash["failure_predictions"]["total"] >= 1
    assert dash["resource_optimization"]["total_recommendations"] >= 1

    await agent.stop()
