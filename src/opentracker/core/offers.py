from __future__ import annotations

from opentracker.core.health_monitor import check_offer_health as _check_offer_health


def check_offer_health(connection, offer_id: int) -> dict:
    """HEAD-check an offer URL and persist health status on the offer row."""
    from opentracker.core.schema import utcnow

    result = _check_offer_health(connection, offer_id)
    return {
        "ok": result.ok,
        "detail": result.detail,
        "checked_at": utcnow().isoformat(),
    }
