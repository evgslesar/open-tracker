from __future__ import annotations

import json
from datetime import date, datetime

import pytest

from opentracker.db import transaction


def _ua_hash(user_agent: str | None, ip: str | None) -> str | None:
    import hashlib
    if not user_agent and not ip:
        return None
    raw = f"{ip or ''}|{user_agent or ''}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


@pytest.fixture(scope="module")
def engine():
    from opentracker.web.app import create_app
    return create_app().state.engine


def _run(engine, fn):
    with transaction(engine) as conn:
        return fn(conn)


def _setup_unique_campaign_filter(conn):
    m = conn.engine._opentracker_metadata
    for tname in (
        "conversions", "clicks", "stats_clicks_daily", "stats_conversions_daily",
        "visitors", "cmp_stream_filters", "cmp_stream_targets", "cmp_streams",
        "cmp_campaigns", "cat_group_items", "cat_groups", "cat_landings",
        "cat_offers", "cat_affiliate_networks", "cat_traffic_sources",
    ):
        conn.execute(m.tables[tname].delete())

    net_id = conn.execute(m.tables["cat_affiliate_networks"].insert().values(
        name="Net", slug="net", offer_url_param="sub_id_1",
    )).inserted_primary_key[0]
    offer_unique = conn.execute(m.tables["cat_offers"].insert().values(
        name="Unique Offer", affiliate_network_id=net_id,
        url="https://unique.example.com", payout_minor=1000, currency="USD",
    )).inserted_primary_key[0]
    offer_repeat = conn.execute(m.tables["cat_offers"].insert().values(
        name="Repeat Offer", affiliate_network_id=net_id,
        url="https://repeat.example.com", payout_minor=1000, currency="USD",
    )).inserted_primary_key[0]
    cid = conn.execute(m.tables["cmp_campaigns"].insert().values(
        name="Unique", slug="unique-filter", is_active=True, default_action="404",
    )).inserted_primary_key[0]
    unique_sid = conn.execute(m.tables["cmp_streams"].insert().values(
        campaign_id=cid, name="Unique only", position=0, stream_type="regular",
        mode="without_rotation", output_type="offer", offer_id=offer_unique,
        is_active=True,
    )).inserted_primary_key[0]
    conn.execute(m.tables["cmp_stream_filters"].insert().values(
        stream_id=unique_sid, position=0, field="uniqueness", op="eq",
        value=json.dumps("unique:campaign"), is_negate=False,
    ))
    repeat_sid = conn.execute(m.tables["cmp_streams"].insert().values(
        campaign_id=cid, name="Repeat", position=1, stream_type="default",
        mode="without_rotation", output_type="offer", offer_id=offer_repeat,
        is_active=True,
    )).inserted_primary_key[0]

    visitors = m.tables["visitors"]
    clicks = m.tables["clicks"]
    visitor_id = "visitor-uniq-filter"
    ua = "Mozilla/5.0"
    ip = "8.8.8.8"
    conn.execute(visitors.insert().values(
        id=visitor_id, ip=ip, ua_hash=_ua_hash(ua, ip), click_count=1,
    ))
    conn.execute(clicks.insert().values(
        id="click-uniq-1", campaign_id=cid, stream_id=unique_sid,
        offer_id=offer_unique, visitor_id=visitor_id,
        occurred_at=datetime(2026, 1, 1, 10, 0, 0),
        date=date(2026, 1, 1), is_bot=False, is_unique=True, cost_minor=0,
    ))
    return cid, unique_sid, repeat_sid, offer_unique, offer_repeat, ip, ua


def test_uniqueness_filter_routes_repeat_visitor_to_default(engine):
    from opentracker.core.streams import resolve_stream

    setup = _run(engine, _setup_unique_campaign_filter)
    cid, unique_sid, repeat_sid, offer_unique, offer_repeat, ip, ua = setup
    context = {
        "hour": 12, "dow": 3, "ip": ip, "ua": ua,
    }

    resolution = _run(engine, lambda c: resolve_stream(c, cid, context))
    assert resolution.stream_id == repeat_sid
    assert resolution.offer_id == offer_repeat

    new_visitor_ctx = {
        "hour": 12, "dow": 3, "ip": "1.1.1.1", "ua": "Mozilla/5.0",
    }
    resolution_new = _run(engine, lambda c: resolve_stream(c, cid, new_visitor_ctx))
    assert resolution_new.stream_id == unique_sid
    assert resolution_new.offer_id == offer_unique
