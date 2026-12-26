"""Unit tests for the Monitoring Agent."""

from __future__ import annotations

import asyncio

import pytest

from agents.monitoring_agent import MonitoringAgent
from events.event_bus import bus


@pytest.fixture(autouse=True)
def clear_bus():
    bus._history.clear()
    for subs in bus._subscribers.values():
        subs.clear()
    bus._pattern_subscribers.clear()
    yield


@pytest.mark.asyncio
async def test_monitoring_emits_metrics():
    agent = MonitoringAgent(agent_id="mon-test", interval_seconds=0.1)
    await agent.start()
    await asyncio.sleep(0.35)
    await agent.stop()

    events = bus.get_history(event_type="metric_collected")
    assert any(e.source == "mon-test" for e in events)


@pytest.mark.asyncio
async def test_monitoring_emits_anomalies():
    agent = MonitoringAgent(agent_id="mon-test", interval_seconds=0.1)
    await agent.start()
    await asyncio.sleep(0.5)
    await agent.stop()

    events = bus.get_history(event_type="anomaly_detected")
    # Seeded simulators inject spikes; we should see at least one anomaly
    assert len(events) >= 1
    for e in events:
        assert "resource_id" in e.payload
        assert "metric_name" in e.payload
        assert "severity" in e.payload


@pytest.mark.asyncio
async def test_monitoring_health():
    agent = MonitoringAgent(agent_id="mon-test", interval_seconds=0.1)
    await agent.start()
    await asyncio.sleep(0.2)
    await agent.stop()

    h = agent.health()
    assert h["agent_id"] == "mon-test"
    assert "anomalies_detected" in h
    assert h["events_published"] > 0
