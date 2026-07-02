from __future__ import annotations

from datetime import date, timedelta

import pytest

from opentracker.db import transaction


@pytest.fixture(scope="module")
def engine():
    from opentracker.web.app import create_app
    return create_app().state.engine


@pytest.fixture(scope="module")
def client(engine):
    from starlette.testclient import TestClient

    from opentracker.web.app import create_app

    return TestClient(create_app())


def _run(engine, fn):
    with transaction(engine) as conn:
        return fn(conn)


def _setup_date_mode_data(conn):
    m = conn.engine._opentracker_metadata
    for tname in (
        "conversions", "clicks", "stats_clicks_daily", "stats_conversions_daily",
        "cmp_stream_targets", "cmp_stream_filters", "cmp_streams", "cmp_campaigns",
        "cat_offers", "cat_affiliate_networks",
    ):
        conn.execute(m.tables[tname].delete())

    net_id = conn.execute(m.tables["cat_affiliate_networks"].insert().values(
        name="Net", slug="net", offer_url_param="s",
    )).inserted_primary_key[0]
    offer_id = conn.execute(m.tables["cat_offers"].insert().values(
        name="Offer", affiliate_network_id=net_id, url="https://o.com", payout_minor=5000,
    )).inserted_primary_key[0]
    cid = conn.execute(m.tables["cmp_campaigns"].insert().values(
        name="Camp", slug="camp", is_active=True,
    )).inserted_primary_key[0]
    sid = conn.execute(m.tables["cmp_streams"].insert().values(
        campaign_id=cid, name="Stream A", position=0, output_type="offer", offer_id=offer_id,
    )).inserted_primary_key[0]

    click_day = date.today() - timedelta(days=1)
    conv_day = date.today()
    conn.execute(m.tables["clicks"].insert().values(
        id="clkdate01", campaign_id=cid, stream_id=sid, offer_id=offer_id,
        occurred_at=click_day, date=click_day, is_bot=False, is_unique=True,
    ))
    conn.execute(m.tables["conversions"].insert().values(
        click_id="clkdate01", transaction_id="tx1", campaign_id=cid, offer_id=offer_id,
        occurred_at=conv_day, date=conv_day, status="sale", payout_minor=5000, currency="USD",
    ))
    return cid, sid, offer_id, click_day, conv_day


def test_date_mode_conversion_counts_by_postback_date(engine):
    from opentracker.core.stats import build_chart_payload

    cid, _sid, _oid, click_day, conv_day = _run(engine, _setup_date_mode_data)
    frm = (click_day - timedelta(days=1)).isoformat()
    to = conv_day.isoformat()

    conv_payload = _run(engine, lambda c: build_chart_payload(
        c, campaign_id=cid, date_from=frm, date_to=to, date_mode="conversion",
    ))
    assert conv_payload["kpis"][2]["value"] == 1

    click_only_to = click_day.isoformat()
    conv_payload_narrow = _run(engine, lambda c: build_chart_payload(
        c, campaign_id=cid, date_from=frm, date_to=click_only_to, date_mode="conversion",
    ))
    assert conv_payload_narrow["kpis"][2]["value"] == 0

    click_payload = _run(engine, lambda c: build_chart_payload(
        c, campaign_id=cid, date_from=frm, date_to=click_only_to, date_mode="click",
    ))
    assert click_payload["kpis"][2]["value"] == 1


def test_drilldown_campaign_stream_offer(engine):
    from opentracker.core.stats import build_drilldown_payload

    cid, sid, offer_id, click_day, conv_day = _run(engine, _setup_date_mode_data)
    frm = (click_day - timedelta(days=1)).isoformat()
    to = conv_day.isoformat()

    payload = _run(engine, lambda c: build_drilldown_payload(
        c,
        levels="campaign,stream,offer",
        date_from=frm,
        date_to=to,
        date_mode="conversion",
    ))
    assert payload["levels"] == ["campaign", "stream", "offer"]
    assert len(payload["rows"]) == 1
    camp = payload["rows"][0]
    assert camp["conversions"] == 1
    assert len(camp["children"]) == 1
    stream = camp["children"][0]
    assert stream["conversions"] == 1
    assert len(stream["children"]) == 1
    offer = stream["children"][0]
    assert offer["conversions"] == 1
    assert int(offer["key"]) == offer_id


def test_drilldown_api_endpoint(client, engine):
    from opentracker.core.ratelimit import reset as rl_reset

    _run(engine, _setup_date_mode_data)
    rl_reset()
    client.post(
        "/login",
        data={"email": "admin@example.local", "password": "admin", "next": "/"},
        follow_redirects=False,
    )
    r = client.get(
        "/api/stats/drilldown?levels=campaign,stream,offer&date_mode=conversion",
    )
    assert r.status_code == 200
    body = r.json()
    assert body["rows"]
    assert "date_mode_note" in body
