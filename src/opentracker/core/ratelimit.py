from __future__ import annotations

import time
from collections import deque
from threading import Lock

# Lightweight in-memory rate limiter (sliding window).
#
# For a self-hosted single-instance tracker this is enough to protect /click
# and /postback from floods. Multi-instance deployments would swap this for a
# Redis token bucket — the public surface (is_limited / reset) stays the same.
#
# Every distinct client IP gets a bucket, so idle buckets are swept
# periodically; otherwise a long-running process would grow without bound.

_SWEEP_INTERVAL_SECONDS = 300.0

_buckets: dict[tuple[str, str], deque[float]] = {}
_bucket_windows: dict[tuple[str, str], float] = {}
_lock = Lock()
_last_sweep = time.monotonic()


def is_limited(key: str, identifier: str, *, max_hits: int, window_seconds: int) -> bool:
    """Return True if `identifier` has exceeded `max_hits` per `window_seconds`.

    `key` namespaces the limit (e.g. "click", "postback"). `identifier` is the
    client key (IP or click_id). Records a hit when called (rejected hits are
    not recorded, so a client recovers as soon as the window slides).
    """
    now = time.monotonic()
    cutoff = now - window_seconds
    bucket_key = (key, identifier)
    with _lock:
        _maybe_sweep(now)
        bucket = _buckets.get(bucket_key)
        if bucket is None:
            bucket = _buckets[bucket_key] = deque()
        _bucket_windows[bucket_key] = window_seconds
        while bucket and bucket[0] < cutoff:
            bucket.popleft()
        if len(bucket) >= max_hits:
            return True
        bucket.append(now)
        return False


def _maybe_sweep(now: float) -> None:
    """Drop buckets whose newest hit is older than their window (lock held)."""
    global _last_sweep
    if now - _last_sweep < _SWEEP_INTERVAL_SECONDS:
        return
    _last_sweep = now
    stale = [
        bucket_key
        for bucket_key, bucket in _buckets.items()
        if not bucket or bucket[-1] < now - _bucket_windows.get(bucket_key, 0)
    ]
    for bucket_key in stale:
        _buckets.pop(bucket_key, None)
        _bucket_windows.pop(bucket_key, None)


def bucket_count() -> int:
    """Number of live buckets (diagnostics / tests)."""
    with _lock:
        return len(_buckets)


def reset() -> None:
    """Clear all buckets (used by tests)."""
    with _lock:
        _buckets.clear()
        _bucket_windows.clear()
