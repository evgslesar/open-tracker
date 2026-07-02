from __future__ import annotations

import csv
import io
import json
from datetime import date

from sqlalchemy import and_, desc, select
from sqlalchemy.engine import Connection


def _table(connection: Connection, name: str):
    return connection.engine._opentracker_metadata.tables[name]


def _geo_country(geo_json: str | None) -> str | None:
    if not geo_json:
        return None
    try:
        return json.loads(geo_json).get("country")
    except (ValueError, TypeError):
        return None


def list_clicks(
    connection: Connection,
    *,
    campaign_id: int | None = None,
    stream_id: int | None = None,
    is_bot: bool | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    limit: int = 100,
    offset: int = 0,
) -> list[dict]:
    """Return recent clicks with optional filters."""
    clicks = _table(connection, "clicks")
    conds = []
    if campaign_id is not None:
        conds.append(clicks.c.campaign_id == campaign_id)
    if stream_id is not None:
        conds.append(clicks.c.stream_id == stream_id)
    if is_bot is not None:
        conds.append(clicks.c.is_bot.is_(is_bot))
    if date_from is not None:
        conds.append(clicks.c.date >= date_from)
    if date_to is not None:
        conds.append(clicks.c.date <= date_to)

    q = select(clicks).order_by(desc(clicks.c.occurred_at)).limit(limit).offset(offset)
    if conds:
        q = q.where(and_(*conds))

    rows = connection.execute(q).all()
    out = []
    for row in rows:
        m = row._mapping
        out.append({
            "id": m["id"],
            "occurred_at": m["occurred_at"],
            "campaign_id": m["campaign_id"],
            "stream_id": m["stream_id"],
            "offer_id": m["offer_id"],
            "source": m["source"],
            "keyword": m["keyword"],
            "ip": m["ip"],
            "country": _geo_country(m.get("geo_json")),
            "is_bot": m["is_bot"],
            "is_unique": m["is_unique"],
        })
    return out


def clicks_to_csv(rows: list[dict]) -> str:
    """Serialize click rows to CSV text."""
    buf = io.StringIO()
    fields = [
        "id", "occurred_at", "campaign_id", "stream_id", "offer_id",
        "source", "keyword", "ip", "country", "is_bot", "is_unique",
    ]
    writer = csv.DictWriter(buf, fieldnames=fields, extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        writer.writerow(row)
    return buf.getvalue()
