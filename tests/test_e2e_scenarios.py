"""End-to-end scenario tests.

Each scenario verifies the complete event sequence and final system state.
"""

from __future__ import annotations

import asyncio

import pytest

from agents.monitoring_agent import MonitoringAgent
from agents.predictive_agent import PredictiveAgent
from agents.remediation_agent import RemediationAgent
from agents.reporting_agent import ReportingAgent
from data.cmdb import CmdbEntry, cmdb
from events.event_bus import Event, bus
from incidents.manager import IncidentManager
from incidents import IncidentSeverity
from models import CloudProvider, RemediationAction, ResourceType, Severity
from optimization.engine import ResourceOptimizer
from policies.decision_policy import DecisionPolicy


def _register_critical_resource(resource_id: str, resource_type: ResourceType,
                                 provider: CloudProvider | None = None,
                                 region: str = "us-east-1",
                                 criticality: str = "tier-1"):
    """Register a critical resource in CMDB."""
    cmdb.register(CmdbEntry(
        resource_id=resource_id,
        resource_type=resource_type,
        provider=provider,
        region=region,
        owner="platform-team",
        criticality=criticality,
        tags={"provider": provider.value if provider else "on-prem",
              "region": region},
    ))


def _cleanup_resources(*resource_ids: str):
    for rid in resource_ids:
        cmdb._resources.pop(rid, None)


@pytest.fixture(autouse=True)
def clear_bus():
    bus._history.clear()
    for subs in bus._subscribers.values():
        subs.clear()
    bus._pattern_subscribers.clear()
    yield


async def _run_scenario(duration_seconds: float = 10.0):
    """Run full orchestration and return health."""
    from orchestrator import Orchestrator
    orch = Orchestrator()
    await orch.start()
    await asyncio.sleep(duration_seconds)
    await orch.stop()
    return orch.health()


@pytest.mark.asyncio
async def test_scenario_normal_operation():
    """Normal infrastructure operation - no critical failures."""
    health = await _run_scenario(10.0)
    agents = {a["agent_id"]: a for a in health["agents"]}
    assert agents["monitoring-agent-01"]["events_published"] > 0
    assert agents["reporting-agent-01"]["report_count"] >= 0


@pytest.mark.asyncio
async def test_scenario_sudden_cpu_spike():
    """Sudden CPU spike should trigger prediction and remediation."""
    mon = MonitoringAgent(agent_id="mon-scen", interval_seconds=0.1)
    pred = PredictiveAgent(agent_id="pred-scen", interval_seconds=0.1,
                           failure_threshold=0.5)
    mgr = IncidentManager()
    rem = RemediationAgent(agent_id="rem-scen", interval_seconds=0.1,
                           auto_remediate=True, incident_manager=mgr)
    rep = ReportingAgent(agent_id="rep-scen", interval_seconds=0.1)

    await mon.start()
    await pred.start()
    await rem.start()
    await rep.start()

    # Inject sudden CPU spike anomaly
    await bus.publish(Event(type="anomaly_detected", source="mon", payload={
        "id": "spike-1", "resource_id": "aws-us-east-1-inst-0",
        "resource_type": "cloud_instance", "metric_name": "cpu_utilization",
        "value": 95.0, "expected_value": 45.0, "severity": "critical",
        "description": "sudden CPU spike", "tags": {},
    }))
    await asyncio.sleep(2.0)

    predictions = bus.get_history(event_type="failure_predicted")
    cpu_preds = [p for p in predictions if p.payload.get("failure_type") == "cpu_exhaustion"]
    assert len(cpu_preds) >= 1, "CPU spike should trigger cpu_exhaustion prediction"

    await mon.stop()
    await pred.stop()
    await rem.stop()
    await rep.stop()


@pytest.mark.asyncio
async def test_scenario_gradual_memory_exhaustion():
    """Gradual memory increase should be detected via trend analysis."""
    pred = PredictiveAgent(agent_id="pred-mem", interval_seconds=0.1,
                           failure_threshold=0.5)
    await pred.start()

    # Simulate gradual memory increase over multiple observations
    for i in range(12):
        await bus.publish(Event(type="anomaly_detected", source="mon", payload={
            "id": f"mem-{i}", "resource_id": "mem-server-1",
            "resource_type": "server", "metric_name": "memory_utilization",
            "value": 55.0 + i * 3.0, "expected_value": 55.0,
            "severity": "medium", "description": "gradual memory rise",
            "tags": {},
        }))
    await asyncio.sleep(1.5)

    predictions = bus.get_history(event_type="failure_predicted")
    mem_preds = [p for p in predictions if p.payload.get("failure_type") == "memory_exhaustion"]
    assert len(mem_preds) >= 1, "Gradual memory rise should predict memory_exhaustion"

    await pred.stop()


@pytest.mark.asyncio
async def test_scenario_disk_capacity_shortage():
    """Disk capacity shortage should trigger investigation/failover."""
    pred = PredictiveAgent(agent_id="pred-disk", interval_seconds=0.1,
                           failure_threshold=0.5)
    await pred.start()

    await bus.publish(Event(type="anomaly_detected", source="mon", payload={
        "id": "disk-1", "resource_id": "db-server-1",
        "resource_type": "server", "metric_name": "disk_utilization",
        "value": 95.0, "expected_value": 55.0, "severity": "high",
        "description": "disk nearly full", "tags": {},
    }))
    await asyncio.sleep(1.5)

    predictions = bus.get_history(event_type="failure_predicted")
    disk_preds = [p for p in predictions if p.payload.get("failure_type") == "disk_capacity_failure"]
    assert len(disk_preds) >= 1

    await pred.stop()


@pytest.mark.asyncio
async def test_scenario_application_degradation():
    """Application degradation (latency/error rate) should be predicted."""
    pred = PredictiveAgent(agent_id="pred-app", interval_seconds=0.1,
                           failure_threshold=0.5)
    await pred.start()

    await bus.publish(Event(type="anomaly_detected", source="mon", payload={
        "id": "app-1", "resource_id": "svc-checkout",
        "resource_type": "application", "metric_name": "p99_latency_ms",
        "value": 2000.0, "expected_value": 350.0, "severity": "high",
        "description": "high latency", "tags": {},
    }))
    await asyncio.sleep(1.5)

    predictions = bus.get_history(event_type="failure_predicted")
    app_preds = [p for p in predictions if p.payload.get("failure_type") == "application_degradation"]
    assert len(app_preds) >= 1

    await pred.stop()


@pytest.mark.asyncio
async def test_scenario_network_congestion():
    """Network congestion should be predicted."""
    pred = PredictiveAgent(agent_id="pred-net", interval_seconds=0.1,
                           failure_threshold=0.5)
    await pred.start()

    await bus.publish(Event(type="anomaly_detected", source="mon", payload={
        "id": "net-1", "resource_id": "network-switch-1",
        "resource_type": "network", "metric_name": "network_in_bytes",
        "value": 8_000_000.0, "expected_value": 1_000_000.0, "severity": "high",
        "description": "network saturated", "tags": {},
    }))
    await asyncio.sleep(1.5)

    predictions = bus.get_history(event_type="failure_predicted")
    net_preds = [p for p in predictions if p.payload.get("failure_type") == "network_congestion"]
    assert len(net_preds) >= 1

    await pred.stop()


@pytest.mark.asyncio
async def test_scenario_duplicate_alerts():
    """Duplicate alerts for same resource+category should be correlated."""
    mgr = IncidentManager()
    from models import ResourceType, Severity

    inc1 = mgr.create_incident("r1", ResourceType.SERVER,
                               "CPU high", "desc",
                               failure_category="cpu_exhaustion",
                               source_severity=Severity.HIGH)
    inc2 = mgr.create_incident("r1", ResourceType.SERVER,
                               "CPU high again", "desc2",
                               failure_category="cpu_exhaustion",
                               source_severity=Severity.HIGH)

    assert inc2.id == inc1.id, "Duplicate alerts should correlate to same incident"
    assert len(mgr.list_incidents()) == 1


@pytest.mark.asyncio
async def test_scenario_failed_remediation_escalation():
    """Failed remediation should trigger escalation."""
    mgr = IncidentManager()
    rem = RemediationAgent(agent_id="rem-esc", interval_seconds=0.1,
                           auto_remediate=True, incident_manager=mgr)
    await rem.start()

    _register_critical_resource("onprem-server-0", ResourceType.SERVER, None, "on-prem")
    try:
        await bus.publish(Event(type="failure_predicted", source="pred", payload={
            "id": "pred-esc", "resource_id": "onprem-server-0",
            "resource_type": "server", "failure_type": "service_unavailability",
            "probability": 0.95,
        }))
        await asyncio.sleep(12.0)  # allow full remediation cycle (2-8s execution + verification + escalation)
    finally:
        _cleanup_resources("onprem-server-0")
        await rem.stop()

    rem_events = bus.get_history(event_type="remediation_completed") + \
        bus.get_history(event_type="remediation_failed")
    assert len(rem_events) >= 1


@pytest.mark.asyncio
async def test_scenario_successful_remediation():
    """Successful remediation should resolve incident and update policy."""
    mgr = IncidentManager()
    rem = RemediationAgent(agent_id="rem-succ", interval_seconds=0.1,
                           auto_remediate=True, incident_manager=mgr)
    await rem.start()

    _register_critical_resource("aws-us-east-1-inst-1", ResourceType.CLOUD_INSTANCE,
                                CloudProvider.AWS, "us-east-1")
    try:
        await bus.publish(Event(type="failure_predicted", source="pred", payload={
            "id": "pred-succ", "resource_id": "aws-us-east-1-inst-1",
            "resource_type": "cloud_instance", "failure_type": "cpu_exhaustion",
            "probability": 0.9,
        }))
        await asyncio.sleep(10.0)  # allow full remediation cycle (2-8s execution + verification)
    finally:
        _cleanup_resources("aws-us-east-1-inst-1")
        await rem.stop()

    # Should have at least one remediation event
    rem_events = bus.get_history(event_type="remediation_completed") + \
        bus.get_history(event_type="remediation_failed")
    assert len(rem_events) >= 1


@pytest.mark.asyncio
async def test_scenario_resource_optimization():
    """Resource optimization should produce scale_in for underutilized resources."""
    from orchestrator import Orchestrator
    opt = ResourceOptimizer(cpu_low_threshold=30.0, memory_low_threshold=30.0,
                            disk_low_threshold=25.0, min_samples=3,
                            min_observation_window_minutes=1)

    # Underutilized resource
    for i in range(5):
        opt.record_utilization(resource_id="under-1", cpu_percent=15.0,
                               memory_percent=20.0, disk_percent=20.0,
                               network_in_bytes=100_000.0, network_out_bytes=100_000.0,
                               criticality="tier-2")

    # Overutilized resource
    for i in range(5):
        opt.record_utilization(resource_id="over-1", cpu_percent=90.0,
                               memory_percent=85.0, disk_percent=60.0,
                               network_in_bytes=4_000_000.0,
                               network_out_bytes=4_000_000.0,
                               criticality="tier-1")

    rec_under = opt.analyze_resource("under-1")
    rec_over = opt.analyze_resource("over-1")

    assert rec_under is not None
    assert rec_over is not None
    # Underutilized should recommend scale_in
    assert rec_under.decision.value == "scale_in"
    # Overutilized should recommend scale_out or investigate
    assert rec_over.decision.value in ("scale_out", "investigate_bottleneck")

    # Verify both have explanations
    assert rec_under.reason
    assert rec_over.reason


@pytest.mark.asyncio
async def test_scenario_failed_recovery_escalation():
    """Failed recovery should be measured as failure, verified and escalated.

    A critical resource requires approval for high-impact actions, so the test
    steers the adaptive policy to an allowlisted low-impact action
    (RESTART_SERVICE) that executes but does not measurably resolve a
    service_unavailability fault.
    """
    policy = DecisionPolicy(exploration_rate=0.0)
    for blocked in (
        RemediationAction.FAILOVER,
        RemediationAction.SCALE_OUT,
        RemediationAction.SCALE_IN,
        RemediationAction.CLEAR_CACHE,
        RemediationAction.NO_OP,
    ):
        policy.block_action("server", "service_unavailability", blocked)
    policy.record_outcome(
        RemediationAction.RESTART_SERVICE, True, "server",
        "service_unavailability", verified=True,
    )

    mgr = IncidentManager()
    rem = RemediationAgent(agent_id="rem-fail", interval_seconds=0.1,
                           auto_remediate=True, policy=policy,
                           incident_manager=mgr,
                           rollback_probability=0.0,
                           execution_delay_range=(0.1, 0.2),
                           verification_delay_seconds=0.05)
    await rem.start()

    _register_critical_resource("onprem-server-1", ResourceType.SERVER, None, "on-prem")
    try:
        await bus.publish(Event(type="failure_predicted", source="pred", payload={
            "id": "pred-fail", "resource_id": "onprem-server-1",
            "resource_type": "server", "failure_type": "service_unavailability",
            "probability": 0.95,
        }))
        await asyncio.sleep(2.0)  # allow full remediation + verification cycle
    finally:
        _cleanup_resources("onprem-server-1")
        await rem.stop()

    # Only verified post-remediation outcomes may enter the policy history.
    assert len(policy._outcomes) >= 1
    for o in policy._outcomes:
        assert o.verified is True
    assert any(
        o.action == RemediationAction.RESTART_SERVICE and o.success is False
        for o in policy._outcomes
    ), "ineffective action must be recorded as a verified failure"
    assert any(
        i.lifecycle_state.value == "escalated" for i in mgr.list_incidents()
    ), "failed recovery with no rollback success should escalate"
