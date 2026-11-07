from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, tzinfo
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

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


def _tz(timezone: str | None) -> tzinfo:
    """Resolve a cap timezone name; unknown / empty names fall back to UTC."""
    if not timezone or timezone.upper() == "UTC":
        return UTC
    try:
        return ZoneInfo(timezone)
    except (ZoneInfoNotFoundError, ValueError):
        return UTC


def cap_local_date(timezone: str | None) -> date:
    """Today's date in the offer cap timezone."""
    return datetime.now(_tz(timezone)).date()


def _day_bounds_utc(local_date: date, timezone: str | None) -> tuple[datetime, datetime]:
    """Naive-UTC [start, end] of a cap-local day (DB timestamps are naive UTC)."""
    tz = _tz(timezone)
    start_local = datetime.combine(local_date, time.min, tzinfo=tz)
    end_local = datetime.combine(local_date, time.max, tzinfo=tz)
    return (
        start_local.astimezone(UTC).replace(tzinfo=None),
        end_local.astimezone(UTC).replace(tzinfo=None),
    )


def _load_offer_row(connection: Connection, offer_id: int):
    offers = _table(connection, "cat_offers")
    row = connection.execute(
        select(offers).where(offers.c.id == offer_id).limit(1)
    ).first()
    return row._mapping if row is not None else None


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


def _offer_count(connection: Connection, offer_m) -> int:
    return count_daily_conversions(
        connection,
        offer_m["id"],
        timezone=offer_m.get("cap_timezone"),
        allow_upsells=bool(offer_m.get("allow_upsells")),
    )


def _row_at_cap(connection: Connection, offer_m) -> bool:
    cap_daily = offer_m.get("cap_daily")
    if not cap_daily or cap_daily <= 0:
        return False
    return _offer_count(connection, offer_m) >= cap_daily


def is_offer_at_cap(connection: Connection, offer_id: int) -> bool:
    offer_m = _load_offer_row(connection, offer_id)
    return offer_m is not None and _row_at_cap(connection, offer_m)


def _available_alternative(connection: Connection, offer_m) -> int | None:
    """The offer's alternative when it exists and is itself below its cap."""
    alt = offer_m.get("alternative_offer_id")
    if not alt or alt == offer_m["id"] or is_offer_at_cap(connection, alt):
        return None
    return alt


def resolve_capped_offer(connection: Connection, offer_id: int | None) -> int | None:
    """Return offer_id or its alternative when the daily cap is reached.

    A capped offer without a usable alternative is still returned: a single
    offer stream has nowhere else to send the visitor.
    """
    if offer_id is None:
        return None
    offer_m = _load_offer_row(connection, offer_id)
    if offer_m is None or not _row_at_cap(connection, offer_m):
        return offer_id
    return _available_alternative(connection, offer_m) or offer_id


def offer_cap_info(connection: Connection, offer_id: int) -> OfferCapInfo:
    """Cap snapshot for admin UI indicators."""
    offer_m = _load_offer_row(connection, offer_id)
    if offer_m is None:
        return OfferCapInfo(offer_id, None, 0, "none", None, "UTC")
    cap_daily = offer_m.get("cap_daily")
    tz = offer_m.get("cap_timezone") or "UTC"
    alt = offer_m.get("alternative_offer_id")
    if not cap_daily or cap_daily <= 0:
        return OfferCapInfo(offer_id, None, 0, "none", alt, tz)
    count = _offer_count(connection, offer_m)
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
        offer_m = _load_offer_row(connection, target["offer_id"])
        if offer_m is None or not _row_at_cap(connection, offer_m):
            result.append(target)
            continue
        alt = _available_alternative(connection, offer_m)
        if alt:
            result.append({**target, "offer_id": alt})
    return result
