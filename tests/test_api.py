from __future__ import annotations

import pytest


@pytest.fixture(scope="module")
def app():
    from opentracker.web.app import create_app
    return create_app()


@pytest.fixture()
def token(app):
    """Generate an API token for the admin user."""
    from sqlalchemy import select

    from opentracker.core.security import generate_api_token
    from opentracker.db import transaction

    with transaction(app.state.engine) as conn:
        m = conn.engine._opentracker_metadata
        users = m.tables["sys_users"]
        uid = conn.execute(
            select(users.c.id).where(users.c.email == "admin@example.local")
        ).scalar()
        return generate_api_token(conn, uid)


@pytest.fixture()
def client(app):
    from fastapi.testclient import TestClient
    with TestClient(app) as c:
        yield c


def _auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------

def test_no_token_401(client):
    assert client.get("/api/v1/whoami").status_code == 401


def test_bad_token_401(client):
    r = client.get("/api/v1/whoami", headers={"Authorization": "Bearer nope"})
    assert r.status_code == 401


def test_whoami(client, token):
    r = client.get("/api/v1/whoami", headers=_auth(token))
    assert r.status_code == 200
    body = r.json()
    assert body["email"] == "admin@example.local"
    assert body["is_admin"] is True


# ---------------------------------------------------------------------------
# Campaign CRUD
# ---------------------------------------------------------------------------

def test_campaign_crud(client, token):
    h = _auth(token)
    # Create.
    r = client.post("/api/v1/campaigns", headers=h, json={"name": "API Camp", "is_active": True})
    assert r.status_code == 200
    cid = r.json()["id"]
    assert r.json()["slug"]  # auto-generated

    # Get.
    assert client.get(f"/api/v1/campaigns/{cid}", headers=h).status_code == 200

    # List contains it.
    names = [c["name"] for c in client.get("/api/v1/campaigns", headers=h).json()["items"]]
    assert "API Camp" in names

    # Patch.
    r = client.patch(f"/api/v1/campaigns/{cid}", headers=h, json={"name": "Renamed"})
    assert r.status_code == 200
    assert r.json()["name"] == "Renamed"

    # Delete.
    assert client.delete(f"/api/v1/campaigns/{cid}", headers=h).status_code == 200
    assert client.get(f"/api/v1/campaigns/{cid}", headers=h).status_code == 404


def test_campaign_create_validates_name(client, token):
    r = client.post("/api/v1/campaigns", headers=_auth(token), json={"is_active": True})
    assert r.status_code == 422


# ---------------------------------------------------------------------------
# Streams
# ---------------------------------------------------------------------------

def test_stream_create(client, token):
    h = _auth(token)
    cid = client.post("/api/v1/campaigns", headers=h, json={"name": "Stream Test"}).json()["id"]
    r = client.post(f"/api/v1/campaigns/{cid}/streams", headers=h, json={
        "name": "S1", "output_type": "offer", "mode": "without_rotation",
    })
    assert r.status_code == 200
    assert r.json()["name"] == "S1"
    # Listed under the campaign.
    items = client.get(f"/api/v1/campaigns/{cid}/streams", headers=h).json()["items"]
    assert len(items) == 1


def test_stream_create_unknown_campaign_404(client, token):
    r = client.post("/api/v1/campaigns/999999/streams", headers=_auth(token), json={"name": "x"})
    assert r.status_code == 404


# ---------------------------------------------------------------------------
# Offers
# ---------------------------------------------------------------------------

def test_offer_create_accepts_major_units(client, token):
    h = _auth(token)
    r = client.post("/api/v1/offers", headers=h, json={
        "name": "Offer", "url": "https://x/?sub={subid}", "payout": 1.50,
    })
    assert r.status_code == 200
    assert r.json()["payout_minor"] == 150  # 1.50 -> 150 minor
    assert "Offer" in [o["name"] for o in client.get("/api/v1/offers", headers=h).json()["items"]]


def test_offer_create_validates(client, token):
    r = client.post("/api/v1/offers", headers=_auth(token), json={"name": "X"})
    assert r.status_code == 422


# ---------------------------------------------------------------------------
# Clicks / Conversions reads
# ---------------------------------------------------------------------------

def test_clicks_and_conversions_lists(client, token):
    h = _auth(token)
    r = client.get("/api/v1/clicks", headers=h)
    assert r.status_code == 200
    assert "items" in r.json()
    r2 = client.get("/api/v1/conversions", headers=h)
    assert r2.status_code == 200
    assert "items" in r2.json()


# ---------------------------------------------------------------------------
# Reports
# ---------------------------------------------------------------------------

def test_report_stats(client, token):
    r = client.get("/api/v1/reports/stats?group_by=date", headers=_auth(token))
    assert r.status_code == 200
    body = r.json()
    assert "kpis" in body and "rows" in body


def test_report_summary(client, token):
    r = client.get("/api/v1/reports/summary", headers=_auth(token))
    assert r.status_code == 200
    assert "clicks" in r.json()
