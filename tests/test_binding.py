from __future__ import annotations

from unittest.mock import patch

import pytest

from opentracker.db import transaction


@pytest.fixture(scope="module")
def engine():
    from opentracker.web.app import create_app
    return create_app().state.engine


def _run(engine, fn):
    with transaction(engine) as conn:
        return fn(conn)


def _setup_binding_campaign(conn, *, binding_enabled: bool = True):
    m = conn.engine._opentracker_metadata
    for tname in (
        "cmp_visitor_bindings", "conversions", "clicks", "stats_clicks_daily",
        "stats_conversions_daily", "visitors", "cmp_stream_filters",
        "cmp_stream_targets", "cmp_streams", "cmp_campaigns", "cat_group_items",
        "cat_groups", "cat_landings", "cat_offers", "cat_affiliate_networks",
        "cat_traffic_sources",
    ):
        conn.execute(m.tables[tname].delete())

    net_id = conn.execute(m.tables["cat_affiliate_networks"].insert().values(
        name="Net", slug="net", offer_url_param="sub_id_1",
    )).inserted_primary_key[0]
    offer_a = conn.execute(m.tables["cat_offers"].insert().values(
        name="Offer A", affiliate_network_id=net_id,
        url="https://a.example.com/?id={subid}", payout_minor=1000, currency="USD",
    )).inserted_primary_key[0]
    offer_b = conn.execute(m.tables["cat_offers"].insert().values(
        name="Offer B", affiliate_network_id=net_id,
        url="https://b.example.com/?id={subid}", payout_minor=1000, currency="USD",
    )).inserted_primary_key[0]
    cid = conn.execute(m.tables["cmp_campaigns"].insert().values(
        name="Binding", slug="binding", is_active=True, default_action="404",
        binding_enabled=binding_enabled, cookie_ttl_hours=24,
    )).inserted_primary_key[0]
    sid = conn.execute(m.tables["cmp_streams"].insert().values(
        campaign_id=cid, name="S1", position=0, mode="without_rotation",
        output_type="offer", offer_id=offer_a,
    )).inserted_primary_key[0]
    conn.execute(m.tables["cmp_stream_targets"].insert().values(
        stream_id=sid, target_type="offer", offer_id=offer_a, weight=100, position=0,
    ))
    conn.execute(m.tables["cmp_stream_targets"].insert().values(
        stream_id=sid, target_type="offer", offer_id=offer_b, weight=0, position=1,
    ))
    return offer_a, offer_b


def _ingest(engine, *, cookie_hash=None, ip="10.0.0.1"):
    from opentracker.core.ingest import SyncIngestor

    with transaction(engine) as conn:
        return SyncIngestor().handle(
            conn,
            campaign_slug="binding",
            params={},
            ip=ip,
            user_agent="Mozilla/5.0 BindingTest",
            accept_language="en",
            referer=None,
            cookie_hash=cookie_hash,
        )


def test_binding_returns_same_offer_on_return_visit(engine):
    offer_a, offer_b = _run(engine, lambda c: _setup_binding_campaign(c, binding_enabled=True))
    targets = [
        {"target_type": "offer", "offer_id": offer_a, "landing_id": None, "weight": 100},
        {"target_type": "offer", "offer_id": offer_b, "landing_id": None, "weight": 0},
    ]

    with patch("opentracker.core.streams.random.choices", return_value=[targets[1]]):
        first = _ingest(engine)
    assert first.status == "redirect"
    assert first.target_url and "b.example.com" in first.target_url
    assert first.click_id

    with patch("opentracker.core.streams.random.choices", return_value=[targets[0]]):
        second = _ingest(engine, cookie_hash=first.click_id, ip="10.0.0.1")
    assert second.status == "redirect"
    assert second.target_url and "b.example.com" in second.target_url


def test_binding_disabled_picks_by_weight_each_visit(engine):
    offer_a, offer_b = _run(engine, lambda c: _setup_binding_campaign(c, binding_enabled=False))
    targets = [
        {"target_type": "offer", "offer_id": offer_a, "landing_id": None, "weight": 100},
        {"target_type": "offer", "offer_id": offer_b, "landing_id": None, "weight": 0},
    ]

    with patch("opentracker.core.streams.random.choices", return_value=[targets[0]]):
        first = _ingest(engine)
    assert first.target_url and "a.example.com" in first.target_url

    with patch("opentracker.core.streams.random.choices", return_value=[targets[1]]):
        second = _ingest(engine, cookie_hash=first.click_id, ip="10.0.0.1")
    assert second.target_url and "b.example.com" in second.target_url


def test_binding_zero_weight_offer_still_served(engine):
    offer_a, offer_b = _run(engine, lambda c: _setup_binding_campaign(c, binding_enabled=True))
    targets = [
        {"target_type": "offer", "offer_id": offer_a, "landing_id": None, "weight": 100},
        {"target_type": "offer", "offer_id": offer_b, "landing_id": None, "weight": 0},
    ]

    with patch("opentracker.core.streams.random.choices", return_value=[targets[1]]):
        first = _ingest(engine)
    assert "b.example.com" in (first.target_url or "")

    with patch("opentracker.core.streams.random.choices") as mock_choices:
        mock_choices.side_effect = AssertionError("random pick should not run when bound")
        second = _ingest(engine, cookie_hash=first.click_id, ip="10.0.0.1")
    assert "b.example.com" in (second.target_url or "")
