from __future__ import annotations

import time
from collections import defaultdict
from threading import Lock

# Lightweight in-memory rate limiter (sliding window).
#
# For a self-hosted single-instance tracker this is enough to protect /click
# and /postback from floods. Multi-instance deployments would swap this for a
# Redis token bucket — the public surface (is_limited / hit) stays the same.

_buckets: dict[tuple[str, str], list[float]] = defaultdict(list)
_lock = Lock()


def is_limited(key: str, identifier: str, *, max_hits: int, window_seconds: int) -> bool:
    """Return True if `identifier` has exceeded `max_hits` per `window_seconds`.

    `key` namespaces the limit (e.g. "click", "postback"). `identifier` is the
    client key (IP or click_id). Records a hit when called.
    """
    now = time.monotonic()
    cutoff = now - window_seconds
    bucket_key = (key, identifier)
    with _lock:
        bucket = _buckets[bucket_key]
        # Drop expired entries.
        while bucket and bucket[0] < cutoff:
            bucket.pop(0)
        if len(bucket) >= max_hits:
            return True
        bucket.append(now)
        return False


def reset() -> None:
    """Clear all buckets (used by tests)."""
    with _lock:
        _buckets.clear()
