from __future__ import annotations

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


def _seed_click(conn, click_id="CLICK_1"):
    """Insert a campaign + stream + offer + a single click, return click_id."""
    m = conn.engine._opentracker_metadata
    for tname in (
        "conversions", "clicks", "stats_clicks_daily", "stats_conversions_daily",
        "visitors", "cmp_stream_filters", "cmp_streams", "cmp_campaigns",
        "cat_offers", "cat_affiliate_networks",
    ):
        conn.execute(m.tables[tname].delete())
    net_id = conn.execute(m.tables["cat_affiliate_networks"].insert().values(
        name="N", slug="n", offer_url_param="sub_id_1",
    )).inserted_primary_key[0]
    offer_id = conn.execute(m.tables["cat_offers"].insert().values(
        name="O", affiliate_network_id=net_id, url="https://o/{subid}", payout_minor=500,
    )).inserted_primary_key[0]
    cid = conn.execute(m.tables["cmp_campaigns"].insert().values(
        name="C", slug="c", is_active=True,
    )).inserted_primary_key[0]
    sid = conn.execute(m.tables["cmp_streams"].insert().values(
        campaign_id=cid, name="S", position=0, output_type="offer", offer_id=offer_id,
    )).inserted_primary_key[0]
    from opentracker.core.schema import utcnow
    conn.execute(m.tables["clicks"].insert().values(
        id=click_id, campaign_id=cid, stream_id=sid, offer_id=offer_id,
        occurred_at=utcnow(), date=utcnow().date(), ip="203.0.113.1",
    ))
    return click_id


# ---------------------------------------------------------------------------
# Param normalization
# ---------------------------------------------------------------------------

def test_parse_aliases():
    from opentracker.core.postback import parse_postback_params
    p = parse_postback_params({
        "click_id": "ABC", "payout": "12.50", "status": "Sale", "cur": "eur",
    })
    assert p["click_id"] == "ABC"
    assert p["payout_minor"] == 1250
    assert p["status"] == "sale"
    assert p["currency"] == "EUR"


def test_parse_tid_alias():
    from opentracker.core.postback import parse_postback_params
    p = parse_postback_params({"subid": "X", "tid": "TX-9"})
    assert p["transaction_id"] == "TX-9"


def test_tid_is_not_used_as_click_id():
    from opentracker.core.postback import parse_postback_params
    p = parse_postback_params({"tid": "TX-ONLY"})
    assert p["click_id"] is None
    assert p["transaction_id"] == "TX-ONLY"


def test_parse_status_collapse():
    from opentracker.core.postback import parse_postback_params
    assert parse_postback_params({"subid": "x", "status": "approved"})["status"] == "sale"
    assert parse_postback_params({"subid": "x", "status": "rejected"})["status"] == "reject"
    assert parse_postback_params({"subid": "x", "status": "recurring"})["status"] == "rebill"
    assert parse_postback_params({"subid": "x", "status": "unknown"})["status"] == "sale"


def test_parse_synthesizes_tid_when_missing():
    from opentracker.core.postback import parse_postback_params
    p = parse_postback_params({"subid": "X"})
    assert p["transaction_id"] == "X"


def test_parse_invalid_payout_becomes_zero():
    from opentracker.core.postback import parse_postback_params
    p = parse_postback_params({"subid": "X", "payout": "not-a-number"})
    assert p["payout_minor"] == 0


@pytest.mark.parametrize("payout", ["NaN", "Infinity", "-Infinity", "1e100000"])
def test_parse_unusable_payout_becomes_zero(payout):
    from opentracker.core.postback import parse_postback_params
    p = parse_postback_params({"subid": "X", "payout": payout})
    assert p["payout_minor"] == 0


def test_parse_aliases_are_case_insensitive():
    from opentracker.core.postback import parse_postback_params
    p = parse_postback_params({"Click_Id": "ABC", "PayOut": "1.23"})
    assert p["click_id"] == "ABC"
    assert p["payout_minor"] == 123


# ---------------------------------------------------------------------------
# Processing + dedup + totals
# ---------------------------------------------------------------------------

def test_postback_creates_conversion(app, conn):
    from opentracker.core.postback import process_postback
    _run(conn, _seed_click)
    res = _run(conn, lambda c: process_postback(
        c, {"click_id": "CLICK_1", "payout": "10.00", "status": "sale", "tid": "TX1"}
    ))
    assert res.created is True
    assert res.reason == "ok"
    n = _query(conn, lambda c: c.execute(
        select(func.count()).select_from(c.engine._opentracker_metadata.tables["conversions"])
    ).scalar())
    assert n == 1


def test_postback_dedups_same_tid(app, conn):
    from opentracker.core.postback import process_postback
    _run(conn, _seed_click)
    _run(conn, lambda c: process_postback(
        c, {"click_id": "CLICK_1", "payout": "10.00", "tid": "TX1"}
    ))
    res2 = _run(conn, lambda c: process_postback(
        c, {"click_id": "CLICK_1", "payout": "10.00", "tid": "TX1"}
    ))
    assert res2.created is False
    assert res2.reason == "duplicate"
    n = _query(conn, lambda c: c.execute(
        select(func.count()).select_from(c.engine._opentracker_metadata.tables["conversions"])
    ).scalar())
    assert n == 1  # not doubled


def test_postback_different_tid_both_recorded(app, conn):
    from opentracker.core.postback import process_postback
    _run(conn, _seed_click)
    _run(conn, lambda c: process_postback(c, {"click_id": "CLICK_1", "tid": "TX1"}))
    _run(conn, lambda c: process_postback(c, {"click_id": "CLICK_1", "tid": "TX2"}))
    n = _query(conn, lambda c: c.execute(
        select(func.count()).select_from(c.engine._opentracker_metadata.tables["conversions"])
    ).scalar())
    assert n == 2


def test_postback_unknown_click_not_found(app, conn):
    from opentracker.core.postback import process_postback
    _run(conn, _seed_click)
    res = _run(conn, lambda c: process_postback(c, {"click_id": "NOPE", "tid": "TX"}))
    assert res.created is False
    assert res.reason == "click_not_found"


def test_postback_missing_click_id(app, conn):
    from opentracker.core.postback import process_postback
    _run(conn, _seed_click)
    res = _run(conn, lambda c: process_postback(c, {"payout": "5.00"}))
    assert res.reason == "no_click_id"


def test_postback_updates_daily_totals(app, conn):
    from opentracker.core.postback import process_postback
    _run(conn, _seed_click)
    _run(conn, lambda c: process_postback(
        c, {"click_id": "CLICK_1", "payout": "15.00", "status": "sale", "tid": "TX1"}
    ))
    totals = app.state.metadata.tables["stats_conversions_daily"]
    row = _query(conn, lambda c: c.execute(
        select(totals).where(totals.c.status == "sale").limit(1)
    ).first())
    m = row._mapping
    assert m["conversions"] == 1
    assert m["revenue_minor"] == 1500


def test_postback_reject_excluded_from_revenue(app, conn):
    from opentracker.core.postback import process_postback
    _run(conn, _seed_click)
    _run(conn, lambda c: process_postback(
        c, {"click_id": "CLICK_1", "payout": "15.00", "status": "rejected", "tid": "TX1"}
    ))
    totals = app.state.metadata.tables["stats_conversions_daily"]
    row = _query(conn, lambda c: c.execute(
        select(totals).where(totals.c.status == "reject").limit(1)
    ).first())
    m = row._mapping
    assert m["conversions"] == 1
    assert m["revenue_minor"] == 0  # rejects contribute 0 revenue


# ---------------------------------------------------------------------------
# HTTP routes
# ---------------------------------------------------------------------------

def test_postback_route(app, conn):
    from fastapi.testclient import TestClient
    _run(conn, _seed_click)
    with TestClient(app) as client:
        r = client.get("/postback?click_id=CLICK_1&payout=10&status=sale&tid=RT1")
    assert r.status_code == 201
    assert r.json()["status"] == "ok"


def test_postback_route_duplicate_200(app, conn):
    from fastapi.testclient import TestClient
    _run(conn, _seed_click)
    with TestClient(app) as client:
        client.get("/postback?click_id=CLICK_1&payout=10&tid=RT2")
        r2 = client.get("/postback?click_id=CLICK_1&payout=10&tid=RT2")
    assert r2.status_code == 200
    assert r2.json()["status"] == "duplicate"


def test_pixel_route_returns_gif(app, conn):
    from fastapi.testclient import TestClient
    _run(conn, _seed_click)
    with TestClient(app) as client:
        r = client.get("/pixel.gif?click_id=CLICK_1&payout=5&tid=PX1")
    assert r.status_code == 200
    assert r.headers["content-type"] == "image/gif"
    assert len(r.content) > 0
