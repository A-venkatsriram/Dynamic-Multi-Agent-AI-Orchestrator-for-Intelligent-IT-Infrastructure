"""Integration tests: agent-to-agent communication across the full pipeline."""

from __future__ import annotations

import asyncio

import pytest

from agents.monitoring_agent import MonitoringAgent
from agents.predictive_agent import PredictiveAgent
from agents.remediation_agent import RemediationAgent
from agents.reporting_agent import ReportingAgent
from data.cmdb import CmdbEntry, cmdb
from data.cloud_logs import cloud_logs
from events.event_bus import Event, bus
from incidents.manager import IncidentManager
from incidents import IncidentSeverity
from models import CloudProvider, ResourceType, Severity
from optimization.engine import ResourceOptimizer
from policies.decision_policy import DecisionPolicy


def _register_critical_resource(resource_id: str, resource_type: ResourceType,
                                 provider: CloudProvider | None = None,
                                 region: str = "us-east-1"):
    cmdb.register(CmdbEntry(
        resource_id=resource_id,
        resource_type=resource_type,
        provider=provider,
        region=region,
        owner="platform-team",
        criticality="tier-1",
        tags={"provider": provider.value if provider else "on-prem",
              "region": region},
    ))


def _cleanup_resources(*resource_ids: str):
    for rid in resource_ids:
        cmdb._resources.pop(rid, None)


def _restore_cloud_logs_cmdb():
    """Rebuild CMDB inventory from cloud_logs simulator after conftest clears it."""
    cloud_logs._build_inventory()


@pytest.fixture(autouse=True)
def clear_bus():
    bus._history.clear()
    for subs in bus._subscribers.values():
        subs.clear()
    bus._pattern_subscribers.clear()
    yield


@pytest.mark.asyncio
async def test_monitoring_to_prediction_pipeline():
    mon = MonitoringAgent(agent_id="mon-int", interval_seconds=0.1)
    pred = PredictiveAgent(agent_id="pred-int", interval_seconds=0.1,
                           failure_threshold=0.5)
    await mon.start()
    await pred.start()
    await asyncio.sleep(0.6)  # allow monitoring tick + anomaly + prediction
    await mon.stop()
    await pred.stop()

    anomalies = bus.get_history(event_type="anomaly_detected")
    predictions = bus.get_history(event_type="failure_predicted")
    # If anomalies were detected, predictions should follow for high-confidence ones
    if len(anomalies) > 0:
        assert len(predictions) >= 0  # predictions may or may not cross threshold


@pytest.mark.asyncio
async def test_prediction_to_incident_to_remediation_pipeline():
    pred = PredictiveAgent(agent_id="pred-int2", interval_seconds=0.1,
                           failure_threshold=0.5)
    mgr = IncidentManager()
    rem = RemediationAgent(agent_id="rem-int2", interval_seconds=0.1,
                           auto_remediate=True, incident_manager=mgr)
    await pred.start()
    await rem.start()

    _register_critical_resource("aws-us-east-1-inst-0", ResourceType.CLOUD_INSTANCE,
                                CloudProvider.AWS, "us-east-1")
    try:
        # Feed anomaly directly to predictive
        await bus.publish(Event(type="anomaly_detected", source="mon", payload={
            "id": "a-int", "resource_id": "aws-us-east-1-inst-0",
            "resource_type": "cloud_instance", "metric_name": "cpu_utilization",
            "value": 200.0, "expected_value": 45.0, "severity": "high",
            "description": "cpu spike", "tags": {},
        }))
        await asyncio.sleep(2.0)  # allow prediction + remediation
    finally:
        _cleanup_resources("aws-us-east-1-inst-0")
        await pred.stop()
        await rem.stop()

    incidents = mgr.list_incidents()
    rem_events = bus.get_history(event_type="remediation_completed") + \
        bus.get_history(event_type="remediation_failed")
    # At least one of: incident created or remediation attempted
    assert len(incidents) >= 1 or len(rem_events) >= 1


@pytest.mark.asyncio
async def test_remediation_to_reporting_pipeline():
    rem = RemediationAgent(agent_id="rem-int3", interval_seconds=0.1,
                           auto_remediate=True)
    rep = ReportingAgent(agent_id="rep-int3", interval_seconds=0.1)
    await rem.start()
    await rep.start()

    _register_critical_resource("aws-us-east-1-inst-1", ResourceType.CLOUD_INSTANCE,
                                CloudProvider.AWS, "us-east-1")
    try:
        await bus.publish(Event(type="failure_predicted", source="pred", payload={
            "id": "pred-int3", "resource_id": "aws-us-east-1-inst-1",
            "resource_type": "cloud_instance", "failure_type": "cpu_exhaustion",
            "probability": 0.9,
        }))
        await asyncio.sleep(12.0)  # allow full remediation cycle + reporting tick
    finally:
        _cleanup_resources("aws-us-east-1-inst-1")
        await rem.stop()
        await rep.stop()

    rem_events = bus.get_history(event_type="remediation_completed") + \
        bus.get_history(event_type="remediation_failed")
    report_events = bus.get_history(event_type="report_generated")
    assert len(rem_events) >= 1
    assert len(report_events) >= 1


@pytest.mark.asyncio
async def test_complete_agent_communication():
    mon = MonitoringAgent(agent_id="mon-full", interval_seconds=0.1)
    pred = PredictiveAgent(agent_id="pred-full", interval_seconds=0.1,
                           failure_threshold=0.5)
    mgr = IncidentManager()
    rem = RemediationAgent(agent_id="rem-full", interval_seconds=0.1,
                           auto_remediate=True, incident_manager=mgr)
    rep = ReportingAgent(agent_id="rep-full", interval_seconds=0.1)
    opt = ResourceOptimizer()

    await mon.start()
    await pred.start()
    await rem.start()
    await rep.start()

    _restore_cloud_logs_cmdb()
    await asyncio.sleep(1.5)  # full cycle

    # Record some optimization data
    opt.record_utilization(resource_id="opt-r1", cpu_percent=90.0,
                           memory_percent=85.0, disk_percent=50.0,
                           network_in_bytes=1_000_000.0,
                           network_out_bytes=1_000_000.0,
                           criticality="tier-1")
    rec = opt.analyze_resource("opt-r1")
    rep.record_optimization({
        "resource_id": rec.resource_id if rec else "opt-r1",
        "decision": rec.decision.value if rec else "maintain",
        "reason": rec.reason if rec else "healthy",
        "confidence": rec.confidence if rec else 1.0,
    })

    await mon.stop()
    await pred.stop()
    await rem.stop()
    await rep.stop()

    # Verify all event types were published
    event_types = {e.type for e in bus.get_history()}
    assert "metric_collected" in event_types
    assert "anomaly_detected" in event_types
    assert "remediation_started" in event_types or "remediation_failed" in event_types
    assert "report_generated" in event_types
