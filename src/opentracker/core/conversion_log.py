from __future__ import annotations

import csv
import io
from dataclasses import dataclass
from datetime import date

from sqlalchemy import and_, desc, func, select
from sqlalchemy.engine import Connection


def _table(connection: Connection, name: str):
    return connection.engine._opentracker_metadata.tables[name]


@dataclass(frozen=True)
class ConversionLogFilters:
    campaign_id: int | None = None
    stream_id: int | None = None
    status: str | None = None
    click_id: str | None = None
    date_from: date | None = None
    date_to: date | None = None


def _conversion_conditions(conversions, clicks, filters: ConversionLogFilters) -> list:
    conds = []
    if filters.campaign_id is not None:
        conds.append(conversions.c.campaign_id == filters.campaign_id)
    if filters.status:
        conds.append(conversions.c.status == filters.status)
    if filters.click_id:
        conds.append(conversions.c.click_id == filters.click_id)
    if filters.date_from is not None:
        conds.append(conversions.c.date >= filters.date_from)
    if filters.date_to is not None:
        conds.append(conversions.c.date <= filters.date_to)
    if filters.stream_id is not None:
        conds.append(clicks.c.stream_id == filters.stream_id)
    return conds


def _row_to_dict(conv_m, click_m=None) -> dict:
    payout = conv_m["payout_minor"] or 0
    return {
        "id": conv_m["id"],
        "occurred_at": conv_m["occurred_at"],
        "date": conv_m["date"],
        "click_id": conv_m["click_id"],
        "transaction_id": conv_m["transaction_id"],
        "campaign_id": conv_m["campaign_id"],
        "offer_id": conv_m["offer_id"],
        "stream_id": click_m["stream_id"] if click_m else None,
        "status": conv_m["status"],
        "payout_minor": payout,
        "revenue": f"{payout / 100:.2f}",
        "currency": conv_m["currency"],
        "sub_id_1": conv_m["sub_id_1"],
        "source": conv_m["source"],
    }


CONVERSION_CSV_FIELDS = [
    "id", "occurred_at", "date", "click_id", "transaction_id", "campaign_id",
    "stream_id", "offer_id", "status", "revenue", "payout_minor", "currency",
    "sub_id_1", "source",
]


def list_conversions(
    connection: Connection,
    *,
    filters: ConversionLogFilters | None = None,
    limit: int = 100,
    offset: int = 0,
) -> list[dict]:
    filters = filters or ConversionLogFilters()
    conversions = _table(connection, "conversions")
    clicks = _table(connection, "clicks")
    conds = _conversion_conditions(conversions, clicks, filters)

    q = (
        select(conversions, clicks.c.stream_id)
        .select_from(
            conversions.outerjoin(clicks, conversions.c.click_id == clicks.c.id)
        )
        .order_by(desc(conversions.c.occurred_at))
        .limit(limit)
        .offset(offset)
    )
    if conds:
        q = q.where(and_(*conds))

    rows = connection.execute(q).all()
    conv_cols = (
        "id", "click_id", "transaction_id", "campaign_id", "offer_id",
        "occurred_at", "date", "status", "payout_minor", "currency",
        "sub_id_1", "source",
    )
    out = []
    for row in rows:
        m = row._mapping
        conv_m = {col: m[col] for col in conv_cols}
        out.append(_row_to_dict(conv_m, {"stream_id": m.get("stream_id")}))
    return out


def count_conversions(
    connection: Connection, *, filters: ConversionLogFilters | None = None,
) -> int:
    filters = filters or ConversionLogFilters()
    conversions = _table(connection, "conversions")
    clicks = _table(connection, "clicks")
    conds = _conversion_conditions(conversions, clicks, filters)

    q = (
        select(func.count())
        .select_from(conversions.outerjoin(clicks, conversions.c.click_id == clicks.c.id))
    )
    if conds:
        q = q.where(and_(*conds))
    return connection.execute(q).scalar() or 0


def conversions_to_csv(rows: list[dict]) -> str:
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=CONVERSION_CSV_FIELDS, extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        writer.writerow(row)
    return buf.getvalue()
