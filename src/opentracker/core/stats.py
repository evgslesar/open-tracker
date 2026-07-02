from __future__ import annotations

import json
from collections import defaultdict
from datetime import date, datetime, timedelta

from sqlalchemy import and_, func, select
from sqlalchemy.engine import Connection

from opentracker.core.schema import utcnow


def _table(connection: Connection, name: str):
    return connection.engine._opentracker_metadata.tables[name]


def _to_date(value: str | date | None) -> date | None:
    if value is None or value == "":
        return None
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if isinstance(value, datetime):
        return value.date()
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except (ValueError, TypeError):
        return None


def _resolve_range(
    connection: Connection, date_from: str | None, date_to: str | None
) -> tuple[date, date]:
    """Default window: last 14 days. Expand to the actual data span if available."""
    to = _to_date(date_to) or utcnow().date()
    frm = _to_date(date_from) or (to - timedelta(days=13))
    return frm, to


# ---------------------------------------------------------------------------
# Metric helpers (open-erp / tracker conventions; money in minor units)
# ---------------------------------------------------------------------------

def _safe_div(numerator: float, denominator: float) -> float:
    return numerator / denominator if denominator else 0.0


def compute_cr(conversions: int, clicks: int) -> float:
    return _safe_div(conversions, clicks) * 100


def compute_epc(revenue_minor: int, clicks: int) -> int:
    """Earnings per click, in minor units (avoid float rounding)."""
    return int(revenue_minor / clicks) if clicks else 0


def compute_roi(revenue_minor: int, cost_minor: int) -> float:
    if not cost_minor:
        return 0.0
    return (revenue_minor - cost_minor) / cost_minor * 100


# ---------------------------------------------------------------------------
# Time-series: sparse SQL GROUP BY -> Python zero-fill (style of open-board
# daily_audit_activity / weekly_throughput).
# ---------------------------------------------------------------------------

def _date_labels(start: date, end: date) -> list[str]:
    labels = []
    cur = start
    while cur <= end:
        labels.append(cur.isoformat())
        cur += timedelta(days=1)
    return labels


def clicks_and_conversions_series(
    connection: Connection,
    *,
    campaign_id: int | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
) -> dict:
    """Return {labels, clicks, conversions} zero-filled over the date range."""
    frm, to = _resolve_range(connection, date_from, date_to)
    labels = _date_labels(frm, to)
    click_map: dict[str, int] = defaultdict(int)
    conv_map: dict[str, int] = defaultdict(int)

    clicks = _table(connection, "clicks")
    cl_conds = [clicks.c.date >= frm, clicks.c.date <= to, clicks.c.is_bot.is_(False)]
    if campaign_id is not None:
        cl_conds.append(clicks.c.campaign_id == campaign_id)
    rows = connection.execute(
        select(clicks.c.date, func.count()).where(and_(*cl_conds)).group_by(clicks.c.date)
    ).all()
    for d, n in rows:
        click_map[d.isoformat()] = n

    conv = _table(connection, "conversions")
    conv_conds = [conv.c.date >= frm, conv.c.date <= to, conv.c.status != "reject"]
    if campaign_id is not None:
        conv_conds.append(conv.c.campaign_id == campaign_id)
    rows = connection.execute(
        select(conv.c.date, func.count()).where(and_(*conv_conds)).group_by(conv.c.date)
    ).all()
    for d, n in rows:
        conv_map[d.isoformat()] = n

    return {
        "labels": labels,
        "clicks": [click_map.get(lb, 0) for lb in labels],
        "conversions": [conv_map.get(lb, 0) for lb in labels],
    }


# ---------------------------------------------------------------------------
# Distribution by an arbitrary dimension (group_by).
# Returns top-N {labels, values} plus row-level metrics for the detail table.
# ---------------------------------------------------------------------------

# Mapping of group_by key -> (column expression on clicks, label fallback).
# For fields stored inside geo_json/device_json we parse in Python (JSON column
# is cheap for the volumes a self-hosted tracker handles).
_GROUP_FIELDS = {
    "date": "date",
    "source": "source",
    "keyword": "keyword",
    "creative": "creative",
    "sub_id_1": "sub_id_1",
    "sub_id_2": "sub_id_2",
    "sub_id_3": "sub_id_3",
    "country": "country",
    "os": "os",
    "browser": "browser",
    "device_type": "device_type",
    "stream": "stream",
    "offer": "offer",
    "campaign": "campaign",
}


def distribution(
    connection: Connection,
    *,
    group_by: str = "date",
    campaign_id: int | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    top_n: int = 10,
) -> dict:
    """Aggregate clicks + conversions by a dimension, return chart payload + rows."""
    frm, to = _resolve_range(connection, date_from, date_to)
    clicks = _table(connection, "clicks")

    # Determine the raw column to group by. For JSON-embedded fields
    # (country/os/browser/device_type) we fall back to reading from geo_json/
    # device_json in Python after fetching grouped rows.
    direct = {
        "date": clicks.c.date,
        "source": clicks.c.source,
        "keyword": clicks.c.keyword,
        "creative": clicks.c.creative,
        "sub_id_1": clicks.c.sub_id_1,
        "sub_id_2": clicks.c.sub_id_2,
        "sub_id_3": clicks.c.sub_id_3,
        "stream": clicks.c.stream_id,
        "offer": clicks.c.offer_id,
        "campaign": clicks.c.campaign_id,
    }.get(group_by)

    conds = [clicks.c.date >= frm, clicks.c.date <= to, clicks.c.is_bot.is_(False)]
    if campaign_id is not None:
        conds.append(clicks.c.campaign_id == campaign_id)

    if direct is not None:
        rows = connection.execute(
            select(
                direct, func.count(),
                func.sum(clicks.c.is_unique.cast(Integer_)),
                func.sum(clicks.c.cost_minor),
            )
            .where(and_(*conds))
            .group_by(direct)
            .order_by(func.count().desc())
            .limit(top_n)
        ).all()
        buckets = [
            {"label": str(r[0]) if r[0] is not None else "—", "clicks": int(r[1] or 0),
             "unique_clicks": int(r[2] or 0), "cost_minor": int(r[3] or 0)}
            for r in rows
        ]
    else:
        # JSON-embedded dimension: fetch rows and bucket in Python.
        buckets = _distribution_from_json(connection, group_by, conds, clicks, top_n)

    # Attach conversions + revenue per bucket by joining on the dimension.
    buckets = _attach_conversions(connection, group_by, frm, to, campaign_id, buckets)

    rows = []
    for b in buckets:
        clicks_n = b["clicks"]
        conversions = b.get("conversions", 0)
        revenue = b.get("revenue_minor", 0)
        cost = b.get("cost_minor", 0)
        rows.append({
            "label": b["label"],
            "clicks": clicks_n,
            "unique_clicks": b["unique_clicks"],
            "conversions": conversions,
            "cr": compute_cr(conversions, clicks_n),
            "epc": compute_epc(revenue, clicks_n),
            "roi": compute_roi(revenue, cost),
            "revenue_minor": revenue,
        })

    labels = [r["label"] for r in rows]
    values = [r["clicks"] for r in rows]
    return {"labels": labels, "values": values, "rows": rows}


def _distribution_from_json(connection, group_by, conds, clicks, top_n):
    """Group by a field embedded in clicks.geo_json or clicks.device_json."""
    dev_fields = {"os": "os", "browser": "browser", "device_type": "device_type"}
    counter: dict[str, dict] = defaultdict(
        lambda: {"clicks": 0, "unique_clicks": 0, "cost_minor": 0}
    )
    rows = connection.execute(
        select(clicks.c.geo_json, clicks.c.device_json, clicks.c.is_unique, clicks.c.cost_minor)
        .where(and_(*conds))
    ).all()
    for geo_json, dev_json, is_unique, cost in rows:
        if group_by == "country":
            try:
                val = (json.loads(geo_json).get("country") if geo_json else None)
            except (ValueError, TypeError):
                val = None
        else:
            field = dev_fields[group_by]
            try:
                val = (json.loads(dev_json).get(field) if dev_json else None)
            except (ValueError, TypeError):
                val = None
        key = str(val) if val else "—"
        counter[key]["clicks"] += 1
        if is_unique:
            counter[key]["unique_clicks"] += 1
        counter[key]["cost_minor"] += int(cost or 0)
    ranked = sorted(counter.items(), key=lambda kv: kv[1]["clicks"], reverse=True)[:top_n]
    return [{"label": k, **v} for k, v in ranked]


def _attach_conversions(connection, group_by, frm, to, campaign_id, buckets):
    """Add conversions + revenue_minor to each bucket by re-querying the conversions table."""
    if not buckets:
        return buckets
    conv = _table(connection, "conversions")
    conv_conds = [conv.c.date >= frm, conv.c.date <= to, conv.c.status != "reject"]
    if campaign_id is not None:
        conv_conds.append(conv.c.campaign_id == campaign_id)

    # NOTE: conversions table has date/source/offer_id/campaign_id but NOT
    # stream_id, so a stream/country/os/browser/device_type grouping only gets
    # clicks-side counts (conversions stay 0 for those dimensions).
    conv_dim_map = {
        "date": conv.c.date,
        "source": conv.c.source,
        "offer": conv.c.offer_id,
        "campaign": conv.c.campaign_id,
    }.get(group_by)

    bucket_by_label = {b["label"]: b for b in buckets}
    if conv_dim_map is not None:
        rows = connection.execute(
            select(conv_dim_map, func.count(), func.sum(conv.c.payout_minor))
            .where(and_(*conv_conds))
            .group_by(conv_dim_map)
        ).all()
        for val, n, rev in rows:
            label = str(val) if val is not None else "—"
            if label in bucket_by_label:
                bucket_by_label[label]["conversions"] = int(n or 0)
                bucket_by_label[label]["revenue_minor"] = int(rev or 0)
    for b in buckets:
        b.setdefault("conversions", 0)
        b.setdefault("revenue_minor", 0)
    return buckets


# SQLAlchemy integer literal type shim (used for cast on boolean sums).
from sqlalchemy import Integer as Integer_  # noqa: E402

# ---------------------------------------------------------------------------
# Aggregated totals across the whole window (for KPI cards).
# ---------------------------------------------------------------------------

def _window_totals(connection, frm, to, campaign_id):
    clicks = _table(connection, "clicks")
    conv = _table(connection, "conversions")
    cl_conds = [clicks.c.date >= frm, clicks.c.date <= to, clicks.c.is_bot.is_(False)]
    conv_conds = [conv.c.date >= frm, conv.c.date <= to, conv.c.status != "reject"]
    if campaign_id is not None:
        cl_conds.append(clicks.c.campaign_id == campaign_id)
        conv_conds.append(conv.c.campaign_id == campaign_id)

    click_row = connection.execute(
        select(
            func.count(),
            func.sum(clicks.c.is_unique.cast(Integer_)),
            func.sum(clicks.c.cost_minor),
        ).where(and_(*cl_conds))
    ).first()
    conv_row = connection.execute(
        select(func.count(), func.sum(conv.c.payout_minor)).where(and_(*conv_conds))
    ).first()

    return {
        "clicks": int(click_row[0] or 0),
        "unique_clicks": int(click_row[1] or 0),
        "cost_minor": int(click_row[2] or 0),
        "conversions": int(conv_row[0] or 0),
        "revenue_minor": int(conv_row[1] or 0),
    }


# ---------------------------------------------------------------------------
# Public entry points used by the web layer.
# ---------------------------------------------------------------------------

def build_chart_payload(
    connection: Connection,
    *,
    campaign_id: int | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    group_by: str = "date",
) -> dict:
    frm, to = _resolve_range(connection, date_from, date_to)
    totals = _window_totals(connection, frm, to, campaign_id)
    series = clicks_and_conversions_series(
        connection, campaign_id=campaign_id, date_from=frm.isoformat(), date_to=to.isoformat()
    )
    dist = distribution(
        connection, group_by=group_by, campaign_id=campaign_id,
        date_from=frm.isoformat(), date_to=to.isoformat(),
    )

    cr = compute_cr(totals["conversions"], totals["clicks"])
    epc_minor = compute_epc(totals["revenue_minor"], totals["clicks"])
    roi = compute_roi(totals["revenue_minor"], totals["cost_minor"])

    kpis = [
        {"label": "Клики", "value": totals["clicks"]},
        {"label": "Уникальные", "value": totals["unique_clicks"]},
        {"label": "Конверсии", "value": totals["conversions"]},
        {"label": "CR", "value": f"{cr:.2f}%"},
        {"label": "EPC", "value": f"{epc_minor / 100:.2f}"},
        {"label": "ROI", "value": f"{roi:.1f}%"},
    ]
    return {
        "kpis": kpis,
        "trend": series,
        "distribution": {"labels": dist["labels"], "values": dist["values"]},
        "rows": dist["rows"],
        "row_label": group_by,
    }


def dashboard_summary(connection: Connection) -> dict:
    """Lightweight KPI + trend payload for the home dashboard."""
    frm, to = _resolve_range(connection, None, None)
    totals = _window_totals(connection, frm, to, None)
    series = clicks_and_conversions_series(
        connection, campaign_id=None, date_from=frm.isoformat(), date_to=to.isoformat()
    )

    # Top campaigns by clicks.
    clicks = _table(connection, "clicks")
    campaigns = _table(connection, "cmp_campaigns")
    top_rows = connection.execute(
        select(clicks.c.campaign_id, func.count())
        .where(and_(clicks.c.date >= frm, clicks.c.date <= to, clicks.c.is_bot.is_(False)))
        .group_by(clicks.c.campaign_id)
        .order_by(func.count().desc())
        .limit(5)
    ).all()
    top_campaigns = []
    for cid, n in top_rows:
        name_row = connection.execute(
            select(campaigns.c.name).where(campaigns.c.id == cid)
        ).first()
        # conversions + revenue for this campaign in window
        conv = _table(connection, "conversions")
        cr = connection.execute(
            select(func.count(), func.sum(conv.c.payout_minor)).where(
                and_(
                    conv.c.campaign_id == cid,
                    conv.c.date >= frm,
                    conv.c.date <= to,
                    conv.c.status != "reject",
                )
            )
        ).first()
        conv_n = int(cr[0] or 0) if cr else 0
        rev = int(cr[1] or 0) if cr else 0
        top_campaigns.append({
            "name": name_row[0] if name_row else f"#{cid}",
            "clicks": int(n),
            "conversions": conv_n,
            "cr": compute_cr(conv_n, int(n)),
            "revenue_minor": rev,
        })

    return {
        "clicks": totals["clicks"],
        "unique_clicks": totals["unique_clicks"],
        "conversions": totals["conversions"],
        "revenue_minor": totals["revenue_minor"],
        "currency": "USD",
        "trend": series,
        "top_campaigns": top_campaigns,
    }
