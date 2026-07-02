from __future__ import annotations

import json

import pytest
from sqlalchemy import func, select


@pytest.fixture(scope="module")
def app():
    from opentracker.web.app import create_app
    return create_app()


@pytest.fixture()
def conn(app):
    return app.state.engine


def _run(engine, fn):
    from opentracker.db import transaction
    with transaction(engine) as c:
        return fn(c)


def _query(engine, fn):
    from opentracker.db import transaction
    with transaction(engine) as c:
        return fn(c)


def _setup_filtered_campaign(conn):
    m = conn.engine._opentracker_metadata
    for tname in (
        "traffic_logs", "conversions", "clicks", "stats_clicks_daily",
        "stats_conversions_daily", "visitors", "cmp_stream_filters",
        "cmp_stream_targets", "cmp_streams", "cmp_campaigns",
        "cat_group_items", "cat_groups", "cat_landings", "cat_offers",
        "cat_affiliate_networks", "cat_traffic_sources",
    ):
        conn.execute(m.tables[tname].delete())

    net_id = conn.execute(m.tables["cat_affiliate_networks"].insert().values(
        name="Net", slug="net", offer_url_param="sub_id_1",
    )).inserted_primary_key[0]
    offer_ru = conn.execute(m.tables["cat_offers"].insert().values(
        name="RU Offer", affiliate_network_id=net_id,
        url="https://ru.example.com", payout_minor=1000, currency="USD",
    )).inserted_primary_key[0]
    offer_us = conn.execute(m.tables["cat_offers"].insert().values(
        name="US Offer", affiliate_network_id=net_id,
        url="https://us.example.com", payout_minor=1000, currency="USD",
    )).inserted_primary_key[0]
    cid = conn.execute(m.tables["cmp_campaigns"].insert().values(
        name="Geo", slug="geo-log", is_active=True, default_action="404",
    )).inserted_primary_key[0]
    ru_sid = conn.execute(m.tables["cmp_streams"].insert().values(
        campaign_id=cid, name="RU only", position=0, mode="without_rotation",
        output_type="offer", offer_id=offer_ru, is_active=True,
    )).inserted_primary_key[0]
    conn.execute(m.tables["cmp_stream_filters"].insert().values(
        stream_id=ru_sid, position=0, field="country", op="in",
        value=json.dumps(["RU"]), is_negate=False,
    ))
    fallback_sid = conn.execute(m.tables["cmp_streams"].insert().values(
        campaign_id=cid, name="Catch-all", position=1, mode="without_rotation",
        output_type="offer", offer_id=offer_us, is_active=True, stream_type="default",
    )).inserted_primary_key[0]
    return cid, ru_sid, fallback_sid, offer_ru, offer_us


def test_traffic_log_records_filter_rejection(app, conn):
    from fastapi.testclient import TestClient

    setup = _run(conn, _setup_filtered_campaign)
    cid, ru_sid, fallback_sid, _offer_ru, _offer_us = setup
    with TestClient(app) as client:
        r = client.get(
            "/click/geo-log?dry_run=1&log=1&country=US",
            headers={"User-Agent": "Mozilla/5.0 Chrome/120"},
        )
    assert r.status_code == 200
    data = r.json()
    assert data["dry_run"] is True
    assert data["click_id"] is None
    assert data["stream_id"] == fallback_sid
    log_text = "\n".join(data["log"])
    assert f"Checking stream #{ru_sid}" in log_text
    assert "rejected" in log_text
    assert f"Stream #{fallback_sid}" in log_text

    n_clicks = _query(conn, lambda c: c.execute(
        select(func.count()).select_from(c.engine._opentracker_metadata.tables["clicks"])
    ).scalar())
    assert n_clicks == 0

    n_logs = _query(conn, lambda c: c.execute(
        select(func.count()).select_from(c.engine._opentracker_metadata.tables["traffic_logs"])
        .where(c.engine._opentracker_metadata.tables["traffic_logs"].c.campaign_id == cid)
    ).scalar())
    assert n_logs == 1


def test_traffic_log_accepts_matching_country(app, conn):
    from fastapi.testclient import TestClient

    setup = _run(conn, _setup_filtered_campaign)
    _cid, ru_sid, _fallback_sid, _offer_ru, _offer_us = setup
    with TestClient(app) as client:
        r = client.get(
            "/click/geo-log?dry_run=1&country=RU",
            headers={"User-Agent": "Mozilla/5.0 Chrome/120"},
        )
    data = r.json()
    assert data["stream_id"] == ru_sid
    assert any(f"Stream #{ru_sid}" in line and "accepted" in line for line in data["log"])


def test_resolve_stream_with_traffic_log_unit(conn):
    from opentracker.core.streams import resolve_stream
    from opentracker.core.traffic_log import TrafficLog

    setup = _run(conn, _setup_filtered_campaign)
    cid, ru_sid, _fallback_sid, _offer_ru, _offer_us = setup
    log = TrafficLog()
    resolution = _run(
        conn,
        lambda c: resolve_stream(
            c, cid, {"hour": 12, "dow": 3, "country": "RU"}, traffic_log=log,
        ),
    )
    assert resolution.stream_id == ru_sid
    lines = log.to_list()
    assert any("eligible" in line for line in lines)
    assert any("accepted" in line for line in lines)


def test_cap_logged_in_traffic_log(conn):
    from opentracker.core.streams import resolve_stream
    from opentracker.core.traffic_log import TrafficLog

    setup = _run(conn, lambda c: _setup_visitor_cap_for_log(c))
    cid, capped_sid, fallback_sid = setup
    log = TrafficLog()
    resolution = _run(
        conn,
        lambda c: resolve_stream(c, cid, {"hour": 12, "dow": 3}, traffic_log=log),
    )
    assert resolution.stream_id == fallback_sid
    log_text = "\n".join(log.to_list())
    assert f"Checking stream #{capped_sid}" in log_text
    assert "cap" in log_text


def _setup_visitor_cap_for_log(conn):
    m = conn.engine._opentracker_metadata
    for tname in (
        "traffic_logs", "conversions", "clicks", "stats_clicks_daily",
        "stats_conversions_daily", "visitors", "cmp_stream_filters",
        "cmp_stream_targets", "cmp_streams", "cmp_campaigns",
        "cat_offers", "cat_affiliate_networks", "cat_traffic_sources",
        "cat_group_items", "cat_groups", "cat_landings",
    ):
        conn.execute(m.tables[tname].delete())

    from datetime import date, datetime

    net_id = conn.execute(m.tables["cat_affiliate_networks"].insert().values(
        name="Net", slug="net", offer_url_param="sub_id_1",
    )).inserted_primary_key[0]
    offer_id = conn.execute(m.tables["cat_offers"].insert().values(
        name="Off", affiliate_network_id=net_id,
        url="https://offer.example.com", payout_minor=1000, currency="USD",
    )).inserted_primary_key[0]
    cid = conn.execute(m.tables["cmp_campaigns"].insert().values(
        name="Cap", slug="cap-log", is_active=True, default_action="404",
    )).inserted_primary_key[0]
    capped_sid = conn.execute(m.tables["cmp_streams"].insert().values(
        campaign_id=cid, name="Capped", position=0, mode="without_rotation",
        output_type="offer", offer_id=offer_id, cap_visitors=1, cap_period="total",
        is_active=True,
    )).inserted_primary_key[0]
    fallback_sid = conn.execute(m.tables["cmp_streams"].insert().values(
        campaign_id=cid, name="Fallback", position=1, mode="without_rotation",
        output_type="action", action="text", stream_type="default", is_active=True,
    )).inserted_primary_key[0]
    visitor_id = "visitor-cap-log-01"
    conn.execute(m.tables["visitors"].insert().values(
        id=visitor_id, ip="9.9.9.9", ua_hash="abc", click_count=1,
    ))
    conn.execute(m.tables["clicks"].insert().values(
        id="click-cap-log-1", campaign_id=cid, stream_id=capped_sid,
        offer_id=offer_id, visitor_id=visitor_id,
        occurred_at=datetime(2026, 1, 1, 10, 0, 0),
        date=date(2026, 1, 1), is_bot=False, is_unique=True, cost_minor=0,
    ))
    return cid, capped_sid, fallback_sid
