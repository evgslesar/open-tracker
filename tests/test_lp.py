from __future__ import annotations

import pytest
from sqlalchemy import select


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


def _seed_landing_campaign(conn, slug="lp-test"):
    """Campaign whose stream points at an offer, for LP-API testing."""
    m = conn.engine._opentracker_metadata
    for tname in (
        "conversions", "clicks", "stats_clicks_daily", "stats_conversions_daily",
        "visitors", "cmp_stream_filters", "cmp_streams", "cmp_campaigns",
        "cat_landings", "cat_offers", "cat_affiliate_networks",
    ):
        conn.execute(m.tables[tname].delete())
    net_id = conn.execute(m.tables["cat_affiliate_networks"].insert().values(
        name="N", slug="n", offer_url_param="sub_id_1",
    )).inserted_primary_key[0]
    offer_id = conn.execute(m.tables["cat_offers"].insert().values(
        name="Off", affiliate_network_id=net_id,
        url="https://merchant.example.com/?aff=me&sub_id_1={subid}",
        payout_minor=1000, currency="USD",
    )).inserted_primary_key[0]
    cid = conn.execute(m.tables["cmp_campaigns"].insert().values(
        name="LP", slug=slug, is_active=True, uniqueness_mode="cookie",
    )).inserted_primary_key[0]
    sid = conn.execute(m.tables["cmp_streams"].insert().values(
        campaign_id=cid, name="S", position=0, output_type="offer",
        offer_id=offer_id, redirect_type="http302",
    )).inserted_primary_key[0]
    return cid, sid, offer_id


def test_lp_register_click_creates_click_and_returns_id(app, conn):
    from opentracker.core.landings import lp_register_click
    _run(conn, lambda c: _seed_landing_campaign(c))
    click_id = _run(conn, lambda c: lp_register_click(
        c, campaign_slug="lp-test",
        params={"source": "native", "keyword": "kw"},
        ip="203.0.113.7",
        user_agent="Mozilla/5.0 Chrome/121",
        accept_language="en-US", referer="https://ref.example.com",
    ))
    assert click_id is not None
    # Click row present.
    n = _query(conn, lambda c: c.execute(
        select(c.engine._opentracker_metadata.tables["clicks"])
        .where(c.engine._opentracker_metadata.tables["clicks"].c.id == click_id)
    ).first())
    assert n is not None


def test_lp_register_click_unknown_campaign_returns_none(app, conn):
    from opentracker.core.landings import lp_register_click
    _run(conn, lambda c: _seed_landing_campaign(c))
    click_id = _run(conn, lambda c: lp_register_click(
        c, campaign_slug="nope", params={}, ip=None,
        user_agent=None, accept_language=None, referer=None,
    ))
    assert click_id is None


def test_lp_visit_returns_offer_url(app, conn):
    from opentracker.core.landings import lp_register_click, lp_visit
    _run(conn, lambda c: _seed_landing_campaign(c))
    click_id = _run(conn, lambda c: lp_register_click(
        c, campaign_slug="lp-test", params={}, ip="203.0.113.8",
        user_agent="Mozilla/5.0 Chrome", accept_language=None, referer=None,
    ))
    result = _run(conn, lambda c: lp_visit(c, click_id=click_id))
    assert result.status == "ok"
    assert result.click_id == click_id
    # Macro substituted with the click_id.
    assert f"sub_id_1={click_id}" in result.offer_url


def test_lp_visit_unknown_click(app, conn):
    from opentracker.core.landings import lp_visit
    _run(conn, lambda c: _seed_landing_campaign(c))
    result = _run(conn, lambda c: lp_visit(c, click_id="DOES-NOT-EXIST"))
    assert result.status == "click_not_found"
    assert result.offer_url is None


# ---------------------------------------------------------------------------
# HTTP routes
# ---------------------------------------------------------------------------

def test_lp_register_click_http(app, conn):
    from fastapi.testclient import TestClient
    _run(conn, lambda c: _seed_landing_campaign(c))
    with TestClient(app) as client:
        r = client.post(
            "/lp/register-click?campaign_slug=lp-test&source=push",
            headers={"User-Agent": "Mozilla/5.0 Chrome"},
        )
    assert r.status_code == 201
    click_id = r.json()["click_id"]
    assert click_id

    # Now call /lp/visit with that click_id.
    with TestClient(app) as client:
        r2 = client.get("/lp/visit", params={"click_id": click_id})
    assert r2.status_code == 200
    body = r2.json()
    assert body["status"] == "ok"
    assert f"sub_id_1={click_id}" in body["offer_url"]


def test_lp_register_click_unknown_http_404(app, conn):
    from fastapi.testclient import TestClient
    with TestClient(app) as client:
        r = client.post("/lp/register-click?campaign_slug=nope")
    assert r.status_code == 404


def test_lp_register_click_rate_limited(app):
    from unittest.mock import patch

    from fastapi.testclient import TestClient

    with patch("opentracker.core.ratelimit.is_limited", return_value=True):
        with TestClient(app) as client:
            r = client.post("/lp/register-click?campaign_slug=lp-test")
    assert r.status_code == 429


def test_lp_visit_unknown_click_http_404(app, conn):
    from fastapi.testclient import TestClient
    with TestClient(app) as client:
        r = client.get("/lp/visit", params={"click_id": "NOPE"})
    assert r.status_code == 404
