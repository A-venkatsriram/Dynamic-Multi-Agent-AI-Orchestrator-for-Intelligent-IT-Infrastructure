"""Advanced Predictive Failure Agent.

Combines:
- Logistic Regression (baseline classifier, preserved and evaluated)
- Isolation Forest (unsupervised anomaly detection)
- Time-series trend analysis (gradual exhaustion detection)
- Feature engineering (rolling windows, rates of change)
- Model persistence (joblib)
- Evaluation metrics (accuracy, precision, recall, F1, ROC-AUC, confusion matrix)
- Calibrated failure probabilities distinct from anomaly scores and confidence

Label semantics
---------------
Ground-truth failure labels are not available inside the running system.
Samples are therefore *weakly labelled* from observable rule-based evidence
(large deviation / high severity -> 1, normal variation -> 0). These labels
are logged as derived, not verified incident outcomes.

Failure categories:
- cpu_exhaustion, memory_exhaustion, disk_capacity_failure,
  network_congestion, application_degradation, service_unavailability
"""

from __future__ import annotations

import math
import random
import time
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import joblib
import numpy as np
from sklearn.ensemble import IsolationForest
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import (
    accuracy_score,
    confusion_matrix,
    f1_score,
    precision_score,
    recall_score,
    roc_auc_score,
)
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler

from agents.base_agent import BaseAgent
from data.cmdb import cmdb
from events.event_bus import (
    Event,
    EVENT_ANOMALY_DETECTED,
    EVENT_FAILURE_PREDICTED,
    EVENT_METRIC_COLLECTED,
    bus,
)
from models import FailurePrediction, ResourceType
from utils.logging import get_logger
from utils.timestamps import parse_utc, utc_now

logger = get_logger("predictive_agent")

MODEL_DIR = Path(__file__).resolve().parents[2] / "models_store"
MODEL_DIR.mkdir(parents=True, exist_ok=True)

METRIC_TO_FAILURE = {
    "cpu_utilization": "cpu_exhaustion",
    "memory_utilization": "memory_exhaustion",
    "disk_utilization": "disk_capacity_failure",
    "error_rate": "application_degradation",
    "p99_latency_ms": "application_degradation",
    "latency_ms": "application_degradation",
    "network_in_bytes": "network_congestion",
    "network_out_bytes": "network_congestion",
}

SEVERITY_WEIGHT = {"low": 0.25, "medium": 0.5, "high": 0.75, "critical": 0.9}

# Expected metric baselines used to derive observable (weak) labels for raw
# metric events. Kept local to avoid importing the monitoring agent.
_METRIC_BASELINES = {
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

# Deviation above which an observation is weakly labelled as failure-indicating.
WEAK_LABEL_DEVIATION = 0.5

FEATURE_NAMES = [
    "value", "expected", "deviation", "severity_weight",
    "is_cpu", "is_memory", "is_disk", "is_error", "is_latency",
    "is_network", "is_server", "is_cloud_instance", "is_network_device",
    "is_application",
    "cpu_roll_mean", "memory_roll_mean", "disk_roll_mean",
    "cpu_rate_of_change", "memory_rate_of_change", "disk_rate_of_change",
]


class _TrendTracker:
    """Tracks recent values per (resource, metric) for trend analysis."""

    def __init__(self, window: int = 20) -> None:
        self.window = window
        self._values: dict[tuple[str, str], deque[float]] = defaultdict(
            lambda: deque(maxlen=window)
        )
        self._timestamps: dict[tuple[str, str], deque[datetime]] = defaultdict(
            lambda: deque(maxlen=window)
        )

    def add(self, resource_id: str, metric_name: str, value: float,
            timestamp: datetime) -> None:
        if timestamp.tzinfo is None:
            timestamp = timestamp.replace(tzinfo=timezone.utc)
        key = (resource_id, metric_name)
        self._values[key].append(value)
        self._timestamps[key].append(timestamp)

    def trend(self, resource_id: str, metric_name: str) -> tuple[float, float]:
        """Return (slope_per_minute, recent_avg)."""
        key = (resource_id, metric_name)
        vals = list(self._values[key])
        times = list(self._timestamps[key])
        if len(vals) < 3:
            return 0.0, float(vals[-1]) if vals else 0.0
        n = len(vals)
        x = [(times[i] - times[0]).total_seconds() / 60.0 for i in range(n)]
        y = vals
        mean_x = sum(x) / n
        mean_y = sum(y) / n
        num = sum((x[i] - mean_x) * (y[i] - mean_y) for i in range(n))
        den = sum((xi - mean_x) ** 2 for xi in x)
        slope = num / den if den != 0 else 0.0
        return slope, float(np.mean(vals))


class PredictiveAgent(BaseAgent):
    def __init__(
        self,
        agent_id: str = "predictive-agent-01",
        interval_seconds: float = 4.0,
        failure_threshold: float = 0.75,
        model_path: str | None = None,
        prediction_cooldown_seconds: float = 5.0,
        **kwargs: Any,
    ) -> None:
        super().__init__(agent_id, "Predictive Failure Agent", interval_seconds, **kwargs)
        self.failure_threshold = failure_threshold
        self.prediction_cooldown_seconds = prediction_cooldown_seconds
        self.model_path = Path(model_path) if model_path else MODEL_DIR / "predictive_model.joblib"

        # Models
        self._clf: Pipeline | None = None  # Logistic Regression baseline
        self._iso_forest: IsolationForest | None = None  # unsupervised anomaly

        # Trend tracker for gradual exhaustion detection
        self._trends = _TrendTracker(window=30)

        # Sliding window of labeled samples for online training
        self._samples: deque[dict[str, Any]] = deque(maxlen=5000)
        self._trained_on = 0
        self._prediction_count = 0
        self._suppressed_predictions = 0

        # Per-(resource_id, failure_type) cooldown using the monotonic clock.
        # Only elapsed suppression time is tracked here (never reported as a
        # wall-clock timestamp).
        self._last_prediction_monotonic: dict[tuple[str, str], float] = {}

        # Evaluation store (last evaluation results)
        self._evaluation: dict[str, Any] = {}

        # Load existing model if present
        self._load_model()

    # ------------------------------------------------------------------ #
    # Lifecycle
    # ------------------------------------------------------------------ #
    async def tick(self) -> None:
        # Periodic retraining (bounded: when the deque is full we have trained
        # on everything currently retained).
        if len(self._samples) >= 50 and len(self._samples) > self._trained_on:
            self._train()
            self._persist_model()

    # ------------------------------------------------------------------ #
    # Event handlers
    # ------------------------------------------------------------------ #
    @BaseAgent.subscribe(EVENT_ANOMALY_DETECTED)
    async def _on_anomaly(self, event) -> None:
        payload = event.payload
        metric_name = payload.get("metric_name") or payload.get("name") or ""
        resource_id = payload.get("resource_id", "")
        severity = str(payload.get("severity", "medium"))
        value = float(payload.get("value", 0) or 0)
        expected = float(payload.get("expected_value", 0) or 0)
        ts = (
            parse_utc(payload.get("timestamp"))
            or parse_utc(event.timestamp)
            or utc_now()
        )

        entry = cmdb.get(resource_id)
        resource_type_str = (
            entry.resource_type.value if entry
            else str(payload.get("resource_type", "server"))
        )
        try:
            resource_type_enum = ResourceType(resource_type_str)
        except ValueError:
            resource_type_enum = ResourceType.SERVER

        # Track trend and derive an observable weak label from the evidence.
        self._trends.add(resource_id, metric_name, value, ts)
        trend_slope, recent_avg = self._trends.trend(resource_id, metric_name)

        deviation = abs(value - expected) / (abs(expected) + 1e-6)
        weak_label = int(
            deviation >= WEAK_LABEL_DEVIATION
            or severity in ("high", "critical")
        )

        features = self._features(
            metric_name, value, expected, severity, resource_type_str,
            trend_slope, recent_avg,
        )
        self._samples.append({
            **features,
            "label": weak_label,
            "label_source": "rule_derived",
            "metric_name": metric_name,
            "resource_id": resource_id,
        })

        # --- Predict ---
        failure_type = METRIC_TO_FAILURE.get(metric_name, "resource_failure")

        # 1. Calibrated failure probability (classifier, or heuristic cold start)
        if self._clf is not None:
            clf_proba = self._predict_proba(features)
            probability_source = "logistic_regression"
        else:
            clf_proba = self._heuristic_proba(severity, value, expected, trend_slope)
            probability_source = "heuristic_cold_start"

        # 2. Anomaly score from Isolation Forest (0 = normal, 1 = anomalous)
        anomaly_score = self._iso_anomaly_score(features)

        # 3. Calibrated probability blends the classifier and (never inverted)
        #    the anomaly score. If the forest is unavailable, use the classifier.
        if anomaly_score is not None:
            calibrated = 0.7 * clf_proba + 0.3 * anomaly_score
        else:
            calibrated = clf_proba
        calibrated = max(0.0, min(1.0, calibrated))

        # 4. Confidence is distinct from the probability: it measures the
        #    agreement/separation of the underlying evidence.
        separation = abs(2.0 * calibrated - 1.0)
        if anomaly_score is not None:
            agreement = 1.0 - abs(clf_proba - anomaly_score)
        else:
            agreement = 1.0 - abs(clf_proba - 0.5)
        confidence = max(0.0, min(1.0, 0.5 * separation + 0.5 * agreement))

        if calibrated >= self.failure_threshold:
            key = (resource_id, failure_type)
            now = time.monotonic()
            last = self._last_prediction_monotonic.get(key)
            if (
                last is not None
                and self.prediction_cooldown_seconds > 0
                and (now - last) < self.prediction_cooldown_seconds
            ):
                self._suppressed_predictions += 1
                logger.debug(
                    "[%s] suppressed duplicate prediction for %s/%s within cooldown",
                    self.agent_id, resource_id, failure_type,
                )
                return
            self._last_prediction_monotonic[key] = now
            self._prediction_count += 1
            prediction = FailurePrediction(
                resource_id=resource_id,
                resource_type=resource_type_enum,
                failure_type=failure_type,
                probability=round(calibrated, 4),
                horizon_minutes=30,
                confidence=round(confidence, 4),
                contributing_metrics=[metric_name],
                tags={
                    "source": "anomaly",
                    "severity": severity,
                    "anomaly_score": (
                        str(round(anomaly_score, 4)) if anomaly_score is not None else "N/A"
                    ),
                    "calibrated_probability": str(round(calibrated, 4)),
                    "confidence": str(round(confidence, 4)),
                    "probability_source": probability_source,
                    "timestamp": ts.isoformat(),
                },
            )
            await bus.publish(
                Event(
                    type=EVENT_FAILURE_PREDICTED,
                    source=self.agent_id,
                    payload=prediction.model_dump(),
                )
            )
            logger.info(
                "[%s] FAILURE PREDICTED %s on %s (p=%.2f, conf=%.2f, anomaly_score=%s)",
                self.agent_id, failure_type, resource_id, calibrated, confidence,
                f"{anomaly_score:.2f}" if anomaly_score is not None else "N/A",
            )

    @BaseAgent.subscribe(EVENT_METRIC_COLLECTED)
    async def _on_metric(self, event) -> None:
        """Learn normal/spike structure from raw collected metrics.

        Fixes the old implementation which sampled 5% of events at random and
        read the wrong field (``metric_name`` instead of the serialized
        ``Metric.name``), producing noisy, mislabelled training data.
        """
        payload = event.payload
        metric_name = payload.get("name") or payload.get("metric_name") or ""
        if not metric_name:
            return
        try:
            value = float(payload.get("value", 0) or 0)
        except (TypeError, ValueError):
            return
        expected = _METRIC_BASELINES.get(metric_name)
        if expected is None:
            return
        resource_id = payload.get("resource_id", "")
        ts = (
            parse_utc(payload.get("timestamp"))
            or parse_utc(event.timestamp)
            or utc_now()
        )
        entry = cmdb.get(resource_id)
        resource_type = (
            entry.resource_type.value if entry
            else str(payload.get("resource_type", "unknown"))
        )
        self._trends.add(resource_id, metric_name, value, ts)
        trend_slope, recent_avg = self._trends.trend(resource_id, metric_name)
        deviation = abs(value - expected) / (abs(expected) + 1e-6)
        weak_label = int(deviation >= WEAK_LABEL_DEVIATION)
        features = self._features(
            metric_name, value, expected, "low", resource_type,
            trend_slope=trend_slope, recent_avg=recent_avg,
        )
        self._samples.append({
            **features,
            "label": weak_label,
            "label_source": "rule_derived",
            "metric_name": metric_name,
            "resource_id": resource_id,
        })

    # ------------------------------------------------------------------ #
    # Feature engineering
    # ------------------------------------------------------------------ #
    def _features(
        self, metric_name: str, value: float, expected: float, severity: str,
        resource_type: str, trend_slope: float, recent_avg: float,
    ) -> dict[str, float]:
        deviation = abs(value - expected) / (abs(expected) + 1e-6)
        return {
            "value": float(value),
            "expected": float(expected),
            "deviation": float(deviation),
            "severity_weight": float(SEVERITY_WEIGHT.get(severity, 0.5)),
            "is_cpu": float(metric_name == "cpu_utilization"),
            "is_memory": float(metric_name == "memory_utilization"),
            "is_disk": float(metric_name == "disk_utilization"),
            "is_error": float(metric_name == "error_rate"),
            "is_latency": float("latency" in metric_name),
            "is_network": float("network" in metric_name),
            "is_server": float(resource_type == "server"),
            "is_cloud_instance": float(resource_type == "cloud_instance"),
            "is_network_device": float(resource_type == "network"),
            "is_application": float(resource_type == "application"),
            "cpu_roll_mean": float(recent_avg if metric_name == "cpu_utilization" else value),
            "memory_roll_mean": float(recent_avg if metric_name == "memory_utilization" else value),
            "disk_roll_mean": float(recent_avg if metric_name == "disk_utilization" else value),
            "cpu_rate_of_change": float(trend_slope if metric_name == "cpu_utilization" else 0.0),
            "memory_rate_of_change": float(trend_slope if metric_name == "memory_utilization" else 0.0),
            "disk_rate_of_change": float(trend_slope if metric_name == "disk_utilization" else 0.0),
        }

    # ------------------------------------------------------------------ #
    # ML training
    # ------------------------------------------------------------------ #
    def _train(self) -> None:
        samples = list(self._samples)
        if len(samples) < 20:
            return

        X = np.array([[s.get(f, 0.0) for f in FEATURE_NAMES] for s in samples], dtype=float)
        y = np.array([s["label"] for s in samples], dtype=int)

        if len(np.unique(y)) < 2:
            return

        # Evaluate with a time-based hold-out BEFORE fitting the deployed
        # models on all samples, so reported metrics are out-of-sample and
        # the deployed model never score itself on its own training data.
        self._evaluate(X, y)

        # Logistic Regression classifier (calibrated probability)
        self._clf = Pipeline([
            ("scaler", StandardScaler()),
            ("clf", LogisticRegression(max_iter=1000)),
        ])
        self._clf.fit(X, y)

        # Isolation Forest (unsupervised anomaly detection)
        self._iso_forest = IsolationForest(
            contamination=0.1, random_state=42, n_estimators=100
        )
        self._iso_forest.fit(X)

        self._trained_on = len(samples)
        logger.debug("[%s] models retrained on %d samples", self.agent_id, len(samples))

    def _evaluate(self, X: np.ndarray, y: np.ndarray) -> None:
        """Evaluate model performance without data leakage using a time-based split."""
        n = len(X)
        split = int(n * 0.8)
        if split < 10 or (n - split) < 2:
            return
        X_train, X_test = X[:split], X[split:]
        y_train, y_test = y[:split], y[split:]

        if len(np.unique(y_train)) < 2 or len(np.unique(y_test)) < 2:
            return

        clf = Pipeline([
            ("scaler", StandardScaler()),
            ("clf", LogisticRegression(max_iter=1000)),
        ])
        clf.fit(X_train, y_train)
        y_proba = clf.predict_proba(X_test)[:, 1]
        y_pred = (y_proba >= 0.5).astype(int)
        tn, fp, fn, tp = confusion_matrix(y_test, y_pred, labels=[0, 1]).ravel()

        self._evaluation = {
            "sample_count": int(n),
            "train_samples": int(len(y_train)),
            "test_samples": int(len(y_test)),
            "samples_tested": int(len(y_test)),
            "accuracy": float(accuracy_score(y_test, y_pred)),
            "precision": float(precision_score(y_test, y_pred, zero_division=0)),
            "recall": float(recall_score(y_test, y_pred, zero_division=0)),
            "f1_score": float(f1_score(y_test, y_pred, zero_division=0)),
            "roc_auc": float(roc_auc_score(y_test, y_proba)),
            "confusion_matrix": {"tn": int(tn), "fp": int(fp), "fn": int(fn), "tp": int(tp)},
            "label_source": "rule_derived_weak_labels",
            "trained_on": self._trained_on,
        }
        logger.info(
            "[%s] evaluation: accuracy=%.3f precision=%.3f recall=%.3f f1=%.3f roc_auc=%.3f",
            self.agent_id,
            self._evaluation["accuracy"], self._evaluation["precision"],
            self._evaluation["recall"], self._evaluation["f1_score"],
            self._evaluation["roc_auc"],
        )

    # ------------------------------------------------------------------ #
    # Prediction helpers
    # ------------------------------------------------------------------ #
    def _predict_proba(self, features: dict[str, float]) -> float:
        if self._clf is None:
            return self._heuristic_proba(
                "medium", features["value"], features["expected"], 0.0
            )
        X = np.array([[features.get(f, 0.0) for f in FEATURE_NAMES]], dtype=float)
        return float(self._clf.predict_proba(X)[0][1])

    def _iso_anomaly_score(self, features: dict[str, float]) -> float | None:
        """Return an anomaly score in [0, 1] where 1 = most anomalous.

        IsolationForest.decision_function is higher for normal points, so the
        anomaly score is the negated sigmoid: ``1 / (1 + exp(raw))``.
        """
        if self._iso_forest is None:
            return None
        X = np.array([[features.get(f, 0.0) for f in FEATURE_NAMES]], dtype=float)
        raw = float(self._iso_forest.decision_function(X)[0])
        try:
            score = 1.0 / (1.0 + math.exp(raw))
        except OverflowError:
            score = 0.0 if raw > 0 else 1.0
        return max(0.0, min(1.0, score))

    @staticmethod
    def _heuristic_proba(severity: str, value: float, expected: float,
                         trend_slope: float = 0.0) -> float:
        base = SEVERITY_WEIGHT.get(severity, 0.5)
        deviation = abs(value - expected) / (abs(expected) + 1e-6)
        trend_boost = min(trend_slope * 0.1, 0.15) if trend_slope > 0 else 0.0
        return max(0.0, min(1.0, base + 0.3 * min(deviation, 1.0) + trend_boost))

    # ------------------------------------------------------------------ #
    # Model persistence
    # ------------------------------------------------------------------ #
    def _persist_model(self) -> None:
        if self._clf is None and self._iso_forest is None:
            return
        payload = {
            "clf": self._clf,
            "iso_forest": self._iso_forest,
            "trained_on": self._trained_on,
            "failure_threshold": self.failure_threshold,
            "feature_names": FEATURE_NAMES,
        }
        joblib.dump(payload, self.model_path)
        logger.debug("[%s] model persisted to %s", self.agent_id, self.model_path)

    def _load_model(self) -> None:
        if not self.model_path.exists():
            return
        try:
            payload = joblib.load(self.model_path)
            if payload.get("feature_names") not in (None, FEATURE_NAMES):
                logger.warning(
                    "[%s] ignoring persisted model with incompatible feature set",
                    self.agent_id,
                )
                return
            self._clf = payload.get("clf")
            self._iso_forest = payload.get("iso_forest")
            self._trained_on = int(payload.get("trained_on", 0))
            logger.info("[%s] model loaded from %s (trained_on=%d)",
                        self.agent_id, self.model_path, self._trained_on)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[%s] failed to load model: %s", self.agent_id, exc)

    # ------------------------------------------------------------------ #
    # Introspection
    # ------------------------------------------------------------------ #
    def health(self) -> dict:
        h = super().health()
        h.update({
            "predictions_made": self._prediction_count,
            "predictions_suppressed": self._suppressed_predictions,
            "prediction_cooldown_seconds": self.prediction_cooldown_seconds,
            "samples": len(self._samples),
            "clf_trained": self._clf is not None,
            "iso_forest_trained": self._iso_forest is not None,
            "trained_on": self._trained_on,
            "failure_threshold": self.failure_threshold,
            "evaluation": self._evaluation,
        })
        return h

    def feature_importance(self) -> dict[str, float] | None:
        """Return approximate feature importance from Logistic Regression coefficients."""
        if self._clf is None:
            return None
        try:
            clf = self._clf.named_steps["clf"]
            coefs = np.abs(clf.coef_[0])
            total = coefs.sum()
            if total == 0:
                return {f: 0.0 for f in FEATURE_NAMES}
            return {f: float(c / total) for f, c in zip(FEATURE_NAMES, coefs)}
        except Exception:  # noqa: BLE001
            return None
