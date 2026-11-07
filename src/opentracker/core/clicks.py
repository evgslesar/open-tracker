from __future__ import annotations

import hashlib
import json
import secrets
from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.engine import Connection

from opentracker.core.detection import bot, device, geoip
from opentracker.core.schema import utcnow

# Click ingestion core.
#
# Pipeline (synchronous MVP):
#   1. build_click_context() — parse request, run detection, flatten to a dict.
#   2. streams.resolve() — pick the matching stream for this context.
#   3. record_click() — persist the click row + update daily totals.
#   4. web layer issues a 302 to the resolved offer/landing URL with macros
#      substituted ({subid}, {click_id}).
#
# The whole pipeline is wrapped behind the ClickIngestor interface so we can
# later swap a synchronous writer for an async/queued one without touching the
# web layer or reports.

_CLICK_ID_LEN = 20


def generate_click_id() -> str:
    """URL-safe click id / subid, stored as clicks.id (primary key)."""
    return secrets.token_urlsafe(16)[:_CLICK_ID_LEN]


def _extra_sub_ids_json(context: dict) -> str | None:
    extra = {
        f"sub_id_{i}": context[f"sub_id_{i}"]
        for i in range(4, 31)
        if context.get(f"sub_id_{i}")
    }
    if not extra:
        return None
    return json.dumps(extra, ensure_ascii=False)


def substitute_macros(url: str, click_id: str, context: dict) -> str:
    """Replace placeholders in an offer/landing/postback URL."""
    from opentracker.core.placeholders import substitute
    return substitute(url, click_id, context)


def build_click_context(
    *,
    campaign_id: int,
    params: dict[str, str],
    ip: str | None,
    user_agent: str | None,
    accept_language: str | None,
    referer: str | None,
    cookie_hash: str | None = None,
) -> dict[str, Any]:
    """Run detection and assemble the flat context the filter engine reads.

    This is the single source of truth for every dimension a stream filter or
    a report can group by. We compute geo/device/bot once and reuse the result
    both for filtering and for the persisted click row.
    """
    geo = geoip.detect(ip)
    dev = device.detect(user_agent, accept_language)
    bot_result = bot.detect(user_agent, ip, geo=geo)

    now = utcnow()
    # Day-of-week: Monday=0 .. Sunday=6 (Python convention; filter value uses
    # the same numbering, matching cron-style schedules).
    ctx: dict[str, Any] = {
        # Source attribution (passed-through params).
        "source": params.get("source"),
        "keyword": params.get("keyword"),
        "creative": params.get("creative"),
        "external_id": params.get("external_id"),
        # Geo.
        "country": geo.get("country"),
        "region": geo.get("region"),
        "city": geo.get("city"),
        "isp": geo.get("isp"),
        "asn": geo.get("asn"),
        "connection_type": geo.get("connection_type"),
        "is_anonymous_proxy": geo.get("is_anonymous_proxy"),
        "is_anonymous": geo.get("is_anonymous"),
        "timezone": geo.get("timezone"),
        # Device.
        "device_type": dev["device_type"],
        "brand": dev["brand"],
        "model": dev["model"],
        "os": dev["os"],
        "os_version": dev["os_version"],
        "browser": dev["browser"],
        "browser_version": dev["browser_version"],
        "language": dev["language"],
        "ua": user_agent,
        "ip": ip,
        "referer": referer,
        # Schedule.
        "hour": now.hour,
        "dow": now.weekday(),
        # Bot / uniqueness.
        "is_bot": bot_result["is_bot"],
        "bot_reason": bot_result["bot_reason"],
        "cookie_hash": cookie_hash,
    }
    for i in range(1, 31):
        key = f"sub_id_{i}"
        if key in params:
            ctx[key] = params[key]
    return ctx


def _table(connection: Connection, name: str):
    return connection.engine._opentracker_metadata.tables[name]


def _ua_hash(user_agent: str | None, ip: str | None) -> str | None:
    if not user_agent and not ip:
        return None
    raw = f"{ip or ''}|{user_agent or ''}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


def find_visitor_id(
    connection: Connection,
    *,
    ip: str | None,
    user_agent: str | None,
    cookie_hash: str | None,
) -> str | None:
    """Read-only visitor lookup by cookie or ip+ua (no row creation)."""
    visitors = _table(connection, "visitors")
    if cookie_hash:
        row = connection.execute(
            select(visitors.c.id).where(visitors.c.cookie_hash == cookie_hash).limit(1)
        ).first()
        if row:
            return row[0]
    ua_hash = _ua_hash(user_agent, ip)
    if ip:
        row = connection.execute(
            select(visitors.c.id).where(
                (visitors.c.ip == ip) & (visitors.c.ua_hash == ua_hash)
            ).limit(1)
        ).first()
        if row:
            return row[0]
    return None


def peek_uniqueness_flags(
    connection: Connection,
    *,
    ip: str | None,
    user_agent: str | None,
    cookie_hash: str | None,
    campaign_id: int,
    stream_id: int | None = None,
) -> dict[str, bool]:
    """Return uniqueness flags for stream filters (before the click is recorded)."""
    visitor_id = find_visitor_id(
        connection, ip=ip, user_agent=user_agent, cookie_hash=cookie_hash
    )
    if visitor_id is None:
        return {
            "uniqueness_campaign": True,
            "uniqueness_stream": True,
            "uniqueness_global": True,
        }

    clicks = _table(connection, "clicks")
    global_count = connection.execute(
        select(func.count()).select_from(clicks).where(clicks.c.visitor_id == visitor_id)
    ).scalar() or 0
    campaign_count = connection.execute(
        select(func.count()).select_from(clicks).where(
            clicks.c.visitor_id == visitor_id,
            clicks.c.campaign_id == campaign_id,
        )
    ).scalar() or 0
    stream_unique = True
    if stream_id is not None:
        stream_count = connection.execute(
            select(func.count()).select_from(clicks).where(
                clicks.c.visitor_id == visitor_id,
                clicks.c.stream_id == stream_id,
            )
        ).scalar() or 0
        stream_unique = stream_count == 0

    return {
        "uniqueness_campaign": campaign_count == 0,
        "uniqueness_stream": stream_unique,
        "uniqueness_global": global_count == 0,
    }


def enrich_uniqueness_context(
    connection: Connection,
    context: dict[str, Any],
    *,
    campaign_id: int,
    stream_id: int | None = None,
) -> None:
    """Merge peek_uniqueness_flags() into context for filter evaluation."""
    context.update(peek_uniqueness_flags(
        connection,
        ip=context.get("ip"),
        user_agent=context.get("ua"),
        cookie_hash=context.get("cookie_hash"),
        campaign_id=campaign_id,
        stream_id=stream_id,
    ))


def _resolve_or_create_visitor(
    connection: Connection,
    *,
    click_id: str,
    campaign_id: int,
    ip: str | None,
    user_agent: str | None,
    cookie_hash: str | None,
    country: str | None,
    uniqueness_mode: str,
) -> tuple[str | None, bool]:
    """Return (visitor_id, is_unique) for the click.

    A visitor is resolved by the ``ot_visitor`` cookie first, then by ip+ua_hash
    (the natural device key). Uniqueness is scoped to the campaign (industry
    convention: a visitor is unique once per campaign) and uniqueness_mode
    decides which identity counts:
      - cookie:      unique when no earlier click in the campaign carried this cookie
      - ip:          unique when no earlier click in the campaign came from this ip
      - ip_ua / fingerprint: unique when this ip+ua device has not clicked the campaign

    The visitor row stores the cookie value the browser will hold after this
    click: the incoming cookie, or the new click_id when the web layer is about
    to set ``ot_visitor=<click_id>``.
    """
    visitors = _table(connection, "visitors")
    ua_hash = _ua_hash(user_agent, ip)

    by_cookie = None
    if cookie_hash:
        by_cookie = connection.execute(
            select(visitors.c.id).where(visitors.c.cookie_hash == cookie_hash).limit(1)
        ).first()
    by_device = None
    if ip:
        by_device = connection.execute(
            select(visitors.c.id).where(
                (visitors.c.ip == ip) & (visitors.c.ua_hash == ua_hash)
            ).limit(1)
        ).first()

    is_unique = _is_unique_click(
        connection,
        uniqueness_mode,
        campaign_id=campaign_id,
        ip=ip,
        cookie_visitor_id=by_cookie[0] if by_cookie else None,
        device_visitor_id=by_device[0] if by_device else None,
    )

    existing = by_cookie or by_device
    if existing:
        visitor_id = existing[0]
        update_values: dict[str, Any] = {
            "last_seen_at": utcnow(),
            "click_count": visitors.c.click_count + 1,
        }
        if by_cookie is None:
            # Matched by device only: remember the cookie the browser now holds.
            update_values["cookie_hash"] = cookie_hash or click_id
        connection.execute(
            visitors.update().where(visitors.c.id == visitor_id).values(**update_values)
        )
        return visitor_id, is_unique

    visitor_id = secrets.token_urlsafe(16)[:_CLICK_ID_LEN]
    connection.execute(visitors.insert().values(
        id=visitor_id,
        ip=ip, ua_hash=ua_hash, cookie_hash=cookie_hash or click_id, country=country,
        click_count=1,
    ))
    return visitor_id, is_unique


def _campaign_has_click(connection: Connection, campaign_id: int, condition) -> bool:
    clicks = _table(connection, "clicks")
    row = connection.execute(
        select(clicks.c.id)
        .where((clicks.c.campaign_id == campaign_id) & condition)
        .limit(1)
    ).first()
    return row is not None


def _is_unique_click(
    connection: Connection,
    mode: str,
    *,
    campaign_id: int,
    ip: str | None,
    cookie_visitor_id: str | None,
    device_visitor_id: str | None,
) -> bool:
    """Decide whether this click is unique within the campaign under ``mode``."""
    clicks = _table(connection, "clicks")
    if mode == "cookie":
        if cookie_visitor_id is None:
            return True
        return not _campaign_has_click(
            connection, campaign_id, clicks.c.visitor_id == cookie_visitor_id
        )
    if mode == "ip":
        if not ip:
            return True
        return not _campaign_has_click(connection, campaign_id, clicks.c.ip == ip)
    # ip_ua / fingerprint
    if device_visitor_id is None:
        return True
    return not _campaign_has_click(
        connection, campaign_id, clicks.c.visitor_id == device_visitor_id
    )


def record_click(
    connection: Connection,
    *,
    campaign_id: int,
    stream_id: int | None,
    offer_id: int | None,
    landing_id: int | None,
    context: dict[str, Any],
    occurred_at: datetime | None = None,
    cost_minor: int = 0,
    uniqueness_mode: str = "cookie",
) -> tuple[str, bool]:
    """Persist a click row and update daily aggregates. Returns (click_id, is_unique)."""
    ts = occurred_at or utcnow()
    click_id = generate_click_id()

    visitor_id, is_unique = _resolve_or_create_visitor(
        connection,
        click_id=click_id,
        campaign_id=campaign_id,
        ip=context.get("ip"),
        user_agent=context.get("ua"),
        cookie_hash=context.get("cookie_hash"),
        country=context.get("country"),
        uniqueness_mode=uniqueness_mode,
    )

    # Pack geo + device detection results as JSON blobs the stats layer
    # reads back (country/os/browser/device_type grouping parses these).
    geo_blob = json.dumps({
        "country": context.get("country"),
        "region": context.get("region"),
        "city": context.get("city"),
        "isp": context.get("isp"),
        "asn": context.get("asn"),
        "connection_type": context.get("connection_type"),
        "is_anonymous_proxy": context.get("is_anonymous_proxy"),
        "is_anonymous": context.get("is_anonymous"),
        "timezone": context.get("timezone"),
    }, ensure_ascii=False, default=str)
    device_blob = json.dumps({
        "device_type": context.get("device_type"),
        "brand": context.get("brand"),
        "model": context.get("model"),
        "os": context.get("os"),
        "os_version": context.get("os_version"),
        "browser": context.get("browser"),
        "browser_version": context.get("browser_version"),
        "language": context.get("language"),
    }, ensure_ascii=False, default=str)

    clicks = _table(connection, "clicks")
    connection.execute(clicks.insert().values(
        id=click_id,
        campaign_id=campaign_id,
        stream_id=stream_id,
        offer_id=offer_id,
        landing_id=landing_id,
        visitor_id=visitor_id,
        occurred_at=ts,
        date=ts.date(),
        source=context.get("source"),
        keyword=context.get("keyword"),
        creative=context.get("creative"),
        sub_id_1=context.get("sub_id_1"),
        sub_id_2=context.get("sub_id_2"),
        sub_id_3=context.get("sub_id_3"),
        sub_ids_json=_extra_sub_ids_json(context),
        external_id=context.get("external_id"),
        ip=context.get("ip"),
        geo_json=geo_blob,
        device_json=device_blob,
        user_agent=context.get("ua"),
        referer=context.get("referer"),
        language=context.get("language"),
        is_bot=bool(context.get("is_bot")),
        bot_reason=context.get("bot_reason"),
        is_unique=is_unique,
        cost_minor=cost_minor,
    ))

    _bump_click_totals(
        connection,
        date_=ts.date(),
        campaign_id=campaign_id,
        stream_id=stream_id,
        is_bot=bool(context.get("is_bot")),
        is_unique=is_unique,
        cost_minor=cost_minor,
    )
    return click_id, is_unique


def _bump_click_totals(
    connection: Connection,
    *,
    date_,
    campaign_id: int,
    stream_id: int | None,
    is_bot: bool,
    is_unique: bool,
    cost_minor: int,
) -> None:
    """Increment stats_clicks_daily (open-erp reg_*_totals style)."""
    totals = _table(connection, "stats_clicks_daily")
    row = connection.execute(
        select(totals.c.id).where(
            totals.c.date == date_,
            totals.c.campaign_id == campaign_id,
            (
                totals.c.stream_id == stream_id
                if stream_id is not None
                else totals.c.stream_id.is_(None)
            ),
        ).limit(1)
    ).first()

    if row:
        rid = row._mapping["id"]
        connection.execute(totals.update().where(totals.c.id == rid).values(
            clicks=totals.c.clicks + 1,
            unique_clicks=totals.c.unique_clicks + (1 if is_unique else 0),
            bots=totals.c.bots + (1 if is_bot else 0),
            cost_minor=totals.c.cost_minor + cost_minor,
        ))
    else:
        connection.execute(totals.insert().values(
            date=date_,
            campaign_id=campaign_id,
            stream_id=stream_id,
            clicks=1,
            unique_clicks=1 if is_unique else 0,
            bots=1 if is_bot else 0,
            cost_minor=cost_minor,
        ))
