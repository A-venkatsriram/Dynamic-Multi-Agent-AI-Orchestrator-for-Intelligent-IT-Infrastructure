"""Shared test fixtures: start the event bus and clear state between tests."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

# Ensure the `src` package is importable
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from data.cmdb import cmdb
from events.event_bus import bus


@pytest.fixture(autouse=True)
async def clear_bus():
    """Start the event bus and clear state between tests."""
    await bus.start()
    bus._history.clear()
    for subs in bus._subscribers.values():
        subs.clear()
    bus._pattern_subscribers.clear()
    cmdb._resources.clear()
    yield
    await bus.stop()
