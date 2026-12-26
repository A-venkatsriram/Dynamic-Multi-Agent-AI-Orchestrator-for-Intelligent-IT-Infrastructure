"""Adaptive learning decision policy for remediation actions.

Tracks which remediation actions succeed for each (resource_type, failure_type)
context and shifts selection probability toward historically successful actions.
Preserves the original weight-update mechanism (success x1.2, failure x0.7)
while adding context-aware selection, verified-outcome tracking, and
prevention of repeated unsuccessful actions.
"""

from __future__ import annotations

import random
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

from models import RemediationAction
from utils.logging import get_logger

logger = get_logger("decision_policy")


@dataclass
class ActionOutcome:
    action: RemediationAction
    success: bool
    resource_type: str
    failure_type: str
    resource_id: str | None = None
    verified: bool = False  # True only if post-remediation verification passed


class DecisionPolicy:
    """Adaptive policy mapping (resource_type, failure_type) -> action probabilities."""

    def __init__(self, exploration_rate: float = 0.15) -> None:
        # (resource_type, failure_type) -> {action: weight}
        self._weights: dict[tuple[str, str], dict[RemediationAction, float]] = defaultdict(
            lambda: {a: 1.0 for a in RemediationAction}
        )
        # Track consecutive failures per (context, action) to prevent repeats
        self._consecutive_failures: dict[tuple[str, str, RemediationAction], int] = defaultdict(int)
        self._outcomes: list[ActionOutcome] = []  # verified outcomes only
        self._unverified_outcomes: list[ActionOutcome] = []
        self.exploration_rate = exploration_rate
        # Actions that should never be auto-selected for critical resources
        self._dangerous_for_critical: set[RemediationAction] = {
            RemediationAction.SCALE_IN,
            RemediationAction.ROLLBACK,
        }

    def _key(self, resource_type: str, failure_type: str) -> tuple[str, str]:
        return (resource_type, failure_type)

    def select_action(
        self,
        resource_type: str,
        failure_type: str,
        recommended: RemediationAction | None = None,
        resource_id: str | None = None,
        is_critical: bool = False,
        blocked_actions: set[RemediationAction] | None = None,
        allowed_actions: set[RemediationAction] | None = None,
    ) -> RemediationAction:
        key = self._key(resource_type, failure_type)
        weights = dict(self._weights[key])
        blocked = set(blocked_actions or ())

        # Only consider allowlisted actions when an allowlist is provided.
        if allowed_actions is not None:
            for action in list(weights):
                if action not in allowed_actions:
                    weights[action] = 0.0

        # Remove dangerous actions for critical resources unless explicitly recommended
        if is_critical:
            for action in self._dangerous_for_critical:
                if action != recommended:
                    weights[action] = min(weights[action], 0.01)

        # Remove blocked actions
        for action in blocked:
            weights[action] = 0.0

        # Prevent repeated unsuccessful actions (3+ consecutive verified failures)
        for action in list(weights):
            cf_key = (resource_type, failure_type, action)
            if self._consecutive_failures[cf_key] >= 3:
                weights[action] = 0.0

        candidates = {a: w for a, w in weights.items() if w > 0}
        if not candidates:
            if (
                recommended is not None
                and recommended not in blocked
                and (allowed_actions is None or recommended in allowed_actions)
            ):
                return recommended
            return RemediationAction.NO_OP

        context_has_verified = any(
            o.verified
            and o.resource_type == resource_type
            and o.failure_type == failure_type
            for o in self._outcomes
        )

        # Cold start for a context: trust the rule-based recommendation when
        # it is an eligible action. Learning takes over once verified outcomes
        # exist for this (resource_type, failure_type) context.
        if recommended in candidates and not context_has_verified:
            return recommended

        # Exploration
        if random.random() < self.exploration_rate:
            if recommended in candidates and random.random() < 0.7:
                return recommended
            return random.choices(
                list(candidates.keys()), weights=list(candidates.values())
            )[0]

        # Exploitation: weight-proportional selection with a modest guidance
        # prior toward the rule-based recommendation.
        effective = dict(candidates)
        if recommended in effective:
            effective[recommended] *= 2.0
        total = sum(effective.values())
        draw = random.random() * total
        cumulative = 0.0
        for action, weight in effective.items():
            cumulative += weight
            if draw <= cumulative:
                return action
        return recommended if recommended in candidates else next(iter(candidates))

    def record_outcome(
        self,
        action: RemediationAction,
        success: bool,
        resource_type: str,
        failure_type: str,
        resource_id: str | None = None,
        verified: bool = False,
    ) -> None:
        """Record an outcome. Only verified outcomes shift weights.

        Unverified outcomes (including pre-execution approval blocks) are
        stored separately and never appear in ``_outcomes`` or affect weights.
        """
        outcome = ActionOutcome(
            action=action,
            success=success,
            resource_type=resource_type,
            failure_type=failure_type,
            resource_id=resource_id,
            verified=verified,
        )
        key = self._key(resource_type, failure_type)

        if not verified:
            self._unverified_outcomes.append(outcome)
            logger.debug(
                "Policy: unverified outcome for %s on %s/%s - weight unchanged",
                action.value, resource_type, failure_type,
            )
            return

        self._outcomes.append(outcome)

        if success:
            self._weights[key][action] *= 1.2  # reinforce
            self._consecutive_failures[(resource_type, failure_type, action)] = 0
        else:
            self._weights[key][action] *= 0.7  # punish
            self._consecutive_failures[(resource_type, failure_type, action)] += 1

        self._weights[key][action] = max(self._weights[key][action], 0.05)

    def block_action(
        self, resource_type: str, failure_type: str, action: RemediationAction
    ) -> None:
        """Permanently block an action for a context (e.g. after repeated failure)."""
        key = self._key(resource_type, failure_type)
        self._weights[key][action] = 0.0

    def success_rate(
        self,
        action: RemediationAction | None = None,
        failure_type: str | None = None,
        verified_only: bool = True,
    ) -> float:
        if verified_only:
            relevant = self._outcomes
        else:
            relevant = self._outcomes + self._unverified_outcomes
        if action is not None:
            relevant = [o for o in relevant if o.action == action]
        if failure_type is not None:
            relevant = [o for o in relevant if o.failure_type == failure_type]
        if not relevant:
            return 0.0
        return sum(1 for o in relevant if o.success) / len(relevant)

    def summary(self) -> dict[str, Any]:
        return {
            "tracked_combinations": len(self._weights),
            "total_outcomes": len(self._outcomes) + len(self._unverified_outcomes),
            "verified_outcomes": len(self._outcomes),
            "unverified_outcomes": len(self._unverified_outcomes),
            "overall_success_rate": round(self.success_rate(verified_only=False), 3),
            "verified_success_rate": round(self.success_rate(verified_only=True), 3),
            "blocked_actions": {
                f"{k[0]}:{k[1]}": [a.value for a, w in v.items() if w == 0.0]
                for k, v in self._weights.items()
                if any(w == 0.0 for w in v.values())
            },
            "by_action": {
                a.value: {
                    "success_rate": round(self.success_rate(a), 3),
                    "verified_success_rate": round(self.success_rate(a, verified_only=True), 3),
                }
                for a in RemediationAction
            },
        }
