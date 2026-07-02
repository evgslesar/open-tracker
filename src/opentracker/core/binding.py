from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.engine import Connection

from opentracker.core.schema import utcnow


def _table(connection: Connection, name: str):
    return connection.engine._opentracker_metadata.tables[name]


@dataclass(frozen=True)
class VisitorBinding:
    """Stored stream/LP/offer assignment for a returning visitor."""
    stream_id: int
    offer_id: int | None
    landing_id: int | None
    bound_at: object  # datetime


def load_binding(
    connection: Connection,
    *,
    visitor_id: str,
    campaign_id: int,
    ttl_hours: int,
) -> VisitorBinding | None:
    """Return the active binding for a visitor, or None when absent/expired."""
    bindings = _table(connection, "cmp_visitor_bindings")
    row = connection.execute(
        select(bindings).where(
            (bindings.c.visitor_id == visitor_id)
            & (bindings.c.campaign_id == campaign_id)
        ).limit(1)
    ).first()
    if row is None:
        return None
    m = row._mapping
    bound_at = m["bound_at"]
    if ttl_hours > 0 and bound_at is not None:
        if bound_at + timedelta(hours=ttl_hours) < utcnow():
            return None
    return VisitorBinding(
        stream_id=m["bound_stream_id"],
        offer_id=m["bound_offer_id"],
        landing_id=m["bound_landing_id"],
        bound_at=bound_at,
    )


def save_binding(
    connection: Connection,
    *,
    visitor_id: str,
    campaign_id: int,
    stream_id: int,
    offer_id: int | None,
    landing_id: int | None,
) -> None:
    """Upsert the visitor's stream/LP/offer binding for a campaign."""
    bindings = _table(connection, "cmp_visitor_bindings")
    existing = connection.execute(
        select(bindings.c.id).where(
            (bindings.c.visitor_id == visitor_id)
            & (bindings.c.campaign_id == campaign_id)
        ).limit(1)
    ).first()
    values = {
        "bound_stream_id": stream_id,
        "bound_offer_id": offer_id,
        "bound_landing_id": landing_id,
        "bound_at": utcnow(),
    }
    if existing:
        connection.execute(
            bindings.update()
            .where(bindings.c.id == existing[0])
            .values(**values)
        )
    else:
        connection.execute(bindings.insert().values(
            visitor_id=visitor_id,
            campaign_id=campaign_id,
            **values,
        ))
