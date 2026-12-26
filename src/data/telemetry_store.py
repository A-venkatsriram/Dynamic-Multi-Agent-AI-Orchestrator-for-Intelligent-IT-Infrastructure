"""Shared telemetry store: single source of truth for observed metrics.

Monitoring agents / the system tracker write every collected metric sample
here. Reporting, the REST API and the dashboard read from this store instead
of re-deriving values from inconsistent event counts.
"""

from __future__ import annotations

from collections import defaultdict, deque
from datetime import datetime, timezone
from typing import Any


def _to_iso(value: Any) -> str:
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).isoformat()
    if isinstance(value, str) and value:
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return parsed.astimezone(timezone.utc).isoformat()
        except ValueError:
            return value
    if isinstance(value, (int, float)):
        try:
            return datetime.fromtimestamp(float(value), tz=timezone.utc).isoformat()
        except (OverflowError, OSError, ValueError):
            return datetime.now(timezone.utc).isoformat()
    return datetime.now(timezone.utc).isoformat()


class TelemetryStore:
    """Bounded in-memory time-series store keyed by (resource_id, metric_name)."""

    def __init__(self, max_points_per_series: int = 500) -> None:
        self.max_points_per_series = max_points_per_series
        self._latest: dict[str, dict[str, dict[str, Any]]] = {}
        self._history: dict[tuple[str, str], deque[dict[str, Any]]] = defaultdict(
            lambda: deque(maxlen=self.max_points_per_series)
        )
        self._resource_meta: dict[str, dict[str, Any]] = {}
        self._sample_count = 0

    def record(self, metric: dict[str, Any], timestamp: Any = None) -> None:
        resource_id = metric.get("resource_id")
        name = metric.get("name") or metric.get("metric_name")
        if not resource_id or not name:
            return
        try:
            value = float(metric.get("value", 0.0))
        except (TypeError, ValueError):
            return
        ts = _to_iso(timestamp or metric.get("timestamp"))
        unit = metric.get("unit")
        point = {"timestamp": ts, "value": value}
        self._history[(resource_id, name)].append(point)
        self._latest.setdefault(resource_id, {})[name] = {
            "value": value,
            "unit": unit,
            "timestamp": ts,
        }
        meta = self._resource_meta.setdefault(resource_id, {})
        for key in ("resource_type", "provider", "region"):
            val = metric.get(key)
            if val is not None:
                # Enums are stored by value for JSON friendliness.
                meta[key] = val.value if hasattr(val, "value") else val
        if metric.get("tags"):
            meta.setdefault("tags", dict(metric["tags"]))
        self._sample_count += 1

    def latest(self) -> dict[str, dict[str, dict[str, Any]]]:
        return {
            rid: {name: dict(point) for name, point in metrics.items()}
            for rid, metrics in self._latest.items()
        }

    def latest_for(self, resource_id: str) -> dict[str, dict[str, Any]]:
        return {
            name: dict(point)
            for name, point in self._latest.get(resource_id, {}).items()
        }

    def history(
        self,
        resource_id: str | None = None,
        metric_name: str | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        points: list[dict[str, Any]] = []
        for (rid, name), series in self._history.items():
            if resource_id is not None and rid != resource_id:
                continue
            if metric_name is not None and name != metric_name:
                continue
            for p in series:
                points.append(
                    {
                        "resource_id": rid,
                        "metric_name": name,
                        "timestamp": p["timestamp"],
                        "value": p["value"],
                    }
                )
        points.sort(key=lambda p: p["timestamp"])
        return points[-limit:]

    def series_names(self) -> list[dict[str, str]]:
        return [
            {"resource_id": rid, "metric_name": name}
            for (rid, name) in sorted(self._history.keys())
        ]

    def meta(self, resource_id: str) -> dict[str, Any]:
        return dict(self._resource_meta.get(resource_id, {}))

    def clear(self) -> None:
        self._latest.clear()
        self._history.clear()
        self._resource_meta.clear()
        self._sample_count = 0

    @property
    def sample_count(self) -> int:
        return self._sample_count

    @property
    def resource_count(self) -> int:
        return len(self._latest)

    def summary(self) -> dict[str, Any]:
        return {
            "resources_with_metrics": self.resource_count,
            "series_count": len(self._history),
            "sample_count": self._sample_count,
        }
