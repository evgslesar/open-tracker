from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Callable, Iterable
from datetime import date, datetime, timedelta

from sqlalchemy import Integer, and_, func, select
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
    """Default window: last 14 days. A reversed range is swapped."""
    to = _to_date(date_to) or utcnow().date()
    frm = _to_date(date_from) or (to - timedelta(days=13))
    if frm > to:
        frm, to = to, frm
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


def compute_cpc(cost_minor: int, clicks: int) -> int:
    """Cost per click, in minor units."""
    return int(cost_minor / clicks) if clicks else 0


def compute_cpa(cost_minor: int, conversions: int) -> int:
    """Cost per acquisition (conversion), in minor units."""
    return int(cost_minor / conversions) if conversions else 0


def report_metrics(
    *,
    clicks: int,
    unique_clicks: int,
    conversions: int,
    revenue_minor: int,
    cost_minor: int,
) -> dict:
    """Derived per-row metrics shared by reports, drill-down and exports."""
    return {
        "clicks": clicks,
        "unique_clicks": unique_clicks,
        "conversions": conversions,
        "cr": compute_cr(conversions, clicks),
        "epc": compute_epc(revenue_minor, clicks),
        "roi": compute_roi(revenue_minor, cost_minor),
        "revenue_minor": revenue_minor,
        "cost_minor": cost_minor,
        "profit_minor": revenue_minor - cost_minor,
        "cpc": compute_cpc(cost_minor, clicks),
        "cpa": compute_cpa(cost_minor, conversions),
    }


# ---------------------------------------------------------------------------
# Time-series: sparse SQL GROUP BY -> Python zero-fill (style of open-board
# daily_audit_activity / weekly_throughput).
# ---------------------------------------------------------------------------

def _date_range(start: date, end: date) -> list[date]:
    days = []
    cur = start
    while cur <= end:
        days.append(cur)
        cur += timedelta(days=1)
    return days


def _date_labels(start: date, end: date) -> list[str]:
    return [d.isoformat() for d in _date_range(start, end)]


def clicks_and_conversions_series(
    connection: Connection,
    *,
    campaign_id: int | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    date_mode: str = "conversion",
) -> dict:
    """Return {labels, clicks, conversions} zero-filled over the date range."""
    frm, to = _resolve_range(connection, date_from, date_to)
    date_mode = _normalize_date_mode(date_mode)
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
    if date_mode == "click":
        rows = connection.execute(
            select(clicks.c.date, func.count())
            .select_from(conv.join(clicks, conv.c.click_id == clicks.c.id))
            .where(and_(
                clicks.c.date >= frm,
                clicks.c.date <= to,
                conv.c.status != "reject",
                clicks.c.is_bot.is_(False),
                *([conv.c.campaign_id == campaign_id] if campaign_id is not None else []),
            ))
            .group_by(clicks.c.date)
        ).all()
    else:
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
# Returns {labels, values} for the chart plus row-level metrics for the table.
# ---------------------------------------------------------------------------

# group_by key -> clicks column. Aggregated with SQL GROUP BY.
_COLUMN_DIMENSIONS = {
    "date": "date",
    "campaign": "campaign_id",
    "stream": "stream_id",
    "offer": "offer_id",
    "landing": "landing_id",
    "source": "source",
    "keyword": "keyword",
    "creative": "creative",
    "sub_id_1": "sub_id_1",
    "sub_id_2": "sub_id_2",
    "sub_id_3": "sub_id_3",
    "external_id": "external_id",
    "language": "language",
}
# Fields packed into clicks.geo_json / clicks.device_json, aggregated in Python
# (cheap for the volumes a self-hosted tracker handles).
_GEO_DIMENSIONS = ("country", "region", "city", "isp", "connection_type")
_DEVICE_DIMENSIONS = (
    "device_type", "os", "os_version", "browser", "browser_version", "brand", "model",
)
# Dimensions derived from the click timestamp.
_TIME_DIMENSIONS = ("hour",)
_GROUP_ALIASES = {"device": "device_type"}
# Natural-order dimensions: sorted by key, never truncated to top-N.
_ORDERED_DIMENSIONS = ("date", "hour")
# Dimensions whose keys are ids of catalog rows (label = row name).
_NAMED_DIMENSIONS = {
    "campaign": "cmp_campaigns",
    "stream": "cmp_streams",
    "offer": "cat_offers",
    "landing": "cat_landings",
}

GROUP_BY_KEYS = (
    tuple(_COLUMN_DIMENSIONS) + _GEO_DIMENSIONS + _DEVICE_DIMENSIONS + _TIME_DIMENSIONS
)

DRILLDOWN_LEVELS = ("campaign", "stream", "offer", "landing")
_DRILLDOWN_FILTER_KEYS = {
    "campaign": "campaign_id",
    "stream": "stream_id",
    "offer": "offer_id",
    "landing": "landing_id",
}
VALID_DATE_MODES = ("click", "conversion")
_CHART_TOP_N = 10


def normalize_group_by(group_by: str | None) -> str:
    """Return a supported group_by key; unknown values fall back to "date"."""
    key = (group_by or "date").strip().lower()
    key = _GROUP_ALIASES.get(key, key)
    return key if key in GROUP_BY_KEYS else "date"


def _normalize_date_mode(date_mode: str | None) -> str:
    mode = (date_mode or "conversion").strip().lower()
    return mode if mode in VALID_DATE_MODES else "conversion"


def parse_drilldown_levels(levels: str | list[str] | None) -> list[str]:
    """Parse up to 3 drill-down dimensions (campaign → stream → offer / landing)."""
    if not levels:
        return []
    if isinstance(levels, str):
        parts = [p.strip() for p in levels.split(",") if p.strip()]
    else:
        parts = [str(p).strip() for p in levels if str(p).strip()]
    out: list[str] = []
    for part in parts[:3]:
        if part in DRILLDOWN_LEVELS and part not in out:
            out.append(part)
    return out


def _parent_conditions(clicks, parent_filters: dict | None) -> list:
    if not parent_filters:
        return []
    conds = []
    for key in _DRILLDOWN_FILTER_KEYS.values():
        if parent_filters.get(key) is not None:
            conds.append(clicks.c[key] == parent_filters[key])
    return conds


def _json_field(blob: str | None, field: str):
    if not blob:
        return None
    try:
        data = json.loads(blob)
    except (ValueError, TypeError):
        return None
    return data.get(field) if isinstance(data, dict) else None


_KeyExtractor = Callable[[str | None, str | None, datetime | None], object]


def _python_key_extractor(group_by: str) -> _KeyExtractor:
    """Key extractor for dimensions not available as a plain clicks column."""
    if group_by in _GEO_DIMENSIONS:
        return lambda geo, _dev, _ts: _json_field(geo, group_by)
    if group_by in _DEVICE_DIMENSIONS:
        return lambda _geo, dev, _ts: _json_field(dev, group_by)
    return lambda _geo, _dev, ts: ts.hour if ts is not None else None


def _clean_key(value):
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if isinstance(value, (list, dict)):
        return json.dumps(value, ensure_ascii=False)
    return value


def _empty_bucket() -> dict:
    return {
        "clicks": 0, "unique_clicks": 0, "cost_minor": 0,
        "conversions": 0, "revenue_minor": 0,
    }


def _aggregate_clicks(connection, group_by, conds, buckets: dict) -> None:
    clicks = _table(connection, "clicks")
    if group_by in _COLUMN_DIMENSIONS:
        column = clicks.c[_COLUMN_DIMENSIONS[group_by]]
        rows = connection.execute(
            select(
                column,
                func.count(),
                func.sum(clicks.c.is_unique.cast(Integer)),
                func.sum(clicks.c.cost_minor),
            )
            .where(and_(*conds))
            .group_by(column)
        ).all()
        for key, n, unique_n, cost in rows:
            bucket = buckets[_clean_key(key)]
            bucket["clicks"] += int(n or 0)
            bucket["unique_clicks"] += int(unique_n or 0)
            bucket["cost_minor"] += int(cost or 0)
        return

    extract = _python_key_extractor(group_by)
    rows = connection.execute(
        select(
            clicks.c.geo_json, clicks.c.device_json, clicks.c.occurred_at,
            clicks.c.is_unique, clicks.c.cost_minor,
        ).where(and_(*conds))
    ).all()
    for geo_json, dev_json, occurred_at, is_unique, cost in rows:
        bucket = buckets[_clean_key(extract(geo_json, dev_json, occurred_at))]
        bucket["clicks"] += 1
        if is_unique:
            bucket["unique_clicks"] += 1
        bucket["cost_minor"] += int(cost or 0)


def _aggregate_conversions(connection, group_by, conds, date_mode, buckets: dict) -> None:
    conv = _table(connection, "conversions")
    clicks = _table(connection, "clicks")
    from_clause = conv.join(clicks, conv.c.click_id == clicks.c.id)
    if group_by in _COLUMN_DIMENSIONS:
        if group_by == "date":
            column = clicks.c.date if date_mode == "click" else conv.c.date
        else:
            column = clicks.c[_COLUMN_DIMENSIONS[group_by]]
        rows = connection.execute(
            select(column, func.count(), func.sum(conv.c.payout_minor))
            .select_from(from_clause)
            .where(and_(*conds))
            .group_by(column)
        ).all()
        for key, n, revenue in rows:
            bucket = buckets[_clean_key(key)]
            bucket["conversions"] += int(n or 0)
            bucket["revenue_minor"] += int(revenue or 0)
        return

    extract = _python_key_extractor(group_by)
    ts_column = clicks.c.occurred_at if date_mode == "click" else conv.c.occurred_at
    rows = connection.execute(
        select(clicks.c.geo_json, clicks.c.device_json, ts_column, conv.c.payout_minor)
        .select_from(from_clause)
        .where(and_(*conds))
    ).all()
    for geo_json, dev_json, occurred_at, payout in rows:
        bucket = buckets[_clean_key(extract(geo_json, dev_json, occurred_at))]
        bucket["conversions"] += 1
        bucket["revenue_minor"] += int(payout or 0)


def _dimension_labeler(connection: Connection, group_by: str, keys: Iterable) -> Callable:
    """Build key -> label, prefetching catalog names in one query (no N+1)."""
    table_name = _NAMED_DIMENSIONS.get(group_by)
    names: dict = {}
    ids = [k for k in keys if k is not None]
    if table_name and ids:
        table = _table(connection, table_name)
        names = dict(connection.execute(
            select(table.c.id, table.c.name).where(table.c.id.in_(ids))
        ).all())

    def _label(key) -> str:
        if key is None:
            return "—"
        if table_name:
            return names.get(key) or f"#{key}"
        if group_by == "date" and hasattr(key, "isoformat"):
            return key.isoformat()
        if group_by == "hour":
            return f"{int(key):02d}:00"
        return str(key)

    return _label


def distribution(
    connection: Connection,
    *,
    group_by: str = "date",
    campaign_id: int | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    top_n: int = 50,
    date_mode: str = "conversion",
    parent_filters: dict | None = None,
) -> dict:
    """Aggregate clicks + conversions by a dimension, return chart payload + rows.

    Every dimension gets both click and conversion metrics (conversions are
    joined to their click, so geo/device/sub_id groupings work as well).
    Date/hour rows are in natural order; other dimensions are ranked by clicks
    and truncated to ``top_n``.
    """
    group_by = normalize_group_by(group_by)
    frm, to = _resolve_range(connection, date_from, date_to)
    date_mode = _normalize_date_mode(date_mode)
    clicks = _table(connection, "clicks")
    conv = _table(connection, "conversions")

    click_conds = [clicks.c.date >= frm, clicks.c.date <= to, clicks.c.is_bot.is_(False)]
    conv_date = clicks.c.date if date_mode == "click" else conv.c.date
    conv_conds = [
        conv_date >= frm,
        conv_date <= to,
        conv.c.status != "reject",
        clicks.c.is_bot.is_(False),
    ]
    if campaign_id is not None:
        click_conds.append(clicks.c.campaign_id == campaign_id)
        conv_conds.append(conv.c.campaign_id == campaign_id)
    click_conds.extend(_parent_conditions(clicks, parent_filters))
    conv_conds.extend(_parent_conditions(clicks, parent_filters))

    buckets: dict = defaultdict(_empty_bucket)
    if group_by == "date":
        for day in _date_range(frm, to):
            buckets.setdefault(day, _empty_bucket())  # zero-fill the whole window
    _aggregate_clicks(connection, group_by, click_conds, buckets)
    _aggregate_conversions(connection, group_by, conv_conds, date_mode, buckets)

    if group_by in _ORDERED_DIMENSIONS:
        ordered = sorted(
            buckets.items(), key=lambda kv: (kv[0] is None, kv[0] if kv[0] is not None else 0)
        )
    else:
        ordered = sorted(
            buckets.items(),
            key=lambda kv: (kv[1]["clicks"], kv[1]["conversions"]),
            reverse=True,
        )[:top_n]

    label_for = _dimension_labeler(connection, group_by, (k for k, _ in ordered))
    rows = []
    for key, bucket in ordered:
        rows.append({
            "label": label_for(key),
            "key": str(key) if key is not None else "",
            **report_metrics(**bucket),
        })

    chart_rows = rows if group_by in _ORDERED_DIMENSIONS else rows[:_CHART_TOP_N]
    return {
        "labels": [r["label"] for r in chart_rows],
        "values": [r["clicks"] for r in chart_rows],
        "rows": rows,
        "group_by": group_by,
    }


# ---------------------------------------------------------------------------
# Aggregated totals across the whole window (for KPI cards).
# ---------------------------------------------------------------------------

def _window_totals(connection, frm, to, campaign_id, date_mode: str = "conversion"):
    date_mode = _normalize_date_mode(date_mode)
    clicks = _table(connection, "clicks")
    conv = _table(connection, "conversions")
    cl_conds = [clicks.c.date >= frm, clicks.c.date <= to, clicks.c.is_bot.is_(False)]
    if campaign_id is not None:
        cl_conds.append(clicks.c.campaign_id == campaign_id)

    click_row = connection.execute(
        select(
            func.count(),
            func.sum(clicks.c.is_unique.cast(Integer)),
            func.sum(clicks.c.cost_minor),
        ).where(and_(*cl_conds))
    ).first()

    if date_mode == "click":
        conv_conds = [
            clicks.c.date >= frm,
            clicks.c.date <= to,
            conv.c.status != "reject",
            clicks.c.is_bot.is_(False),
        ]
        if campaign_id is not None:
            conv_conds.append(conv.c.campaign_id == campaign_id)
        conv_row = connection.execute(
            select(func.count(), func.sum(conv.c.payout_minor))
            .select_from(conv.join(clicks, conv.c.click_id == clicks.c.id))
            .where(and_(*conv_conds))
        ).first()
    else:
        conv_conds = [conv.c.date >= frm, conv.c.date <= to, conv.c.status != "reject"]
        if campaign_id is not None:
            conv_conds.append(conv.c.campaign_id == campaign_id)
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

def _money_text(minor: int) -> str:
    return f"{minor / 100:.2f}"


def build_chart_payload(
    connection: Connection,
    *,
    campaign_id: int | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    group_by: str = "date",
    date_mode: str = "conversion",
) -> dict:
    frm, to = _resolve_range(connection, date_from, date_to)
    date_mode = _normalize_date_mode(date_mode)
    group_by = normalize_group_by(group_by)
    totals = _window_totals(connection, frm, to, campaign_id, date_mode)
    series = clicks_and_conversions_series(
        connection,
        campaign_id=campaign_id,
        date_from=frm.isoformat(),
        date_to=to.isoformat(),
        date_mode=date_mode,
    )
    dist = distribution(
        connection, group_by=group_by, campaign_id=campaign_id,
        date_from=frm.isoformat(), date_to=to.isoformat(),
        date_mode=date_mode,
    )

    metrics = report_metrics(**totals)
    kpis = [
        {"label": "Клики", "value": totals["clicks"]},
        {"label": "Уникальные", "value": totals["unique_clicks"]},
        {"label": "Конверсии", "value": totals["conversions"]},
        {"label": "CR", "value": f"{metrics['cr']:.2f}%"},
        {"label": "EPC", "value": _money_text(metrics["epc"])},
        {"label": "ROI", "value": f"{metrics['roi']:.1f}%"},
        {"label": "Доход", "value": _money_text(metrics["revenue_minor"])},
        {"label": "Расход", "value": _money_text(metrics["cost_minor"])},
        {"label": "Прибыль", "value": _money_text(metrics["profit_minor"])},
        {"label": "CPA", "value": _money_text(metrics["cpa"])},
    ]
    from opentracker.core.custom_metrics import build_custom_kpis
    kpis.extend(build_custom_kpis(connection, totals))
    return {
        "kpis": kpis,
        "totals": metrics,
        "trend": series,
        "distribution": {"labels": dist["labels"], "values": dist["values"]},
        "rows": dist["rows"],
        "row_label": group_by,
        "group_by": group_by,
        "date_mode": date_mode,
        "date_mode_note": _date_mode_note(date_mode),
    }


def _date_mode_note(date_mode: str) -> str:
    if date_mode == "click":
        return (
            "Конверсии привязаны к дате клика. ROI может отличаться от conversion log "
            "(где дата = postback)."
        )
    return (
        "Конверсии привязаны к дате postback (как в conversion log). "
        "Клики — по дате клика; CR/EPC смешивают обе шкалы."
    )


def build_drilldown_payload(
    connection: Connection,
    *,
    levels: str | list[str] | None = None,
    campaign_id: int | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    date_mode: str = "conversion",
    top_n: int = 20,
) -> dict:
    """Nested report: campaign → stream → offer (up to 3 levels)."""
    parsed = parse_drilldown_levels(levels)
    if not parsed:
        parsed = ["campaign", "stream", "offer"]
    date_mode = _normalize_date_mode(date_mode)

    def _build_level(
        level: str,
        remaining: list[str],
        parent_filters: dict | None,
    ) -> list[dict]:
        dist = distribution(
            connection,
            group_by=level,
            campaign_id=campaign_id,
            date_from=date_from,
            date_to=date_to,
            top_n=top_n,
            date_mode=date_mode,
            parent_filters=parent_filters,
        )
        rows = []
        for row in dist["rows"]:
            item = dict(row)
            item["level"] = level
            item["children"] = []
            key = row.get("key")
            if remaining and key not in (None, "", "—"):
                try:
                    dim_id = int(key)
                except (TypeError, ValueError):
                    dim_id = None
                if dim_id is not None:
                    child_filters = dict(parent_filters or {})
                    child_filters[_DRILLDOWN_FILTER_KEYS[level]] = dim_id
                    item["children"] = _build_level(remaining[0], remaining[1:], child_filters)
            rows.append(item)
        return rows

    tree = _build_level(parsed[0], parsed[1:], None)
    return {
        "levels": parsed,
        "date_mode": date_mode,
        "date_mode_note": _date_mode_note(date_mode),
        "rows": tree,
    }


def dashboard_summary(connection: Connection) -> dict:
    """Lightweight KPI + trend payload for the home dashboard."""
    frm, to = _resolve_range(connection, None, None)
    totals = _window_totals(connection, frm, to, None)
    series = clicks_and_conversions_series(
        connection, campaign_id=None, date_from=frm.isoformat(), date_to=to.isoformat()
    )

    # Top campaigns by clicks: one grouped query per table (no per-row lookups).
    clicks = _table(connection, "clicks")
    campaigns = _table(connection, "cmp_campaigns")
    conv = _table(connection, "conversions")
    top_rows = connection.execute(
        select(clicks.c.campaign_id, func.count(), func.sum(clicks.c.cost_minor))
        .where(and_(clicks.c.date >= frm, clicks.c.date <= to, clicks.c.is_bot.is_(False)))
        .group_by(clicks.c.campaign_id)
        .order_by(func.count().desc())
        .limit(5)
    ).all()
    campaign_ids = [row[0] for row in top_rows]
    names: dict = {}
    conv_by_campaign: dict = {}
    if campaign_ids:
        names = dict(connection.execute(
            select(campaigns.c.id, campaigns.c.name).where(campaigns.c.id.in_(campaign_ids))
        ).all())
        conv_by_campaign = {
            cid: (int(n or 0), int(rev or 0))
            for cid, n, rev in connection.execute(
                select(conv.c.campaign_id, func.count(), func.sum(conv.c.payout_minor))
                .where(and_(
                    conv.c.campaign_id.in_(campaign_ids),
                    conv.c.date >= frm,
                    conv.c.date <= to,
                    conv.c.status != "reject",
                ))
                .group_by(conv.c.campaign_id)
            ).all()
        }

    top_campaigns = []
    for cid, n, cost in top_rows:
        conv_n, rev = conv_by_campaign.get(cid, (0, 0))
        cost_minor = int(cost or 0)
        top_campaigns.append({
            "name": names.get(cid) or f"#{cid}",
            "clicks": int(n),
            "conversions": conv_n,
            "cr": compute_cr(conv_n, int(n)),
            "revenue_minor": rev,
            "cost_minor": cost_minor,
            "profit_minor": rev - cost_minor,
        })

    return {
        "clicks": totals["clicks"],
        "unique_clicks": totals["unique_clicks"],
        "conversions": totals["conversions"],
        "revenue_minor": totals["revenue_minor"],
        "cost_minor": totals["cost_minor"],
        "profit_minor": totals["revenue_minor"] - totals["cost_minor"],
        "currency": "USD",
        "trend": series,
        "top_campaigns": top_campaigns,
    }
