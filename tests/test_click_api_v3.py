from __future__ import annotations

import pytest

from opentracker.db import transaction


@pytest.fixture(scope="module")
def engine():
    from opentracker.web.app import create_app
    return create_app().state.engine


def _run(engine, fn):
    with transaction(engine) as conn:
        return fn(conn)


def _setup_click_api_campaign(conn):
    from opentracker.core.click_api import new_click_api_token

    m = conn.engine._opentracker_metadata
    for tname in (
        "cmp_visitor_bindings", "conversions", "clicks", "stats_clicks_daily",
        "stats_conversions_daily", "visitors", "cmp_stream_filters",
        "cmp_stream_targets", "cmp_streams", "cmp_campaigns", "cat_group_items",
        "cat_groups", "cat_landings", "cat_offers", "cat_affiliate_networks",
        "cat_traffic_sources",
    ):
        conn.execute(m.tables[tname].delete())

    token = new_click_api_token()
    net_id = conn.execute(m.tables["cat_affiliate_networks"].insert().values(
        name="Net", slug="net", offer_url_param="sub_id_1",
    )).inserted_primary_key[0]
    offer_id = conn.execute(m.tables["cat_offers"].insert().values(
        name="Offer", affiliate_network_id=net_id,
        url="https://offer.example.com/?subid={subid}",
        payout_minor=1000, currency="USD",
    )).inserted_primary_key[0]
    cid = conn.execute(m.tables["cmp_campaigns"].insert().values(
        name="API", slug="api-camp", is_active=True, click_api_token=token,
    )).inserted_primary_key[0]
    conn.execute(m.tables["cmp_streams"].insert().values(
        campaign_id=cid, name="S1", position=0, mode="without_rotation",
        output_type="offer", offer_id=offer_id,
    ))
    return token, offer_id


@pytest.fixture(scope="module")
def click_api_setup(engine):
    return _run(engine, _setup_click_api_campaign)


@pytest.fixture(scope="module")
def client():
    from starlette.testclient import TestClient

    from opentracker.web.app import create_app

    app = create_app()
    return TestClient(app)


def test_click_api_v3_unknown_token_404(client):
    from opentracker.core.ratelimit import reset as rl_reset

    rl_reset()
    r = client.get("/click_api/v3?token=invalid-token-xyz&info=1")
    assert r.status_code == 404


def test_click_api_v3_returns_subid_and_offer_url(client, click_api_setup):
    from opentracker.core.ratelimit import reset as rl_reset

    token, _offer_id = click_api_setup
    rl_reset()
    r = client.get(
        f"/click_api/v3?token={token}&info=1",
        headers={"User-Agent": "Mozilla/5.0 ClickAPI"},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["info"]["sub_id"]
    assert body["info"]["url"] and "offer.example.com" in body["info"]["url"]
    assert body["uniqueness_cookie"] == body["info"]["sub_id"]
    assert any(h.startswith("Location:") for h in body["headers"])
    assert body["info"]["is_bot"] is False


def test_click_api_v3_force_redirect_offer_in_body(client, click_api_setup):
    from opentracker.core.ratelimit import reset as rl_reset

    token, _offer_id = click_api_setup
    rl_reset()
    r = client.get(
        f"/click_api/v3?token={token}&info=1&force_redirect_offer=1",
        headers={"User-Agent": "Mozilla/5.0 ClickAPI"},
    )
    body = r.json()
    assert body["body"] and "offer.example.com" in body["body"]
    assert body["headers"] == []


def test_click_api_v3_log_includes_traffic_steps(client, click_api_setup):
    from opentracker.core.ratelimit import reset as rl_reset

    token, _offer_id = click_api_setup
    rl_reset()
    r = client.get(
        f"/click_api/v3?token={token}&info=1&log=1",
        headers={"User-Agent": "Mozilla/5.0 ClickAPI"},
    )
    body = r.json()
    assert "log" in body
    assert isinstance(body["log"], list)
    assert len(body["log"]) > 0


def test_click_api_v3_returning_visitor_cookie(client, click_api_setup):
    from opentracker.core.ratelimit import reset as rl_reset

    token, _offer_id = click_api_setup
    rl_reset()
    first = client.get(
        f"/click_api/v3?token={token}&info=1",
        headers={"User-Agent": "Mozilla/5.0 ClickAPI"},
    )
    sub_id = first.json()["info"]["sub_id"]
    rl_reset()
    second = client.get(
        f"/click_api/v3?token={token}&info=1&uniqueness_cookie={sub_id}",
        headers={"User-Agent": "Mozilla/5.0 ClickAPI"},
    )
    assert second.json()["info"]["uniqueness"]["campaign"] is False
