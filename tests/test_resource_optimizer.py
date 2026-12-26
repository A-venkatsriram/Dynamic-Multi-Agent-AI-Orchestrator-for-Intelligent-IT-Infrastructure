"""Unit tests for the Resource Optimization Engine."""

from __future__ import annotations

from optimization.engine import ResourceOptimizer
from optimization import OptimizationDecision


def test_optimizer_scale_out_high_cpu_memory():
    opt = ResourceOptimizer(cpu_high_threshold=80.0, memory_high_threshold=80.0,
                            min_samples=3, min_observation_window_minutes=1)

    # Feed high CPU + memory samples
    for i in range(5):
        opt.record_utilization(
            resource_id="r1", cpu_percent=90.0, memory_percent=85.0,
            disk_percent=50.0, network_in_bytes=1_000_000.0,
            network_out_bytes=1_000_000.0,
            tags={"env": "prod"}, criticality="tier-1",
        )

    rec = opt.analyze_resource("r1")
    assert rec is not None
    assert rec.decision in (OptimizationDecision.SCALE_OUT, OptimizationDecision.INVESTIGATE)
    assert rec.confidence > 0.0
    assert rec.reason  # must have an explanation


def test_optimizer_scale_in_underutilized():
    opt = ResourceOptimizer(cpu_low_threshold=30.0, memory_low_threshold=30.0,
                            disk_low_threshold=25.0, min_samples=3,
                            min_observation_window_minutes=1)

    for i in range(5):
        opt.record_utilization(
            resource_id="r2", cpu_percent=15.0, memory_percent=20.0,
            disk_percent=20.0, network_in_bytes=100_000.0,
            network_out_bytes=100_000.0, tags={"env": "prod"},
        )

    rec = opt.analyze_resource("r2")
    assert rec is not None
    assert rec.decision == OptimizationDecision.SCALE_IN


def test_optimizer_maintain_healthy():
    opt = ResourceOptimizer(min_samples=3, min_observation_window_minutes=1)

    for i in range(5):
        opt.record_utilization(
            resource_id="r3", cpu_percent=50.0, memory_percent=55.0,
            disk_percent=60.0, network_in_bytes=1_000_000.0,
            network_out_bytes=1_000_000.0, tags={"env": "prod"},
        )

    rec = opt.analyze_resource("r3")
    assert rec is not None
    assert rec.decision == OptimizationDecision.MAINTAIN


def test_optimizer_disk_investigate():
    opt = ResourceOptimizer(disk_high_threshold=85.0, min_samples=3,
                            min_observation_window_minutes=1)

    for i in range(5):
        opt.record_utilization(
            resource_id="r4", cpu_percent=40.0, memory_percent=40.0,
            disk_percent=95.0, network_in_bytes=1_000_000.0,
            network_out_bytes=1_000_000.0, tags={"env": "prod"},
        )

    rec = opt.analyze_resource("r4")
    assert rec is not None
    assert rec.decision == OptimizationDecision.INVESTIGATE
    assert "disk" in rec.reason.lower()


def test_optimizer_not_enough_samples():
    opt = ResourceOptimizer(min_samples=10)
    opt.record_utilization(resource_id="r5", cpu_percent=90.0, memory_percent=90.0,
                           disk_percent=90.0, network_in_bytes=1.0,
                           network_out_bytes=1.0)
    assert opt.analyze_resource("r5") is None


def test_optimizer_estimate_savings_flagged():
    opt = ResourceOptimizer(cpu_low_threshold=30.0, memory_low_threshold=30.0,
                            disk_low_threshold=25.0, min_samples=3,
                            min_observation_window_minutes=1)
    for i in range(5):
        opt.record_utilization(resource_id="r6", cpu_percent=10.0, memory_percent=10.0,
                               disk_percent=10.0, network_in_bytes=1.0,
                               network_out_bytes=1.0)

    rec = opt.analyze_resource("r6")
    assert rec is not None
    # Estimated savings must be flagged as not measured
    assert rec.savings_measured is False


def test_optimizer_mark_savings_measured():
    opt = ResourceOptimizer(cpu_low_threshold=30.0, min_samples=3,
                            min_observation_window_minutes=1)
    for i in range(5):
        opt.record_utilization(resource_id="r7", cpu_percent=10.0, memory_percent=10.0,
                               disk_percent=10.0, network_in_bytes=1.0,
                               network_out_bytes=1.0)

    rec = opt.analyze_resource("r7")
    opt.mark_savings_measured(rec.id, 25.0)
    updated = [r for r in opt.get_recommendations("r7") if r.id == rec.id][0]
    assert updated.savings_measured is True
    assert updated.estimated_savings_percent == 25.0
