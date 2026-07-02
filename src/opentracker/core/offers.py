from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.engine import Connection

from opentracker.core.schema import utcnow


def _table(connection: Connection, name: str):
    return connection.engine._opentracker_metadata.tables[name]


def check_offer_health(connection: Connection, offer_id: int) -> dict:
    """HEAD-check an offer URL and persist health status on the offer row."""
    import httpx

    offers = _table(connection, "cat_offers")
    row = connection.execute(
        select(offers).where(offers.c.id == offer_id).limit(1)
    ).first()
    if row is None:
        return {"ok": False, "error": "offer_not_found"}
    url = row._mapping["url"]
    health_ok = False
    detail = ""
    try:
        resp = httpx.head(url, timeout=10, follow_redirects=True)
        health_ok = resp.status_code < 400
        detail = f"HTTP {resp.status_code}"
    except httpx.HTTPError as exc:
        detail = str(exc)

    checked_at = utcnow()
    connection.execute(
        offers.update().where(offers.c.id == offer_id).values(
            health_ok=health_ok,
            health_checked_at=checked_at,
        )
    )
    return {"ok": health_ok, "detail": detail, "checked_at": checked_at.isoformat()}
