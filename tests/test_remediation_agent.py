"""Unit tests for the Remediation & Deployment Agent."""

from __future__ import annotations

import asyncio

import pytest

from agents.remediation_agent import RemediationAgent, ALLOWLISTED_ACTIONS, HIGH_IMPACT_ACTIONS
from data.cmdb import CmdbEntry, cmdb
from events.event_bus import Event, EVENT_FAILURE_PREDICTED, bus
from incidents.manager import IncidentManager
from incidents import IncidentSeverity
from policies.decision_policy import DecisionPolicy
from models import CloudProvider, RemediationAction, ResourceType, Severity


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


@pytest.fixture(autouse=True)
def clear_bus():
    bus._history.clear()
    for subs in bus._subscribers.values():
        subs.clear()
    bus._pattern_subscribers.clear()
    cmdb._resources.clear()
    yield


@pytest.mark.asyncio
async def test_remediation_allows_only_allowlisted_actions():
    agent = RemediationAgent(agent_id="rem-test", interval_seconds=0.1,
                             auto_remediate=False)
    assert RemediationAction.PATCH not in ALLOWLISTED_ACTIONS
    assert RemediationAction.RESTART_SERVICE in ALLOWLISTED_ACTIONS
    assert RemediationAction.SCALE_OUT in ALLOWLISTED_ACTIONS
    assert RemediationAction.FAILOVER in ALLOWLISTED_ACTIONS


@pytest.mark.asyncio
async def test_remediation_creates_incident_and_executes():
    mgr = IncidentManager()
    _register_critical_resource("aws-us-east-1-inst-0", ResourceType.CLOUD_INSTANCE,
                                CloudProvider.AWS, "us-east-1")
    try:
        agent = RemediationAgent(agent_id="rem-test", interval_seconds=0.1,
                                 auto_remediate=True, incident_manager=mgr)
        await agent.start()

        await bus.publish(Event(type=EVENT_FAILURE_PREDICTED, source="pred", payload={
            "id": "pred-1", "resource_id": "aws-us-east-1-inst-0",
            "resource_type": "cloud_instance", "failure_type": "cpu_exhaustion",
            "probability": 0.9,
        }))
        await asyncio.sleep(12.0)  # allow full remediation cycle (2-8s execution + verification)
        await agent.stop()
    finally:
        _cleanup_resources("aws-us-east-1-inst-0")

    events = bus.get_history(event_type="remediation_completed") + \
        bus.get_history(event_type="remediation_failed")
    assert len(events) >= 1, "should have remediation outcome"


@pytest.mark.asyncio
async def test_remediation_blocks_high_impact_on_critical():
    """High-impact actions on critical resources require approval - should fail."""
    policy = DecisionPolicy(exploration_rate=0.0)
    # Pre-train policy to strongly prefer FAILOVER for disk_capacity_failure on server
    for _ in range(50):
        policy.record_outcome(RemediationAction.FAILOVER, True, "server",
                              "disk_capacity_failure", verified=True)

    agent = RemediationAgent(agent_id="rem-test", interval_seconds=0.1,
                             auto_remediate=True, policy=policy,
                             require_approval_for_high_impact=True)
    await agent.start()

    _register_critical_resource("onprem-server-0", ResourceType.SERVER, None, "on-prem")
    try:
        await bus.publish(Event(type=EVENT_FAILURE_PREDICTED, source="pred", payload={
            "id": "pred-2", "resource_id": "onprem-server-0",
            "resource_type": "server", "failure_type": "disk_capacity_failure",
            "probability": 0.9,
        }))
        await asyncio.sleep(6.0)
        await agent.stop()
    finally:
        _cleanup_resources("onprem-server-0")

    # Should have failed due to approval requirement for high-impact action
    failed = bus.get_history(event_type="remediation_failed")
    assert len(failed) >= 1, "high-impact action on critical should fail without approval"
    # Verify the failure reason is approval_required
    assert any(e.payload.get("message") == "approval_required"
               for e in failed), "should fail due to approval_required"


@pytest.mark.asyncio
async def test_remediation_verification_and_policy_update():
    """Test that remediation records verified outcomes and updates policy."""
    policy = DecisionPolicy(exploration_rate=0.0)
    mgr = IncidentManager()
    _register_critical_resource("aws-us-east-1-inst-1", ResourceType.CLOUD_INSTANCE,
                                CloudProvider.AWS, "us-east-1")
    try:
        agent = RemediationAgent(agent_id="rem-test", interval_seconds=0.1,
                                 auto_remediate=True, policy=policy,
                                 incident_manager=mgr)
        await agent.start()

        # Directly invoke remediation core logic (deterministic, avoids event bus timing)
        from incidents import ExtendedIncident
        from incidents.manager import IncidentLifecycleState
        inc = ExtendedIncident(
            resource_id="aws-us-east-1-inst-1",
            resource_type=ResourceType.CLOUD_INSTANCE,
            title="Test remediation",
            description="Direct test",
            failure_category="cpu_exhaustion",
        )
        agent._pending[inc.id] = {
            "failure_type": "cpu_exhaustion",
            "resource_type": "cloud_instance",
            "resource_id": "aws-us-east-1-inst-1",
            "criticality": "tier-1",
            "is_critical": True,
        }
        await agent._remediate(inc)
        await agent.stop()
    finally:
        _cleanup_resources("aws-us-east-1-inst-1")

    # Policy should have at least one verified outcome
    assert len(policy._outcomes) >= 1
    for o in policy._outcomes:
        assert o.verified is True  # only verified outcomes recorded


@pytest.mark.asyncio
async def test_remediation_health():
    agent = RemediationAgent(agent_id="rem-test", interval_seconds=0.1,
                             auto_remediate=False)
    await agent.start()
    await asyncio.sleep(0.2)
    await agent.stop()

    h = agent.health()
    assert "remediations" in h
    assert "success_rate" in h
    assert "verified_success_rate" in h
    assert "policy" in h
