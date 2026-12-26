"""Cloud monitoring log simulator - emits infrastructure metrics."""

from __future__ import annotations

import random
from datetime import datetime, timezone

from models import CloudProvider, Metric, ResourceType

from data.cmdb import CmdbEntry, cmdb


class CloudLogsSimulator:
    """Simulates cloud provider monitoring logs (CPU, memory, disk, network)."""

    def __init__(
        self,
        providers: list[CloudProvider] | None = None,
        regions: list[str] | None = None,
        seed: int | None = None,
    ) -> None:
        self._rng = random.Random(seed)
        self.providers = providers or [CloudProvider.AWS, CloudProvider.AZURE, CloudProvider.GCP]
        self.regions = regions or ["us-east-1", "eu-west-1", "ap-southeast-1"]
        # Baseline resource inventory
        self._instances: list[dict] = []
        self._build_inventory()

    def _instance_entry(self, inst: dict) -> CmdbEntry:
        if inst["resource_type"] == ResourceType.CLOUD_INSTANCE:
            return CmdbEntry(
                resource_id=inst["resource_id"],
                resource_type=inst["resource_type"],
                provider=inst["provider"],
                region=inst["region"],
                owner="platform-team",
                criticality="tier-1",
                tags={
                    "provider": inst["provider"].value if inst["provider"] else "on-prem",
                    "region": inst["region"],
                },
            )
        if inst["resource_type"] == ResourceType.SERVER:
            return CmdbEntry(
                resource_id=inst["resource_id"],
                resource_type=inst["resource_type"],
                provider=None,
                region="on-prem",
                owner="infra-team",
                criticality="tier-1",
                tags={"provider": "on-prem", "region": "on-prem"},
            )
        return CmdbEntry(
            resource_id=inst["resource_id"],
            resource_type=inst["resource_type"],
            provider=None,
            region="on-prem",
            owner="network-team",
            criticality="tier-1",
            tags={"provider": "on-prem", "region": "on-prem"},
        )

    def _build_inventory(self) -> None:
        if self._instances:
            # Inventory list already built; just make sure the CMDB reflects it
            # (the CMDB may have been cleared between isolated runs).
            for inst in self._instances:
                if cmdb.get(inst["resource_id"]) is None:
                    cmdb.register(self._instance_entry(inst))
            return

        for p in self.providers:
            for r in self.regions:
                for i in range(3):
                    rid = f"{p.value}-{r}-inst-{i}"
                    self._instances.append({
                        "resource_id": rid,
                        "resource_type": ResourceType.CLOUD_INSTANCE,
                        "provider": p,
                        "region": r,
                    })
        # Some servers and network gear too
        for i in range(4):
            self._instances.append({
                "resource_id": f"onprem-server-{i}",
                "resource_type": ResourceType.SERVER,
                "provider": None,
                "region": "on-prem",
            })
        for i in range(3):
            self._instances.append({
                "resource_id": f"network-switch-{i}",
                "resource_type": ResourceType.NETWORK,
                "provider": None,
                "region": "on-prem",
            })
        for inst in self._instances:
            if cmdb.get(inst["resource_id"]) is None:
                cmdb.register(self._instance_entry(inst))

    def generate(self, count: int = 1) -> list[Metric]:
        metrics: list[Metric] = []
        now = datetime.now(timezone.utc)
        for _ in range(count):
            inst = self._rng.choice(self._instances)
            # Ensure the resource exists in the CMDB even if it was cleared.
            if cmdb.get(inst["resource_id"]) is None:
                cmdb.register(self._instance_entry(inst))
            metric_name = self._rng.choice(
                ["cpu_utilization", "memory_utilization", "disk_utilization",
                 "network_in_bytes", "network_out_bytes", "latency_ms"]
            )
            base = {
                "cpu_utilization": 45.0, "memory_utilization": 60.0,
                "disk_utilization": 55.0, "network_in_bytes": 1_000_000.0,
                "network_out_bytes": 800_000.0, "latency_ms": 25.0,
            }[metric_name]
            # Inject anomalies ~12% of the time
            if self._rng.random() < 0.12:
                value = base * self._rng.uniform(2.5, 6.0)
            else:
                value = base * self._rng.uniform(0.7, 1.3)
            # Cap percentages
            if metric_name.endswith("utilization"):
                value = min(value, 100.0)
            metrics.append(
                Metric(
                    timestamp=now,
                    resource_id=inst["resource_id"],
                    resource_type=inst["resource_type"],
                    provider=inst["provider"],
                    region=inst["region"],
                    name=metric_name,
                    value=round(value, 3),
                    unit="percent" if metric_name.endswith("utilization") else (
                        "bytes" if "bytes" in metric_name else "ms"),
                    tags={"provider": inst["provider"].value if inst["provider"] else "on-prem"},
                )
            )
        return metrics


cloud_logs = CloudLogsSimulator(seed=42)
