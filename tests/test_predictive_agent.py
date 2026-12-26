"""Unit tests for the Advanced Predictive Failure Agent."""

from __future__ import annotations

import asyncio

import pytest

from agents.predictive_agent import PredictiveAgent, FEATURE_NAMES
from events.event_bus import Event, EVENT_ANOMALY_DETECTED, bus


@pytest.fixture(autouse=True)
def clear_bus():
    bus._history.clear()
    for subs in bus._subscribers.values():
        subs.clear()
    bus._pattern_subscribers.clear()
    yield


@pytest.mark.asyncio
async def test_predictive_produces_prediction():
    agent = PredictiveAgent(agent_id="pred-test", interval_seconds=0.1,
                            failure_threshold=0.5)
    await agent.start()
    # Feed a high-severity anomaly directly
    await bus.publish(Event(type=EVENT_ANOMALY_DETECTED, source="mon", payload={
        "id": "a1", "resource_id": "aws-us-east-1-inst-0",
        "resource_type": "cloud_instance", "metric_name": "cpu_utilization",
        "value": 200.0, "expected_value": 45.0, "severity": "high",
        "description": "cpu spike", "tags": {},
    }))
    await asyncio.sleep(1.0)
    await agent.stop()

    events = bus.get_history(event_type="failure_predicted")
    assert len(events) >= 1
    for e in events:
        p = e.payload
        assert 0.0 <= p["probability"] <= 1.0
        assert 0.0 <= p["confidence"] <= 1.0
        assert "failure_type" in p
        assert "anomaly_score" in p["tags"]


@pytest.mark.asyncio
async def test_trend_detection_gradual_exhaustion():
    agent = PredictiveAgent(agent_id="pred-test", interval_seconds=0.1,
                            failure_threshold=0.5)
    await agent.start()
    # Simulate gradually increasing memory usage
    for i in range(10):
        await bus.publish(Event(type=EVENT_ANOMALY_DETECTED, source="mon", payload={
            "id": f"a{i}", "resource_id": "mem-server-1",
            "resource_type": "server", "metric_name": "memory_utilization",
            "value": 60.0 + i * 4.0, "expected_value": 60.0,
            "severity": "medium", "description": "gradual rise", "tags": {},
        }))
    await asyncio.sleep(1.0)
    await agent.stop()

    events = bus.get_history(event_type="failure_predicted")
    # Should predict memory_exhaustion due to trend
    mem_preds = [e for e in events if e.payload.get("failure_type") == "memory_exhaustion"]
    assert len(mem_preds) >= 1


@pytest.mark.asyncio
async def test_model_evaluation_metrics():
    agent = PredictiveAgent(agent_id="pred-test", interval_seconds=0.1,
                            failure_threshold=0.5)
    await agent.start()
    await asyncio.sleep(0.3)
    await agent.stop()

    # After training, evaluation should be present
    assert "evaluation" in agent.health()
    eval_metrics = agent.health().get("evaluation", {})
    if eval_metrics:
        for key in ("accuracy", "precision", "recall", "f1_score", "roc_auc"):
            assert key in eval_metrics
            assert 0.0 <= eval_metrics[key] <= 1.0


@pytest.mark.asyncio
async def test_feature_importance():
    agent = PredictiveAgent(agent_id="pred-test", interval_seconds=0.1,
                            failure_threshold=0.5)
    await agent.start()
    await asyncio.sleep(0.3)
    await agent.stop()

    importance = agent.feature_importance()
    if importance is not None:
        assert set(importance.keys()) == set(FEATURE_NAMES)
        total = sum(importance.values())
        assert abs(total - 1.0) < 0.01  # normalized


@pytest.mark.asyncio
async def test_model_persistence(tmp_path):
    model_path = tmp_path / "test_model.joblib"
    agent = PredictiveAgent(agent_id="pred-test", interval_seconds=0.1,
                            failure_threshold=0.5, model_path=str(model_path))

    # Directly add labeled samples with both classes for deterministic training
    for i in range(30):
        agent._samples.append({
            "value": 90.0, "expected": 45.0, "deviation": 1.0,
            "severity_weight": 0.75, "is_cpu": 1.0, "is_memory": 0.0,
            "is_disk": 0.0, "is_error": 0.0, "is_latency": 0.0,
            "is_network": 0.0, "is_server": 0.0, "is_cloud_instance": 1.0,
            "is_network_device": 0.0, "is_application": 0.0,
            "cpu_roll_mean": 90.0, "memory_roll_mean": 90.0,
            "disk_roll_mean": 90.0, "cpu_rate_of_change": 0.0,
            "memory_rate_of_change": 0.0, "disk_rate_of_change": 0.0,
            "label": 1,
        })
    for i in range(30):
        agent._samples.append({
            "value": 40.0, "expected": 45.0, "deviation": 0.1,
            "severity_weight": 0.25, "is_cpu": 1.0, "is_memory": 0.0,
            "is_disk": 0.0, "is_error": 0.0, "is_latency": 0.0,
            "is_network": 0.0, "is_server": 0.0, "is_cloud_instance": 1.0,
            "is_network_device": 0.0, "is_application": 0.0,
            "cpu_roll_mean": 40.0, "memory_roll_mean": 40.0,
            "disk_roll_mean": 40.0, "cpu_rate_of_change": 0.0,
            "memory_rate_of_change": 0.0, "disk_rate_of_change": 0.0,
            "label": 0,
        })

    agent._train()
    agent._persist_model()

    assert model_path.exists(), "Model should be persisted to disk"

    # Load in a new agent
    agent2 = PredictiveAgent(agent_id="pred-test2", interval_seconds=0.1,
                             failure_threshold=0.5, model_path=str(model_path))
    assert agent2._clf is not None or agent2._iso_forest is not None


def test_feature_names():
    assert "cpu_utilization" not in FEATURE_NAMES  # feature names are generic
    assert "is_cpu" in FEATURE_NAMES
    assert "memory_rate_of_change" in FEATURE_NAMES
