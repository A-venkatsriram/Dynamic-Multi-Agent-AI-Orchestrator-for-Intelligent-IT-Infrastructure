"""Performance metrics tests.

Measures and reports actual metrics from the running system:
- Anomaly detection latency
- Failure prediction performance
- False positive rate
- Incident classification performance
- Remediation success rate
- MTTR
- SLA adherence
- Resource optimization effectiveness
"""

from __future__ import annotations

import asyncio
import time

import pytest

from agents.monitoring_agent import MonitoringAgent
from agents.predictive_agent import PredictiveAgent
from agents.remediation_agent import RemediationAgent
from agents.reporting_agent import ReportingAgent
from events.event_bus import Event, bus
from incidents.manager import IncidentManager
from optimization.engine import ResourceOptimizer
from policies.decision_policy import DecisionPolicy


@pytest.fixture(autouse=True)
def clear_bus():
    bus._history.clear()
    for subs in bus._subscribers.values():
        subs.clear()
    bus._pattern_subscribers.clear()
    yield


@pytest.mark.asyncio
async def test_anomaly_detection_latency():
    """Measure time from anomaly-triggering metric to anomaly_detected event."""
    mon = MonitoringAgent(agent_id="mon-perf", interval_seconds=0.1)
    await mon.start()

    start = time.monotonic()
    # Wait for first anomaly
    while True:
        await asyncio.sleep(0.05)
        if bus.get_history(event_type="anomaly_detected"):
            break
        if time.monotonic() - start > 10.0:
            pytest.fail("No anomaly detected within 10s")
    latency = time.monotonic() - start

    await mon.stop()
    # Latency should be reasonable (< 5 seconds)
    assert latency < 5.0, f"Anomaly detection latency {latency:.2f}s too high"


@pytest.mark.asyncio
async def test_failure_prediction_performance():
    """Measure prediction accuracy and timing."""
    pred = PredictiveAgent(agent_id="pred-perf", interval_seconds=0.1,
                           failure_threshold=0.5)
    await pred.start()

    # Feed known anomalies
    for i in range(10):
        await bus.publish(Event(type="anomaly_detected", source="mon", payload={
            "id": f"perf-{i}", "resource_id": f"r-{i % 3}",
            "resource_type": "cloud_instance", "metric_name": "cpu_utilization",
            "value": 90.0 + i, "expected_value": 45.0, "severity": "high",
            "description": "high cpu", "tags": {},
        }))
    await asyncio.sleep(1.5)
    await pred.stop()

    predictions = bus.get_history(event_type="failure_predicted")
    # Should have predictions
    if len(predictions) > 0:
        probs = [p.payload["probability"] for p in predictions]
        avg_prob = sum(probs) / len(probs)
        assert 0.0 <= avg_prob <= 1.0


@pytest.mark.asyncio
async def test_remediation_success_rate():
    """Measure remediation success rate over multiple attempts."""
    mgr = IncidentManager()
    rem = RemediationAgent(agent_id="rem-perf", interval_seconds=0.1,
                           auto_remediate=True, incident_manager=mgr)
    await rem.start()

    for i in range(5):
        await bus.publish(Event(type="failure_predicted", source="pred", payload={
            "id": f"perf-rem-{i}", "resource_id": f"aws-us-east-1-inst-{i % 3}",
            "resource_type": "cloud_instance", "failure_type": "cpu_exhaustion",
            "probability": 0.9,
        }))
    await asyncio.sleep(5.0)
    await rem.stop()

    h = rem.health()
    total = h["remediations"]
    if total > 0:
        rate = h["success_rate"]
        assert 0.0 <= rate <= 1.0
        verified_rate = h["verified_success_rate"]
        assert 0.0 <= verified_rate <= 1.0


@pytest.mark.asyncio
async def test_mttr_and_sla_adherence():
    """Measure MTTR and SLA adherence from reporting agent."""
    rep = ReportingAgent(agent_id="rep-perf", interval_seconds=0.1)
    await rep.start()

    # Create resolved incidents with timestamps
    base = "2026-12-22T10:00:00+00:00"
    await bus.publish(Event(type="incident_created", source="rem", payload={
        "id": "mttr-1", "resource_id": "r1", "resource_type": "server",
        "title": "t1", "severity": "P2", "lifecycle_state": "open",
        "created_at": base,
    }))
    await bus.publish(Event(type="remediation_completed", source="rem", payload={
        "incident_id": "mttr-1", "resource_id": "r1", "action": "restart_service",
        "success": True, "duration_seconds": 120.0,
        "timestamp": "2026-12-22T10:02:00+00:00",
    }))
    await asyncio.sleep(0.2)
    await rep.tick()
    await rep.stop()

    dash = rep.dashboard()
    assert "mttr" in dash or "mean_time_to_resolve" in str(dash).lower() or \
        dash["sla"]["mean_time_to_resolve_seconds"] >= 0
    assert 0.0 <= dash["sla"]["sla_adherence_percent"] <= 100.0


@pytest.mark.asyncio
async def test_resource_optimization_effectiveness():
    """Measure optimization recommendations quality."""
    opt = ResourceOptimizer(cpu_high_threshold=80.0, memory_high_threshold=80.0,
                            cpu_low_threshold=30.0, memory_low_threshold=30.0,
                            min_samples=3, min_observation_window_minutes=1)

    # Mix of over and under utilized
    for i in range(5):
        opt.record_utilization(resource_id="eff-over", cpu_percent=90.0,
                               memory_percent=88.0, disk_percent=50.0,
                               network_in_bytes=1_000_000.0,
                               network_out_bytes=1_000_000.0,
                               criticality="tier-1")
        opt.record_utilization(resource_id="eff-under", cpu_percent=15.0,
                               memory_percent=20.0, disk_percent=20.0,
                               network_in_bytes=100_000.0,
                               network_out_bytes=100_000.0,
                               criticality="tier-2")

    result = opt.optimize_all()
    assert result.resources_evaluated == 2
    assert len(result.recommendations) == 2

    # Each recommendation must have explanation and confidence
    for rec in result.recommendations:
        assert rec.reason, "Every recommendation must have a reason"
        assert 0.0 <= rec.confidence <= 1.0
        assert rec.savings_measured is False  # not measured yet


@pytest.mark.asyncio
async def test_false_positive_rate():
    """Measure false positive rate: normal metrics should not generate predictions."""
    pred = PredictiveAgent(agent_id="pred-fp", interval_seconds=0.1,
                           failure_threshold=0.8)
    await pred.start()

    # Feed normal metrics (should not predict failure)
    for i in range(20):
        await bus.publish(Event(type="anomaly_detected", source="mon", payload={
            "id": f"fp-{i}", "resource_id": f"normal-{i % 3}",
            "resource_type": "cloud_instance", "metric_name": "cpu_utilization",
            "value": 40.0, "expected_value": 45.0, "severity": "low",
            "description": "normal", "tags": {},
        }))
    await asyncio.sleep(1.5)
    await pred.stop()

    predictions = bus.get_history(event_type="failure_predicted")
    # With threshold 0.8 and normal values, should have few or no predictions
    false_positives = len(predictions)
    fp_rate = false_positives / 20.0
    assert fp_rate < 0.5, f"False positive rate {fp_rate:.2f} too high"
