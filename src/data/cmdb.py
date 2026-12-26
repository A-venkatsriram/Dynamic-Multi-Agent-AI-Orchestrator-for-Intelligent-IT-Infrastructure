"""Configuration Management Database (CMDB) - simulated inventory of resources."""

from __future__ import annotations

from typing import Any

from models import CloudProvider, ResourceType


class CmdbEntry:
    def __init__(
        self,
        resource_id: str,
        resource_type: ResourceType,
        provider: CloudProvider | None,
        region: str,
        owner: str,
        criticality: str,
        tags: dict[str, str] | None = None,
    ) -> None:
        self.resource_id = resource_id
        self.resource_type = resource_type
        self.provider = provider
        self.region = region
        self.owner = owner
        self.criticality = criticality  # e.g. tier-1, tier-2, tier-3
        self.tags = tags or {}


class Cmdb:
    """In-memory CMDB. In production this backs ServiceNow, CMDBi, etc."""

    def __init__(self) -> None:
        self._resources: dict[str, CmdbEntry] = {}

    def register(self, entry: CmdbEntry) -> None:
        self._resources[entry.resource_id] = entry

    def get(self, resource_id: str) -> CmdbEntry | None:
        return self._resources.get(resource_id)

    def all(self) -> list[CmdbEntry]:
        return list(self._resources.values())

    def by_type(self, resource_type: ResourceType) -> list[CmdbEntry]:
        return [r for r in self._resources.values() if r.resource_type == resource_type]

    def by_provider(self, provider: CloudProvider) -> list[CmdbEntry]:
        return [r for r in self._resources.values() if r.provider == provider]

    def to_dict(self) -> dict[str, dict[str, Any]]:
        return {
            rid: {
                "resource_type": r.resource_type.value,
                "provider": r.provider.value if r.provider else None,
                "region": r.region,
                "owner": r.owner,
                "criticality": r.criticality,
                "tags": r.tags,
            }
            for rid, r in self._resources.items()
        }


# Global CMDB instance
cmdb = Cmdb()
