from __future__ import annotations

import pytest


@pytest.fixture(scope="module")
def app():
    from opentracker.web.app import create_app
    return create_app()


@pytest.fixture()
def client(app):
    from fastapi.testclient import TestClient
    with TestClient(app) as c:
        c.post("/login", data={"email": "admin@example.local", "password": "admin", "next": "/"})
        yield c


def test_clicks_log_page(client):
    r = client.get("/clicks")
    assert r.status_code == 200
    assert "Журнал кликов" in r.text or "clicks" in r.text.lower()


def test_clicks_csv_export(client):
    r = client.get("/clicks/export.csv")
    assert r.status_code == 200
    assert "text/csv" in r.headers.get("content-type", "")
    assert "id" in r.text.splitlines()[0]


def test_domains_page(client):
    r = client.get("/domains")
    assert r.status_code == 200


def test_domain_create(client):
    r = client.post("/domains/new", data={
        "domain": "track-test.example.com",
        "kind": "tracking",
    }, follow_redirects=False)
    assert r.status_code == 303


def test_stats_xlsx_export(client):
    r = client.get("/stats/export.xlsx")
    assert r.status_code == 200
    assert len(r.content) > 100
    assert r.content[:2] == b"PK"


def test_settings_webhook(client):
    r = client.post("/settings", data={
        "webhook_url": "https://hooks.example.com/conv",
    }, follow_redirects=False)
    assert r.status_code == 303


def test_meta_refresh_redirect(app):
    from fastapi.testclient import TestClient

    from opentracker.db import transaction

    engine = app.state.engine
    with transaction(engine) as conn:
        m = conn.engine._opentracker_metadata
        for tname in (
            "conversions", "clicks", "stats_clicks_daily", "visitors",
            "cmp_stream_filters", "cmp_stream_targets", "cmp_streams",
            "cmp_campaigns", "cat_offers", "cat_affiliate_networks",
        ):
            conn.execute(m.tables[tname].delete())
        net_id = conn.execute(m.tables["cat_affiliate_networks"].insert().values(
            name="Net", slug="net", offer_url_param="sub_id_1",
        )).inserted_primary_key[0]
        offer_id = conn.execute(m.tables["cat_offers"].insert().values(
            name="Off", affiliate_network_id=net_id,
            url="https://offer.example.com/?s={subid}",
            payout_minor=1000, currency="USD",
        )).inserted_primary_key[0]
        cid = conn.execute(m.tables["cmp_campaigns"].insert().values(
            name="Meta", slug="meta", is_active=True, default_action="404",
        )).inserted_primary_key[0]
        conn.execute(m.tables["cmp_streams"].insert().values(
            campaign_id=cid, name="S1", position=0, mode="without_rotation",
            output_type="offer", offer_id=offer_id, redirect_type="meta_refresh",
        ))

    with TestClient(app) as client:
        r = client.get("/click/meta", follow_redirects=False,
                       headers={"User-Agent": "Mozilla/5.0 Chrome/120"})
    assert r.status_code == 200
    assert "meta http-equiv" in r.text
    assert "offer.example.com" in r.text


def test_html_redirects_escape_target_url():
    from types import SimpleNamespace

    from opentracker.web.app import _click_response

    meta_result = SimpleNamespace(
        status="redirect",
        redirect_type="meta_refresh",
        target_url='https://example.com/" onload="alert(1)',
    )
    meta_response = _click_response(meta_result)
    assert "&quot; onload=&quot;" in meta_response.body.decode()
    assert '" onload="' not in meta_response.body.decode()

    js_result = SimpleNamespace(
        status="redirect",
        redirect_type="js_redirect",
        target_url="https://example.com/</script><script>alert(1)</script>",
    )
    js_response = _click_response(js_result)
    assert "</script><script>" not in js_response.body.decode()
    assert "\\u003c/script>" in js_response.body.decode()


def test_trafficback_redirect(app):
    from fastapi.testclient import TestClient

    from opentracker.db import transaction

    engine = app.state.engine
    with transaction(engine) as conn:
        m = conn.engine._opentracker_metadata
        for tname in (
            "conversions", "clicks", "stats_clicks_daily", "visitors",
            "cmp_stream_filters", "cmp_stream_targets", "cmp_streams",
            "cmp_campaigns", "cat_offers", "cat_affiliate_networks",
        ):
            conn.execute(m.tables[tname].delete())
        cid = conn.execute(m.tables["cmp_campaigns"].insert().values(
            name="TB", slug="tb", is_active=True, default_action="404",
            trafficback_url="https://trafficback.example.com/?id={click_id}",
        )).inserted_primary_key[0]
        conn.execute(m.tables["cmp_streams"].insert().values(
            campaign_id=cid, name="Catch", position=0, mode="without_rotation",
            output_type="action", action="404",
        ))

    with TestClient(app) as client:
        r = client.get("/click/tb", follow_redirects=False,
                       headers={"User-Agent": "Mozilla/5.0 Chrome/120"})
    assert r.status_code == 302
    assert "trafficback.example.com" in r.headers["location"]
