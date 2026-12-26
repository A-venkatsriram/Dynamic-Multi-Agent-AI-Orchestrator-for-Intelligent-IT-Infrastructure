"""Async event-driven message bus for agent-to-agent (A2A) communication.

Agents publish typed events to the bus and subscribe to the event types they
care about. The bus fans each event out to all matching subscribers.

Reliability properties:
- Subscriber exceptions are isolated: one failing handler never blocks others.
- All delivery tasks are tracked and cancelled/awaited on stop so no background
  work leaks past a simulation or test run.
- Subscribers can be removed (used by agents when they stop/restart so a
  restart never duplicates event handlers).
- Every recorded event carries a timezone-aware UTC timestamp.
"""

from __future__ import annotations

import asyncio
import fnmatch
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable

from utils.logging import get_logger

logger = get_logger("event_bus")

# Built-in event types used across the agent pipeline
EVENT_METRIC_COLLECTED = "metric_collected"
EVENT_ANOMALY_DETECTED = "anomaly_detected"
EVENT_FAILURE_PREDICTED = "failure_predicted"
EVENT_INCIDENT_CREATED = "incident_created"
EVENT_INCIDENT_UPDATED = "incident_updated"
EVENT_REMEDIATION_STARTED = "remediation_started"
EVENT_REMEDIATION_COMPLETED = "remediation_completed"
EVENT_REMEDIATION_FAILED = "remediation_failed"
EVENT_REMEDIATION_ROLLBACK = "remediation_rollback"
EVENT_OPTIMIZATION_RECOMMENDED = "optimization_recommended"
EVENT_REPORT_GENERATED = "report_generated"
EVENT_AGENT_HEALTH = "agent_health"
EVENT_SHUTDOWN = "shutdown"


@dataclass
class Event:
    """A single event on the bus.

    ``timestamp`` is a timezone-aware UTC wall-clock timestamp (used for
    ordering, reporting and external serialization). Elapsed durations should
    always be measured with ``time.monotonic()`` rather than with this field.
    """

    type: str
    source: str  # agent id that published it
    payload: dict[str, Any]
    timestamp: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    correlation_id: str | None = None

    def __post_init__(self) -> None:
        # Accept epoch floats / ISO strings for backwards compatibility and
        # normalize everything to timezone-aware UTC.
        ts = self.timestamp
        if isinstance(ts, (int, float)):
            self.timestamp = datetime.fromtimestamp(float(ts), tz=timezone.utc)
        elif isinstance(ts, str):
            try:
                parsed = datetime.fromisoformat(ts.replace("Z", "+00:00"))
                self.timestamp = (
                    parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
                )
            except ValueError:
                self.timestamp = datetime.now(timezone.utc)
        elif isinstance(ts, datetime):
            self.timestamp = (
                ts.astimezone(timezone.utc)
                if ts.tzinfo
                else ts.replace(tzinfo=timezone.utc)
            )


Subscriber = Callable[[Event], Any]


class EventBus:
    """In-memory async event bus supporting pub/sub with wildcard patterns."""

    def __init__(self) -> None:
        self._subscribers: dict[str, list[Subscriber]] = defaultdict(list)
        self._pattern_subscribers: list[tuple[str, Subscriber]] = []
        self._history: list[Event] = []
        self._max_history = 10_000
        self._lock = asyncio.Lock()
        self._started = False
        self._tasks: set[asyncio.Task] = set()

    async def start(self) -> None:
        self._started = True
        logger.info("Event bus started")

    async def stop(self) -> None:
        """Stop the bus and cancel any in-flight delivery tasks."""
        self._started = False
        pending = [t for t in self._tasks if not t.done()]
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        self._tasks.clear()
        logger.info("Event bus stopped")

    def subscribe(self, event_type: str, callback: Subscriber) -> None:
        """Subscribe to an exact event type."""
        # Avoid registering the exact same callback twice for one event type.
        if callback in self._subscribers[event_type]:
            return
        self._subscribers[event_type].append(callback)
        logger.debug("Subscriber registered for %s", event_type)

    def unsubscribe(self, event_type: str, callback: Subscriber) -> None:
        """Remove a previously registered exact-match callback."""
        subs = self._subscribers.get(event_type)
        if subs and callback in subs:
            subs.remove(callback)

    def subscribe_pattern(self, pattern: str, callback: Subscriber) -> None:
        """Subscribe using a glob-style pattern (e.g. 'remediation_*')."""
        if (pattern, callback) in self._pattern_subscribers:
            return
        self._pattern_subscribers.append((pattern, callback))
        logger.debug("Pattern subscriber registered for %s", pattern)

    def unsubscribe_pattern(self, pattern: str, callback: Subscriber) -> None:
        """Remove a previously registered pattern callback."""
        entry = (pattern, callback)
        if entry in self._pattern_subscribers:
            self._pattern_subscribers.remove(entry)

    async def publish(self, event: Event) -> None:
        if not self._started:
            await self.start()

        async with self._lock:
            self._history.append(event)
            if len(self._history) > self._max_history:
                self._history = self._history[-self._max_history :]

        matches: set[Subscriber] = set()
        for cb in self._subscribers.get(event.type, []):
            matches.add(cb)
        for pattern, cb in self._pattern_subscribers:
            if fnmatch.fnmatch(event.type, pattern):
                matches.add(cb)

        if not matches:
            logger.debug("No subscribers for event %s from %s", event.type, event.source)
            return

        # Fire-and-forget async delivery; exceptions inside subscribers are
        # captured per-task so one failing handler never affects the others.
        for cb in matches:
            try:
                result = cb(event)
                if asyncio.iscoroutine(result) or asyncio.isfuture(result):
                    task = asyncio.ensure_future(self._await_callback(result, event))
                    self._tasks.add(task)
                    task.add_done_callback(self._tasks.discard)
            except Exception as exc:  # noqa: BLE001
                logger.exception("Error delivering event %s to subscriber: %s", event.type, exc)

    async def _await_callback(self, awaitable: Any, event: Event) -> None:
        try:
            await awaitable
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.exception("Subscriber callback failed for event %s: %s", event.type, exc)

    def get_history(self, event_type: str | None = None, limit: int = 100) -> list[Event]:
        if event_type:
            filtered = [e for e in self._history if e.type == event_type]
        else:
            filtered = list(self._history)
        return filtered[-limit:]

    @property
    def history_size(self) -> int:
        return len(self._history)

    @property
    def subscriber_count(self) -> int:
        return sum(len(v) for v in self._subscribers.values()) + len(self._pattern_subscribers)

    @property
    def pending_task_count(self) -> int:
        return sum(1 for t in self._tasks if not t.done())


# Singleton bus used throughout the process
bus = EventBus()
