"""Unit tests for the EventBus (A2A message bus)."""

from __future__ import annotations

import asyncio

import pytest

from events.event_bus import Event, bus


@pytest.fixture(autouse=True)
def clear_bus():
    bus._history.clear()
    for subs in bus._subscribers.values():
        subs.clear()
    bus._pattern_subscribers.clear()
    yield


@pytest.mark.asyncio
async def test_publish_subscribe_exact():
    received = []

    async def handler(event):
        received.append(event)

    bus.subscribe("test.event", handler)
    await bus.start()
    await bus.publish(Event(type="test.event", source="s", payload={"k": "v"}))
    await asyncio.sleep(0.05)
    await bus.stop()
    assert len(received) == 1
    assert received[0].payload["k"] == "v"


@pytest.mark.asyncio
async def test_publish_subscribe_pattern():
    received = []

    async def handler(event):
        received.append(event)

    bus.subscribe_pattern("remediation_*", handler)
    await bus.start()
    await bus.publish(
        Event(type="remediation_started", source="s", payload={"i": 1})
    )
    await bus.publish(Event(type="unrelated_event", source="s", payload={"i": 2}))
    await asyncio.sleep(0.05)
    await bus.stop()
    assert len(received) == 1
    assert received[0].type == "remediation_started"


@pytest.mark.asyncio
async def test_history_retention():
    await bus.start()
    for i in range(5):
        await bus.publish(Event(type="evt", source="s", payload={"n": i}))
    history = bus.get_history(event_type="evt", limit=3)
    assert len(history) == 3
    assert history[-1].payload["n"] == 4
    await bus.stop()


@pytest.mark.asyncio
async def test_no_subscribers_does_not_raise():
    await bus.start()
    await bus.publish(Event(type="orphan.event", source="s", payload={}))
    await bus.stop()


@pytest.mark.asyncio
async def test_subscriber_exception_isolated():
    results = []

    async def bad_handler(event):
        raise RuntimeError("boom")

    async def good_handler(event):
        results.append(event)

    bus.subscribe("evt", bad_handler)
    bus.subscribe("evt", good_handler)
    await bus.start()
    await bus.publish(Event(type="evt", source="s", payload={}))
    await asyncio.sleep(0.1)
    await bus.stop()
    assert len(results) == 1  # good handler still ran
