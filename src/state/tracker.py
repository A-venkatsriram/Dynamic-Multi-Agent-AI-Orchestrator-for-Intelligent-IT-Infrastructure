"""System state tracker shared between the orchestrator and reporting.

Listens to metric events on the event bus and feeds the shared TelemetryStore
and the Resource Optimization Engine. Keeping this outside the agents means
every agent still communicates only through the bus, while reporting and the
dashboard read a single consistent state.
"""

from __future__ import annotations

from typing import Any, Callable

from data.telemetry_store import TelemetryStore
from events.event_bus import EVENT_METRIC_COLLECTED, bus
from optimization.engine import ResourceOptimizer
from utils.logging import get_logger

logger = get_logger("system_tracker")


class SystemTracker:
    """Bridges event-bus metric events into shared stores."""

    def __init__(
        self,
        telemetry: TelemetryStore,
        optimizer: ResourceOptimizer,
    ) -> None:
        self.telemetry = telemetry
        self.optimizer = optimizer
        self._subscriptions: list[tuple[str, Callable[[Any], Any]]] = []

    def attach(self) -> None:
        self.detach()
        handler = self._on_metric
        bus.subscribe(EVENT_METRIC_COLLECTED, handler)
        self._subscriptions.append((EVENT_METRIC_COLLECTED, handler))

    def detach(self) -> None:
        for event_type, handler in self._subscriptions:
            bus.unsubscribe(event_type, handler)
        self._subscriptions = []

    async def _on_metric(self, event: Any) -> None:
        try:
            payload = event.payload
            self.telemetry.record(payload, timestamp=payload.get("timestamp") or event.timestamp)
            self.optimizer.record_metric(payload, timestamp=payload.get("timestamp") or event.timestamp)
        except Exception as exc:  # noqa: BLE001
            logger.exception("SystemTracker failed to record metric: %s", exc)
