"""Timezone-aware UTC timestamp and monotonic duration helpers.

Recorded events/results always use timezone-aware UTC wall-clock timestamps.
Elapsed durations (latencies, loop timings, restart delays) are measured using
the monotonic clock so they are immune to wall-clock adjustments.
"""

from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Any


def utc_now() -> datetime:
    """Current timezone-aware UTC timestamp."""
    return datetime.now(timezone.utc)


def parse_utc(value: Any) -> datetime | None:
    """Parse a timestamp-like value into a timezone-aware UTC datetime.

    Accepts aware/naive datetimes, ISO-8601 strings (including trailing Z),
    numeric epoch seconds, or ``None``. Returns ``None`` for invalid input.
    """
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc) if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, (int, float)):
        try:
            return datetime.fromtimestamp(float(value), tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            return None
        try:
            parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            return None
        return parsed.astimezone(timezone.utc) if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    return None


def to_iso_utc(value: Any) -> str | None:
    """Serialize any supported timestamp to an ISO-8601 UTC string."""
    parsed = parse_utc(value)
    return parsed.isoformat() if parsed else None


def monotonic_now() -> float:
    """Monotonic clock reading (seconds). Use only for elapsed durations."""
    return time.monotonic()


def elapsed_seconds(start_monotonic: float, end_monotonic: float | None = None) -> float:
    """Non-negative elapsed seconds between two monotonic readings."""
    end = time.monotonic() if end_monotonic is None else end_monotonic
    return max(0.0, end - start_monotonic)
