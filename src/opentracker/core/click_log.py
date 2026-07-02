from __future__ import annotations

import csv
import io
import json
from dataclasses import dataclass
from datetime import date

from sqlalchemy import and_, desc, func, select
from sqlalchemy.engine import Connection


def _table(connection: Connection, name: str):
    return connection.engine._opentracker_metadata.tables[name]


@dataclass(frozen=True)
class ClickLogFilters:
    campaign_id: int | None = None
    stream_id: int | None = None
    is_bot: bool | None = None
    is_unique: bool | None = None
    country: str | None = None
    sub_id: str | None = None
    click_id: str | None = None
    date_from: date | None = None
    date_to: date | None = None


def _geo_country(geo_json: str | None) -> str | None:
    if not geo_json:
        return None
    try:
        return json.loads(geo_json).get("country")
    except (ValueError, TypeError):
        return None


def _click_conditions(clicks, filters: ClickLogFilters) -> list:
    conds = []
    if filters.campaign_id is not None:
        conds.append(clicks.c.campaign_id == filters.campaign_id)
    if filters.stream_id is not None:
        conds.append(clicks.c.stream_id == filters.stream_id)
    if filters.is_bot is not None:
        conds.append(clicks.c.is_bot.is_(filters.is_bot))
    if filters.is_unique is not None:
        conds.append(clicks.c.is_unique.is_(filters.is_unique))
    if filters.country:
        conds.append(clicks.c.geo_json.like(f'%\"country\": \"{filters.country.upper()}\"%'))
    if filters.sub_id:
        conds.append(clicks.c.sub_id_1 == filters.sub_id)
    if filters.click_id:
        conds.append(clicks.c.id == filters.click_id)
    if filters.date_from is not None:
        conds.append(clicks.c.date >= filters.date_from)
    if filters.date_to is not None:
        conds.append(clicks.c.date <= filters.date_to)
    return conds


def _row_to_dict(m) -> dict:
    return {
        "id": m["id"],
        "occurred_at": m["occurred_at"],
        "date": m["date"],
        "campaign_id": m["campaign_id"],
        "stream_id": m["stream_id"],
        "offer_id": m["offer_id"],
        "landing_id": m["landing_id"],
        "source": m["source"],
        "keyword": m["keyword"],
        "creative": m["creative"],
        "sub_id_1": m["sub_id_1"],
        "sub_id_2": m["sub_id_2"],
        "sub_id_3": m["sub_id_3"],
        "external_id": m.get("external_id"),
        "ip": m["ip"],
        "country": _geo_country(m.get("geo_json")),
        "is_bot": m["is_bot"],
        "is_unique": m["is_unique"],
        "cost_minor": m["cost_minor"],
    }


CLICK_CSV_FIELDS = [
    "id", "occurred_at", "date", "campaign_id", "stream_id", "offer_id",
    "landing_id", "source", "keyword", "creative", "sub_id_1", "sub_id_2",
    "sub_id_3", "external_id", "ip", "country", "is_bot", "is_unique", "cost_minor",
]


def list_clicks(
    connection: Connection,
    *,
    filters: ClickLogFilters | None = None,
    limit: int = 100,
    offset: int = 0,
) -> list[dict]:
    """Return clicks matching filters."""
    filters = filters or ClickLogFilters()
    clicks = _table(connection, "clicks")
    conds = _click_conditions(clicks, filters)

    q = select(clicks).order_by(desc(clicks.c.occurred_at)).limit(limit).offset(offset)
    if conds:
        q = q.where(and_(*conds))

    rows = connection.execute(q).all()
    return [_row_to_dict(r._mapping) for r in rows]


def count_clicks(connection: Connection, *, filters: ClickLogFilters | None = None) -> int:
    filters = filters or ClickLogFilters()
    clicks = _table(connection, "clicks")
    conds = _click_conditions(clicks, filters)
    q = select(func.count()).select_from(clicks)
    if conds:
        q = q.where(and_(*conds))
    return connection.execute(q).scalar() or 0


def clicks_to_csv(rows: list[dict]) -> str:
    """Serialize click rows to CSV text."""
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=CLICK_CSV_FIELDS, extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        writer.writerow(row)
    return buf.getvalue()
