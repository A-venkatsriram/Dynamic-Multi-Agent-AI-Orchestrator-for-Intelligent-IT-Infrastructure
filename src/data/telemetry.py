"""Application telemetry simulator - emits metric samples."""

from __future__ import annotations

import random
from datetime import datetime, timezone

from models import CloudProvider, Metric, ResourceType

from data.cmdb import CmdbEntry, cmdb


class TelemetrySimulator:
    """Simulates application telemetry (latency, error rate, throughput)."""

    SERVICES = ["checkout", "payments", "inventory", "user-service", "gateway"]
    _CRITICAL_SERVICES = {"checkout", "payments", "gateway"}

    def __init__(self, seed: int | None = None) -> None:
        self._rng = random.Random(seed)
        self._register_services()

    def _register_services(self) -> None:
        for service in self.SERVICES:
            rid = f"svc-{service}"
            if cmdb.get(rid) is None:
                cmdb.register(CmdbEntry(
                    resource_id=rid,
                    resource_type=ResourceType.APPLICATION,
                    provider=CloudProvider.AWS,
                    region="us-east-1",
                    owner="app-team",
                    criticality=(
                        "tier-1" if service in self._CRITICAL_SERVICES else "tier-2"
                    ),
                    tags={"service": service, "env": "production"},
                ))

    def generate(self, count: int = 1) -> list[Metric]:
        self._register_services()
        metrics: list[Metric] = []
        now = datetime.now(timezone.utc)
        for _ in range(count):
            service = self._rng.choice(self.SERVICES)
            metric_name = self._rng.choice(
                ["latency_ms", "error_rate", "requests_per_second", "p99_latency_ms"]
            )
            base = {"latency_ms": 120, "error_rate": 0.01, "requests_per_second": 450,
                    "p99_latency_ms": 350}[metric_name]
            # Occasional spikes to create anomalies
            if self._rng.random() < 0.10:
                value = base * self._rng.uniform(3.0, 8.0)
            else:
                value = base * self._rng.uniform(0.8, 1.3)
            metrics.append(
                Metric(
                    timestamp=now,
                    resource_id=f"svc-{service}",
                    resource_type=ResourceType.APPLICATION,
                    provider=CloudProvider.AWS,
                    region="us-east-1",
                    name=metric_name,
                    value=round(value, 3),
                    unit="ms" if "latency" in metric_name else ("rps" if "requests" in metric_name else "ratio"),
                    tags={"service": service, "env": "production"},
                )
            )
        return metrics


telemetry = TelemetrySimulator(seed=42)
