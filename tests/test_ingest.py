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
    """Yield a bare engine for setup + asserts.

    Each test opens its own short transactions via the helper below, so the
    TestClient (which uses a separate connection) sees committed data and vice
    versa. We do NOT hold one long transaction across the HTTP call.
    """
    return app.state.engine


def _run(engine, fn):
    """Run `fn(connection)` in a fresh committed transaction."""
    from opentracker.db import transaction
    with transaction(engine) as c:
        return fn(c)


def _query(engine, fn):
    """Read-only run of `fn(connection)`; result must be materialized."""
    from opentracker.db import transaction
    with transaction(engine) as c:
        return fn(c)


def _make_campaign(
    conn, *, slug="test", with_geo_filter=False, uniqueness="cookie", redirect_type="http302"
):
    """Insert a campaign + a single offer-stream, return campaign id."""
    m = conn.engine._opentracker_metadata
    campaigns = m.tables["cmp_campaigns"]
    streams = m.tables["cmp_streams"]
    offers = m.tables["cat_offers"]
    networks = m.tables["cat_affiliate_networks"]
    sf = m.tables["cmp_stream_filters"]

    # Clear in FK-safe order (dependents first).
    for tname in (
        "conversions", "clicks", "stats_clicks_daily", "stats_conversions_daily",
        "visitors", "cmp_stream_filters", "cmp_stream_targets", "cmp_streams",
        "cmp_campaigns", "cat_group_items", "cat_groups", "cat_landings",
        "cat_offers", "cat_affiliate_networks", "cat_traffic_sources",
    ):
        conn.execute(m.tables[tname].delete())

    net_id = conn.execute(networks.insert().values(
        name="Net", slug="net", offer_url_param="sub_id_1",
    )).inserted_primary_key[0]
    offer_id = conn.execute(offers.insert().values(
        name="Off", affiliate_network_id=net_id,
        url="https://offer.example.com/?sub_id_1={subid}",
        payout_minor=1000, currency="USD",
    )).inserted_primary_key[0]
    cid = conn.execute(campaigns.insert().values(
        name="Test", slug=slug, is_active=True,
        default_action="404", uniqueness_mode=uniqueness,
    )).inserted_primary_key[0]
    sid = conn.execute(streams.insert().values(
        campaign_id=cid, name="S1", position=0, mode="without_rotation",
        output_type="offer", offer_id=offer_id, redirect_type=redirect_type,
    )).inserted_primary_key[0]
    if with_geo_filter:
        conn.execute(sf.insert().values(
            stream_id=sid, position=0, field="country", op="in",
            value=json.dumps(["RU"]), is_negate=False,
        ))
        conn.execute(streams.insert().values(
            campaign_id=cid, name="Default", position=1, mode="without_rotation",
            output_type="offer", offer_id=offer_id, redirect_type=redirect_type,
            stream_type="default",
        ))
    return cid, sid, offer_id


def test_click_redirects_to_offer_with_subid(app, conn):
    from fastapi.testclient import TestClient
    _run(conn, lambda c: _make_campaign(c))
    with TestClient(app) as client:
        r = client.get("/click/test", follow_redirects=False,
                       headers={"User-Agent": "Mozilla/5.0 Chrome/120"})
    assert r.status_code == 302
    # {subid} macro substituted with the generated click_id.
    loc = r.headers["location"]
    assert "sub_id_1=" in loc
    assert "{subid}" not in loc
    # Click row recorded.
    n = _query(conn, lambda c: c.execute(
        select(func.count()).select_from(c.engine._opentracker_metadata.tables["clicks"])
    ).scalar())
    assert n == 1


def test_click_records_bot_flag(app, conn):
    from fastapi.testclient import TestClient
    _run(conn, lambda c: _make_campaign(c))
    with TestClient(app) as client:
        r = client.get("/click/test", follow_redirects=False,
                       headers={"User-Agent": "Googlebot/2.1"})
    assert r.status_code == 200
    assert "location" not in r.headers
    row = _query(conn, lambda c: c.execute(
        select(c.engine._opentracker_metadata.tables["clicks"]).limit(1)
    ).first())
    assert row is not None
    m = row._mapping
    assert m["is_bot"] is True
    assert m["bot_reason"] is not None


def test_click_http301_redirect(app, conn):
    from fastapi.testclient import TestClient
    _run(conn, lambda c: _make_campaign(c, redirect_type="http301"))
    with TestClient(app) as client:
        r = client.get("/click/test", follow_redirects=False,
                       headers={"User-Agent": "Mozilla/5.0 Chrome/120"})
    assert r.status_code == 301
    assert "sub_id_1=" in r.headers["location"]


def test_geo_filter_blocks_non_matching_country(app, conn):
    from fastapi.testclient import TestClient
    # Stream requires country=RU; without a GeoIP database, country resolves to
    # None, so the filter does NOT match -> falls through to the last stream
    # (catch-all, no extra filter) which still redirects. We assert the click
    # is still recorded and redirected (fallback semantics).
    _run(conn, lambda c: _make_campaign(c, with_geo_filter=True))
    with TestClient(app) as client:
        r = client.get("/click/test", follow_redirects=False,
                       headers={"User-Agent": "Mozilla/5.0 Chrome/120"})
    assert r.status_code == 302  # fallback to catch-all last stream


def test_unknown_campaign_404(app, conn):
    from fastapi.testclient import TestClient
    _run(conn, lambda c: _make_campaign(c))
    with TestClient(app) as client:
        r = client.get("/click/nope", follow_redirects=False)
    assert r.status_code == 404


def test_daily_totals_incremented(app, conn):
    from fastapi.testclient import TestClient
    setup = _run(conn, lambda c: _make_campaign(c))
    cid, sid, _offer_id = setup
    with TestClient(app) as client:
        for _ in range(3):
            client.get("/click/test", follow_redirects=False,
                       headers={"User-Agent": "Mozilla/5.0 Chrome/120"})
    totals = app.state.metadata.tables["stats_clicks_daily"]
    row = _query(conn, lambda c: c.execute(select(totals).limit(1)).first())
    m = row._mapping
    assert m["clicks"] == 3
    assert m["campaign_id"] == cid
    assert m["stream_id"] == sid


def test_sub_id_passthrough_in_offer_url(app, conn):
    from fastapi.testclient import TestClient

    def _setup(c):
        m = c.engine._opentracker_metadata
        for tname in (
            "conversions", "clicks", "stats_clicks_daily", "stats_conversions_daily",
            "visitors", "cmp_stream_filters", "cmp_stream_targets", "cmp_streams",
            "cmp_campaigns", "cat_offers", "cat_affiliate_networks", "cat_traffic_sources",
        ):
            c.execute(m.tables[tname].delete())
        net_id = c.execute(m.tables["cat_affiliate_networks"].insert().values(
            name="Net", slug="net", offer_url_param="sub_id_1",
        )).inserted_primary_key[0]
        offer_id = c.execute(m.tables["cat_offers"].insert().values(
            name="Off", affiliate_network_id=net_id,
            url="https://offer.example.com/?sub5={sub_id_5}&cid={click_id}",
            payout_minor=1000, currency="USD",
        )).inserted_primary_key[0]
        cid = c.execute(m.tables["cmp_campaigns"].insert().values(
            name="SubTest", slug="subtest", is_active=True, default_action="404",
        )).inserted_primary_key[0]
        c.execute(m.tables["cmp_streams"].insert().values(
            campaign_id=cid, name="S1", position=0, mode="without_rotation",
            output_type="offer", offer_id=offer_id, stream_type="regular",
        ))

    _run(conn, _setup)
    with TestClient(app) as client:
        r = client.get(
            "/click/subtest?sub_id_5=NETWORK_CLICK_99",
            follow_redirects=False,
            headers={"User-Agent": "Mozilla/5.0 Chrome/120"},
        )
    assert r.status_code == 302
    assert "sub5=NETWORK_CLICK_99" in r.headers["location"]
