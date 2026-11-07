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


# ---------------------------------------------------------------------------
# Status updates (lead -> sale, sale -> reject, payout corrections)
# ---------------------------------------------------------------------------

def _totals_by_status(engine) -> dict[str, tuple[int, int]]:
    from opentracker.db import transaction
    with transaction(engine) as c:
        t = c.engine._opentracker_metadata.tables["stats_conversions_daily"]
        return {
            r.status: (r.conversions, r.revenue_minor)
            for r in c.execute(select(t.c.status, t.c.conversions, t.c.revenue_minor))
        }


def test_parse_hold_statuses_are_leads():
    from opentracker.core.postback import parse_postback_params
    for raw in ("hold", "on_hold", "processing"):
        assert parse_postback_params({"subid": "x", "status": raw})["status"] == "lead"


def test_status_update_moves_totals(app, conn):
    from opentracker.core.postback import process_postback
    _run(conn, _seed_click)
    first = _run(conn, lambda c: process_postback(
        c, {"click_id": "CLICK_1", "tid": "U1", "status": "pending", "payout": "8"},
    ))
    res = _run(conn, lambda c: process_postback(
        c, {"click_id": "CLICK_1", "tid": "U1", "status": "approved"},
    ))
    assert res.reason == "updated"
    assert res.created is False
    assert res.conversion_id == first.conversion_id
    totals = _totals_by_status(conn)
    assert totals["lead"] == (0, 0)
    assert totals["sale"] == (1, 800)  # payout kept: the repeat did not send one
    row = _query(conn, lambda c: c.execute(
        select(c.engine._opentracker_metadata.tables["conversions"])
    ).all())
    assert len(row) == 1
    assert row[0]._mapping["status"] == "sale"


def test_payout_correction_updates_revenue(app, conn):
    from opentracker.core.postback import process_postback
    _run(conn, _seed_click)
    _run(conn, lambda c: process_postback(c, {"click_id": "CLICK_1", "tid": "P", "payout": "5"}))
    res = _run(conn, lambda c: process_postback(
        c, {"click_id": "CLICK_1", "tid": "P", "payout": "7.50"},
    ))
    assert res.reason == "updated"
    assert _totals_by_status(conn)["sale"] == (1, 750)


def test_repeat_without_status_is_duplicate(app, conn):
    from opentracker.core.postback import process_postback
    _run(conn, _seed_click)
    _run(conn, lambda c: process_postback(
        c, {"click_id": "CLICK_1", "tid": "D", "status": "rejected", "payout": "3"},
    ))
    # A bare repeat must not silently flip the reject back to the default "sale".
    res = _run(conn, lambda c: process_postback(c, {"click_id": "CLICK_1", "tid": "D"}))
    assert res.reason == "duplicate"
    assert _totals_by_status(conn) == {"reject": (1, 0)}


def test_status_update_fires_outgoing_notifications(app, conn, monkeypatch):
    from opentracker.core import postback
    calls = []
    monkeypatch.setattr(
        postback, "_notify_conversion", lambda *a, **kw: calls.append(kw["status"]),
    )
    _run(conn, _seed_click)
    _run(conn, lambda c: postback.process_postback(
        c, {"click_id": "CLICK_1", "tid": "N", "status": "lead"},
    ))
    _run(conn, lambda c: postback.process_postback(
        c, {"click_id": "CLICK_1", "tid": "N", "status": "sale"},
    ))
    _run(conn, lambda c: postback.process_postback(
        c, {"click_id": "CLICK_1", "tid": "N", "status": "sale"},
    ))
    assert calls == ["lead", "sale"]


# ---------------------------------------------------------------------------
# Postback secret
# ---------------------------------------------------------------------------

def test_postback_secret_enforced(app, conn):
    from fastapi.testclient import TestClient

    from opentracker.core.postback import set_postback_secret
    _run(conn, _seed_click)
    _run(conn, lambda c: set_postback_secret(c, "s3cret"))
    try:
        with TestClient(app) as client:
            denied = client.get("/postback?click_id=CLICK_1&tid=S1")
            wrong = client.get("/postback?click_id=CLICK_1&tid=S1&key=nope")
            ok = client.get("/postback?click_id=CLICK_1&tid=S1&key=s3cret")
            pixel = client.get("/pixel.gif?click_id=CLICK_1&tid=S2")
    finally:
        _run(conn, lambda c: set_postback_secret(c, None))
    assert denied.status_code == 403
    assert denied.json()["status"] == "forbidden"
    assert wrong.status_code == 403
    assert ok.status_code == 201
    assert pixel.status_code == 200  # the pixel always answers with the GIF
    rows = _query(conn, lambda c: c.execute(
        select(c.engine._opentracker_metadata.tables["conversions"].c.raw_json)
    ).all())
    assert len(rows) == 1  # neither the forged postbacks nor the keyless pixel
    assert "s3cret" not in rows[0][0]


def test_settings_page_saves_postback_secret(app, conn):
    from fastapi.testclient import TestClient

    from opentracker.core.postback import get_postback_secret
    with TestClient(app) as client:
        client.post("/login", data={
            "email": "admin@example.local", "password": "admin", "next": "/",
        })
        r = client.post("/settings", data={"postback_secret": "  abc  "},
                        follow_redirects=False)
        assert r.status_code == 303
        assert _query(conn, get_postback_secret) == "abc"
        assert 'value="abc"' in client.get("/settings").text
        client.post("/settings", data={"postback_secret": ""}, follow_redirects=False)
    assert _query(conn, get_postback_secret) is None
