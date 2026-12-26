"""Agent Reliability & Fault Tolerance Testing.

Demonstrates and verifies that the orchestrator can handle:
1. Agent failures (repeated tick exceptions) -> automatic restart
2. Circuit breaker activation (open -> half-open -> closed recovery)
3. Communication/tick failure isolation -> healthy agents unaffected
4. Unsuccessful remediation -> measured failure, rollback/escalation, no
   pollution of policy weights by blocked actions
5. Supervisor recovery -> an externally stopped agent is restarted

Run with: python main.py --fault-tolerance
or:       python src/evaluation/fault_tolerance_test.py
"""

from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path
from typing import Any

_SRC = Path(__file__).resolve().parents[1]
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from agents.monitoring_agent import MonitoringAgent
from agents.remediation_agent import RemediationAgent
from agents.reporting_agent import ReportingAgent
from data.cmdb import CmdbEntry, cmdb
from events.event_bus import Event, bus
from incidents.manager import IncidentManager
from models import (
    CloudProvider,
    RemediationAction,
    ResourceType,
)
from policies.decision_policy import DecisionPolicy


def _clear_bus() -> None:
    bus._history.clear()
    for subs in bus._subscribers.values():
        subs.clear()
    bus._pattern_subscribers.clear()


def _register_inventory() -> None:
    """Register standard inventory (tier-1 critical resources)."""
    resources = [
        ("aws-us-east-1-inst-0", ResourceType.CLOUD_INSTANCE, CloudProvider.AWS, "us-east-1", "tier-1"),
        ("aws-us-east-1-inst-1", ResourceType.CLOUD_INSTANCE, CloudProvider.AWS, "us-east-1", "tier-1"),
        ("onprem-server-0", ResourceType.SERVER, None, "on-prem", "tier-1"),
        ("svc-checkout", ResourceType.APPLICATION, CloudProvider.AWS, "us-east-1", "tier-1"),
    ]
    for rid, rtype, prov, region, crit in resources:
        cmdb.register(CmdbEntry(
            resource_id=rid, resource_type=rtype, provider=prov, region=region,
            owner="platform-team", criticality=crit,
            tags={"provider": prov.value if prov else "on-prem", "region": region},
        ))


class FailingMonitoringAgent(MonitoringAgent):
    """Monitoring agent with controllable tick failures for fault injection."""

    def __init__(
        self,
        fail_every_n_ticks: int = 0,
        fail_first_n_ticks: int = 0,
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self._tick_count = 0
        self._fail_every_n = fail_every_n_ticks
        self._fail_first_n_ticks = fail_first_n_ticks
        self.fail_enabled = True

    async def tick(self) -> None:
        self._tick_count += 1
        if self.fail_enabled:
            if self._tick_count <= self._fail_first_n_ticks:
                raise RuntimeError("Simulated monitoring agent failure")
            if self._fail_every_n and self._tick_count % self._fail_every_n == 0:
                raise RuntimeError("Simulated monitoring agent failure")
        await super().tick()


async def _wait_for(predicate, timeout: float, interval: float = 0.05) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        await asyncio.sleep(interval)
    return bool(predicate())


async def test_agent_auto_restart() -> dict[str, Any]:
    """An agent failing 3 consecutive ticks must auto-restart and recover."""
    print("\n" + "=" * 60)
    print("TEST 1: Agent Auto-Restart on Repeated Failures")
    print("=" * 60)

    _clear_bus()
    cmdb._resources.clear()
    await bus.start()

    # Fails on the first 3 ticks only; after the restart it succeeds.
    agent = FailingMonitoringAgent(
        agent_id="failing-mon",
        interval_seconds=0.2,
        fail_first_n_ticks=3,
        enable_auto_restart=True,
        MAX_CONSECUTIVE_FAILURES=3,
        AUTO_RESTART_DELAY=0.2,
    )
    await agent.start()

    restarted = await _wait_for(
        lambda: agent.health()["restart_count"] >= 1
        and agent.health()["status"] == "healthy"
        and agent.health()["running"],
        timeout=4.0,
    )
    h = agent.health()
    print(f"  Agent status: {h['status']}")
    print(f"  Restart count: {h['restart_count']}")
    print(f"  Consecutive failures: {h['consecutive_failures']}")
    print(f"  Circuit state: {h['circuit_state']}")

    await agent.stop()
    await bus.stop()

    assert restarted, f"agent did not auto-restart and recover: {h}"
    assert h["restart_count"] >= 1
    assert h["status"] == "healthy"
    assert h["consecutive_failures"] == 0
    print("  PASSED: Agent auto-restart works")
    return {
        "restart_count": h["restart_count"],
        "status": h["status"],
        "circuit_state": h["circuit_state"],
    }


async def test_circuit_breaker() -> dict[str, Any]:
    """Circuit opens after threshold failures and closes after recovery."""
    print("\n" + "=" * 60)
    print("TEST 2: Circuit Breaker Activation & Recovery")
    print("=" * 60)

    _clear_bus()
    cmdb._resources.clear()
    await bus.start()

    agent = FailingMonitoringAgent(
        agent_id="circuit-mon",
        interval_seconds=0.15,
        fail_every_n_ticks=1,  # always fail while fail_enabled
        enable_auto_restart=False,  # isolate circuit breaker behaviour
        MAX_CONSECUTIVE_FAILURES=100,
        CIRCUIT_BREAKER_THRESHOLD=3,
        CIRCUIT_BREAKER_TIMEOUT=0.6,
    )
    await agent.start()

    opened = await _wait_for(
        lambda: agent.health()["circuit_state"] == "open", timeout=3.0
    )
    h_open = agent.health()
    print(f"  Circuit state after failures: {h_open['circuit_state']}")
    print(f"  Circuit failures: {h_open['circuit_failures']}")
    print(f"  Agent status while open: {h_open['status']}")

    assert opened, f"circuit should open after threshold failures: {h_open}"
    assert h_open["circuit_failures"] >= 3
    assert h_open["status"] != "healthy"

    # Stop injecting failures; after timeout the half-open probe should close.
    agent.fail_enabled = False
    closed = await _wait_for(
        lambda: agent.health()["circuit_state"] == "closed"
        and agent.health()["status"] == "healthy",
        timeout=4.0,
    )
    h_closed = agent.health()
    print(f"  Circuit state after timeout + healthy tick: {h_closed['circuit_state']}")
    print(f"  Agent status: {h_closed['status']}")

    await agent.stop()
    await bus.stop()

    assert closed, f"circuit should close after successful probe: {h_closed}"
    assert h_closed["circuit_failures"] == 0
    assert h_closed["status"] == "healthy"
    print("  PASSED: Circuit breaker opens and recovers")
    return {
        "opened_failures": h_open["circuit_failures"],
        "final_circuit_state": h_closed["circuit_state"],
        "final_status": h_closed["status"],
    }


async def test_communication_failure_isolation() -> dict[str, Any]:
    """A failing agent must not cascade failures to a healthy agent."""
    print("\n" + "=" * 60)
    print("TEST 3: Failure Isolation")
    print("=" * 60)

    _clear_bus()
    cmdb._resources.clear()
    await bus.start()
    _register_inventory()

    failing_agent = FailingMonitoringAgent(
        agent_id="isolated-mon",
        interval_seconds=0.15,
        fail_every_n_ticks=1,
        enable_auto_restart=False,
        MAX_CONSECUTIVE_FAILURES=3,
        CIRCUIT_BREAKER_THRESHOLD=3,
    )
    healthy_reporter = ReportingAgent(
        agent_id="healthy-rep", interval_seconds=0.3
    )

    await failing_agent.start()
    await healthy_reporter.start()

    await _wait_for(
        lambda: failing_agent.health()["status"] == "unhealthy"
        and healthy_reporter.health()["report_count"] >= 1,
        timeout=3.0,
    )
    h_failing = failing_agent.health()
    h_reporter = healthy_reporter.health()

    print(f"  Failing agent status: {h_failing['status']}")
    print(f"  Failing agent circuit: {h_failing['circuit_state']}")
    print(f"  Healthy reporter status: {h_reporter['status']}")
    print(f"  Reporter reports generated: {h_reporter['report_count']}")

    await failing_agent.stop()
    await healthy_reporter.stop()
    await bus.stop()

    assert h_reporter["status"] == "healthy", "Healthy agent should not be affected"
    assert h_reporter["running"] is True
    assert h_reporter["report_count"] >= 1
    assert h_failing["status"] != "healthy", "Failing agent should be degraded/unhealthy"
    assert h_failing["circuit_state"] == "open"
    print("  PASSED: Failure isolation works")
    return {
        "failing_status": h_failing["status"],
        "failing_circuit": h_failing["circuit_state"],
        "healthy_status": h_reporter["status"],
        "reporter_reports": h_reporter["report_count"],
    }


async def test_unsuccessful_remediation_escalation() -> dict[str, Any]:
    """An executed but ineffective action must be recorded as a verified
    failure and the incident escalated (no rollback in this deterministic run).
    """
    print("\n" + "=" * 60)
    print("TEST 4: Unsuccessful Remediation -> Escalation")
    print("=" * 60)

    _clear_bus()
    cmdb._resources.clear()
    await bus.start()
    _register_inventory()

    mgr = IncidentManager()
    policy = DecisionPolicy(exploration_rate=0.0)
    # Steer the adaptive policy to RESTART_SERVICE (allowlisted, non-high-impact,
    # so it is permitted on a critical resource) and block all other choices.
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
        "service_unavailability", resource_id="onprem-server-0", verified=True,
    )

    rem = RemediationAgent(
        agent_id="escalation-rem",
        interval_seconds=0.2,
        auto_remediate=True,
        policy=policy,
        incident_manager=mgr,
        rollback_probability=0.0,
        execution_delay_range=(0.1, 0.2),
        verification_delay_seconds=0.05,
    )
    await rem.start()

    await bus.publish(Event(type="failure_predicted", source="pred", payload={
        "id": "esc-1", "resource_id": "onprem-server-0",
        "resource_type": "server", "failure_type": "service_unavailability",
        "probability": 0.95,
    }))

    completed = await _wait_for(
        lambda: rem.health()["remediations"] >= 1
        and rem.health()["escalations"] >= 1
        and len(policy._outcomes) >= 2,
        timeout=4.0,
    )
    h = rem.health()

    print(f"  Remediation count: {h['remediations']}")
    print(f"  Successes: {h['successes']}")
    print(f"  Escalation count: {h['escalations']}")
    print(f"  Rollback count: {h['rollbacks']}")
    print(f"  Verified policy outcomes: {h['policy']['verified_outcomes']}")

    await rem.stop()
    await bus.stop()

    assert completed, f"remediation did not execute/escalate: {h}"
    assert h["remediations"] >= 1
    assert h["successes"] == 0, "ineffective remediation must not be a success"
    assert h["escalations"] >= 1
    assert h["rollbacks"] == 0
    assert len(policy._outcomes) >= 2
    assert all(o.verified for o in policy._outcomes)
    assert policy._outcomes[-1].success is False
    assert any(i.lifecycle_state.value == "escalated" for i in mgr.list_incidents())
    print("  PASSED: Unsuccessful remediation escalated safely")
    return {
        "remediations": h["remediations"],
        "successes": h["successes"],
        "escalations": h["escalations"],
        "rollbacks": h["rollbacks"],
        "verified_outcomes": h["policy"]["verified_outcomes"],
    }


async def test_supervisor_recovery() -> dict[str, Any]:
    """The supervisor must detect and restart an agent that stopped running."""
    print("\n" + "=" * 60)
    print("TEST 5: Supervisor Health Monitoring & Recovery")
    print("=" * 60)

    _clear_bus()
    cmdb._resources.clear()
    from orchestrator import Orchestrator

    orch = Orchestrator(supervisor_interval_seconds=0.2)
    await orch.start()

    mon = orch._agents[0]  # Monitoring agent
    mon.AUTO_RESTART_DELAY = 0.2
    restarts_before = mon.health()["restart_count"]

    # Simulate an externally stopped/crashed agent.
    await mon.stop()
    assert mon.health()["running"] is False

    recovered = await _wait_for(
        lambda: mon.health()["running"]
        and mon.health()["status"] == "healthy"
        and mon.health()["restart_count"] > restarts_before,
        timeout=4.0,
    )
    h = mon.health()
    print(f"  Agent status after supervisor intervention: {h['status']}")
    print(f"  Restart count: {h['restart_count']}")
    print(f"  Supervisor running: {orch.health()['supervisor_running']}")

    await orch.stop()

    assert recovered, f"supervisor did not recover stopped agent: {h}"
    assert h["restart_count"] >= 1
    assert h["running"] is True
    print("  PASSED: Supervisor recovery works")
    return {
        "restart_count": h["restart_count"],
        "status": h["status"],
        "supervisor_running": True,
    }


async def main() -> dict[str, Any]:
    print("\n=== AGENT RELIABILITY & FAULT TOLERANCE TESTS ===")

    results = {
        "auto_restart": await test_agent_auto_restart(),
        "circuit_breaker": await test_circuit_breaker(),
        "failure_isolation": await test_communication_failure_isolation(),
        "unsuccessful_remediation": await test_unsuccessful_remediation_escalation(),
        "supervisor_recovery": await test_supervisor_recovery(),
    }

    print("\n" + "=" * 60)
    print("ALL FAULT TOLERANCE TESTS PASSED")
    print("=" * 60 + "\n")
    return results


if __name__ == "__main__":
    asyncio.run(main())
