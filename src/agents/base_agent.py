"""Base agent class with A2A pub/sub capabilities over the event bus.

Fault tolerance features:
- Circuit breaker for repeated tick failures (closed / open / half-open)
- Automatic restart on repeated failures (bounded attempts per failure episode)
- Health degradation tracking (healthy -> degraded -> unhealthy -> restarting)
- Supervisor-friendly ``request_restart()`` entry point
- Safe subscription lifecycle (handlers are removed on stop and never duplicated
  across restarts)
- Backward compatible timestamp handling: elapsed durations use the monotonic
  clock, reported timestamps are timezone-aware UTC wall-clock values.
"""

from __future__ import annotations

import asyncio
import inspect
import time
from collections import deque
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Callable

from events.event_bus import Event, bus
from utils.logging import get_logger

logger = get_logger("base_agent")


class HealthStatus(str, Enum):
    HEALTHY = "healthy"
    DEGRADED = "degraded"
    UNHEALTHY = "unhealthy"
    STOPPED = "stopped"
    INITIALIZING = "initializing"
    RESTARTING = "restarting"


class CircuitState(str, Enum):
    CLOSED = "closed"          # Normal operation
    OPEN = "open"              # Failing, reject calls
    HALF_OPEN = "half_open"    # Testing recovery


# Names that may be overridden through constructor keyword arguments.
_OVERRIDABLE_CLASS_ATTRS = {
    "MAX_CONSECUTIVE_FAILURES",
    "CIRCUIT_BREAKER_THRESHOLD",
    "CIRCUIT_BREAKER_TIMEOUT",
    "AUTO_RESTART_DELAY",
    "MAX_RESTART_ATTEMPTS",
}


class BaseAgent:
    """Every agent extends this. It registers subscribers on the bus and can
    publish events. Runs an async lifecycle loop: start -> run -> stop.

    Fault tolerance:
    - Circuit breaker prevents cascade failures when tick processing fails
    - Automatic restart after repeated tick failures
    - Health state transitions based on failure patterns
    """

    # Fault tolerance configuration (overridable per instance via kwargs)
    MAX_CONSECUTIVE_FAILURES = 3
    CIRCUIT_BREAKER_THRESHOLD = 3   # failures to open circuit
    CIRCUIT_BREAKER_TIMEOUT = 30.0  # seconds before trying half-open
    AUTO_RESTART_DELAY = 2.0        # seconds before restart attempt
    MAX_RESTART_ATTEMPTS = 3        # attempts per failure episode

    def __init__(
        self,
        agent_id: str,
        name: str,
        interval_seconds: float = 5.0,
        enable_auto_restart: bool = True,
        **fault_tolerance_overrides: Any,
    ) -> None:
        self.agent_id = agent_id
        self.name = name
        self.interval_seconds = interval_seconds
        self.enable_auto_restart = enable_auto_restart

        for key, value in fault_tolerance_overrides.items():
            if key in _OVERRIDABLE_CLASS_ATTRS:
                setattr(self, key, value)
            else:
                raise TypeError(
                    f"BaseAgent.__init__() got an unexpected keyword argument {key!r}"
                )

        self._running = False
        self._task: asyncio.Task | None = None
        self._started_at: datetime | None = None
        self._events_published = 0
        self._events_received = 0
        self._recent_events: deque[Event] = deque(maxlen=100)
        self._health = HealthStatus.INITIALIZING
        self._subscriptions: list[tuple[str, str, Callable[[Event], Any]]] = []

        # Fault tolerance state
        self._consecutive_failures = 0
        self._restart_count = 0
        self._restart_attempts_current = 0
        self._restart_in_progress = False
        self._restart_task: asyncio.Task | None = None
        self._circuit_state = CircuitState.CLOSED
        self._circuit_opened_at: float | None = None  # monotonic
        self._circuit_failures = 0
        # Elapsed-time measurement uses the monotonic clock.
        self._last_successful_tick_monotonic: float | None = None
        # Reported wall-clock timestamp (timezone-aware UTC).
        self._last_successful_tick_at: datetime | None = None
        self._last_error: str | None = None
        self._health_history: list[dict[str, Any]] = []

    # ------------------------------------------------------------------ #
    # Subscription helpers
    # ------------------------------------------------------------------ #
    @classmethod
    def subscribe(cls, event_type: str) -> Callable:
        """Decorator: mark a method to subscribe to an exact event type.

        A method may be decorated multiple times to subscribe to several events.
        """

        def wrapper(handler: Callable[[Event], Any]) -> Callable:
            event_types = list(getattr(handler, "_subscribed_event_types", []) or [])
            if event_type not in event_types:
                event_types.append(event_type)
            handler._subscribed_event_types = event_types  # type: ignore[attr-defined]
            # Backwards compatible single-value attribute
            handler._subscribed_event_type = event_type  # type: ignore[attr-defined]
            return handler

        return wrapper

    @classmethod
    def subscribe_pattern(cls, pattern: str) -> Callable:
        """Decorator: mark a method to subscribe to a glob-style event pattern."""

        def wrapper(handler: Callable[[Event], Any]) -> Callable:
            patterns = list(getattr(handler, "_subscribed_patterns", []) or [])
            if pattern not in patterns:
                patterns.append(pattern)
            handler._subscribed_patterns = patterns  # type: ignore[attr-defined]
            handler._subscribed_pattern = pattern  # type: ignore[attr-defined]
            return handler

        return wrapper

    # ------------------------------------------------------------------ #
    # Circuit breaker
    # ------------------------------------------------------------------ #
    def _circuit_closed(self) -> bool:
        """Check if circuit breaker allows execution (advances OPEN -> HALF_OPEN)."""
        if self._circuit_state == CircuitState.CLOSED:
            return True
        if self._circuit_state == CircuitState.OPEN:
            if self._circuit_opened_at is not None and (
                time.monotonic() - self._circuit_opened_at
            ) > self.CIRCUIT_BREAKER_TIMEOUT:
                self._circuit_state = CircuitState.HALF_OPEN
                self._circuit_failures = 0
                logger.info("[%s] circuit breaker half-open (testing recovery)", self.agent_id)
                return True
            return False
        if self._circuit_state == CircuitState.HALF_OPEN:
            return True
        return True

    def _circuit_record_success(self) -> None:
        """Record a successful execution."""
        self._circuit_failures = 0
        if self._circuit_state == CircuitState.HALF_OPEN:
            self._circuit_state = CircuitState.CLOSED
            self._circuit_opened_at = None
            logger.info("[%s] circuit breaker closed (recovered)", self.agent_id)
        elif self._circuit_state == CircuitState.CLOSED:
            self._circuit_opened_at = None

    def _circuit_record_failure(self) -> None:
        """Record a failed execution and potentially open circuit."""
        self._circuit_failures += 1
        if self._circuit_state == CircuitState.HALF_OPEN:
            self._circuit_state = CircuitState.OPEN
            self._circuit_opened_at = time.monotonic()
            logger.warning("[%s] circuit breaker reopened (recovery failed)", self.agent_id)
        elif (
            self._circuit_state == CircuitState.CLOSED
            and self._circuit_failures >= self.CIRCUIT_BREAKER_THRESHOLD
        ):
            self._circuit_state = CircuitState.OPEN
            self._circuit_opened_at = time.monotonic()
            logger.warning(
                "[%s] circuit breaker OPEN after %d failures",
                self.agent_id,
                self._circuit_failures,
            )

    # ------------------------------------------------------------------ #
    # Publishing
    # ------------------------------------------------------------------ #
    async def publish(
        self,
        event_type: str,
        payload: dict[str, Any],
        correlation_id: str | None = None,
    ) -> None:
        event = Event(
            type=event_type,
            source=self.agent_id,
            payload=payload,
            correlation_id=correlation_id,
        )
        await bus.publish(event)
        self._events_published += 1
        logger.info("[%s] published %s", self.agent_id, event_type)

    # ------------------------------------------------------------------ #
    # Lifecycle
    # ------------------------------------------------------------------ #
    async def start(self) -> None:
        if self._running and self._task is not None and not self._task.done():
            logger.debug("[%s] already running - start() ignored", self.agent_id)
            return
        self._running = True
        self._started_at = datetime.now(timezone.utc)
        self._consecutive_failures = 0
        self._last_error = None
        self._set_health(HealthStatus.HEALTHY, "started")
        self._wire_subscriptions()
        await self._on_start()
        self._task = asyncio.create_task(self._run_loop())
        logger.info("Agent %s (%s) started", self.name, self.agent_id)

    async def stop(self) -> None:
        self._running = False

        # Cancel any pending restart task so stop is final and deterministic.
        restart_task = self._restart_task
        if (
            restart_task is not None
            and not restart_task.done()
            and restart_task is not asyncio.current_task()
        ):
            restart_task.cancel()
            try:
                await restart_task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
        self._restart_task = None
        self._restart_in_progress = False

        task = self._task
        if (
            task is not None
            and not task.done()
            and task is not asyncio.current_task()
        ):
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception:  # noqa: BLE001
                logger.exception("[%s] error while stopping run loop", self.agent_id)
        self._task = None

        self._unwire_subscriptions()
        self._set_health(HealthStatus.STOPPED, "stopped")
        await self._on_stop()
        logger.info("Agent %s (%s) stopped", self.name, self.agent_id)

    def request_restart(self, reset_attempts: bool = False) -> bool:
        """Schedule a restart if one is not already in progress.

        Used both by the self-healing run loop and by the orchestrator
        supervisor. Returns True if a restart task was scheduled. The
        supervisor passes ``reset_attempts=True`` to recover an agent whose
        self-restart budget was exhausted.
        """
        if self._restart_in_progress or self._health == HealthStatus.RESTARTING:
            return False
        if reset_attempts:
            self._restart_attempts_current = 0
        if self._restart_attempts_current >= self.MAX_RESTART_ATTEMPTS:
            logger.error(
                "[%s] max restart attempts (%d) reached - giving up",
                self.agent_id,
                self.MAX_RESTART_ATTEMPTS,
            )
            self._running = False
            self._set_health(HealthStatus.UNHEALTHY, "max restart attempts reached")
            return False
        if self._restart_task is not None and not self._restart_task.done():
            return False
        self._restart_task = asyncio.create_task(self.restart())
        return True

    async def restart(self) -> None:
        """Restart the agent safely: terminate old loop, reset circuit, start."""
        if self._restart_in_progress:
            return
        if self._restart_attempts_current >= self.MAX_RESTART_ATTEMPTS:
            self._running = False
            self._set_health(HealthStatus.UNHEALTHY, "max restart attempts reached")
            return

        self._restart_in_progress = True
        try:
            self._restart_count += 1
            self._restart_attempts_current += 1
            logger.warning(
                "[%s] restart attempt %d/%d",
                self.agent_id,
                self._restart_attempts_current,
                self.MAX_RESTART_ATTEMPTS,
            )

            # Stop the old loop WITHOUT setting the health to STOPPED.
            self._running = False
            old_task = self._task
            self._set_health(HealthStatus.RESTARTING, "restart requested")
            if (
                old_task is not None
                and not old_task.done()
                and old_task is not asyncio.current_task()
            ):
                old_task.cancel()
                try:
                    await old_task
                except asyncio.CancelledError:
                    pass
                except Exception:  # noqa: BLE001
                    logger.exception("[%s] old run loop raised during restart", self.agent_id)
            self._task = None
            self._unwire_subscriptions()

            await asyncio.sleep(self.AUTO_RESTART_DELAY)

            # Reset transient failure state and bring the agent back up.
            self._circuit_state = CircuitState.CLOSED
            self._circuit_failures = 0
            self._circuit_opened_at = None
            self._consecutive_failures = 0
            self._restart_in_progress = False
            await self.start()
        finally:
            self._restart_in_progress = False

    async def _run_loop(self) -> None:
        while self._running:
            try:
                if not self._circuit_closed():
                    # Circuit open - skip tick but don't count as a failure.
                    await asyncio.sleep(self.interval_seconds)
                    continue

                await self.tick()
                self._circuit_record_success()
                self._last_successful_tick_monotonic = time.monotonic()
                self._last_successful_tick_at = datetime.now(timezone.utc)
                self._consecutive_failures = 0
                self._restart_attempts_current = 0

                # Health recovery
                if self._health in (HealthStatus.DEGRADED, HealthStatus.UNHEALTHY):
                    self._set_health(HealthStatus.HEALTHY, "tick succeeded")

            except asyncio.CancelledError:
                break
            except Exception as exc:  # noqa: BLE001
                self._consecutive_failures += 1
                self._last_error = str(exc)
                self._circuit_record_failure()
                logger.exception("Agent %s tick error: %s", self.agent_id, exc)

                # Record health degradation
                self._record_health_state()

                # Auto-restart on repeated failures
                if (
                    self.enable_auto_restart
                    and self._consecutive_failures >= self.MAX_CONSECUTIVE_FAILURES
                    and not self._restart_in_progress
                ):
                    logger.error(
                        "[%s] %d consecutive failures - triggering auto-restart",
                        self.agent_id,
                        self._consecutive_failures,
                    )
                    self.request_restart()
                    break

            await asyncio.sleep(self.interval_seconds)

    # ------------------------------------------------------------------ #
    # Health tracking
    # ------------------------------------------------------------------ #
    def _set_health(self, new_health: HealthStatus, reason: str) -> None:
        if new_health == self._health:
            return
        self._health = new_health
        self._health_history.append(
            {
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "status": new_health.value,
                "consecutive_failures": self._consecutive_failures,
                "reason": reason,
                "last_error": self._last_error,
            }
        )
        if len(self._health_history) > 200:
            self._health_history = self._health_history[-200:]
        logger.warning(
            "[%s] health changed to %s (%s, failures=%d)",
            self.agent_id,
            new_health.value,
            reason,
            self._consecutive_failures,
        )

    def _record_health_state(self) -> None:
        """Derive and record health state from the consecutive failure count."""
        if self._restart_in_progress or self._health == HealthStatus.RESTARTING:
            return
        if self._consecutive_failures == 0:
            new_health = HealthStatus.HEALTHY
        elif self._consecutive_failures < self.MAX_CONSECUTIVE_FAILURES:
            new_health = HealthStatus.DEGRADED
        else:
            new_health = HealthStatus.UNHEALTHY
        self._set_health(new_health, f"{self._consecutive_failures} consecutive failures")

    # ------------------------------------------------------------------ #
    # Event subscriptions
    # ------------------------------------------------------------------ #
    def _wire_subscriptions(self) -> None:
        """Bind decorated methods to the event bus as this instance's handlers."""
        # Never duplicate subscriptions if start() is called twice.
        self._unwire_subscriptions()
        seen_methods: set[str] = set()
        for klass in type(self).__mro__:
            for name, fn in vars(klass).items():
                if name in seen_methods:
                    continue
                event_types = list(getattr(fn, "_subscribed_event_types", []) or [])
                legacy = getattr(fn, "_subscribed_event_type", None)
                if legacy and legacy not in event_types:
                    event_types.append(legacy)
                patterns = list(getattr(fn, "_subscribed_patterns", []) or [])
                legacy_pattern = getattr(fn, "_subscribed_pattern", None)
                if legacy_pattern and legacy_pattern not in patterns:
                    patterns.append(legacy_pattern)
                if not event_types and not patterns:
                    continue
                seen_methods.add(name)
                handler = getattr(self, name)
                adapter = self._make_adapter(handler)
                for event_type in event_types:
                    bus.subscribe(event_type, adapter)
                    self._subscriptions.append(("event", event_type, adapter))
                for pattern in patterns:
                    bus.subscribe_pattern(pattern, adapter)
                    self._subscriptions.append(("pattern", pattern, adapter))

    def _unwire_subscriptions(self) -> None:
        """Remove all handlers registered by this agent from the bus."""
        for kind, key, adapter in self._subscriptions:
            if kind == "event":
                bus.unsubscribe(key, adapter)
            else:
                bus.unsubscribe_pattern(key, adapter)
        self._subscriptions = []

    @staticmethod
    def _make_adapter(handler: Callable[[Event], Any]) -> Callable[[Event], Any]:
        instance = getattr(handler, "__self__", None)

        async def _adapt(event: Event) -> None:
            if instance is not None:
                instance._events_received += 1
                instance._recent_events.append(event)
            maybe = handler(event)
            if inspect.isawaitable(maybe):
                await maybe

        return _adapt

    # ------------------------------------------------------------------ #
    # Overridable hooks
    # ------------------------------------------------------------------ #
    async def _on_start(self) -> None:
        pass

    async def _on_stop(self) -> None:
        pass

    async def tick(self) -> None:
        """Called every interval_seconds while running. Override in subclasses."""
        pass

    # ------------------------------------------------------------------ #
    # Introspection
    # ------------------------------------------------------------------ #
    def health(self) -> dict[str, Any]:
        monotonic_since = None
        if self._last_successful_tick_monotonic is not None:
            monotonic_since = round(
                max(0.0, time.monotonic() - self._last_successful_tick_monotonic), 3
            )
        return {
            "agent_id": self.agent_id,
            "name": self.name,
            "healthy": self._running and self._health == HealthStatus.HEALTHY,
            "status": (
                self._health.value if isinstance(self._health, HealthStatus) else self._health
            ),
            "running": self._running,
            "started_at": self._started_at.isoformat() if self._started_at else None,
            "events_published": self._events_published,
            "events_received": self._events_received,
            "consecutive_failures": self._consecutive_failures,
            "restart_count": self._restart_count,
            "restart_in_progress": self._restart_in_progress,
            "circuit_state": (
                self._circuit_state.value
                if isinstance(self._circuit_state, CircuitState)
                else self._circuit_state
            ),
            "circuit_failures": self._circuit_failures,
            "last_error": self._last_error,
            # Wall-clock UTC ISO timestamp (never derived from monotonic time)
            "last_successful_tick": (
                self._last_successful_tick_at.isoformat()
                if self._last_successful_tick_at
                else None
            ),
            # Monotonic-based elapsed measurement for durations/latency
            "seconds_since_last_success": monotonic_since,
            "health_history": self._health_history[-20:],
            "subscriptions": len(self._subscriptions),
        }
