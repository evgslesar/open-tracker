from __future__ import annotations

from datetime import date, timedelta

import pytest
from sqlalchemy import func, select

from opentracker.core import costs

_UA = {"User-Agent": "Mozilla/5.0 Chrome/120"}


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


def _t(c, name):
    return c.engine._opentracker_metadata.tables[name]


def _make_campaign(c, *, cost_model="none", cost_value_minor=0, source_id=None):
    """Fresh campaign + offer stream; returns (campaign_id, stream_id)."""
    for tname in (
        "conversions", "clicks", "stats_clicks_daily", "stats_conversions_daily",
        "visitors", "cmp_stream_filters", "cmp_stream_targets", "cmp_streams",
        "cmp_campaigns", "cat_offers", "cat_affiliate_networks",
    ):
        c.execute(_t(c, tname).delete())
    net_id = c.execute(_t(c, "cat_affiliate_networks").insert().values(
        name="Net", slug="net", offer_url_param="sub_id_1",
    )).inserted_primary_key[0]
    offer_id = c.execute(_t(c, "cat_offers").insert().values(
        name="Off", affiliate_network_id=net_id,
        url="https://offer.example.com/?s={subid}", payout_minor=1000,
    )).inserted_primary_key[0]
    cid = c.execute(_t(c, "cmp_campaigns").insert().values(
        name="Cost", slug="cost", is_active=True, default_action="404",
        uniqueness_mode="cookie", cost_model=cost_model,
        cost_value_minor=cost_value_minor, traffic_source_id=source_id,
    )).inserted_primary_key[0]
    sid = c.execute(_t(c, "cmp_streams").insert().values(
        campaign_id=cid, name="S", position=0, mode="without_rotation",
        output_type="offer", offer_id=offer_id,
    )).inserted_primary_key[0]
    return cid, sid


def _insert_clicks(c, campaign_id, stream_id, ids, *, day=None, is_bot=False):
    """Insert clicks with deterministic ids (+ their daily aggregate row)."""
    from opentracker.core.schema import utcnow

    ts = utcnow()
    day = day or ts.date()
    for i, click_id in enumerate(ids):
        c.execute(_t(c, "clicks").insert().values(
            id=click_id, campaign_id=campaign_id, stream_id=stream_id,
            occurred_at=ts + timedelta(seconds=i), date=day, ip="203.0.113.5",
            is_bot=is_bot, cost_minor=0,
        ))
    totals = _t(c, "stats_clicks_daily")
    row = c.execute(select(totals.c.id).where(
        (totals.c.date == day) & (totals.c.campaign_id == campaign_id)
        & (totals.c.stream_id == stream_id)
    )).first()
    if row is None:
        c.execute(totals.insert().values(
            date=day, campaign_id=campaign_id, stream_id=stream_id,
            clicks=len(ids), unique_clicks=len(ids), bots=len(ids) if is_bot else 0,
            cost_minor=0,
        ))
    return day


def _click_costs(engine) -> dict[str, int]:
    return _run(engine, lambda c: {
        r.id: r.cost_minor for r in c.execute(
            select(_t(c, "clicks").c.id, _t(c, "clicks").c.cost_minor)
        ).all()
    })


def _daily_cost(engine) -> int:
    return _run(engine, lambda c: c.execute(
        select(func.coalesce(func.sum(_t(c, "stats_clicks_daily").c.cost_minor), 0))
    ).scalar())


# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(("raw", "expected"), [
    ("0.05", 5), ("1,25", 125), (" 3 ", 300), ("", None), (None, None),
    ("-1", None), ("NaN", None), ("abc", None),
])
def test_parse_money_minor(raw, expected):
    assert costs.parse_money_minor(raw) == expected


def test_cost_settings_from_input():
    assert costs.cost_settings_from_input("cpc", "0.10") == {
        "cost_model": "cpc", "cost_value_minor": 10,
    }
    # RevShare value is a percentage -> basis points, capped at 100%.
    assert costs.cost_settings_from_input("revshare", "30")["cost_value_minor"] == 3000
    assert costs.cost_settings_from_input("revshare", "250")["cost_value_minor"] == 10_000
    # Unknown model and models without a fixed value.
    assert costs.cost_settings_from_input("bogus", "5")["cost_model"] == "none"
    assert costs.cost_settings_from_input("auto", "5")["cost_value_minor"] == 0


def test_click_cost_minor_models():
    assert costs.click_cost_minor({"cost_model": "cpc", "cost_value_minor": 7}, {}) == 7
    assert costs.click_cost_minor({"cost_model": "auto"}, {"cost": "0.12"}) == 12
    assert costs.click_cost_minor({"cost_model": "auto"}, {"cost": "junk"}) == 0
    assert costs.click_cost_minor({"cost_model": "cpa", "cost_value_minor": 7}, {}) == 0
    assert costs.click_cost_minor({}, {"cost": "1"}) == 0


def test_conversion_cost_minor_models():
    cpa = {"cost_model": "cpa", "cost_value_minor": 250}
    assert costs.conversion_cost_minor(cpa, status="sale", payout_minor=1000) == 250
    assert costs.conversion_cost_minor(cpa, status="reject", payout_minor=1000) == 0
    rev = {"cost_model": "revshare", "cost_value_minor": 3000}
    assert costs.conversion_cost_minor(rev, status="sale", payout_minor=1000) == 300
    assert costs.conversion_cost_minor(rev, status="reject", payout_minor=1000) == 0


# ---------------------------------------------------------------------------
# Cost at click time (CPC / auto)
# ---------------------------------------------------------------------------

def test_cpc_campaign_charges_each_click(app, conn):
    from fastapi.testclient import TestClient

    _run(conn, lambda c: _make_campaign(c, cost_model="cpc", cost_value_minor=5))
    with TestClient(app) as client:
        client.get("/click/cost", headers=_UA, follow_redirects=False)
        client.get("/click/cost", headers=_UA, follow_redirects=False)
    assert sorted(_click_costs(conn).values()) == [5, 5]
    assert _daily_cost(conn) == 10


def test_auto_cost_reads_url_param(app, conn):
    from fastapi.testclient import TestClient

    _run(conn, lambda c: _make_campaign(c, cost_model="auto"))
    with TestClient(app) as client:
        client.get("/click/cost?cost=0.37", headers=_UA, follow_redirects=False)
    assert list(_click_costs(conn).values()) == [37]


def test_bot_click_carries_no_cost(app, conn):
    from fastapi.testclient import TestClient

    _run(conn, lambda c: _make_campaign(c, cost_model="cpc", cost_value_minor=5))
    with TestClient(app) as client:
        client.get("/click/cost", headers={"User-Agent": "Googlebot/2.1"})
    assert list(_click_costs(conn).values()) == [0]


# ---------------------------------------------------------------------------
# Cost at conversion time (CPA / RevShare)
# ---------------------------------------------------------------------------

def test_cpa_cost_follows_conversion_status(app, conn):
    from opentracker.core.postback import process_postback

    def seed(c):
        cid, sid = _make_campaign(c, cost_model="cpa", cost_value_minor=400)
        _insert_clicks(c, cid, sid, ["CPA1"])

    _run(conn, seed)
    _run(conn, lambda c: process_postback(
        c, {"click_id": "CPA1", "tid": "T1", "status": "sale", "payout": "10"},
    ))
    assert _click_costs(conn)["CPA1"] == 400
    assert _daily_cost(conn) == 400
    # Chargeback: the CPA cost is reversed.
    res = _run(conn, lambda c: process_postback(
        c, {"click_id": "CPA1", "tid": "T1", "status": "rejected"},
    ))
    assert res.reason == "updated"
    assert _click_costs(conn)["CPA1"] == 0
    assert _daily_cost(conn) == 0


def test_revshare_cost_is_share_of_payout(app, conn):
    from opentracker.core.postback import process_postback

    def seed(c):
        cid, sid = _make_campaign(c, cost_model="revshare", cost_value_minor=2500)
        _insert_clicks(c, cid, sid, ["RS1"])

    _run(conn, seed)
    _run(conn, lambda c: process_postback(c, {"click_id": "RS1", "payout": "20.00"}))
    assert _click_costs(conn)["RS1"] == 500
    conv_cost = _run(conn, lambda c: c.execute(
        select(_t(c, "conversions").c.cost_minor)
    ).scalar())
    assert conv_cost == 500


# ---------------------------------------------------------------------------
# Manual cost update
# ---------------------------------------------------------------------------

def test_update_campaign_costs_spreads_with_remainder(app, conn):
    def seed(c):
        cid, sid = _make_campaign(c)
        day = _insert_clicks(c, cid, sid, ["A", "B", "C"])
        return cid, day

    cid, day = _run(conn, seed)
    res = _run(conn, lambda c: costs.update_campaign_costs(
        c, campaign_id=cid, date_from=day, date_to=day, total_cost_minor=100,
    ))
    assert res == {"ok": True, "clicks": 3, "cost_minor": 100}
    assert _click_costs(conn) == {"A": 34, "B": 33, "C": 33}
    assert _daily_cost(conn) == 100
    # Re-running replaces, never adds.
    _run(conn, lambda c: costs.update_campaign_costs(
        c, campaign_id=cid, date_from=day.isoformat(), date_to=day.isoformat(),
        total_cost_minor=100,
    ))
    assert sum(_click_costs(conn).values()) == 100
    assert _daily_cost(conn) == 100


def test_update_campaign_costs_skips_bots_keeps_conversion_cost(app, conn):
    from opentracker.core.postback import process_postback

    def seed(c):
        cid, sid = _make_campaign(c, cost_model="cpa", cost_value_minor=50)
        day = _insert_clicks(c, cid, sid, ["H1", "H2"])
        _insert_clicks(c, cid, sid, ["BOT"], day=day, is_bot=True)
        return cid, day

    cid, day = _run(conn, seed)
    _run(conn, lambda c: process_postback(c, {"click_id": "H1", "tid": "X"}))
    _run(conn, lambda c: costs.update_campaign_costs(
        c, campaign_id=cid, date_from=day, date_to=day, total_cost_minor=200,
    ))
    assert _click_costs(conn) == {"H1": 150, "H2": 100, "BOT": 0}


def test_update_campaign_costs_errors(app, conn):
    cid, _ = _run(conn, lambda c: _make_campaign(c))
    today = date.today()
    assert _run(conn, lambda c: costs.update_campaign_costs(
        c, campaign_id=cid, date_from=today, date_to=today, total_cost_minor=10,
    ))["error"] == "no_clicks"
    assert _run(conn, lambda c: costs.update_campaign_costs(
        c, campaign_id=cid, date_from="nope", date_to=today, total_cost_minor=10,
    ))["error"] == "invalid_date"
    assert _run(conn, lambda c: costs.update_campaign_costs(
        c, campaign_id=cid, date_from=today, date_to=today, total_cost_minor=-1,
    ))["error"] == "negative_cost"


# ---------------------------------------------------------------------------
# Cost import from a traffic-source API
# ---------------------------------------------------------------------------

def test_import_costs_sums_rows_per_day_and_ignores_foreign_campaigns(
    app, conn, monkeypatch,
):
    import json

    import httpx

    from opentracker.core import integrations

    def seed(c):
        source_id = c.execute(_t(c, "cat_traffic_sources").insert().values(
            name="Api Src", slug="api-src", api_key="K",
            cost_sync_json=json.dumps({
                "kind": "api", "api_endpoint": "https://api.example.com/costs",
            }),
        )).inserted_primary_key[0]
        cid, sid = _make_campaign(c, source_id=source_id)
        day = _insert_clicks(c, cid, sid, ["I1", "I2"])
        return source_id, cid, day

    source_id, cid, day = _run(conn, seed)
    payload = {"data": [
        {"campaign_id": cid, "cost": "1.00", "date": day.isoformat()},
        {"campaign_id": cid, "cost": "0.50", "date": day.isoformat()},
        {"campaign_id": cid + 1000, "cost": "9.99", "date": day.isoformat()},
    ]}

    class _Resp:
        def json(self):
            return payload

    monkeypatch.setattr(httpx, "get", lambda *a, **kw: _Resp())
    res = _run(conn, lambda c: integrations.import_costs(
        c, source_id=source_id, date_from=day.isoformat(), date_to=day.isoformat(),
    ))
    assert res == {"ok": True, "rows_fetched": 3, "applied": 1}
    assert sum(_click_costs(conn).values()) == 150
    assert _daily_cost(conn) == 150


# ---------------------------------------------------------------------------
# Admin UI + API
# ---------------------------------------------------------------------------

@pytest.fixture()
def admin_client(app):
    from fastapi.testclient import TestClient
    with TestClient(app) as c:
        c.post("/login", data={"email": "admin@example.local", "password": "admin", "next": "/"})
        yield c


def test_admin_saves_cost_model(app, conn, admin_client):
    cid, _ = _run(conn, lambda c: _make_campaign(c))
    r = admin_client.post(f"/campaigns/{cid}", data={
        "name": "Cost", "slug": "cost", "is_active": "true",
        "cost_model": "cpc", "cost_value": "0.25",
    }, follow_redirects=False)
    assert r.status_code == 303
    assert _run(conn, lambda c: costs.campaign_cost_settings(c, cid)) == {
        "cost_model": "cpc", "cost_value_minor": 25,
    }
    page = admin_client.get(f"/campaigns/{cid}")
    assert 'value="0.25"' in page.text
    assert 'data-testid="update-costs-form"' in page.text


def test_admin_update_costs_route(app, conn, admin_client):
    def seed(c):
        cid, sid = _make_campaign(c)
        return cid, _insert_clicks(c, cid, sid, ["U1", "U2"])

    cid, day = _run(conn, seed)
    r = admin_client.post(f"/campaigns/{cid}/costs", data={
        "date_from": day.isoformat(), "date_to": day.isoformat(), "total_cost": "3,00",
    }, follow_redirects=False)
    assert r.status_code == 303
    assert sum(_click_costs(conn).values()) == 300


def test_api_cost_fields_and_update(app, conn, admin_client):
    from opentracker.core.security import generate_api_token

    def seed(c):
        users = _t(c, "sys_users")
        uid = c.execute(
            select(users.c.id).where(users.c.email == "admin@example.local")
        ).scalar()
        cid, sid = _make_campaign(c)
        day = _insert_clicks(c, cid, sid, ["P1"])
        return generate_api_token(c, uid), cid, day

    token, cid, day = _run(conn, seed)
    h = {"Authorization": f"Bearer {token}"}
    r = admin_client.patch(f"/api/v1/campaigns/{cid}", headers=h, json={"cost_model": "bad"})
    assert r.status_code == 422
    r = admin_client.patch(f"/api/v1/campaigns/{cid}", headers=h, json={
        "cost_model": "cpa", "cost_value_minor": 120,
    })
    assert r.status_code == 200
    assert r.json()["cost_model"] == "cpa"
    assert r.json()["cost_value_minor"] == 120
    r = admin_client.post(f"/api/v1/campaigns/{cid}/costs", headers=h, json={
        "date_from": day.isoformat(), "date_to": day.isoformat(), "cost_minor": 77,
    })
    assert r.status_code == 200
    assert r.json()["clicks"] == 1
    assert _click_costs(conn)["P1"] == 77
    r = admin_client.post(f"/api/v1/campaigns/{cid}/costs", headers=h, json={
        "date_from": day.isoformat(), "date_to": day.isoformat(), "cost_minor": "7",
    })
    assert r.status_code == 422
