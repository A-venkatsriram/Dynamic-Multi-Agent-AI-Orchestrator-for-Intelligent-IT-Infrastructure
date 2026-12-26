"""Resource Optimization Engine.

Analyzes CPU, memory, disk, and network utilization across historical windows
to identify underutilized, overutilized, and bottlenecked resources, then
produces all seven recommendation types:

  scale_out, scale_in, maintain, redistribute_workload, recommend_upgrade,
  recommend_downsizing, investigate_bottleneck

Every recommendation carries an explanation and a confidence score.
Estimated savings are never presented as measured unless explicitly verified.
"""

from __future__ import annotations

from collections import defaultdict, deque
from datetime import datetime, timezone, timedelta
from typing import Any

from data.cmdb import cmdb
from optimization import (
    OptimizationDecision,
    OptimizationRecommendation,
    OptimizationResult,
    ResourceUsageProfile,
)
from utils.logging import get_logger

logger = get_logger("resource_optimizer")

_METRIC_TO_FIELD = {
    "cpu_utilization": "cpu_percent",
    "memory_utilization": "memory_percent",
    "disk_utilization": "disk_percent",
    "network_in_bytes": "network_in_bytes",
    "network_out_bytes": "network_out_bytes",
}

_PENDING_TEMPLATE = {
    "cpu_percent": None,
    "memory_percent": None,
    "disk_percent": None,
    "network_in_bytes": None,
    "network_out_bytes": None,
}


def _parse_timestamp(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, str) and value:
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    if isinstance(value, (int, float)):
        try:
            return datetime.fromtimestamp(float(value), tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            pass
    return datetime.now(timezone.utc)


class ResourceOptimizer:
    """Core resource optimization engine."""

    def __init__(
        self,
        cpu_high_threshold: float = 80.0,
        cpu_low_threshold: float = 30.0,
        memory_high_threshold: float = 80.0,
        memory_low_threshold: float = 30.0,
        disk_high_threshold: float = 85.0,
        disk_low_threshold: float = 25.0,
        network_high_threshold_bytes: float = 5_000_000.0,
        min_observation_window_minutes: int = 15,
        min_samples: int = 3,
        trend_significance: float = 0.5,  # percent per sample trend threshold
    ) -> None:
        self.cpu_high_threshold = cpu_high_threshold
        self.cpu_low_threshold = cpu_low_threshold
        self.memory_high_threshold = memory_high_threshold
        self.memory_low_threshold = memory_low_threshold
        self.disk_high_threshold = disk_high_threshold
        self.disk_low_threshold = disk_low_threshold
        self.network_high_threshold_bytes = network_high_threshold_bytes
        self.min_observation_window_minutes = min_observation_window_minutes
        self.min_samples = min_samples
        self.trend_significance = trend_significance

        # Rolling history per resource: resource_id -> deque of utilization snapshots
        self._history: dict[str, deque] = defaultdict(lambda: deque(maxlen=1000))
        # Latest known per-metric values used to build snapshots from individual
        # metric events (monitoring emits one metric per event).
        self._pending: dict[str, dict[str, Any]] = {}
        # Latest recommendation per resource (keeps recommendation IDs stable
        # while the decision is unchanged).
        self._current: dict[str, OptimizationRecommendation] = {}
        self._recommendation_history: list[OptimizationRecommendation] = []

    # ------------------------------------------------------------------ #
    # Data ingestion
    # ------------------------------------------------------------------ #
    def _metadata(
        self,
        resource_id: str,
        tags: dict[str, str] | None = None,
        criticality: str | None = None,
        provider: str | None = None,
        region: str | None = None,
        resource_type: str | None = None,
    ) -> dict[str, Any]:
        entry = cmdb.get(resource_id)
        entry_provider = None
        entry_type = None
        if entry is not None:
            entry_provider = entry.provider.value if entry.provider else None
            entry_type = entry.resource_type.value if entry.resource_type else None
        return {
            "tags": dict(tags) if tags is not None else (
                dict(entry.tags) if entry is not None else {}
            ),
            "criticality": criticality if criticality is not None else (
                entry.criticality if entry is not None else "tier-2"
            ),
            "provider": (
                provider.value if hasattr(provider, "value") else provider
            ) or entry_provider,
            "region": region or (entry.region if entry is not None else None),
            "resource_type": (
                resource_type.value if hasattr(resource_type, "value") else resource_type
            ) or entry_type or "unknown",
        }

    def _append_sample(
        self,
        resource_id: str,
        values: dict[str, float | None],
        timestamp: datetime,
        meta: dict[str, Any],
    ) -> None:
        sample = {
            "timestamp": timestamp,
            **{field: values.get(field) for field in _PENDING_TEMPLATE},
            "tags": dict(meta.get("tags", {})),
            "criticality": meta.get("criticality", "tier-2"),
            "provider": meta.get("provider"),
            "region": meta.get("region"),
            "resource_type": meta.get("resource_type", "unknown"),
        }
        self._history[resource_id].append(sample)

    def record_utilization(
        self,
        resource_id: str,
        cpu_percent: float,
        memory_percent: float,
        disk_percent: float,
        network_in_bytes: float,
        network_out_bytes: float,
        tags: dict[str, str] | None = None,
        criticality: str | None = None,
        provider: str | None = None,
        region: str | None = None,
        resource_type: str | None = None,
        timestamp: Any = None,
    ) -> None:
        ts = _parse_timestamp(timestamp)
        meta = self._metadata(
            resource_id, tags, criticality, provider, region, resource_type
        )
        self._append_sample(
            resource_id,
            {
                "cpu_percent": float(cpu_percent),
                "memory_percent": float(memory_percent),
                "disk_percent": float(disk_percent),
                "network_in_bytes": float(network_in_bytes),
                "network_out_bytes": float(network_out_bytes),
            },
            ts,
            meta,
        )

    def record_metric(
        self,
        metric: dict[str, Any],
        timestamp: Any = None,
    ) -> None:
        """Ingest a single metric event (one metric dimension per event).

        Missing dimensions are carried forward from the last known observation
        for the resource so a snapshot is appended on every recognized metric.
        """
        name = metric.get("name") or metric.get("metric_name")
        field = _METRIC_TO_FIELD.get(name or "")
        resource_id = metric.get("resource_id")
        if not field or not resource_id:
            return
        try:
            value = float(metric.get("value", 0.0))
        except (TypeError, ValueError):
            return

        pending = self._pending.setdefault(
            resource_id, {**_PENDING_TEMPLATE, "meta": {}}
        )
        pending[field] = value

        meta = self._metadata(
            resource_id,
            tags=metric.get("tags") or None,
            criticality=metric.get("criticality"),
            provider=metric.get("provider"),
            region=metric.get("region"),
            resource_type=metric.get("resource_type"),
        )
        # Preserve explicit metadata from the event where available.
        if metric.get("tags"):
            meta["tags"] = dict(metric["tags"])
        pending["meta"] = meta
        ts = _parse_timestamp(timestamp or metric.get("timestamp"))
        self._append_sample(
            resource_id,
            {k: pending.get(k) for k in _PENDING_TEMPLATE},
            ts,
            meta,
        )

    def record_from_metrics(self, metrics: list[dict[str, Any]]) -> None:
        """Bulk-record from metric dictionaries."""
        for m in metrics:
            if not m:
                continue
            if (m.get("name") or m.get("metric_name")) in _METRIC_TO_FIELD:
                self.record_metric(m)
                continue
            # Backwards compatible wide-format snapshot dictionary
            self.record_utilization(
                resource_id=m.get("resource_id", "unknown"),
                cpu_percent=float(m.get("cpu_utilization", 0.0)),
                memory_percent=float(m.get("memory_utilization", 0.0)),
                disk_percent=float(m.get("disk_utilization", 0.0)),
                network_in_bytes=float(m.get("network_in_bytes", 0.0)),
                network_out_bytes=float(m.get("network_out_bytes", 0.0)),
                tags=m.get("tags", {}),
                criticality=m.get("criticality"),
                timestamp=m.get("timestamp"),
            )

    # ------------------------------------------------------------------ #
    # Analysis
    # ------------------------------------------------------------------ #
    def _build_profile(
        self, resource_id: str, window_minutes: int | None = None
    ) -> ResourceUsageProfile | None:
        history = self._history.get(resource_id)
        if not history or len(history) < self.min_samples:
            return None

        window = window_minutes or self.min_observation_window_minutes
        cutoff = datetime.now(timezone.utc) - timedelta(minutes=window)
        recent = [s for s in history if s["timestamp"] >= cutoff]

        if len(recent) < self.min_samples:
            # Not enough samples inside the nominal window yet: use the latest
            # available samples and record the actual observation window.
            recent = list(history)[-self.min_samples :]

        def observed_values(field: str) -> list[float]:
            return [float(s[field]) for s in recent if s.get(field) is not None]

        cpus = observed_values("cpu_percent")
        mems = observed_values("memory_percent")
        disks = observed_values("disk_percent")
        net_ins = observed_values("network_in_bytes")
        net_outs = observed_values("network_out_bytes")

        observed: list[str] = []
        if cpus:
            observed.append("cpu")
        if mems:
            observed.append("memory")
        if disks:
            observed.append("disk")
        if net_ins:
            observed.append("network_in")
        if net_outs:
            observed.append("network_out")
        if not observed:
            return None

        def avg(values: list[float]) -> float:
            return sum(values) / len(values) if values else 0.0

        latest = recent[-1]
        return ResourceUsageProfile(
            resource_id=resource_id,
            observation_window_minutes=window,
            sample_count=len(recent),
            avg_cpu=avg(cpus),
            max_cpu=max(cpus) if cpus else 0.0,
            avg_memory=avg(mems),
            max_memory=max(mems) if mems else 0.0,
            avg_disk=avg(disks),
            max_disk=max(disks) if disks else 0.0,
            avg_network_in=avg(net_ins),
            avg_network_out=avg(net_outs),
            cpu_trend=self._slope(list(range(len(cpus))), cpus) if len(cpus) >= 2 else 0.0,
            memory_trend=self._slope(list(range(len(mems))), mems) if len(mems) >= 2 else 0.0,
            disk_trend=self._slope(list(range(len(disks))), disks) if len(disks) >= 2 else 0.0,
            tags=dict(latest.get("tags", {})),
            criticality=latest.get("criticality", "tier-2"),
            provider=latest.get("provider"),
            region=latest.get("region"),
            resource_type=latest.get("resource_type"),
            observed_dimensions=observed,
        )

    @staticmethod
    def _slope(x: list[float], y: list[float]) -> float:
        n = len(x)
        if n < 2:
            return 0.0
        mean_x = sum(x) / n
        mean_y = sum(y) / n
        num = sum((x[i] - mean_x) * (y[i] - mean_y) for i in range(n))
        den = sum((xi - mean_x) ** 2 for xi in x)
        if den == 0:
            return 0.0
        return num / den

    # ------------------------------------------------------------------ #
    # Decision logic
    # ------------------------------------------------------------------ #
    def _decide(
        self, profile: ResourceUsageProfile
    ) -> tuple[OptimizationDecision, str, str, float, float | None]:
        """Return (decision, reason, expected_benefit, confidence, estimated_savings)."""
        observed = set(profile.observed_dimensions)

        cpu = profile.avg_cpu
        memory = profile.avg_memory
        disk = profile.avg_disk
        net_in = profile.avg_network_in

        high_cpu = "cpu" in observed and cpu >= self.cpu_high_threshold
        high_memory = "memory" in observed and memory >= self.memory_high_threshold
        high_disk = "disk" in observed and disk >= self.disk_high_threshold
        high_network = (
            "network_in" in observed
            and net_in >= self.network_high_threshold_bytes
        )
        high_dims = sum([high_cpu, high_memory, high_disk, high_network])

        low_cpu = "cpu" in observed and cpu <= self.cpu_low_threshold
        low_memory = "memory" in observed and memory <= self.memory_low_threshold
        low_disk = "disk" in observed and disk <= self.disk_low_threshold
        low_dims = sum([low_cpu, low_memory, low_disk])

        pct_dims = [d for d in ("cpu", "memory", "disk") if d in observed]

        rising_cpu = (
            "cpu" in observed and profile.cpu_trend > self.trend_significance
        )
        rising_memory = (
            "memory" in observed and profile.memory_trend > self.trend_significance
        )
        rising_disk = (
            "disk" in observed and profile.disk_trend > self.trend_significance
        )
        any_rising = rising_cpu or rising_memory or rising_disk
        rising_dims = [
            name
            for name, flag in (
                ("CPU", rising_cpu),
                ("memory", rising_memory),
                ("disk", rising_disk),
            )
            if flag
        ]

        criticality = profile.criticality
        is_critical = criticality in ("tier-1", "tier-0")
        resource_type = (profile.resource_type or "unknown").lower()

        reason_parts: list[str] = []
        confidence = 0.6
        expected_benefit = ""
        estimated_savings: float | None = None

        # --- A. Over-utilized / bottlenecked --------------------------------
        if high_dims >= 2 or (high_dims == 1 and is_critical):
            if high_dims >= 2 and any_rising:
                decision = OptimizationDecision.UPGRADE
                reason_parts.append(
                    f"Multi-dimensional pressure (cpu={cpu:.0f}%, mem={memory:.0f}%, "
                    f"disk={disk:.0f}%) with upward trend in {', '.join(rising_dims)}"
                )
                confidence = 0.82
                expected_benefit = (
                    "Long-term capacity upgrade to absorb sustained growth"
                )
            elif high_cpu or high_memory:
                decision = OptimizationDecision.SCALE_OUT
                reasons = []
                if high_cpu:
                    reasons.append(
                        f"CPU at {cpu:.0f}% "
                        f"(trend {'rising' if rising_cpu else 'stable'})"
                    )
                if high_memory:
                    reasons.append(
                        f"memory at {memory:.0f}% "
                        f"(trend {'rising' if rising_memory else 'stable'})"
                    )
                reason_parts.extend(reasons)
                confidence = 0.88 if any_rising else 0.8
                expected_benefit = "Add capacity to relieve compute/memory pressure"
            elif high_network:
                decision = OptimizationDecision.REDISTRIBUTE
                reason_parts.append(
                    f"Network ingress at {net_in / 1e6:.1f} MB/s with "
                    f"{'critical' if is_critical else 'elevated'} resource pressure"
                )
                confidence = 0.78
                expected_benefit = "Redistribute traffic across instances"
            elif high_disk:
                decision = OptimizationDecision.UPGRADE
                reason_parts.append(
                    f"Disk at {disk:.0f}% on {criticality} resource "
                    f"(threshold {self.disk_high_threshold:.0f}%)"
                )
                confidence = 0.8
                expected_benefit = "Upgrade storage capacity before disk exhaustion"
            else:
                decision = OptimizationDecision.INVESTIGATE
                reason_parts.append(
                    "Multi-dimensional pressure detected without a dominant dimension"
                )
                confidence = 0.65
                expected_benefit = "Identify the root bottleneck"

        # --- B. Under-utilized ----------------------------------------------
        elif low_dims >= 2 and not any_rising and high_dims == 0:
            reason_parts.append(
                f"Low utilization (cpu={cpu:.0f}%, mem={memory:.0f}%, "
                f"disk={disk:.0f}%)"
            )
            if (
                resource_type in ("server", "database")
                and len(pct_dims) > 0
                and low_dims == len(pct_dims)
            ):
                decision = OptimizationDecision.DOWNSIZE
                reason_parts.append(
                    f"on non-elastic {resource_type}; sustained over-provisioning"
                )
                confidence = 0.8
                expected_benefit = "Downsize the physical/virtual allocation"
            else:
                decision = OptimizationDecision.SCALE_IN
                confidence = 0.8
                expected_benefit = "Reduce over-provisioned elastic capacity"
            max_pct = max(
                [v for v, ok in ((cpu, "cpu" in observed), (memory, "memory" in observed),
                                 (disk, "disk" in observed)) if ok] or [0.0]
            )
            estimated_savings = round(max(0.0, (100.0 - max_pct)) / 100.0 * 30.0, 1)

        # --- C. Single-dimension pressure on non-critical resource ----------
        elif high_dims == 1 and not is_critical:
            if high_cpu:
                decision = OptimizationDecision.INVESTIGATE
                reason_parts.append(
                    f"Single-dimension CPU pressure at {cpu:.0f}% on {criticality} resource"
                )
                confidence = 0.62
                expected_benefit = "Confirm whether the CPU spike is transient"
            elif high_memory:
                decision = OptimizationDecision.INVESTIGATE
                reason_parts.append(
                    f"Single-dimension memory pressure at {memory:.0f}% on {criticality} resource"
                )
                confidence = 0.62
                expected_benefit = "Confirm memory leak vs legitimate usage"
            elif high_disk:
                decision = OptimizationDecision.INVESTIGATE
                reason_parts.append(
                    f"Single-dimension disk pressure at {disk:.0f}% on {criticality} resource"
                )
                confidence = 0.65
                expected_benefit = "Identify disk growth source"
            else:
                decision = OptimizationDecision.REDISTRIBUTE
                reason_parts.append(
                    f"Network ingress at {net_in / 1e6:.1f} MB/s on {criticality} resource"
                )
                confidence = 0.6
                expected_benefit = "Balance network load across instances"

        # --- D. Trending upward but not yet critical ------------------------
        elif any_rising and high_dims == 0:
            decision = OptimizationDecision.INVESTIGATE
            reason_parts.append(
                f"Upward trend in {', '.join(rising_dims)} without threshold breach "
                f"(cpu={cpu:.0f}%, mem={memory:.0f}%, disk={disk:.0f}%)"
            )
            confidence = 0.62
            expected_benefit = "Investigate early to prevent future exhaustion"

        # --- E. Healthy -----------------------------------------------------
        else:
            decision = OptimizationDecision.MAINTAIN
            reason_parts.append(
                f"All observed resources within healthy bounds "
                f"(cpu={cpu:.0f}%, mem={memory:.0f}%, disk={disk:.0f}%)"
            )
            confidence = 0.9
            expected_benefit = "No action required; current allocation is adequate"

        return decision, "; ".join(reason_parts), expected_benefit, min(confidence, 0.95), estimated_savings

    def analyze_resource(self, resource_id: str) -> OptimizationRecommendation | None:
        profile = self._build_profile(resource_id)
        if profile is None:
            return None

        decision, reason, expected_benefit, confidence, estimated_savings = self._decide(profile)

        existing = self._current.get(resource_id)
        # Keep a stable recommendation ID while the decision is unchanged so
        # dashboards/events can update in place instead of duplicating.
        rec_kwargs: dict[str, Any] = {}
        if existing is not None and existing.decision == decision:
            rec_kwargs["id"] = existing.id
        recommendation = OptimizationRecommendation(
            resource_id=resource_id,
            decision=decision,
            reason=reason,
            expected_benefit=expected_benefit,
            confidence=round(confidence, 2),
            current_cpu=round(profile.avg_cpu, 1),
            current_memory=round(profile.avg_memory, 1),
            current_disk=round(profile.avg_disk, 1),
            estimated_savings_percent=estimated_savings,
            savings_measured=False,
            tags=dict(profile.tags),
            **rec_kwargs,
        )
        self._current[resource_id] = recommendation
        self._recommendation_history.append(recommendation)
        if len(self._recommendation_history) > 5000:
            self._recommendation_history = self._recommendation_history[-5000:]
        return recommendation

    # ------------------------------------------------------------------ #
    # Batch optimization
    # ------------------------------------------------------------------ #
    def optimize_all(self) -> OptimizationResult:
        result = OptimizationResult()
        for resource_id in list(self._history.keys()):
            rec = self.analyze_resource(resource_id)
            if rec:
                result.recommendations.append(rec)
                result.resources_evaluated += 1
        # Only sum actually measured savings (never unverified estimates).
        result.total_estimated_savings_percent = round(
            sum(
                (r.estimated_savings_percent or 0.0)
                for r in result.recommendations
                if r.savings_measured
            ),
            1,
        )
        return result

    def get_recommendations(
        self, resource_id: str | None = None
    ) -> list[OptimizationRecommendation]:
        if resource_id:
            rec = self._current.get(resource_id)
            return [rec] if rec is not None else []
        return list(self._current.values())

    def mark_savings_measured(
        self, recommendation_id: str, savings_percent: float
    ) -> None:
        """Mark savings as actually measured (post-optimization verification)."""
        for rec in list(self._current.values()) + self._recommendation_history:
            if rec.id == recommendation_id:
                rec.estimated_savings_percent = savings_percent
                rec.savings_measured = True
                logger.info(
                    "Optimization %s savings measured: %.1f%%",
                    recommendation_id,
                    savings_percent,
                )
                break

    def summary(self) -> dict[str, Any]:
        counts: dict[str, int] = defaultdict(int)
        for rec in self._current.values():
            counts[rec.decision.value] += 1
        estimated_unverified = round(
            sum(
                (r.estimated_savings_percent or 0.0)
                for r in self._current.values()
                if not r.savings_measured
            ),
            1,
        )
        measured = round(
            sum(
                (r.estimated_savings_percent or 0.0)
                for r in self._current.values()
                if r.savings_measured
            ),
            1,
        )
        return {
            "total_recommendations": len(self._current),
            "tracked_resources": len(self._history),
            "by_decision": dict(counts),
            "estimated_unverified_savings_percent": estimated_unverified,
            "measured_savings_percent": measured if any(
                r.savings_measured for r in self._current.values()
            ) else None,
        }
