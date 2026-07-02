from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, time
from zoneinfo import ZoneInfo

from sqlalchemy import and_, func, select
from sqlalchemy.engine import Connection


def _table(connection: Connection, name: str):
    return connection.engine._opentracker_metadata.tables[name]


@dataclass(frozen=True)
class OfferCapInfo:
    """Daily conversion cap state for an offer."""
    offer_id: int
    cap_daily: int | None
    count: int
    state: str  # none / ok / warning / full
    alternative_offer_id: int | None
    timezone: str


def cap_local_date(timezone: str | None) -> date:
    """Today's date in the offer cap timezone."""
    if not timezone or timezone.upper() == "UTC":
        return datetime.now(UTC).date()
    try:
        tz = ZoneInfo(timezone)
        return datetime.now(tz).date()
    except Exception:
        return datetime.now(UTC).date()


def _day_bounds_utc(local_date: date, timezone: str | None) -> tuple[datetime, datetime]:
    if not timezone or timezone.upper() == "UTC":
        return (
            datetime.combine(local_date, time.min),
            datetime.combine(local_date, time.max),
        )
    try:
        tz = ZoneInfo(timezone)
    except Exception:
        return (
            datetime.combine(local_date, time.min),
            datetime.combine(local_date, time.max),
        )
    start_local = datetime.combine(local_date, time.min, tzinfo=tz)
    end_local = datetime.combine(local_date, time.max, tzinfo=tz)
    utc = UTC
    return (
        start_local.astimezone(utc).replace(tzinfo=None),
        end_local.astimezone(utc).replace(tzinfo=None),
    )


def _load_offer_row(connection: Connection, offer_id: int):
    offers = _table(connection, "cat_offers")
    return connection.execute(
        select(offers).where(offers.c.id == offer_id).limit(1)
    ).first()


def count_daily_conversions(
    connection: Connection,
    offer_id: int,
    *,
    timezone: str | None,
    allow_upsells: bool,
    local_date: date | None = None,
) -> int:
    """Count cap-eligible conversions for an offer on the cap-local day."""
    day = local_date or cap_local_date(timezone)
    start, end = _day_bounds_utc(day, timezone)
    conversions = _table(connection, "conversions")
    conds = [
        conversions.c.offer_id == offer_id,
        conversions.c.occurred_at >= start,
        conversions.c.occurred_at <= end,
        conversions.c.status != "reject",
    ]
    if allow_upsells:
        conds.append(conversions.c.status != "rebill")
    return connection.execute(
        select(func.count()).select_from(conversions).where(and_(*conds))
    ).scalar() or 0


def is_offer_at_cap(connection: Connection, offer_id: int) -> bool:
    row = _load_offer_row(connection, offer_id)
    if row is None:
        return False
    m = row._mapping
    cap_daily = m.get("cap_daily")
    if not cap_daily or cap_daily <= 0:
        return False
    count = count_daily_conversions(
        connection,
        offer_id,
        timezone=m.get("cap_timezone"),
        allow_upsells=bool(m.get("allow_upsells")),
    )
    return count >= cap_daily


def resolve_capped_offer(connection: Connection, offer_id: int | None) -> int | None:
    """Return offer_id or its alternative when the daily cap is reached."""
    if offer_id is None:
        return None
    if not is_offer_at_cap(connection, offer_id):
        return offer_id
    row = _load_offer_row(connection, offer_id)
    if row is None:
        return offer_id
    alt = row._mapping.get("alternative_offer_id")
    return alt if alt else offer_id


def offer_cap_info(connection: Connection, offer_id: int) -> OfferCapInfo:
    """Cap snapshot for admin UI indicators."""
    row = _load_offer_row(connection, offer_id)
    if row is None:
        return OfferCapInfo(offer_id, None, 0, "none", None, "UTC")
    m = row._mapping
    cap_daily = m.get("cap_daily")
    tz = m.get("cap_timezone") or "UTC"
    alt = m.get("alternative_offer_id")
    if not cap_daily or cap_daily <= 0:
        return OfferCapInfo(offer_id, None, 0, "none", alt, tz)
    count = count_daily_conversions(
        connection,
        offer_id,
        timezone=tz,
        allow_upsells=bool(m.get("allow_upsells")),
    )
    if count >= cap_daily:
        state = "full"
    elif count >= max(1, int(cap_daily * 0.8)):
        state = "warning"
    else:
        state = "ok"
    return OfferCapInfo(offer_id, cap_daily, count, state, alt, tz)


def filter_capped_targets(connection: Connection, targets: list[dict]) -> list[dict]:
    """Drop capped offers from rotation; swap to alternative when configured."""
    result: list[dict] = []
    for target in targets:
        if target.get("target_type") != "offer" or not target.get("offer_id"):
            result.append(target)
            continue
        oid = target["offer_id"]
        if not is_offer_at_cap(connection, oid):
            result.append(target)
            continue
        row = _load_offer_row(connection, oid)
        alt = row._mapping.get("alternative_offer_id") if row else None
        if alt and not is_offer_at_cap(connection, alt):
            swapped = dict(target)
            swapped["offer_id"] = alt
            result.append(swapped)
    return result
