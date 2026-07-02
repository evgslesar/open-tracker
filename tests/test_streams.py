from __future__ import annotations

import json
from datetime import date, datetime
from unittest.mock import patch

import pytest
from sqlalchemy import select

from opentracker.db import transaction


@pytest.fixture(scope="module")
def engine():
    from opentracker.web.app import create_app
    return create_app().state.engine


def _run(engine, fn):
    with transaction(engine) as conn:
        return fn(conn)


def _setup_weighted_targets(conn):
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
    offer_a = conn.execute(m.tables["cat_offers"].insert().values(
        name="Offer A", affiliate_network_id=net_id,
        url="https://a.example.com", payout_minor=1000, currency="USD",
    )).inserted_primary_key[0]
    offer_b = conn.execute(m.tables["cat_offers"].insert().values(
        name="Offer B", affiliate_network_id=net_id,
        url="https://b.example.com", payout_minor=1000, currency="USD",
    )).inserted_primary_key[0]
    cid = conn.execute(m.tables["cmp_campaigns"].insert().values(
        name="Weighted", slug="weighted", is_active=True, default_action="404",
    )).inserted_primary_key[0]
    sid = conn.execute(m.tables["cmp_streams"].insert().values(
        campaign_id=cid, name="S1", position=0, mode="without_rotation",
        output_type="offer", offer_id=offer_a,
    )).inserted_primary_key[0]
    conn.execute(m.tables["cmp_stream_targets"].insert().values(
        stream_id=sid, target_type="offer", offer_id=offer_a, weight=100, position=0,
    ))
    conn.execute(m.tables["cmp_stream_targets"].insert().values(
        stream_id=sid, target_type="offer", offer_id=offer_b, weight=1, position=1,
    ))
    return cid, sid, offer_a, offer_b


def test_stream_targets_weighted_pick(engine):
    from opentracker.core.streams import _pick_stream_target

    targets = [
        {"target_type": "offer", "offer_id": 10, "landing_id": None, "weight": 100},
        {"target_type": "offer", "offer_id": 20, "landing_id": None, "weight": 1},
    ]
    with patch("opentracker.core.streams.random.choices", return_value=[targets[0]]):
        with transaction(engine) as conn:
            offer_id, landing_id = _pick_stream_target(conn, targets)
    assert offer_id == 10
    assert landing_id is None


def test_resolve_stream_uses_weighted_targets(engine):
    from opentracker.core.streams import resolve_stream

    setup = _run(engine, _setup_weighted_targets)
    _cid, _sid, offer_a, offer_b = setup
    context = {"hour": 12, "dow": 3, "ip": "1.2.3.4", "ua": "Mozilla/5.0"}

    with patch("opentracker.core.streams.random.choices") as mock_choices:
        mock_choices.return_value = [
            {"target_type": "offer", "offer_id": offer_b, "landing_id": None, "weight": 1},
        ]
        resolution = _run(
            engine,
            lambda c: resolve_stream(c, setup[0], context),
        )
    assert resolution.offer_id == offer_b


def _setup_visitor_cap(conn):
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
    offer_id = conn.execute(m.tables["cat_offers"].insert().values(
        name="Off", affiliate_network_id=net_id,
        url="https://offer.example.com", payout_minor=1000, currency="USD",
    )).inserted_primary_key[0]
    cid = conn.execute(m.tables["cmp_campaigns"].insert().values(
        name="Cap", slug="cap", is_active=True, default_action="404",
    )).inserted_primary_key[0]
    capped_sid = conn.execute(m.tables["cmp_streams"].insert().values(
        campaign_id=cid, name="Capped", position=0, mode="without_rotation",
        output_type="offer", offer_id=offer_id, cap_visitors=1, cap_period="total",
    )).inserted_primary_key[0]
    fallback_sid = conn.execute(m.tables["cmp_streams"].insert().values(
        campaign_id=cid, name="Fallback", position=1, mode="without_rotation",
        output_type="action", action="text", stream_type="default",
    )).inserted_primary_key[0]

    visitors = m.tables["visitors"]
    clicks = m.tables["clicks"]
    visitor_id = "visitor-cap-test-01"
    conn.execute(visitors.insert().values(
        id=visitor_id, ip="9.9.9.9", ua_hash="abc", click_count=1,
    ))
    conn.execute(clicks.insert().values(
        id="click-cap-1", campaign_id=cid, stream_id=capped_sid,
        offer_id=offer_id, visitor_id=visitor_id,
        occurred_at=datetime(2026, 1, 1, 10, 0, 0),
        date=date(2026, 1, 1), is_bot=False, is_unique=True, cost_minor=0,
    ))
    return cid, capped_sid, fallback_sid


def test_cap_visitors_skips_capped_stream(engine):
    from opentracker.core.streams import resolve_stream

    setup = _run(engine, _setup_visitor_cap)
    cid, capped_sid, fallback_sid = setup
    context = {"hour": 12, "dow": 3}

    resolution = _run(engine, lambda c: resolve_stream(c, cid, context))
    assert resolution.stream_id == fallback_sid
    assert resolution.action == "text"

    capped = _run(engine, lambda c: (
        c.execute(
            select(c.engine._opentracker_metadata.tables["cmp_streams"])
            .where(c.engine._opentracker_metadata.tables["cmp_streams"].c.id == capped_sid)
        ).first()
    ))
    from opentracker.core.streams import _stream_under_cap, utcnow_date

    under_cap = _run(
        engine,
        lambda c: _stream_under_cap(c, capped, utcnow_date()),
    )
    assert under_cap is False


def _setup_forced_intercept(conn):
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
    offer_regular = conn.execute(m.tables["cat_offers"].insert().values(
        name="Regular Offer", affiliate_network_id=net_id,
        url="https://regular.example.com", payout_minor=1000, currency="USD",
    )).inserted_primary_key[0]
    offer_forced = conn.execute(m.tables["cat_offers"].insert().values(
        name="Forced Offer", affiliate_network_id=net_id,
        url="https://forced.example.com", payout_minor=1000, currency="USD",
    )).inserted_primary_key[0]
    cid = conn.execute(m.tables["cmp_campaigns"].insert().values(
        name="Forced", slug="forced-test", is_active=True, default_action="404",
    )).inserted_primary_key[0]
    regular_sid = conn.execute(m.tables["cmp_streams"].insert().values(
        campaign_id=cid, name="Regular US", position=0, stream_type="regular",
        mode="without_rotation", output_type="offer", offer_id=offer_regular,
        is_active=True,
    )).inserted_primary_key[0]
    conn.execute(m.tables["cmp_stream_filters"].insert().values(
        stream_id=regular_sid, position=0, field="country", op="in",
        value=json.dumps(["US"]), is_negate=False,
    ))
    forced_sid = conn.execute(m.tables["cmp_streams"].insert().values(
        campaign_id=cid, name="Forced RU", position=5, stream_type="forced",
        mode="without_rotation", output_type="offer", offer_id=offer_forced,
        is_active=True,
    )).inserted_primary_key[0]
    conn.execute(m.tables["cmp_stream_filters"].insert().values(
        stream_id=forced_sid, position=0, field="country", op="in",
        value=json.dumps(["RU"]), is_negate=False,
    ))
    return cid, regular_sid, forced_sid, offer_regular, offer_forced


def test_forced_stream_intercepts_before_regular(engine):
    from opentracker.core.streams import resolve_stream

    setup = _run(engine, _setup_forced_intercept)
    cid, regular_sid, forced_sid, _offer_regular, offer_forced = setup

    resolution = _run(
        engine,
        lambda c: resolve_stream(c, cid, {"hour": 12, "dow": 3, "country": "RU"}),
    )
    assert resolution.stream_id == forced_sid
    assert resolution.offer_id == offer_forced

    resolution_us = _run(
        engine,
        lambda c: resolve_stream(c, cid, {"hour": 12, "dow": 3, "country": "US"}),
    )
    assert resolution_us.stream_id == regular_sid


def _setup_or_source_filter(conn):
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
    offer_id = conn.execute(m.tables["cat_offers"].insert().values(
        name="Social Offer", affiliate_network_id=net_id,
        url="https://social.example.com", payout_minor=1000, currency="USD",
    )).inserted_primary_key[0]
    cid = conn.execute(m.tables["cmp_campaigns"].insert().values(
        name="Social", slug="social-or", is_active=True, default_action="404",
    )).inserted_primary_key[0]
    social_sid = conn.execute(m.tables["cmp_streams"].insert().values(
        campaign_id=cid, name="Facebook OR Instagram", position=0,
        stream_type="regular", mode="without_rotation", output_type="offer",
        offer_id=offer_id, is_active=True, filter_logic="or",
    )).inserted_primary_key[0]
    conn.execute(m.tables["cmp_stream_filters"].insert().values(
        stream_id=social_sid, position=0, field="source", op="eq",
        value=json.dumps("facebook"), is_negate=False,
    ))
    conn.execute(m.tables["cmp_stream_filters"].insert().values(
        stream_id=social_sid, position=1, field="source", op="eq",
        value=json.dumps("instagram"), is_negate=False,
    ))
    fallback_sid = conn.execute(m.tables["cmp_streams"].insert().values(
        campaign_id=cid, name="Default", position=1, stream_type="default",
        mode="without_rotation", output_type="action", action="text",
        is_active=True,
    )).inserted_primary_key[0]
    return cid, social_sid, fallback_sid, offer_id


def test_or_filter_facebook_or_instagram(engine):
    from opentracker.core.streams import resolve_stream

    setup = _run(engine, _setup_or_source_filter)
    cid, social_sid, fallback_sid, offer_id = setup
    base = {"hour": 12, "dow": 3}

    for source in ("facebook", "instagram"):
        resolution = _run(
            engine,
            lambda c, s=source: resolve_stream(c, cid, {**base, "source": s}),
        )
        assert resolution.stream_id == social_sid
        assert resolution.offer_id == offer_id

    resolution = _run(
        engine,
        lambda c: resolve_stream(c, cid, {**base, "source": "twitter"}),
    )
    assert resolution.stream_id == fallback_sid
