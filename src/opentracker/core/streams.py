from __future__ import annotations

import json
import random
from dataclasses import dataclass
from datetime import date

from sqlalchemy import and_, func, select
from sqlalchemy.engine import Connection

from opentracker.core import filters


def _table(connection: Connection, name: str):
    return connection.engine._opentracker_metadata.tables[name]


@dataclass(frozen=True)
class StreamResolution:
    """Result of resolving a stream for an incoming click.

    stream_id is None when no stream matched (caller applies the campaign's
    default_action). offer_id/landing_id identify the redirect target.
    """
    stream_id: int | None
    offer_id: int | None
    landing_id: int | None
    output_type: str  # offer / landing / group / action / integration
    action: str | None = None
    action_url: str | None = None
    redirect_type: str = "http302"


def load_stream_conditions(connection: Connection, stream_id: int) -> list[dict]:
    """Return the list of filter conditions for a stream (ordered by position)."""
    sf = _table(connection, "cmp_stream_filters")
    rows = connection.execute(
        select(sf).where(sf.c.stream_id == stream_id).order_by(sf.c.position)
    ).all()
    conditions = []
    for row in rows:
        m = row._mapping
        conditions.append({
            "field": m["field"],
            "op": m["op"],
            "value": m["value"],
            "is_negate": m["is_negate"],
        })
    return conditions


def _within_schedule(schedule_json: str | None, context: dict) -> bool:
    """Check the click's hour/dow falls in the stream's schedule window.

    schedule_json: {"dow": [0..6], "hours": [0..23]}. Empty/missing = always.
    """
    if not schedule_json:
        return True
    try:
        sched = json.loads(schedule_json)
    except (ValueError, TypeError):
        return True
    allowed_dow = sched.get("dow")
    if isinstance(allowed_dow, list) and context.get("dow") not in allowed_dow:
        return False
    allowed_hours = sched.get("hours")
    if isinstance(allowed_hours, list) and context.get("hour") not in allowed_hours:
        return False
    return True


def _cap_period_conds(stream_id: int, period: str, today: date, clicks):
    """Build WHERE clauses for cap counting over the configured period."""
    conds = [clicks.c.stream_id == stream_id]
    if period == "hour":
        from datetime import timedelta

        from opentracker.core.schema import utcnow
        since = utcnow() - timedelta(hours=1)
        conds.append(clicks.c.occurred_at >= since)
    elif period == "day":
        conds.append(clicks.c.date == today)
    return conds


def _stream_under_cap(connection: Connection, stream_row, today: date) -> bool:
    """True if the stream has not yet hit its click/visitor cap for the period."""
    m = stream_row._mapping
    period = m["cap_period"] or "total"
    clicks = _table(connection, "clicks")
    conds = _cap_period_conds(m["id"], period, today, clicks)

    cap_clicks = m["cap_clicks"]
    if cap_clicks:
        count = connection.execute(
            select(func.count()).select_from(clicks).where(and_(*conds))
        ).scalar() or 0
        if count >= cap_clicks:
            return False

    cap_visitors = m["cap_visitors"]
    if cap_visitors:
        visitor_count = connection.execute(
            select(func.count(func.distinct(clicks.c.visitor_id)))
            .select_from(clicks)
            .where(and_(*conds, clicks.c.visitor_id.is_not(None)))
        ).scalar() or 0
        if visitor_count >= cap_visitors:
            return False

    return True


def resolve_stream(connection: Connection, campaign_id: int, context: dict) -> StreamResolution:
    """Pick the stream that should handle this click.

    Semantics (Keitaro-compatible):
      - Streams are evaluated in `position` order.
      - without_rotation: the first stream whose filters + schedule + caps pass
        wins; if none match, fall through to the last stream.
      - weight / ab: among the *eligible* streams, pick one by weighted random.
      - The last stream is always the catch-all (its own filters still apply,
        but if even that fails the campaign's default_action is used).
    """
    streams = _table(connection, "cmp_streams")
    rows = connection.execute(
        select(streams)
        .where(and_(streams.c.campaign_id == campaign_id, streams.c.is_active.is_(True)))
        .order_by(streams.c.position)
    ).all()

    if not rows:
        return StreamResolution(None, None, None, "action", action="404")

    today = utcnow_date()
    eligible = []
    for row in rows:
        if not _within_schedule(row._mapping["schedule_json"], context):
            continue
        if not _stream_under_cap(connection, row, today):
            continue
        conditions = load_stream_conditions(connection, row._mapping["id"])
        if filters.evaluate(conditions, context):
            eligible.append(row)

    if not eligible:
        # Fallback to the last stream regardless of its filters (catch-all),
        # unless it is capped/scheduled out — then the campaign default applies.
        last = rows[-1]
        if _stream_under_cap(connection, last, today) and _within_schedule(
            last._mapping["schedule_json"], context
        ):
            eligible = [last]
        else:
            return StreamResolution(None, None, None, "action", action="404")

    mode = eligible[0]._mapping["mode"] or "without_rotation"
    if mode == "without_rotation" or len(eligible) == 1:
        chosen = eligible[0]
    else:
        # weighted / ab: weighted random among eligible streams.
        weights = []
        for row in eligible:
            targets = fetch_stream_targets(connection, row._mapping["id"])
            if targets:
                weights.append(sum(max(int(t["weight"]) or 1, 1) for t in targets))
            else:
                weights.append(1)
        chosen = random.choices(eligible, weights=weights, k=1)[0]

    return _materialize(connection, chosen)


def _materialize(connection: Connection, stream_row) -> StreamResolution:
    """Resolve the concrete output target (offer/landing/group/action)."""
    m = stream_row._mapping
    output_type = m["output_type"] or "offer"

    offer_id = m["offer_id"]
    landing_id = m["landing_id"]

    if output_type == "group" and m["group_id"]:
        # Pick a landing/offer from the group by weight.
        offer_id, landing_id = _pick_group_item(connection, m["group_id"], m["output_type"])
    elif output_type in ("offer", "landing"):
        targets = fetch_stream_targets(connection, m["id"])
        if targets:
            offer_id, landing_id = _pick_stream_target(targets)

    return StreamResolution(
        stream_id=m["id"],
        offer_id=offer_id,
        landing_id=landing_id,
        output_type=output_type,
        action=m["action"],
        action_url=m["action_url"],
        redirect_type=m["redirect_type"] or "http302",
    )


def _pick_stream_target(targets: list[dict]) -> tuple[int | None, int | None]:
    """Weighted-random pick from cmp_stream_targets. Returns (offer_id, landing_id)."""
    weights = [max(int(t["weight"]) or 1, 1) for t in targets]
    chosen = random.choices(targets, weights=weights, k=1)[0]
    if chosen["target_type"] == "landing":
        return None, chosen["landing_id"]
    return chosen["offer_id"], None


def _pick_group_item(
    connection: Connection, group_id: int, output_type: str
) -> tuple[int | None, int | None]:
    """Weighted-random pick from cat_group_items. Returns (offer_id, landing_id)."""
    items = _table(connection, "cat_group_items")
    rows = connection.execute(
        select(items).where(items.c.group_id == group_id).order_by(items.c.position)
    ).all()
    if not rows:
        return None, None
    weights = [max(int(r._mapping["weight"]) or 1, 1) for r in rows]
    chosen = random.choices(rows, weights=weights, k=1)[0]._mapping
    if chosen["item_type"] == "landing":
        return None, chosen["landing_id"]
    return chosen["offer_id"], None


def utcnow_date() -> date:
    from opentracker.core.schema import utcnow
    return utcnow().date()


def fetch_stream_targets(connection: Connection, stream_id: int) -> list[dict]:
    """Return the per-stream weighted targets (offer/landing rotation sets)."""
    st = _table(connection, "cmp_stream_targets")
    rows = connection.execute(
        select(st).where(st.c.stream_id == stream_id).order_by(st.c.position)
    ).all()
    return [
        {
            "target_type": r._mapping["target_type"],
            "offer_id": r._mapping["offer_id"],
            "landing_id": r._mapping["landing_id"],
            "weight": r._mapping["weight"],
        }
        for r in rows
    ]
