"""Tests for the Dynamic IT Operations Orchestrator."""

from __future__ import annotations

import asyncio

import pytest

from events.event_bus import Event, bus
from models import RemediationAction
from policies.decision_policy import DecisionPolicy


@pytest.fixture(autouse=True)
def clear_bus():
    """Clear the global event bus history and subscribers before each test."""
    bus._history.clear()
    for subs in bus._subscribers.values():
        subs.clear()
    bus._pattern_subscribers.clear()
    yield


@pytest.mark.asyncio
async def test_event_bus_pub_sub():
    received = []

    async def handler(event):
        received.append(event)

    bus.subscribe("test.event", handler)
    await bus.start()
    await bus.publish(Event(type="test.event", source="t", payload={"k": "v"}))
    await asyncio.sleep(0.05)
    await bus.stop()
    assert len(received) == 1
    assert received[0].payload["k"] == "v"


@pytest.mark.asyncio
async def test_decision_policy_learns_success():
    policy = DecisionPolicy(exploration_rate=0.0)
    failure_type = "cpu_exhaustion"
    resource_type = "cloud_instance"

    for _ in range(20):
        policy.record_outcome(RemediationAction.SCALE_OUT, True, resource_type, failure_type, verified=True)
    for _ in range(20):
        policy.record_outcome(RemediationAction.NO_OP, False, resource_type, failure_type, verified=True)

    chosen = [policy.select_action(resource_type, failure_type) for _ in range(200)]
    share = chosen.count(RemediationAction.SCALE_OUT) / len(chosen)
    assert share > 0.5, f"policy did not learn to prefer SCALE_OUT (share={share:.2f})"
    assert policy.success_rate(RemediationAction.SCALE_OUT, failure_type) == 1.0


def test_orchestrator_health_shape():
    from orchestrator import Orchestrator

    orch = Orchestrator()
    health = orch.health()
    assert health["orchestrator"] == "stopped"
    assert len(health["agents"]) == 4
    assert "policy" in health
