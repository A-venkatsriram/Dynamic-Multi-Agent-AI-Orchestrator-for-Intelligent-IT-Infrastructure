"""Monitoring Agent.

Collects metrics from cloud monitoring logs and application telemetry,
detects anomalies, and publishes events to the A2A bus.
"""

from __future__ import annotations

import statistics
from collections import defaultdict, deque
from typing import Any

from agents.base_agent import BaseAgent
from data.cloud_logs import cloud_logs
from data.telemetry import telemetry
from events.event_bus import (
    EVENT_ANOMALY_DETECTED,
    EVENT_METRIC_COLLECTED,
)
from models import Anomaly, Metric, ResourceType, Severity
from utils.logging import get_logger

logger = get_logger("monitoring_agent")

# Expected baseline values per metric name, used for immediate anomaly detection.
BASELINES = {
    "cpu_utilization": 45.0,
    "memory_utilization": 60.0,
    "disk_utilization": 55.0,
    "network_in_bytes": 1_000_000.0,
    "network_out_bytes": 800_000.0,
    "latency_ms": 25.0,
    "p99_latency_ms": 350.0,
    "error_rate": 0.01,
    "requests_per_second": 450.0,
}

# Application telemetry uses different latency units/scales than cloud hosts.
APPLICATION_LATENCY_BASELINE = 120.0


class MonitoringAgent(BaseAgent):
    def __init__(
        self,
        agent_id: str = "monitoring-agent-01",
        interval_seconds: float = 3.0,
        metric_source: Any | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(agent_id, "Monitoring Agent", interval_seconds, **kwargs)
        # Rolling window of recent values per (resource, metric) for z-score
        self._windows: dict[tuple[str, str], deque[float]] = defaultdict(lambda: deque(maxlen=50))
        self._anomaly_count = 0
        self._metric_source = metric_source

    async def tick(self) -> None:
        if self._metric_source is not None:
            metrics = self._metric_source.generate(count=4)
        else:
            metrics = cloud_logs.generate(count=4) + telemetry.generate(count=2)
        for metric in metrics:
            await self._process(metric)

    @staticmethod
    def _baseline_for(metric: Metric) -> float | None:
        """Return the expected baseline for this metric/resource type."""
        if metric.name == "latency_ms" and metric.resource_type == ResourceType.APPLICATION:
            return APPLICATION_LATENCY_BASELINE
        return BASELINES.get(metric.name)

    @staticmethod
    def _linked_tags(metric: Metric) -> dict[str, str]:
        """Metric tags plus a non-label linkage id for evaluation/tracing."""
        tags = dict(metric.tags)
        tags["source_metric_id"] = metric.id
        return tags

    async def _process(self, metric: Metric) -> None:
        # Publish the raw metric downstream (counted via self.publish)
        await self.publish(
            EVENT_METRIC_COLLECTED,
            metric.model_dump(mode="json"),
        )

        # Immediate baseline-based anomaly detection (catches injected spikes)
        baseline = self._baseline_for(metric)
        if baseline and baseline != 0:
            deviation = abs(metric.value - baseline) / abs(baseline)
            if deviation > 0.5:
                self._anomaly_count += 1
                severity = Severity.HIGH if deviation > 1.0 else Severity.MEDIUM
                anomaly = Anomaly(
                    resource_id=metric.resource_id,
                    resource_type=metric.resource_type,
                    metric_name=metric.name,
                    value=metric.value,
                    expected_value=round(baseline, 3),
                    severity=severity,
                    description=(
                        f"{metric.name}={metric.value} deviates {deviation:.1f}x from "
                        f"baseline {baseline:.1f} on {metric.resource_id}"
                    ),
                    tags=self._linked_tags(metric),
                )
                await self.publish(EVENT_ANOMALY_DETECTED, anomaly.model_dump(mode="json"))
                logger.warning(
                    "[%s] ANOMALY %s: %s", self.agent_id, anomaly.severity.value, anomaly.description
                )
                return

        # Rolling z-score detection once enough history exists
        key = (metric.resource_id, metric.name)
        window = self._windows[key]
        window.append(metric.value)

        if len(window) < 5:
            return

        mean = statistics.mean(window)
        stdev = statistics.pstdev(window)
        if stdev == 0:
            return

        zscore = abs((metric.value - mean) / stdev)
        if zscore > 3.0:
            self._anomaly_count += 1
            severity = Severity.HIGH if zscore > 4.5 else Severity.MEDIUM
            anomaly = Anomaly(
                resource_id=metric.resource_id,
                resource_type=metric.resource_type,
                metric_name=metric.name,
                value=metric.value,
                expected_value=round(mean, 3),
                severity=severity,
                description=(
                    f"{metric.name}={metric.value} deviates {zscore:.1f}x stddev "
                    f"from expected {mean:.1f} on {metric.resource_id}"
                ),
                tags=self._linked_tags(metric),
            )
            await self.publish(EVENT_ANOMALY_DETECTED, anomaly.model_dump(mode="json"))
            logger.warning(
                "[%s] ANOMALY %s: %s", self.agent_id, anomaly.severity.value, anomaly.description
            )

    def health(self) -> dict:
        h = super().health()
        h["anomalies_detected"] = self._anomaly_count
        h["tracked_windows"] = len(self._windows)
        return h
