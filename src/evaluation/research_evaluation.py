"""Research-Grade Performance Evaluation for the IT Operations Orchestrator.

Controlled experiment comparing two arms on an identical, ground-truth-labelled
scenario stream:

1. Reactive baseline: static threshold alerting + manual remediation
   (fixed simulated manual-repair delay, no prediction, no automation).
2. Orchestrator: PredictiveAgent + RemediationAgent + ReportingAgent processing
   the same observations through the A2A event bus.

Measurement rules:
- Ground-truth labels live only in this harness (never in event payloads), so
  there is no label leakage into the agents.
- TP/FP/TN/FN are derived per observation; precision/recall/F1 are decimals in
  [0, 1] (percent copies are explicitly suffixed ``_percent``).
- MTTR and SLA adherence are computed from real incident created/resolved
  timestamps (UTC). When there are no resolved incidents the value is ``None``
  (reported as N/A), never a placeholder.
- Resource-optimization savings are flagged unmeasured until a post-
  optimization measurement is taken in the simulated capacity ledger.
- Every trial is repeated (default 3) and aggregates include mean, standard
  deviation and a 95% confidence interval across trials.

This is a simulation-based evaluation; values are not production telemetry.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import statistics
import sys
import tempfile
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# Allow direct execution: python src/evaluation/research_evaluation.py
_SRC_DIR = Path(__file__).resolve().parents[1]
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from agents.predictive_agent import METRIC_TO_FAILURE, PredictiveAgent
from agents.remediation_agent import RemediationAgent
from agents.reporting_agent import ReportingAgent
from data.cmdb import CmdbEntry, cmdb
from data.telemetry_store import TelemetryStore
from events.event_bus import (
    Event,
    EVENT_ANOMALY_DETECTED,
    EVENT_FAILURE_PREDICTED,
    bus,
)
from incidents.manager import IncidentLifecycleState, IncidentManager
from models import CloudProvider, RemediationAction, ResourceType
from optimization import OptimizationDecision
from optimization.engine import ResourceOptimizer
from policies.decision_policy import DecisionPolicy
from utils.timestamps import parse_utc, utc_now

Z_95 = 1.96
DEFAULT_SLA_TARGET_SECONDS = 3.0


@dataclass(frozen=True)
class Observation:
    """One labelled scenario observation.

    The ``is_fault`` label is retained only by the evaluation harness.
    """

    index: int
    resource_id: str
    resource_type: str
    metric_name: str
    value: float
    expected_value: float
    severity: str
    failure_type: str
    is_fault: bool
    note: str
    offset_seconds: float

    def to_event_payload(self) -> dict[str, Any]:
        """Observable payload sent to agents (does NOT include the label)."""
        return {
            "id": f"eval-obs-{self.index}",
            "resource_id": self.resource_id,
            "resource_type": self.resource_type,
            "metric_name": self.metric_name,
            "value": self.value,
            "expected_value": self.expected_value,
            "severity": self.severity,
            "description": f"{self.metric_name} observation on {self.resource_id}",
            "tags": {"source": "scenario_stream"},
        }


@dataclass
class EvaluationConfig:
    trials: int = 3
    base_seed: int = 2026
    sla_target_seconds: float = DEFAULT_SLA_TARGET_SECONDS
    manual_repair_delay_seconds: float = 6.0
    execution_delay_range: tuple[float, float] = (0.5, 2.0)
    verification_delay_seconds: float = 0.1
    rollback_delay_seconds: float = 0.1
    observation_settle_seconds: float = 0.25
    observation_gap_seconds: float = 0.02
    remediation_timeout_seconds: float = 8.0
    prediction_threshold: float = 0.75
    output_path: str = "research_evaluation_report.json"


@dataclass
class _NominalObservation:
    metric_name: str
    value: float
    expected_value: float
    severity: str
    is_fault: bool
    note: str


# Controlled scenario vocabulary: clear faults, elevated faults below static
# thresholds, normal samples and benign transient spikes (no failure).
_NOMINAL_SCENARIO = [
    _NominalObservation("cpu_utilization", 95.0, 45.0, "high", True, "clear cpu exhaustion"),
    _NominalObservation("memory_utilization", 95.0, 60.0, "high", True, "clear memory exhaustion"),
    _NominalObservation("p99_latency_ms", 1200.0, 350.0, "high", True, "clear latency degradation"),
    _NominalObservation("error_rate", 0.06, 0.01, "high", True, "clear error-rate degradation"),
    _NominalObservation("cpu_utilization", 87.0, 45.0, "high", True, "elevated cpu below static threshold"),
    _NominalObservation("memory_utilization", 86.0, 60.0, "high", True, "elevated memory below static threshold"),
    _NominalObservation("disk_utilization", 96.0, 55.0, "high", True, "disk exhaustion requiring high-impact action"),
    _NominalObservation("cpu_utilization", 55.0, 45.0, "low", False, "normal variation"),
    _NominalObservation("memory_utilization", 62.0, 60.0, "low", False, "normal variation"),
    _NominalObservation("cpu_utilization", 93.0, 45.0, "low", False, "benign transient spike (low severity)"),
    _NominalObservation("memory_utilization", 91.5, 60.0, "low", False, "benign transient spike (low severity)"),
    _NominalObservation("cpu_utilization", 76.0, 45.0, "medium", False, "moderate brush without failure"),
    _NominalObservation("error_rate", 0.03, 0.01, "medium", False, "moderate error rate without failure"),
]

# Static thresholds used by the reactive baseline detector.
BASELINE_THRESHOLDS = {
    "cpu_utilization": 90.0,
    "memory_utilization": 90.0,
    "disk_utilization": 95.0,
    "network_in_bytes": 5_000_000.0,
    "p99_latency_ms": 1000.0,
    "latency_ms": 500.0,
    "error_rate": 0.05,
}


def build_scenario(seed: int) -> list[Observation]:
    """Build the labelled observation scenario for a trial seed."""
    import random

    rng = random.Random(seed)
    observations: list[Observation] = []
    for index, nominal in enumerate(_NOMINAL_SCENARIO):
        jitter = rng.uniform(0.995, 1.005)
        value = round(nominal.value * jitter, 5)
        resource_id = f"eval-r-{seed}-{index}"
        observations.append(
            Observation(
                index=index,
                resource_id=resource_id,
                resource_type=ResourceType.CLOUD_INSTANCE.value,
                metric_name=nominal.metric_name,
                value=value,
                expected_value=nominal.expected_value,
                severity=nominal.severity,
                failure_type=METRIC_TO_FAILURE.get(nominal.metric_name, "resource_failure"),
                is_fault=nominal.is_fault,
                note=nominal.note,
                offset_seconds=round(index * 0.25, 2),
            )
        )
    return observations


def baseline_alert(observation: Observation) -> bool:
    """Reactive static-threshold alert rule (no ML, no trend analysis)."""
    threshold = BASELINE_THRESHOLDS.get(observation.metric_name)
    if threshold is None:
        return False
    return observation.value >= threshold


def _classify(observations: list[Observation], predicted: list[bool]) -> dict[str, Any]:
    if len(observations) != len(predicted):
        raise ValueError("observation/prediction length mismatch")
    tp = fp = tn = fn = 0
    for obs, pred in zip(observations, predicted):
        if obs.is_fault and pred:
            tp += 1
        elif not obs.is_fault and pred:
            fp += 1
        elif not obs.is_fault and not pred:
            tn += 1
        else:
            fn += 1
    precision = tp / (tp + fp) if (tp + fp) else 0.0
    recall = tp / (tp + fn) if (tp + fn) else 0.0
    f1 = 2 * precision * recall / (precision + recall) if (precision + recall) else 0.0
    total = tp + fp + tn + fn
    accuracy = (tp + tn) / total if total else 0.0
    return {
        "confusion_matrix": {"tn": tn, "fp": fp, "fn": fn, "tp": tp},
        "tp": tp,
        "fp": fp,
        "tn": tn,
        "fn": fn,
        "precision": round(precision, 6),
        "recall": round(recall, 6),
        "f1_score": round(f1, 6),
        "accuracy": round(accuracy, 6),
        "precision_percent": round(precision * 100.0, 2),
        "recall_percent": round(recall * 100.0, 2),
        "f1_score_percent": round(f1 * 100.0, 2),
        "accuracy_percent": round(accuracy * 100.0, 2),
        "sample_count": total,
    }


def _sla_from_records(records: list[dict[str, Any]], target_seconds: float) -> dict[str, Any]:
    durations: list[float] = []
    for record in records:
        created = parse_utc(record.get("created_at"))
        resolved = parse_utc(record.get("resolved_at"))
        if created and resolved and resolved >= created:
            durations.append((resolved - created).total_seconds())
    if not durations:
        return {
            "mttr_seconds": None,
            "sla_adherence_percent": None,
            "resolved_sample_size": 0,
            "within_sla": 0,
            "sla_target_seconds": target_seconds,
            "durations_seconds": [],
        }
    within = sum(1 for d in durations if d <= target_seconds)
    return {
        "mttr_seconds": round(statistics.mean(durations), 4),
        "sla_adherence_percent": round(within / len(durations) * 100.0, 2),
        "resolved_sample_size": len(durations),
        "within_sla": within,
        "sla_target_seconds": target_seconds,
        "durations_seconds": [round(d, 4) for d in durations],
    }


def _summarize(values: list[float | None]) -> dict[str, Any]:
    clean = [float(v) for v in values if v is not None]
    n = len(clean)
    if n == 0:
        return {
            "n": 0,
            "mean": None,
            "std": None,
            "ci95_low": None,
            "ci95_high": None,
            "min": None,
            "max": None,
            "values": [],
        }
    mean = statistics.mean(clean)
    std = statistics.stdev(clean) if n > 1 else 0.0
    half = Z_95 * std / math.sqrt(n) if n > 1 else None
    return {
        "n": n,
        "mean": round(mean, 6),
        "std": round(std, 6),
        "ci95_low": round(mean - half, 6) if half is not None else None,
        "ci95_high": round(mean + half, 6) if half is not None else None,
        "min": round(min(clean), 6),
        "max": round(max(clean), 6),
        "values": [round(v, 6) for v in clean],
    }


class ResearchEvaluator:
    """Runs paired baseline/orchestrator trials in a controlled simulation."""

    def __init__(self, config: EvaluationConfig | None = None) -> None:
        self.config = config or EvaluationConfig()
        self.results: list[dict[str, Any]] = []

    # ------------------------------------------------------------------ #
    # Global simulation state
    # ------------------------------------------------------------------ #
    async def _reset_global_state(self) -> None:
        try:
            await bus.stop()
        except Exception:  # noqa: BLE001
            pass
        bus._history.clear()
        for subs in bus._subscribers.values():
            subs.clear()
        bus._pattern_subscribers.clear()
        bus._tasks.clear()
        cmdb._resources.clear()

    def _register_observation_resources(self, observations: list[Observation]) -> None:
        for obs in observations:
            cmdb.register(CmdbEntry(
                resource_id=obs.resource_id,
                resource_type=ResourceType(obs.resource_type),
                provider=CloudProvider.AWS,
                region="us-east-1",
                owner="evaluation",
                criticality="tier-1",
                tags={"provider": "aws", "region": "us-east-1", "scenario": "evaluation"},
            ))

    # ------------------------------------------------------------------ #
    # Baseline arm
    # ------------------------------------------------------------------ #
    async def _manual_resolve(self, record: dict[str, Any], delay: float) -> None:
        await asyncio.sleep(delay)
        record["resolved_at"] = utc_now().isoformat()
        record["lifecycle_state"] = "resolved"

    async def run_baseline_trial(self, observations: list[Observation], seed: int, trial: int) -> dict[str, Any]:
        await self._reset_global_state()
        cfg = self.config
        wall_start = time.monotonic()

        predicted: list[bool] = []
        incidents: list[dict[str, Any]] = []
        manual_tasks: list[asyncio.Task] = []
        detection_latencies: list[float] = []

        for obs in observations:
            alert = baseline_alert(obs)
            predicted.append(alert)
            if alert:
                created = utc_now().isoformat()
                record = {
                    "id": f"baseline-inc-{seed}-{obs.index}",
                    "resource_id": obs.resource_id,
                    "resource_type": obs.resource_type,
                    "title": f"Static threshold alert on {obs.resource_id}",
                    "severity": "P2" if obs.severity in ("high", "critical") else "P3",
                    "failure_category": obs.failure_type,
                    "lifecycle_state": "open",
                    "created_at": created,
                    "resolved_at": None,
                    "detection_source": "static_threshold",
                    "ground_truth_fault": obs.is_fault,
                }
                incidents.append(record)
                detection_latencies.append(0.0)  # synchronous threshold evaluation
                manual_tasks.append(
                    asyncio.create_task(self._manual_resolve(record, cfg.manual_repair_delay_seconds))
                )
            if cfg.observation_gap_seconds:
                await asyncio.sleep(cfg.observation_gap_seconds)

        if manual_tasks:
            await asyncio.gather(*manual_tasks)

        classification = _classify(observations, predicted)
        sla = _sla_from_records(incidents, cfg.sla_target_seconds)
        resolved = sum(1 for i in incidents if i.get("lifecycle_state") == "resolved")
        total = len(incidents)
        wall_duration = round(time.monotonic() - wall_start, 3)

        result = {
            "arm": "baseline",
            "trial": trial,
            "seed": seed,
            "wall_duration_seconds": wall_duration,
            "classification": classification,
            "detection_latency_seconds": (
                round(statistics.mean(detection_latencies), 6) if detection_latencies else None
            ),
            "detections": len(detection_latencies),
            "incidents": {
                "total": total,
                "resolved": resolved,
                "failed": total - resolved,
                "blocked": 0,
                "escalated": 0,
                "manual_tasks_resolved": resolved,
            },
            "mttr_seconds": sla["mttr_seconds"],
            "sla_adherence_percent": sla["sla_adherence_percent"],
            "sla_target_seconds": cfg.sla_target_seconds,
            "resolved_sample_size": sla["resolved_sample_size"],
            "incident_durations_seconds": sla["durations_seconds"],
            "remediation_success_rate": (resolved / total if total else None),
            "remediation_blocked": 0,
            "optimization": None,
            "notes": (
                "Reactive baseline: static thresholds + manual repair after a "
                f"simulated {cfg.manual_repair_delay_seconds}s delay; no predictor, "
                "no auto-remediation, no optimization engine."
            ),
        }
        return result

    # ------------------------------------------------------------------ #
    # Orchestrator arm
    # ------------------------------------------------------------------ #
    async def run_orchestrator_trial(self, observations: list[Observation], seed: int, trial: int) -> dict[str, Any]:
        await self._reset_global_state()
        cfg = self.config
        wall_start = time.monotonic()
        self._register_observation_resources(observations)

        telemetry = TelemetryStore()
        manager = IncidentManager()
        policy = DecisionPolicy(exploration_rate=0.0)

        with tempfile.TemporaryDirectory(prefix="itops-eval-") as tmpdir:
            model_path = str(Path(tmpdir) / f"predictive-{seed}.joblib")
            predictor = PredictiveAgent(
                agent_id=f"eval-pred-{trial}",
                interval_seconds=2.0,
                failure_threshold=cfg.prediction_threshold,
                model_path=model_path,
                prediction_cooldown_seconds=0.0,
            )
            remediation = RemediationAgent(
                agent_id=f"eval-rem-{trial}",
                interval_seconds=2.0,
                policy=policy,
                auto_remediate=True,
                incident_manager=manager,
                telemetry=telemetry,
                execution_delay_range=cfg.execution_delay_range,
                verification_delay_seconds=cfg.verification_delay_seconds,
                rollback_delay_seconds=cfg.rollback_delay_seconds,
            )
            reporting = ReportingAgent(
                agent_id=f"eval-rep-{trial}",
                interval_seconds=2.0,
                sla_target_seconds=cfg.sla_target_seconds,
                telemetry=telemetry,
                incident_manager=manager,
            )

            await predictor.start()
            await remediation.start()
            await reporting.start()

            predicted: list[bool] = []
            detection_latencies: list[float] = []
            last_publish = time.monotonic()
            try:
                for obs in observations:
                    before = len(bus.get_history(event_type=EVENT_FAILURE_PREDICTED, limit=100_000))
                    publish_monotonic = time.monotonic()
                    await bus.publish(Event(
                        type=EVENT_ANOMALY_DETECTED,
                        source="scenario_driver",
                        payload=obs.to_event_payload(),
                    ))
                    last_publish = time.monotonic()

                    hit = False
                    deadline = publish_monotonic + cfg.observation_settle_seconds
                    while True:
                        await asyncio.sleep(0.01)
                        events = bus.get_history(event_type=EVENT_FAILURE_PREDICTED, limit=100_000)
                        new_events = events[before:]
                        if any(e.payload.get("resource_id") == obs.resource_id for e in new_events):
                            hit = True
                            detection_latencies.append(time.monotonic() - publish_monotonic)
                            break
                        if time.monotonic() >= deadline:
                            break
                    predicted.append(hit)
                    if cfg.observation_gap_seconds:
                        await asyncio.sleep(cfg.observation_gap_seconds)

                # Allow the last prediction's remediation handler to start.
                await asyncio.sleep(0.2)
                terminal = {
                    IncidentLifecycleState.RESOLVED,
                    IncidentLifecycleState.FAILED,
                    IncidentLifecycleState.ESCALATED,
                }
                settle_deadline = time.monotonic() + cfg.remediation_timeout_seconds
                while time.monotonic() < settle_deadline:
                    active = remediation.health().get("active_remediations", 0)
                    incidents = manager.list_incidents()
                    all_terminal = all(i.lifecycle_state in terminal for i in incidents)
                    if active == 0 and all_terminal and (time.monotonic() - last_publish) > 0.2:
                        break
                    await asyncio.sleep(0.05)
                # Let reporting process the final lifecycle events.
                await asyncio.sleep(0.2)

                dash = reporting.dashboard(include_lists=False)
                policy_summary = policy.summary()
                remed_health = remediation.health()
            finally:
                await predictor.stop()
                await remediation.stop()
                await reporting.stop()

        classification = _classify(observations, predicted)
        sla = dash.get("sla", {})
        inc = dash.get("incidents", {})
        remed = dash.get("remediation", {})

        success_rate_percent = remed.get("success_rate_percent")
        remediation_success_rate = (
            round(float(success_rate_percent) / 100.0, 6)
            if success_rate_percent is not None else None
        )
        optimization = self.run_optimization_experiment(seed)
        wall_duration = round(time.monotonic() - wall_start, 3)

        result = {
            "arm": "orchestrator",
            "trial": trial,
            "seed": seed,
            "wall_duration_seconds": wall_duration,
            "classification": classification,
            "detection_latency_seconds": (
                round(statistics.mean(detection_latencies), 6)
                if detection_latencies else None
            ),
            "detections": len(detection_latencies),
            "incidents": {
                "total": inc.get("total", 0),
                "resolved": inc.get("resolved", 0),
                "failed": inc.get("failed", 0),
                "blocked": inc.get("blocked", 0),
                "escalated": inc.get("escalated", 0),
            },
            "mttr_seconds": sla.get("mean_time_to_resolve_seconds"),
            "sla_adherence_percent": sla.get("sla_adherence_percent"),
            "sla_target_seconds": cfg.sla_target_seconds,
            "resolved_sample_size": sla.get("resolved_sample_size", 0),
            "incident_durations_seconds": [],
            "remediation_success_rate": remediation_success_rate,
            "remediation": {
                "total": remed.get("total", 0),
                "executed": remed.get("executed", 0),
                "successes": remed.get("successes", 0),
                "failures": remed.get("failures", 0),
                "blocked": remed.get("blocked", 0),
                "verified": remed.get("verified", 0),
                "rollbacks": remed.get("rollbacks", 0),
                "success_rate_percent": success_rate_percent,
            },
            "policy": {
                "verified_outcomes": policy_summary.get("verified_outcomes", 0),
                "total_outcomes": policy_summary.get("total_outcomes", 0),
                "verified_success_rate": policy_summary.get("verified_success_rate", 0.0),
            },
            "remediation_health": {
                "execution_attempts": remed_health.get("execution_attempts", 0),
                "execution_successes": remed_health.get("execution_successes", 0),
                "verifications_performed": remed_health.get("verifications_performed", 0),
                "verification_passed": remed_health.get("verification_passed", 0),
                "blocked": remed_health.get("blocked", 0),
                "rollbacks": remed_health.get("rollbacks", 0),
                "escalations": remed_health.get("escalations", 0),
            },
            "optimization": optimization,
            "notes": (
                "Orchestrator arm: identical observation stream via the A2A bus; "
                "fresh non-persisted model per trial; predictions trigger the "
                "remediation agent only for critical resources."
            ),
        }
        await self._reset_global_state()
        return result

    # ------------------------------------------------------------------ #
    # Optimization before/after experiment (simulated capacity ledger)
    # ------------------------------------------------------------------ #
    def run_optimization_experiment(self, seed: int) -> dict[str, Any]:
        """Measure optimization recommendations before/after applying them.

        A local capacity ledger models provisioned capacity (100 units per
        resource). SCALE_IN/DOWNSIZE recommendations are applied by reducing
        capacity, utilization is re-measured under the reduced capacity, and
        savings are marked measured only when the post-optimization state is
        verified against thresholds.
        """
        import random

        rng = random.Random(seed)
        optimizer = ResourceOptimizer(
            cpu_high_threshold=80.0,
            cpu_low_threshold=30.0,
            memory_high_threshold=80.0,
            memory_low_threshold=30.0,
            disk_high_threshold=85.0,
            disk_low_threshold=25.0,
            min_samples=5,
            min_observation_window_minutes=15,
        )
        workloads: dict[str, dict[str, float]] = {}
        capacities: dict[str, float] = {}
        before_measurements: dict[str, dict[str, float]] = {}

        # Four under-utilized cloud instances and two over-utilized instances.
        for i in range(4):
            rid = f"opt-under-{seed}-{i}"
            workloads[rid] = {
                "cpu_percent": round(rng.uniform(16.0, 21.0), 2),
                "memory_percent": round(rng.uniform(20.0, 25.0), 2),
                "disk_percent": round(rng.uniform(18.0, 24.0), 2),
                "network_in_bytes": round(rng.uniform(150_000.0, 300_000.0), 2),
                "network_out_bytes": round(rng.uniform(120_000.0, 250_000.0), 2),
            }
            capacities[rid] = 100.0
        for i in range(2):
            rid = f"opt-over-{seed}-{i}"
            workloads[rid] = {
                "cpu_percent": round(rng.uniform(88.0, 94.0), 2),
                "memory_percent": round(rng.uniform(84.0, 90.0), 2),
                "disk_percent": round(rng.uniform(50.0, 60.0), 2),
                "network_in_bytes": round(rng.uniform(3_500_000.0, 4_500_000.0), 2),
                "network_out_bytes": round(rng.uniform(3_000_000.0, 4_000_000.0), 2),
            }
            capacities[rid] = 100.0

        for _ in range(5):
            for rid, values in workloads.items():
                optimizer.record_utilization(
                    resource_id=rid,
                    cpu_percent=values["cpu_percent"],
                    memory_percent=values["memory_percent"],
                    disk_percent=values["disk_percent"],
                    network_in_bytes=values["network_in_bytes"],
                    network_out_bytes=values["network_out_bytes"],
                    criticality="tier-2",
                    resource_type=ResourceType.CLOUD_INSTANCE.value,
                    timestamp=utc_now(),
                )
                before_measurements[rid] = dict(values)

        result = optimizer.optimize_all()
        applied: list[dict[str, Any]] = []
        recs_report: list[dict[str, Any]] = []

        for rec in result.recommendations:
            rec_dict = {
                "id": rec.id,
                "resource_id": rec.resource_id,
                "decision": rec.decision.value,
                "reason": rec.reason,
                "confidence": rec.confidence,
                "estimated_savings_percent": rec.estimated_savings_percent,
                "savings_measured": rec.savings_measured,
                "current_cpu": rec.current_cpu,
                "current_memory": rec.current_memory,
                "current_disk": rec.current_disk,
            }
            if (
                rec.decision in (OptimizationDecision.SCALE_IN, OptimizationDecision.DOWNSIZE)
                and rec.estimated_savings_percent is not None
                and rec.resource_id in capacities
            ):
                before = before_measurements[rec.resource_id]
                cap_before = capacities[rec.resource_id]
                # Apply a conservative capacity reduction (capped at 25%).
                planned_reduction = min(25.0, max(0.0, float(rec.estimated_savings_percent)))
                cap_after = round(cap_before * (1.0 - planned_reduction / 100.0), 2)
                capacities[rec.resource_id] = cap_after
                scale = cap_before / cap_after  # same workload on smaller capacity
                after = {
                    "cpu_percent": before["cpu_percent"] * scale,
                    "memory_percent": before["memory_percent"] * scale,
                    "disk_percent": before["disk_percent"] * scale,
                    "network_in_bytes": before["network_in_bytes"] * scale,
                    "network_out_bytes": before["network_out_bytes"] * scale,
                }
                # Post-optimization measurements recorded over 5 samples.
                for _ in range(5):
                    optimizer.record_utilization(
                        resource_id=rec.resource_id,
                        cpu_percent=after["cpu_percent"],
                        memory_percent=after["memory_percent"],
                        disk_percent=after["disk_percent"],
                        network_in_bytes=after["network_in_bytes"],
                        network_out_bytes=after["network_out_bytes"],
                        criticality="tier-2",
                        resource_type=ResourceType.CLOUD_INSTANCE.value,
                        timestamp=utc_now(),
                    )
                verified = after["cpu_percent"] <= 80.0 and after["memory_percent"] <= 80.0
                if verified:
                    measured_savings = round(
                        (cap_before - cap_after) / cap_before * 100.0, 2
                    )
                    optimizer.mark_savings_measured(rec.id, measured_savings)
                    rec_dict["savings_measured"] = True
                    rec_dict["estimated_savings_percent"] = measured_savings
                    applied.append({
                        "resource_id": rec.resource_id,
                        "recommendation_id": rec.id,
                        "decision": rec.decision.value,
                        "capacity_before_units": cap_before,
                        "capacity_after_units": cap_after,
                        "before": before,
                        "after": {k: round(v, 2) for k, v in after.items()},
                        "post_measurement_verified": True,
                        "measured_savings_percent": measured_savings,
                    })
            recs_report.append(rec_dict)

        measured_values = [a["measured_savings_percent"] for a in applied]
        summary = optimizer.summary()
        return {
            "experiment": "simulated_capacity_ledger",
            "recommendations_total": len(result.recommendations),
            "by_decision": summary.get("by_decision", {}),
            "applied_count": len(applied),
            "applied": applied,
            "recommendations": recs_report,
            "mean_measured_savings_percent": (
                round(statistics.mean(measured_values), 2) if measured_values else None
            ),
            "estimated_unverified_savings_percent": summary.get(
                "estimated_unverified_savings_percent"
            ),
            "measured_savings_percent_sum": summary.get("measured_savings_percent"),
            "note": (
                "Savings are marked measured only after post-optimization utilization "
                "was re-measured under the reduced capacity in the simulated ledger; "
                "actual cloud billing impact is not available (N/A)."
            ),
        }

    # ------------------------------------------------------------------ #
    # Aggregation / report
    # ------------------------------------------------------------------ #
    @staticmethod
    def _arm_aggregate(trials: list[dict[str, Any]]) -> dict[str, Any]:
        metric_values: dict[str, list[float | None]] = {
            "precision": [],
            "recall": [],
            "f1_score": [],
            "accuracy": [],
            "mttr_seconds": [],
            "sla_adherence_percent": [],
            "remediation_success_rate": [],
            "detection_latency_seconds": [],
            "optimization_mean_measured_savings_percent": [],
        }
        confusion = {"tn": 0, "fp": 0, "fn": 0, "tp": 0}
        incidents_total = resolved_total = failed_total = 0
        blocked_total = escalated_total = 0

        for trial in trials:
            cls = trial["classification"]
            metric_values["precision"].append(cls["precision"])
            metric_values["recall"].append(cls["recall"])
            metric_values["f1_score"].append(cls["f1_score"])
            metric_values["accuracy"].append(cls["accuracy"])
            metric_values["mttr_seconds"].append(trial.get("mttr_seconds"))
            metric_values["sla_adherence_percent"].append(trial.get("sla_adherence_percent"))
            metric_values["remediation_success_rate"].append(trial.get("remediation_success_rate"))
            metric_values["detection_latency_seconds"].append(trial.get("detection_latency_seconds"))
            opt = trial.get("optimization")
            metric_values["optimization_mean_measured_savings_percent"].append(
                opt.get("mean_measured_savings_percent") if isinstance(opt, dict) else None
            )
            for key in confusion:
                confusion[key] += int(cls["confusion_matrix"][key])
            inc = trial.get("incidents", {})
            incidents_total += int(inc.get("total", 0))
            resolved_total += int(inc.get("resolved", 0))
            failed_total += int(inc.get("failed", 0))
            blocked_total += int(inc.get("blocked", 0))
            escalated_total += int(inc.get("escalated", 0))

        tp, fp, tn, fn = confusion["tp"], confusion["fp"], confusion["tn"], confusion["fn"]
        pooled_precision = tp / (tp + fp) if (tp + fp) else 0.0
        pooled_recall = tp / (tp + fn) if (tp + fn) else 0.0
        pooled_f1 = (
            2 * pooled_precision * pooled_recall / (pooled_precision + pooled_recall)
            if (pooled_precision + pooled_recall) else 0.0
        )
        total_obs = tp + fp + tn + fn
        pooled_accuracy = (tp + tn) / total_obs if total_obs else 0.0

        return {
            "trials": len(trials),
            "trials_detail": trials,
            "metrics": {name: _summarize(values) for name, values in metric_values.items()},
            "confusion_matrix": confusion,
            "pooled_classification": {
                "precision": round(pooled_precision, 6),
                "recall": round(pooled_recall, 6),
                "f1_score": round(pooled_f1, 6),
                "accuracy": round(pooled_accuracy, 6),
                "precision_percent": round(pooled_precision * 100.0, 2),
                "recall_percent": round(pooled_recall * 100.0, 2),
                "f1_score_percent": round(pooled_f1 * 100.0, 2),
                "accuracy_percent": round(pooled_accuracy * 100.0, 2),
            },
            "sample_counts": {
                "observations_total": total_obs,
                "faults_total": tp + fn,
                "non_faults_total": tn + fp,
                "predicted_positives_total": tp + fp,
                "true_positives_total": tp,
                "false_positives_total": fp,
                "true_negatives_total": tn,
                "false_negatives_total": fn,
                "incidents_total": incidents_total,
                "resolved_incidents_total": resolved_total,
                "failed_incidents_total": failed_total,
                "blocked_incidents_total": blocked_total,
                "escalated_incidents_total": escalated_total,
            },
        }

    def _comparison_metrics(
        self, baseline: dict[str, Any], orchestrator: dict[str, Any]
    ) -> dict[str, Any]:
        definitions = {
            "precision": ("Classification precision", "ratio (0-1)", "higher"),
            "recall": ("Classification recall", "ratio (0-1)", "higher"),
            "f1_score": ("Classification F1 score", "ratio (0-1)", "higher"),
            "accuracy": ("Classification accuracy", "ratio (0-1)", "higher"),
            "mttr_seconds": ("Mean time to resolve", "seconds", "lower"),
            "sla_adherence_percent": ("SLA adherence", "percent (0-100)", "higher"),
            "remediation_success_rate": ("Remediation success rate", "ratio (0-1)", "higher"),
            "detection_latency_seconds": ("Detection latency", "seconds", "lower"),
            "optimization_mean_measured_savings_percent": (
                "Mean measured optimization savings per applied resource",
                "percent (0-100)",
                "higher",
            ),
        }
        comparison: dict[str, Any] = {}
        for key, (label, unit, direction) in definitions.items():
            b_stats = baseline["metrics"][key]
            o_stats = orchestrator["metrics"][key]
            b_val, o_val = b_stats["mean"], o_stats["mean"]
            delta = None
            delta_percent = None
            better = None
            if b_val is not None and o_val is not None:
                delta = round(o_val - b_val, 6)
                if abs(b_val) > 1e-9:
                    delta_percent = round(delta / abs(b_val) * 100.0, 2)
                if abs(o_val - b_val) < 1e-12:
                    better = "tie"
                elif direction == "higher":
                    better = "orchestrator" if o_val > b_val else "baseline"
                else:
                    better = "orchestrator" if o_val < b_val else "baseline"
            comparison[key] = {
                "label": label,
                "unit": unit,
                "direction": direction,
                "baseline": b_val,
                "orchestrator": o_val,
                "delta": delta,
                "delta_percent": delta_percent,
                "better_arm": better,
                "baseline_ci95": [b_stats["ci95_low"], b_stats["ci95_high"]],
                "orchestrator_ci95": [o_stats["ci95_low"], o_stats["ci95_high"]],
                "baseline_n": b_stats["n"],
                "orchestrator_n": o_stats["n"],
                "available": b_val is not None and o_val is not None,
            }
        return comparison

    @staticmethod
    def _fmt_value(value: Any, unit: str) -> str:
        if value is None:
            return "N/A"
        if unit.startswith("percent"):
            return f"{value:.2f}%"
        if unit == "seconds":
            return f"{value:.3f}s"
        return f"{value:.3f}"

    def _build_conclusion(
        self,
        config: EvaluationConfig,
        baseline: dict[str, Any],
        orchestrator: dict[str, Any],
        comparison: dict[str, Any],
    ) -> str:
        parts: list[str] = []
        for key in (
            "precision", "recall", "f1_score",
            "mttr_seconds", "sla_adherence_percent", "remediation_success_rate",
            "optimization_mean_measured_savings_percent",
        ):
            m = comparison[key]
            if not m["available"]:
                parts.append(
                    f"{m['label']}: N/A (baseline={self._fmt_value(m['baseline'], m['unit'])}, "
                    f"orchestrator={self._fmt_value(m['orchestrator'], m['unit'])})."
                )
                continue
            delta_txt = f"{m['delta']:+.3f}"
            relation = (
                "no difference" if m["better_arm"] == "tie"
                else f"favours {m['better_arm']}"
            )
            parts.append(
                f"{m['label']}: baseline {self._fmt_value(m['baseline'], m['unit'])} vs "
                f"orchestrator {self._fmt_value(m['orchestrator'], m['unit'])} "
                f"(delta {delta_txt}; {relation})."
            )

        counts = orchestrator["sample_counts"]
        baseline_counts = baseline["sample_counts"]
        blocked = counts["blocked_incidents_total"]
        conclusion = (
            f"Across {config.trials} paired trial(s), "
            f"{baseline_counts['observations_total']} labelled observations per arm, and an "
            f"SLA target of {config.sla_target_seconds:.1f}s, the measured results are: "
            + " ".join(parts)
            + f" Orchestrator incidents: {counts['incidents_total']} total, "
            f"{counts['resolved_incidents_total']} resolved, "
            f"{counts['failed_incidents_total']} failed, "
            f"{blocked} blocked by the critical-resource approval gate, "
            f"{counts['escalated_incidents_total']} escalated. "
            "All values were measured in the simulated environment (compressed wall-clock "
            "timescales and rule-derived weak labels for the predictive model); they are not "
            "production claims. Metrics without samples are reported as N/A."
        )
        return conclusion

    async def run(self) -> dict[str, Any]:
        cfg = self.config
        baseline_trials: list[dict[str, Any]] = []
        orchestrator_trials: list[dict[str, Any]] = []
        try:
            for trial_index in range(cfg.trials):
                seed = cfg.base_seed + trial_index
                observations = build_scenario(seed)
                baseline_trials.append(
                    await self.run_baseline_trial(observations, seed, trial_index)
                )
                orchestrator_trials.append(
                    await self.run_orchestrator_trial(observations, seed, trial_index)
                )
        finally:
            await self._reset_global_state()

        baseline = self._arm_aggregate(baseline_trials)
        orchestrator = self._arm_aggregate(orchestrator_trials)
        comparison_metrics = self._comparison_metrics(baseline, orchestrator)

        optimization_report = None
        for trial in orchestrator_trials:
            if isinstance(trial.get("optimization"), dict):
                optimization_report = trial["optimization"]
                break
        optimization_comparison = {
            "baseline": None,
            "baseline_status": "N/A (reactive baseline has no optimization engine)",
            "orchestrator": {
                "recommendations_total": (
                    optimization_report.get("recommendations_total") if optimization_report else None
                ),
                "applied_count": (
                    optimization_report.get("applied_count") if optimization_report else None
                ),
                "mean_measured_savings_percent": (
                    optimization_report.get("mean_measured_savings_percent")
                    if optimization_report else None
                ),
                "estimated_unverified_savings_percent": (
                    optimization_report.get("estimated_unverified_savings_percent")
                    if optimization_report else None
                ),
                "before_after": (
                    optimization_report.get("applied", []) if optimization_report else []
                ),
            },
            "note": (
                "Actual before/after measurements use a simulated capacity ledger; "
                "actual cloud billing savings are unavailable (N/A)."
            ),
        }

        report: dict[str, Any] = {
            "schema_version": "2.0",
            "experiment_timestamp": utc_now().isoformat(),
            "config": {
                **asdict(cfg),
                "execution_delay_range": list(cfg.execution_delay_range),
                "seeds": [cfg.base_seed + i for i in range(cfg.trials)],
                "scenario_observations_per_trial": len(_NOMINAL_SCENARIO),
                "fault_observations_per_trial": sum(1 for o in _NOMINAL_SCENARIO if o.is_fault),
                "non_fault_observations_per_trial": sum(
                    1 for o in _NOMINAL_SCENARIO if not o.is_fault
                ),
                "baseline_thresholds": BASELINE_THRESHOLDS,
            },
            "assumptions": [
                "Both arms receive the identical labelled observation stream per seed; "
                "ground-truth labels are never placed in event payloads.",
                "Reactive baseline = static thresholds + manual repair after a simulated "
                f"{cfg.manual_repair_delay_seconds}s delay; no predictive model or automation.",
                "Orchestrator = PredictiveAgent + RemediationAgent + ReportingAgent with a "
                "fresh, non-persisted model per trial.",
                "Timescales are compressed for evaluation: automated remediation executes in "
                f"{cfg.execution_delay_range[0]}-{cfg.execution_delay_range[1]}s wall-clock; "
                "real deployments would use longer real durations.",
                "SLA target is validated over resolved incidents only; unresolved, blocked and "
                "escalated incidents are reported separately.",
                "Resource optimization savings are measured in a simulated capacity ledger "
                "before/after applying SCALE_IN/DOWNSIZE recommendations.",
            ],
            "limitations": [
                "Simulation-based evaluation; no production infrastructure or billing data.",
                "Predictive model training labels are rule-derived weak labels, not verified "
                "incident outcomes.",
                "High-impact remediation actions on critical resources without approval are "
                "blocked by design and therefore remain unresolved incidents.",
                "Manual remediation time in the baseline is a parameter, not observed human data.",
            ],
            "arms": {
                "baseline": {
                    "label": "Reactive Baseline (static thresholds + manual remediation)",
                    "aggregate": baseline,
                },
                "orchestrator": {
                    "label": "Full Orchestrator (predictive + auto-remediation + optimization)",
                    "aggregate": orchestrator,
                },
            },
            "comparison": {
                "metrics": comparison_metrics,
                "classification": {
                    "baseline": {
                        "confusion_matrix": baseline["confusion_matrix"],
                        "pooled": baseline["pooled_classification"],
                    },
                    "orchestrator": {
                        "confusion_matrix": orchestrator["confusion_matrix"],
                        "pooled": orchestrator["pooled_classification"],
                    },
                },
                "confusion_matrices": {
                    "baseline": baseline["confusion_matrix"],
                    "orchestrator": orchestrator["confusion_matrix"],
                },
                "sample_counts": {
                    "baseline": baseline["sample_counts"],
                    "orchestrator": orchestrator["sample_counts"],
                },
                "optimization_before_after": optimization_comparison,
            },
            "conclusion": self._build_conclusion(
                cfg, baseline, orchestrator, comparison_metrics
            ),
        }
        self.results = baseline_trials + orchestrator_trials
        return report

    # ------------------------------------------------------------------ #
    # Output
    # ------------------------------------------------------------------ #
    def generate_report_text(self, report: dict[str, Any], output_path: str) -> None:
        with open(output_path, "w", encoding="utf-8") as fh:
            json.dump(report, fh, indent=2, default=str)

        print("\n" + "=" * 72)
        print("RESEARCH EVALUATION REPORT")
        print("=" * 72)
        print(f"Trials: {report['config']['trials']} | SLA target: "
              f"{report['config']['sla_target_seconds']}s | "
              f"Observation stream: {report['config']['scenario_observations_per_trial']} per trial")
        for key, metric in report["comparison"]["metrics"].items():
            unit = metric["unit"]
            b = self._fmt_value(metric["baseline"], unit)
            o = self._fmt_value(metric["orchestrator"], unit)
            print(f"  {metric['label']:<52} baseline={b:<10} orchestrator={o}")
        print("\nConfusion matrices (pooled over trials):")
        for arm, cm in report["comparison"]["confusion_matrices"].items():
            print(f"  {arm}: tn={cm['tn']} fp={cm['fp']} fn={cm['fn']} tp={cm['tp']}")
        print("\nSample counts:")
        for arm, counts in report["comparison"]["sample_counts"].items():
            print(f"  {arm}: {counts}")
        print("\nOptimization before/after:")
        opt = report["comparison"]["optimization_before_after"]["orchestrator"]
        print(f"  applied={opt['applied_count']} recommendations, "
              f"mean measured savings={opt['mean_measured_savings_percent']}% "
              f"(estimated unverified sum={opt['estimated_unverified_savings_percent']}%)")
        print("\nConclusion:")
        print(f"  {report['conclusion']}")
        print(f"\nFull report saved to: {output_path}")
        print("=" * 72 + "\n")


async def main() -> dict[str, Any]:
    parser = argparse.ArgumentParser(description="Research-grade evaluation")
    parser.add_argument("--trials", type=int, default=None)
    parser.add_argument("--output", type=str, default=None)
    parser.add_argument("--seed", type=int, default=None)
    # parse_known_args so this also works when invoked through
    # `python main.py --evaluate` (which owns the outer CLI flags).
    args, _ = parser.parse_known_args()

    cfg = EvaluationConfig()
    if args.trials is not None:
        cfg.trials = args.trials
    if args.output is not None:
        cfg.output_path = args.output
    if args.seed is not None:
        cfg.base_seed = args.seed

    evaluator = ResearchEvaluator(cfg)
    report = await evaluator.run()
    evaluator.generate_report_text(report, cfg.output_path)
    return report


if __name__ == "__main__":
    asyncio.run(main())
