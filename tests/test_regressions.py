"""Regression tests for reliability, consistency, evaluation and reporting bugs."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest

from agents.base_agent import BaseAgent
from agents.predictive_agent import PredictiveAgent
from agents.remediation_agent import RemediationAgent
from agents.reporting_agent import ReportingAgent
from data.cmdb import CmdbEntry, cmdb
from data.telemetry_store import TelemetryStore
from evaluation.research_evaluation import (
    EvaluationConfig,
    Observation,
    ResearchEvaluator,
    _classify,
    _sla_from_records,
    _summarize,
    build_scenario,
)
from events.event_bus import Event, bus
from incidents.manager import IncidentManager
from models import CloudProvider, RemediationAction, ResourceType
from optimization.engine import ResourceOptimizer
from orchestrator import Orchestrator
from policies.decision_policy import DecisionPolicy
from state.tracker import SystemTracker
from utils.serialization import to_jsonable
from utils.timestamps import parse_utc, to_iso_utc, utc_now


async def _wait_until(predicate, timeout: float = 3.0, interval: float = 0.02) -> bool:
    deadline = asyncio.get_event_loop().time() + timeout
    while asyncio.get_event_loop().time() < deadline:
        if predicate():
            return True
        await asyncio.sleep(interval)
    return bool(predicate())


def _register_resource(
    resource_id: str,
    resource_type: ResourceType = ResourceType.SERVER,
    criticality: str = "tier-1",
) -> None:
    cmdb.register(CmdbEntry(
        resource_id=resource_id,
        resource_type=resource_type,
        provider=CloudProvider.AWS if resource_type == ResourceType.CLOUD_INSTANCE else None,
        region="us-east-1",
        owner="regression-suite",
        criticality=criticality,
        tags={"source": "regression"},
    ))


# --------------------------------------------------------------------------- #
# Timestamps & serialization
# --------------------------------------------------------------------------- #
def test_parse_utc_accepts_z_naive_epoch_and_converts_to_utc():
    z = parse_utc("2026-12-23T06:36:02.306071Z")
    assert z is not None and z.tzinfo is not None
    assert z.utcoffset() == timedelta(0)
    naive = parse_utc("2026-12-23T06:36:02")
    assert naive is not None and naive.tzinfo == timezone.utc
    epoch = parse_utc(0)
    assert epoch == datetime(1970, 1, 1, tzinfo=timezone.utc)
    offset = datetime(2026, 12, 23, 8, 0, tzinfo=timezone(timedelta(hours=2)))
    assert to_iso_utc(offset) == "2026-12-23T06:00:00+00:00"
    assert to_jsonable(utc_now()).endswith("+00:00")


def test_event_timestamps_are_normalized_to_timezone_aware_utc():
    event_z = Event(type="t", source="s", payload={}, timestamp="2026-12-23T06:36:02Z")
    assert event_z.timestamp.tzinfo == timezone.utc
    assert event_z.timestamp.isoformat() == "2026-12-23T06:36:02+00:00"

    naive = datetime(2026, 12, 23, 6, 36, 2)
    assert Event("t", "s", {}, timestamp=naive).timestamp.tzinfo == timezone.utc

    offset = datetime(2026, 12, 23, 8, 0, tzinfo=timezone(timedelta(hours=2)))
    normalized = Event("t", "s", {}, timestamp=offset).timestamp
    assert normalized.tzinfo == timezone.utc
    assert normalized.hour == 6


# --------------------------------------------------------------------------- #
# Event bus reliability
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_event_bus_deduplicates_and_supports_unsubscribe():
    seen: list[str] = []

    async def handler(event: Event) -> None:
        seen.append(event.type)

    bus.subscribe("demo", handler)
    bus.subscribe("demo", handler)
    assert bus._subscribers["demo"].count(handler) == 1
    await bus.publish(Event("demo", "test", {}))
    assert await _wait_until(lambda: len(seen) == 1, timeout=1.0)
    await asyncio.sleep(0.02)
    assert seen == ["demo"]

    bus.unsubscribe("demo", handler)
    await bus.publish(Event("demo", "test", {}))
    await asyncio.sleep(0.05)
    assert seen == ["demo"]

    pattern_seen: list[str] = []

    async def pattern_handler(event: Event) -> None:
        pattern_seen.append(event.type)

    bus.subscribe_pattern("remediation_*", pattern_handler)
    bus.subscribe_pattern("remediation_*", pattern_handler)
    await bus.publish(Event("remediation_failed", "test", {}))
    await _wait_until(lambda: len(pattern_seen) == 1, timeout=1.0)
    await asyncio.sleep(0.02)
    assert pattern_seen == ["remediation_failed"]
    bus.unsubscribe_pattern("remediation_*", pattern_handler)


@pytest.mark.asyncio
async def test_event_bus_stop_cancels_pending_delivery_tasks():
    started = asyncio.Event()

    async def slow_handler(event: Event) -> None:
        started.set()
        await asyncio.sleep(30)

    bus.subscribe("slow_event", slow_handler)
    await bus.publish(Event("slow_event", "test", {}))
    await asyncio.wait_for(started.wait(), timeout=1.0)
    assert bus.pending_task_count == 1
    await bus.stop()
    assert bus.pending_task_count == 0


# --------------------------------------------------------------------------- #
# Base agent lifecycle / timestamps / fault tolerance
# --------------------------------------------------------------------------- #
class _EchoAgent(BaseAgent):
    def __init__(self, **kwargs: Any) -> None:
        super().__init__("echo-agent", "Echo Agent", interval_seconds=0.05, **kwargs)
        self.seen = 0

    @BaseAgent.subscribe("ping")
    async def _on_ping(self, event: Event) -> None:
        self.seen += 1


@pytest.mark.asyncio
async def test_base_agent_no_duplicate_subscriptions_and_utc_health():
    agent = _EchoAgent()
    await agent.start()
    await agent.start()  # idempotent; must not duplicate handlers
    assert len(agent._subscriptions) == 1
    assert bus.subscriber_count == 1
    await bus.publish(Event("ping", "test", {}))
    assert await _wait_until(lambda: agent.seen == 1, timeout=1.0)
    await asyncio.sleep(0.08)

    health = agent.health()
    parsed = parse_utc(health["last_successful_tick"])
    assert parsed is not None and parsed.tzinfo == timezone.utc
    assert health["seconds_since_last_success"] is not None
    assert health["seconds_since_last_success"] >= 0

    await agent.stop()
    assert bus.subscriber_count == 0
    # Restarting wires subscriptions exactly once again.
    await agent.start()
    assert len(agent._subscriptions) == 1
    await bus.publish(Event("ping", "test", {}))
    assert await _wait_until(lambda: agent.seen == 2, timeout=1.0)
    await agent.stop()


@pytest.mark.asyncio
async def test_base_agent_restart_recovers_after_consecutive_failures():
    class _RecoveringAgent(BaseAgent):
        def __init__(self) -> None:
            super().__init__(
                "recover-agent", "Recovering Agent", interval_seconds=0.05,
                MAX_CONSECUTIVE_FAILURES=3, AUTO_RESTART_DELAY=0.05,
            )
            self.calls = 0

        async def tick(self) -> None:
            self.calls += 1
            if self.calls <= 3:
                raise RuntimeError("injected failure")
            await asyncio.sleep(0)

    agent = _RecoveringAgent()
    await agent.start()
    recovered = await _wait_until(
        lambda: agent.health()["restart_count"] >= 1
        and agent.health()["status"] == "healthy",
        timeout=2.0,
    )
    health = agent.health()
    await agent.stop()
    assert recovered, health
    assert health["consecutive_failures"] == 0
    assert health["circuit_state"] == "closed"


# --------------------------------------------------------------------------- #
# Shared telemetry + tracker
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_tracker_records_metrics_into_store_and_optimizer():
    store = TelemetryStore()
    optimizer = ResourceOptimizer()
    tracker = SystemTracker(store, optimizer)
    tracker.attach()
    try:
        await bus.publish(Event(
            type="metric_collected",
            source="test",
            payload={
                "resource_id": "tracked-1",
                "name": "cpu_utilization",
                "value": 91.5,
                "resource_type": "cloud_instance",
                "provider": "aws",
                "region": "us-east-1",
                "timestamp": "2026-12-23T06:00:00Z",
            },
            timestamp="2026-12-23T06:00:00Z",
        ))
        assert await _wait_until(lambda: store.sample_count >= 1, timeout=1.0)
        await _wait_until(lambda: len(optimizer._history.get("tracked-1", ())) >= 1, timeout=1.0)
    finally:
        tracker.detach()

    latest = store.latest_for("tracked-1")
    assert latest["cpu_utilization"]["value"] == 91.5
    assert latest["cpu_utilization"]["timestamp"].endswith("+00:00")
    assert store.meta("tracked-1")["resource_type"] == "cloud_instance"
    assert len(optimizer._history["tracked-1"]) >= 1

    # After detach, further events are no longer captured by this tracker.
    before = store.sample_count
    await bus.publish(Event(
        type="metric_collected", source="test",
        payload={"resource_id": "tracked-1", "name": "cpu_utilization", "value": 50.0},
    ))
    await asyncio.sleep(0.05)
    assert store.sample_count == before


# --------------------------------------------------------------------------- #
# Adaptive policy verified-only outcomes
# --------------------------------------------------------------------------- #
def test_decision_policy_unverified_outcomes_never_enter_verified_history():
    policy = DecisionPolicy(exploration_rate=0.0)
    rt, ft = "server", "service_unavailability"
    action = RemediationAction.FAILOVER

    policy.record_outcome(action, True, rt, ft, verified=False)
    assert policy._outcomes == []
    assert len(policy._unverified_outcomes) == 1
    assert policy._weights[(rt, ft)][action] == 1.0

    policy.record_outcome(action, True, rt, ft, verified=True)
    assert len(policy._outcomes) == 1
    assert policy._outcomes[0].verified is True
    assert policy._weights[(rt, ft)][action] == pytest.approx(1.2)
    summary = policy.summary()
    assert summary["verified_outcomes"] == 1
    assert summary["unverified_outcomes"] == 1
    assert summary["total_outcomes"] == 2


def test_decision_policy_preserves_success_times_1_2_failure_times_0_7():
    policy = DecisionPolicy(exploration_rate=0.0)
    rt, ft = "cloud_instance", "cpu_exhaustion"
    action = RemediationAction.SCALE_OUT

    policy.record_outcome(action, True, rt, ft, verified=True)
    assert policy._weights[(rt, ft)][action] == pytest.approx(1.2)
    policy.record_outcome(action, False, rt, ft, verified=True)
    assert policy._weights[(rt, ft)][action] == pytest.approx(1.2 * 0.7)


# --------------------------------------------------------------------------- #
# Predictive agent parsing, dedup and label integrity
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_predictive_agent_handles_z_timestamps_and_suppresses_duplicates():
    agent = PredictiveAgent(
        agent_id="reg-pred",
        interval_seconds=1.0,
        failure_threshold=0.5,
        prediction_cooldown_seconds=60.0,
    )
    await agent.start()
    try:
        payload = {
            "id": "anom-reg-1",
            "resource_id": "reg-pred-r1",
            "resource_type": "cloud_instance",
            "metric_name": "cpu_utilization",
            "value": 99.0,
            "expected_value": 45.0,
            "severity": "high",
            "description": "cpu spike",
            "timestamp": "2026-12-23T06:36:02.306071Z",
            "tags": {},
        }
        await bus.publish(Event(
            type="anomaly_detected", source="monitor", payload=payload,
            timestamp="2026-12-23T06:36:02.306071Z",
        ))
        assert await _wait_until(
            lambda: len(bus.get_history(event_type="failure_predicted")) == 1,
            timeout=1.0,
        )
        await bus.publish(Event(
            type="anomaly_detected", source="monitor",
            payload={**payload, "id": "anom-reg-2"},
            timestamp="2026-12-23T06:36:03.306071Z",
        ))
        await asyncio.sleep(0.1)
        predictions = bus.get_history(event_type="failure_predicted")
        assert len(predictions) == 1
        tags = predictions[0].payload["tags"]
        assert tags["calibrated_probability"] is not None
        assert tags["confidence"] is not None
        assert tags["anomaly_score"] is not None
        health = agent.health()
        assert health["predictions_made"] == 1
        assert health["predictions_suppressed"] >= 1

        # Raw metric events carry `name` (serialized Metric), not `metric_name`.
        before = len(agent._samples)
        await agent._on_metric(Event(
            type="metric_collected", source="monitor",
            payload={
                "resource_id": "reg-pred-r1",
                "name": "cpu_utilization",
                "value": 50.0,
                "timestamp": "2026-12-23T06:36:04Z",
            },
            timestamp="2026-12-23T06:36:04Z",
        ))
        assert len(agent._samples) == before + 1
        last = agent._samples[-1]
        assert last["label_source"] == "rule_derived"
        assert last["label"] == 0
    finally:
        await agent.stop()


# --------------------------------------------------------------------------- #
# Remediation safety, verification, rollback
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_remediation_blocks_high_impact_before_execution_without_policy_outcome():
    _register_resource("reg-critical-1", ResourceType.SERVER, "tier-1")
    policy = DecisionPolicy(exploration_rate=0.0)
    manager = IncidentManager()
    agent = RemediationAgent(
        agent_id="reg-rem-block",
        interval_seconds=0.5,
        policy=policy,
        auto_remediate=True,
        incident_manager=manager,
    )
    await agent.start()
    try:
        await bus.publish(Event(
            type="failure_predicted", source="pred",
            payload={
                "id": "pred-block-1",
                "resource_id": "reg-critical-1",
                "resource_type": "server",
                "failure_type": "service_unavailability",
                "probability": 0.95,
            },
        ))
        assert await _wait_until(
            lambda: len(bus.get_history(event_type="remediation_failed")) == 1,
            timeout=2.0,
        )
        await asyncio.sleep(0.1)
        failed = bus.get_history(event_type="remediation_failed")[-1].payload
        assert failed["message"] == "approval_required"
        assert failed["blocked"] is True
        assert failed["action"] == "failover"
        assert policy._outcomes == []
        assert len(policy._unverified_outcomes) == 1
        assert policy._weights[("server", "service_unavailability")][
            RemediationAction.FAILOVER
        ] == 1.0
        health = agent.health()
        assert health["blocked"] == 1
        assert health["remediations"] == 0
        assert health["execution_attempts"] == 0
    finally:
        await agent.stop()


@pytest.mark.asyncio
async def test_remediation_verifies_measured_improvement():
    _register_resource("reg-ci-1", ResourceType.CLOUD_INSTANCE, "tier-1")
    store = TelemetryStore()
    store.record({
        "resource_id": "reg-ci-1",
        "name": "cpu_utilization",
        "value": 95.0,
        "resource_type": "cloud_instance",
        "provider": "aws",
        "region": "us-east-1",
        "timestamp": utc_now().isoformat(),
    })
    policy = DecisionPolicy(exploration_rate=0.0)
    manager = IncidentManager()
    agent = RemediationAgent(
        agent_id="reg-rem-ok",
        interval_seconds=0.5,
        policy=policy,
        auto_remediate=True,
        incident_manager=manager,
        telemetry=store,
        execution_delay_range=(0.01, 0.02),
        verification_delay_seconds=0.01,
        rollback_probability=0.0,
    )
    await agent.start()
    try:
        await bus.publish(Event(
            type="failure_predicted", source="pred",
            payload={
                "id": "pred-ok-1",
                "resource_id": "reg-ci-1",
                "resource_type": "cloud_instance",
                "failure_type": "cpu_exhaustion",
                "probability": 0.95,
            },
        ))
        assert await _wait_until(
            lambda: len(bus.get_history(event_type="remediation_completed")) == 1,
            timeout=2.0,
        )
        completed = bus.get_history(event_type="remediation_completed")[-1].payload
        assert completed["success"] is True
        verification = completed["verification"]
        assert verification["verified"] is True
        assert verification["improved"] is True
        assert verification["change_percent"] > 5.0
        assert (
            verification["post_metrics"]["cpu_percent"]
            < verification["pre_metrics"]["cpu_percent"]
        )
        assert len(policy._outcomes) == 1
        assert policy._outcomes[0].verified is True
        assert policy._outcomes[0].success is True
        incident = manager.list_incidents()[0]
        assert incident.lifecycle_state.value == "resolved"
        assert incident.resolved_at is not None
        assert incident.resolved_at.tzinfo is not None
        # Post-remediation measurement was written back to the telemetry store.
        assert store.latest_for("reg-ci-1")["cpu_utilization"]["value"] < 95.0
    finally:
        await agent.stop()


@pytest.mark.asyncio
async def test_remediation_emits_rollback_event_on_failed_verified_recovery():
    _register_resource("reg-srv-rollback", ResourceType.SERVER, "tier-1")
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
    manager = IncidentManager()
    agent = RemediationAgent(
        agent_id="reg-rem-rb",
        interval_seconds=0.5,
        policy=policy,
        auto_remediate=True,
        incident_manager=manager,
        execution_delay_range=(0.01, 0.02),
        verification_delay_seconds=0.01,
        rollback_delay_seconds=0.01,
        rollback_probability=1.0,
        rollback_success_probability=1.0,
    )
    await agent.start()
    try:
        await bus.publish(Event(
            type="failure_predicted", source="pred",
            payload={
                "id": "pred-rb-1",
                "resource_id": "reg-srv-rollback",
                "resource_type": "server",
                "failure_type": "service_unavailability",
                "probability": 0.95,
            },
        ))
        assert await _wait_until(
            lambda: len(bus.get_history(event_type="remediation_rollback")) == 1,
            timeout=2.0,
        )
        rollback = bus.get_history(event_type="remediation_rollback")[-1].payload
        assert rollback["success"] is True
        assert rollback["rollback_action"] == "rollback"
        assert rollback["action"] == "restart_service"
        assert agent.health()["rollbacks"] == 1
        assert agent.health()["rollback_successes"] == 1
        assert len(policy._outcomes) >= 2
        assert policy._outcomes[-1].verified is True
        assert policy._outcomes[-1].success is False
    finally:
        await agent.stop()


# --------------------------------------------------------------------------- #
# Reporting consistency
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_reporting_uses_shared_state_real_sla_and_deduplicates():
    store = TelemetryStore()
    store.record({
        "resource_id": "rep-r1",
        "name": "cpu_utilization",
        "value": 95.0,
        "timestamp": "2026-12-23T06:00:00Z",
    })
    reporting = ReportingAgent(
        agent_id="reg-report",
        sla_target_seconds=3.0,
        telemetry=store,
    )
    anomaly = {
        "id": "anom-dup",
        "resource_id": "rep-r1",
        "metric_name": "cpu_utilization",
        "value": 95.0,
        "timestamp": "2026-12-23T06:00:00Z",
        "severity": "high",
    }
    reporting.record_anomaly(anomaly)
    reporting.record_anomaly(dict(anomaly))
    assert len(reporting.anomalies) == 1

    await reporting._on_incident(Event(
        type="incident_created", source="rem",
        timestamp=parse_utc("2026-12-23T06:00:00Z"),
        payload={
            "id": "inc-real-1",
            "resource_id": "rep-r1",
            "resource_type": "server",
            "title": "Real SLA incident",
            "description": "test",
            "severity": "P1",
            "lifecycle_state": "open",
            "created_at": "2026-12-23T06:00:00Z",
            "timestamp": "2026-12-23T06:00:00Z",
        },
    ))
    await reporting._on_incident_updated(Event(
        type="incident_updated", source="rem",
        timestamp=parse_utc("2026-12-23T06:00:02Z"),
        payload={
            "id": "inc-real-1",
            "lifecycle_state": "resolved",
            "resolved_at": "2026-12-23T06:00:02Z",
        },
    ))
    dash = reporting.dashboard(include_lists=False)
    assert dash["sla"]["mean_time_to_resolve_seconds"] == 2.0
    assert dash["sla"]["sla_adherence_percent"] == 100.0
    assert dash["sla"]["resolved_sample_size"] == 1
    assert dash["infrastructure"]["resources_by_status"]["rep-r1"] == "unhealthy"

    # SLA is N/A when there are no resolved incidents with timestamps.
    empty = ReportingAgent(agent_id="reg-report-empty", sla_target_seconds=3.0)
    empty_dash = empty.dashboard(include_lists=False)
    assert empty_dash["sla"]["mean_time_to_resolve_seconds"] is None
    assert empty_dash["sla"]["sla_adherence_percent"] is None


@pytest.mark.asyncio
async def test_reporting_preserves_blocked_incident_state_regardless_of_event_order():
    reporting = ReportingAgent(agent_id="reg-report-blocked")
    await reporting._on_incident(Event(
        type="incident_created", source="rem",
        payload={
            "id": "inc-blocked-1",
            "resource_id": "blocked-r1",
            "resource_type": "server",
            "title": "Blocked action",
            "description": "test",
            "severity": "P2",
            "lifecycle_state": "open",
            "created_at": utc_now().isoformat(),
        },
    ))
    # Follow-up incident update can arrive before or after the remediation event.
    update = Event(
        type="incident_updated", source="rem",
        payload={"id": "inc-blocked-1", "lifecycle_state": "failed"},
    )
    remediation = Event(
        type="remediation_failed", source="rem",
        payload={
            "incident_id": "inc-blocked-1",
            "resource_id": "blocked-r1",
            "action": "failover",
            "success": False,
            "message": "approval_required",
            "blocked": True,
            "incident_status": "failed",
            "verification": {"verified": False, "improved": False, "reason": "approval_required"},
        },
    )
    await reporting._on_incident_updated(update)
    await reporting._on_remediation(remediation)
    assert reporting.incidents["inc-blocked-1"]["lifecycle_state"] == "blocked"
    # A later update with the underlying "failed" state must not overwrite it.
    await reporting._on_incident_updated(update)
    assert reporting.incidents["inc-blocked-1"]["lifecycle_state"] == "blocked"
    dash = reporting.dashboard(include_lists=False)
    assert dash["incidents"]["blocked"] == 1
    assert dash["incidents"]["failed"] == 0


# --------------------------------------------------------------------------- #
# Evaluation helpers & consistency
# --------------------------------------------------------------------------- #
def test_evaluation_classification_confusion_matrix_and_ranges():
    observations = [
        Observation(
            index=i,
            resource_id=f"r{i}",
            resource_type="cloud_instance",
            metric_name="cpu_utilization",
            value=1.0,
            expected_value=1.0,
            severity="high",
            failure_type="cpu_exhaustion",
            is_fault=is_fault,
            note="",
            offset_seconds=0.0,
        )
        for i, is_fault in enumerate([True, True, False, False])
    ]
    # TP, FN, FP, TN
    result = _classify(observations, [True, False, True, False])
    assert result["confusion_matrix"] == {"tn": 1, "fp": 1, "fn": 1, "tp": 1}
    assert result["sample_count"] == 4
    for key in ("precision", "recall", "f1_score", "accuracy"):
        assert 0.0 <= result[key] <= 1.0
    assert result["precision"] == pytest.approx(0.5)
    assert result["recall"] == pytest.approx(0.5)
    assert result["f1_score"] == pytest.approx(0.5)
    assert result["accuracy"] == pytest.approx(0.5)

    payload = observations[0].to_event_payload()
    serialized = json.dumps(payload)
    assert "is_fault" not in serialized
    assert "label" not in serialized
    assert "ground_truth" not in serialized

    scenario = build_scenario(1234)
    assert len(scenario) == 13
    assert any(o.is_fault for o in scenario) and any(not o.is_fault for o in scenario)
    assert len({o.resource_id for o in scenario}) == len(scenario)


def test_evaluation_sla_uses_real_timestamps_and_returns_na_without_samples():
    empty = _sla_from_records([], target_seconds=3.0)
    assert empty["mttr_seconds"] is None
    assert empty["sla_adherence_percent"] is None
    assert empty["resolved_sample_size"] == 0

    records = [
        {"created_at": "2026-12-23T06:00:00Z", "resolved_at": "2026-12-23T06:00:02Z"},
        {"created_at": "2026-12-23T06:00:00Z", "resolved_at": "2026-12-23T06:00:05Z"},
        {"created_at": "2026-12-23T06:00:00Z", "resolved_at": None},
    ]
    sla = _sla_from_records(records, target_seconds=3.0)
    assert sla["mttr_seconds"] == pytest.approx(3.5)
    assert sla["sla_adherence_percent"] == pytest.approx(50.0)
    assert sla["resolved_sample_size"] == 2
    assert sla["within_sla"] == 1

    summary = _summarize([1.0, 2.0, 3.0])
    assert summary["n"] == 3
    assert summary["mean"] == pytest.approx(2.0)
    assert summary["std"] == pytest.approx(1.0)
    assert summary["ci95_low"] is not None and summary["ci95_high"] is not None
    empty_summary = _summarize([])
    assert empty_summary["mean"] is None and empty_summary["n"] == 0


@pytest.mark.asyncio
async def test_research_evaluator_report_is_consistent_and_ground_truth_safe():
    cfg = EvaluationConfig(
        trials=1,
        base_seed=777,
        sla_target_seconds=3.0,
        manual_repair_delay_seconds=0.05,
        execution_delay_range=(0.01, 0.02),
        verification_delay_seconds=0.01,
        rollback_delay_seconds=0.01,
        observation_settle_seconds=0.08,
        observation_gap_seconds=0.0,
        remediation_timeout_seconds=2.0,
    )
    report = await ResearchEvaluator(cfg).run()
    observations_count = len(build_scenario(777))
    baseline = report["arms"]["baseline"]["aggregate"]
    orchestrator = report["arms"]["orchestrator"]["aggregate"]

    assert baseline["sample_counts"]["observations_total"] == observations_count
    assert orchestrator["sample_counts"]["observations_total"] == observations_count
    for arm in (baseline, orchestrator):
        cm = arm["confusion_matrix"]
        assert sum(cm.values()) == observations_count
        assert set(cm) == {"tn", "fp", "fn", "tp"}
        pooled = arm["pooled_classification"]
        assert cm["tp"] + cm["fp"] == (
            arm["sample_counts"]["predicted_positives_total"]
        )
        for key in ("precision", "recall", "f1_score", "accuracy"):
            assert 0.0 <= pooled[key] <= 1.0
    assert (
        report["comparison"]["classification"]["orchestrator"]["confusion_matrix"]
        == orchestrator["confusion_matrix"]
    )
    assert (
        report["comparison"]["sample_counts"]["orchestrator"]
        == orchestrator["sample_counts"]
    )
    assert report["arms"]["baseline"]["aggregate"]["metrics"]["mttr_seconds"]["mean"] is not None
    assert report["comparison"]["optimization_before_after"]["baseline"] is None
    assert "N/A" in report["comparison"]["optimization_before_after"]["baseline_status"]
    # Incident outcome accounting must be internally consistent for every trial.
    for aggregate in (baseline, orchestrator):
        for trial in aggregate["trials_detail"]:
            inc = trial["incidents"]
            assert (
                inc["resolved"] + inc["failed"] + inc["blocked"] + inc["escalated"]
                == inc["total"]
            ), inc
        counts = aggregate["sample_counts"]
        assert (
            counts["resolved_incidents_total"]
            + counts["failed_incidents_total"]
            + counts["blocked_incidents_total"]
            + counts["escalated_incidents_total"]
            == counts["incidents_total"]
        ), counts
    assert report["conclusion"]
    assert any("weak labels" in item for item in report["limitations"])


# --------------------------------------------------------------------------- #
# Orchestrator wiring / snapshots / cleanup
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_orchestrator_wires_shared_state_and_cleans_up_tasks():
    orchestrator = Orchestrator(
        supervisor_interval_seconds=0.1,
        optimization_interval_seconds=0.05,
    )
    await orchestrator.start()
    try:
        payload = {
            "resource_id": "orch-r1",
            "name": "cpu_utilization",
            "value": 93.0,
            "resource_type": "cloud_instance",
            "provider": "aws",
            "region": "us-east-1",
            "timestamp": utc_now().isoformat(),
        }
        await bus.publish(Event(
            type="metric_collected", source="test", payload=payload,
        ))
        assert await _wait_until(
            lambda: orchestrator.telemetry.sample_count >= 1
            and len(orchestrator.optimizer._history) >= 1,
            timeout=2.0,
        )
        # The optimization loop needs min_samples (3) snapshots before it can
        # produce a recommendation and publish it on the event bus.
        for i in range(2):
            await bus.publish(Event(
                type="metric_collected", source="test",
                payload={**payload, "value": 93.0 + i + 1,
                         "timestamp": utc_now().isoformat()},
            ))
        assert await _wait_until(
            lambda: len(orchestrator.optimizer.get_recommendations()) >= 1
            and len(bus.get_history(event_type="optimization_recommended")) >= 1,
            timeout=2.0,
        )
        dash = orchestrator.reporting.dashboard(include_lists=False)
        assert dash["infrastructure"]["resources_by_status"].get("orch-r1") == "unhealthy"

        infra = orchestrator.infrastructure_snapshot()
        assert infra["summary"]["total_resources"] >= 1
        by_id = {r["resource_id"]: r for r in infra["resources"]}
        assert by_id["orch-r1"]["status"] == "unhealthy"
        # Three samples were published; the latest value is 95.0 (and the
        # optimizer recommendation was produced from their average).
        assert by_id["orch-r1"]["latest"]["cpu_utilization"]["value"] == 95.0

        agents = orchestrator.agents_snapshot()
        assert len(agents["agents"]) == 4
        assert agents["supervisor_running"] is True
        assert agents["event_bus"]["history_size"] >= 1

        incidents = orchestrator.incidents_snapshot()
        assert "summary" in incidents and "incidents" in incidents
        predictions = orchestrator.predictions_snapshot()
        assert "anomalies" in predictions and "predictions" in predictions
        remediation = orchestrator.remediation_snapshot()
        assert "allowlisted_actions" in remediation
        optimization = orchestrator.optimization_snapshot()
        assert optimization["summary"]["total_recommendations"] >= 1
        assert any(
            r.get("resource_id") == "orch-r1"
            for r in optimization["recommendations"]
        )
        assert orchestrator.reporting.dashboard(include_lists=False)[
            "resource_optimization"
        ]["total_recommendations"] >= 1
        analytics = orchestrator.analytics_snapshot()
        assert "operational" in analytics
        overview = orchestrator.overview_snapshot()
        assert overview["health"]["tracker_attached"] is True
        # All snapshots must be JSON serializable.
        for snapshot in (infra, agents, incidents, predictions, remediation,
                         optimization, analytics, overview):
            json.dumps(to_jsonable(snapshot))
    finally:
        await orchestrator.stop()

    health = orchestrator.health()
    assert health["orchestrator"] == "stopped"
    assert orchestrator._supervisor_task is None
    assert orchestrator._optimization_task is None
    assert not orchestrator._supervisor_tasks
    assert health["tracker_attached"] is False
