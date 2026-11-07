from __future__ import annotations

import json
import random
from dataclasses import dataclass
from datetime import date, timedelta

from sqlalchemy import and_, func, select
from sqlalchemy.engine import Connection

from opentracker.core import filters
from opentracker.core.binding import VisitorBinding
from opentracker.core.clicks import enrich_uniqueness_context
from opentracker.core.conversion_cap import filter_capped_targets, resolve_capped_offer
from opentracker.core.schema import utcnow
from opentracker.core.traffic_log import TrafficLog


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


# No stream matched: action stays None so the ingester falls back to the
# campaign's default_action (redirect / blank / text / 404 + trafficback).
_NO_STREAM = StreamResolution(None, None, None, "action", action=None)


def _target_weight(raw_weight) -> int:
    """Rotation weight with a floor of 1 (0 / NULL / negative => 1)."""
    try:
        return max(int(raw_weight or 0), 1)
    except (TypeError, ValueError):
        return 1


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


def _schedule_rejection(schedule_json: str | None, context: dict) -> str | None:
    """Return a rejection reason when outside the schedule, else None.

    schedule_json: {"dow": [0..6], "hours": [0..23]}. Empty/missing = always.
    """
    if not schedule_json:
        return None
    try:
        sched = json.loads(schedule_json)
    except (ValueError, TypeError):
        return None
    allowed_dow = sched.get("dow")
    if isinstance(allowed_dow, list) and context.get("dow") not in allowed_dow:
        return "schedule (day of week)"
    allowed_hours = sched.get("hours")
    if isinstance(allowed_hours, list) and context.get("hour") not in allowed_hours:
        return "schedule (hour)"
    return None


def _cap_period_conds(stream_id: int, period: str, today: date, clicks):
    """Build WHERE clauses for cap counting over the configured period."""
    conds = [clicks.c.stream_id == stream_id]
    if period == "hour":
        since = utcnow() - timedelta(hours=1)
        conds.append(clicks.c.occurred_at >= since)
    elif period == "day":
        conds.append(clicks.c.date == today)
    return conds


def _stream_under_cap(connection: Connection, stream_row, today: date) -> bool:
    """True if the stream has not yet hit its click/visitor cap for the period."""
    return _stream_cap_reason(connection, stream_row, today) is None


def _stream_cap_reason(connection: Connection, stream_row, today: date) -> str | None:
    """Return cap rejection reason, or None when the stream is under its cap."""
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
            return "cap (clicks)"

    cap_visitors = m["cap_visitors"]
    if cap_visitors:
        visitor_count = connection.execute(
            select(func.count(func.distinct(clicks.c.visitor_id)))
            .select_from(clicks)
            .where(and_(*conds, clicks.c.visitor_id.is_not(None)))
        ).scalar() or 0
        if visitor_count >= cap_visitors:
            return "cap (visitors)"

    return None


def _stream_type(stream_row) -> str:
    return stream_row._mapping.get("stream_type") or "regular"


def _stream_passes_checks(
    connection: Connection,
    stream_row,
    context: dict,
    today: date,
    traffic_log: TrafficLog | None,
    *,
    check_filters: bool,
) -> bool:
    """Return True when schedule, caps, and (optionally) filters all pass."""
    m = stream_row._mapping
    if traffic_log:
        traffic_log.checking_stream(m["id"], m["name"])
    sched_reason = _schedule_rejection(m["schedule_json"], context)
    if sched_reason:
        if traffic_log:
            traffic_log.stream_rejected(m["id"], sched_reason)
        return False
    cap_reason = _stream_cap_reason(connection, stream_row, today)
    if cap_reason:
        if traffic_log:
            traffic_log.stream_rejected(m["id"], cap_reason)
        return False
    if check_filters:
        filter_ctx = dict(context)
        enrich_uniqueness_context(
            connection,
            filter_ctx,
            campaign_id=m["campaign_id"],
            stream_id=m["id"],
        )
        conditions = load_stream_conditions(connection, m["id"])
        logic = m.get("filter_logic") or "and"
        failed = filters.first_failed_stream_filter(conditions, filter_ctx, logic)
        if failed is not None:
            if traffic_log:
                traffic_log.stream_rejected(m["id"], filters.format_failed_condition(failed))
            return False
    if traffic_log:
        traffic_log.stream_eligible(m["id"])
    return True


def _pick_eligible_stream(
    connection: Connection,
    eligible: list,
    traffic_log: TrafficLog | None,
) -> object:
    """Pick one stream from the eligible regular set (mode-aware)."""
    mode = eligible[0]._mapping["mode"] or "without_rotation"
    if mode == "without_rotation" or len(eligible) == 1:
        chosen = eligible[0]
        if traffic_log and len(eligible) > 1:
            traffic_log.info(f"Mode {mode}: first eligible stream wins")
    else:
        if traffic_log:
            traffic_log.info(f"Mode {mode}: weighted random among {len(eligible)} streams")
        weights = []
        for row in eligible:
            targets = fetch_stream_targets(connection, row._mapping["id"])
            if targets:
                weights.append(sum(_target_weight(t["weight"]) for t in targets))
            else:
                weights.append(1)
        chosen = random.choices(eligible, weights=weights, k=1)[0]
    return chosen


def resolve_stream(
    connection: Connection,
    campaign_id: int,
    context: dict,
    *,
    traffic_log: TrafficLog | None = None,
    binding: VisitorBinding | None = None,
) -> StreamResolution:
    """Pick the stream that should handle this click.

    Keitaro-compatible stream types (evaluated in order):
      1. Forced — checked first by position; first match wins.
      2. Regular — filters + schedule + caps; mode controls rotation.
      3. Default — catch-all when nothing else matched (filters ignored).
      4. Campaign default_action when no stream is available.
    """
    streams = _table(connection, "cmp_streams")
    rows = connection.execute(
        select(streams)
        .where(and_(streams.c.campaign_id == campaign_id, streams.c.is_active.is_(True)))
        .order_by(streams.c.position)
    ).all()

    if not rows:
        if traffic_log:
            traffic_log.info("No active streams — campaign default action")
        return _NO_STREAM

    today = utcnow_date()
    forced = [r for r in rows if _stream_type(r) == "forced"]
    regular = [r for r in rows if _stream_type(r) == "regular"]
    default_streams = [r for r in rows if _stream_type(r) == "default"]

    if traffic_log and forced:
        traffic_log.info("Phase: forced streams")
    for row in forced:
        if _stream_passes_checks(
            connection, row, context, today, traffic_log, check_filters=True,
        ):
            chosen_m = row._mapping
            if traffic_log:
                traffic_log.stream_accepted(chosen_m["id"], chosen_m["name"])
            return _materialize(connection, row)

    if traffic_log and regular:
        traffic_log.info("Phase: regular streams")

    if binding and binding.stream_id:
        bound_row = next((r for r in regular if r._mapping["id"] == binding.stream_id), None)
        if bound_row is None:
            bound_row = connection.execute(
                select(streams).where(
                    (streams.c.id == binding.stream_id)
                    & (streams.c.campaign_id == campaign_id)
                    & streams.c.is_active.is_(True)
                ).limit(1)
            ).first()
        if bound_row and _stream_passes_checks(
            connection, bound_row, context, today, traffic_log,
            check_filters=False,
        ):
            chosen_m = bound_row._mapping
            if traffic_log:
                traffic_log.info(f"User binding: stream #{binding.stream_id}")
                traffic_log.stream_accepted(chosen_m["id"], chosen_m["name"])
            return _materialize(
                connection, bound_row,
                fixed_offer_id=binding.offer_id,
                fixed_landing_id=binding.landing_id,
            )
        if traffic_log:
            traffic_log.info("User binding expired or stream unavailable — re-resolving")

    eligible = [
        row for row in regular
        if _stream_passes_checks(
            connection, row, context, today, traffic_log, check_filters=True,
        )
    ]
    if eligible:
        chosen = _pick_eligible_stream(connection, eligible, traffic_log)
        chosen_m = chosen._mapping
        if traffic_log:
            traffic_log.stream_accepted(chosen_m["id"], chosen_m["name"])
        return _materialize(connection, chosen)

    if traffic_log and default_streams:
        traffic_log.info("Phase: default stream")
    for row in default_streams:
        if _stream_passes_checks(
            connection, row, context, today, traffic_log, check_filters=False,
        ):
            chosen_m = row._mapping
            if traffic_log:
                traffic_log.stream_accepted(chosen_m["id"], chosen_m["name"])
            return _materialize(connection, row)

    if traffic_log:
        traffic_log.info("No stream matched — campaign default action")
    return _NO_STREAM


def _materialize(
    connection: Connection,
    stream_row,
    *,
    fixed_offer_id: int | None = None,
    fixed_landing_id: int | None = None,
) -> StreamResolution:
    """Resolve the concrete output target (offer/landing/group/action)."""
    m = stream_row._mapping
    output_type = m["output_type"] or "offer"

    offer_id = fixed_offer_id if fixed_offer_id is not None else m["offer_id"]
    landing_id = fixed_landing_id if fixed_landing_id is not None else m["landing_id"]

    if fixed_offer_id is None and fixed_landing_id is None:
        if output_type == "group" and m["group_id"]:
            offer_id, landing_id = _pick_group_item(connection, m["group_id"])
        elif output_type in ("offer", "landing"):
            targets = fetch_stream_targets(connection, m["id"])
            if targets:
                offer_id, landing_id = _pick_stream_target(connection, targets)

    offer_id = resolve_capped_offer(connection, offer_id)

    return StreamResolution(
        stream_id=m["id"],
        offer_id=offer_id,
        landing_id=landing_id,
        output_type=output_type,
        action=m["action"],
        action_url=m["action_url"],
        redirect_type=m["redirect_type"] or "http302",
    )


def _pick_stream_target(
    connection: Connection,
    targets: list[dict],
    *,
    fixed_offer_id: int | None = None,
    fixed_landing_id: int | None = None,
) -> tuple[int | None, int | None]:
    """Weighted-random pick from cmp_stream_targets. Returns (offer_id, landing_id)."""
    if fixed_offer_id is not None:
        return fixed_offer_id, None
    if fixed_landing_id is not None:
        return None, fixed_landing_id
    eligible = filter_capped_targets(connection, targets)
    if not eligible:
        # filter_capped_targets() only ever drops offer targets (landing
        # targets always pass through), so an empty result here means every
        # offer target hit its daily cap with no usable alternative. Do not
        # silently defeat the cap by falling back to a capped offer — the
        # caller treats (None, None) as "no target" and applies the
        # campaign's default_action instead.
        return None, None
    weights = [_target_weight(t["weight"]) for t in eligible]
    chosen = random.choices(eligible, weights=weights, k=1)[0]
    if chosen["target_type"] == "landing":
        return None, chosen["landing_id"]
    return chosen["offer_id"], None


def _pick_group_item(
    connection: Connection, group_id: int
) -> tuple[int | None, int | None]:
    """Weighted-random pick from cat_group_items. Returns (offer_id, landing_id).

    Offer caps are applied once by the caller (_materialize).
    """
    items = _table(connection, "cat_group_items")
    rows = connection.execute(
        select(items).where(items.c.group_id == group_id).order_by(items.c.position)
    ).all()
    if not rows:
        return None, None
    weights = [_target_weight(r._mapping["weight"]) for r in rows]
    chosen = random.choices(rows, weights=weights, k=1)[0]._mapping
    if chosen["item_type"] == "landing":
        return None, chosen["landing_id"]
    return chosen["offer_id"], None


def utcnow_date() -> date:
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
