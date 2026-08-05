from __future__ import annotations

from datetime import date

import pytest
from sqlalchemy import select

from opentracker.db import transaction


@pytest.fixture(scope="module")
def app():
    from opentracker.web.app import create_app
    return create_app()


def _campaign_id(engine, slug: str) -> int:
    with transaction(engine) as conn:
        m = conn.engine._opentracker_metadata
        t = m.tables["cmp_campaigns"]
        return conn.execute(select(t.c.id).where(t.c.slug == slug)).scalar()


def _col(engine, table: str, col: str, *, by_col: str, by_val) -> object:
    with transaction(engine) as conn:
        m = conn.engine._opentracker_metadata
        t = m.tables[table]
        return conn.execute(
            select(t.c[col]).where(t.c[by_col] == by_val)
        ).scalar()


@pytest.fixture()
def client(app):
    from fastapi.testclient import TestClient
    with TestClient(app) as c:
        c.post("/login", data={"email": "admin@example.local", "password": "admin", "next": "/"})
        yield c


# ---------------------------------------------------------------------------
# Campaign CRUD
# ---------------------------------------------------------------------------

def test_campaign_create_and_list(client, app):
    r = client.post("/campaigns/new", data={
        "name": "Test Campaign", "slug": "test-camp",
        "default_action": "404", "uniqueness_mode": "cookie",
        "cookie_ttl_hours": 24, "is_active": "true",
    }, follow_redirects=False)
    assert r.status_code == 303
    # Appears in the list.
    r2 = client.get("/campaigns")
    assert "Test Campaign" in r2.text


def test_campaign_edit_form(client, app):
    # Create then open the edit form.
    r = client.post("/campaigns/new", data={
        "name": "Edit Me", "slug": "edit-me", "is_active": "true",
    }, follow_redirects=False)
    assert r.status_code == 303
    cid = _campaign_id(app.state.engine, "edit-me")
    form = client.get(f"/campaigns/{cid}")
    assert form.status_code == 200
    assert "Edit Me" in form.text


def test_campaign_update(client, app):
    cid = _campaign_id(app.state.engine, "edit-me")
    r = client.post(f"/campaigns/{cid}", data={
        "name": "Edited Name", "slug": "edit-me", "is_active": "true",
    }, follow_redirects=False)
    assert r.status_code == 303
    name = _col(app.state.engine, "cmp_campaigns", "name", by_col="id", by_val=cid)
    assert name == "Edited Name"


def test_campaign_delete(client, app):
    cid = _campaign_id(app.state.engine, "edit-me")
    r = client.post(f"/campaigns/{cid}/delete", follow_redirects=False)
    assert r.status_code == 303


def test_campaign_delete_after_simulation(client, app):
    client.post("/campaigns/new", data={
        "name": "Simulated Delete", "slug": "simulated-delete", "is_active": "true",
    })
    cid = _campaign_id(app.state.engine, "simulated-delete")
    simulated = client.post(
        f"/campaigns/{cid}/simulate",
        data={"country": "RU", "source": "test"},
        follow_redirects=False,
    )
    assert simulated.status_code == 303
    assert "?toast=" in simulated.headers["location"]
    assert simulated.headers["location"].endswith("#traffic-log")

    deleted = client.post(f"/campaigns/{cid}/delete", follow_redirects=False)
    assert deleted.status_code == 303
    assert _campaign_id(app.state.engine, "simulated-delete") is None


def test_campaign_with_click_is_not_deleted_or_500(client, app):
    client.post("/campaigns/new", data={
        "name": "Protected Campaign", "slug": "protected-campaign", "is_active": "true",
    })
    cid = _campaign_id(app.state.engine, "protected-campaign")
    with transaction(app.state.engine) as conn:
        clicks = conn.engine._opentracker_metadata.tables["clicks"]
        conn.execute(clicks.insert().values(
            id="PROTECTED_CLICK", campaign_id=cid, date=date.today(),
        ))

    response = client.post(f"/campaigns/{cid}/delete", follow_redirects=False)
    assert response.status_code == 303
    assert _campaign_id(app.state.engine, "protected-campaign") == cid


def test_log_filters_accept_empty_select_values(client):
    query = "campaign_id=&stream_id=&status=sale&date_from=&date_to="
    assert client.get(f"/conversions?{query}").status_code == 200

    click_query = "campaign_id=&stream_id=&country=RU&date_from=&date_to="
    assert client.get(f"/clicks?{click_query}").status_code == 200

    assert client.get("/stats?campaign_id=&group_by=campaign").status_code == 200


# ---------------------------------------------------------------------------
# Stream + filter CRUD (visual filter editor)
# ---------------------------------------------------------------------------

def test_stream_and_filter_crud(client, app):
    # Create a campaign + offer first.
    client.post("/campaigns/new", data={
        "name": "Stream Camp", "slug": "stream-camp", "is_active": "true",
    })
    cid = _campaign_id(app.state.engine, "stream-camp")
    with transaction(app.state.engine) as conn:
        m = conn.engine._opentracker_metadata
        # Offer so the stream can point at it.
        oid = conn.execute(m.tables["cat_offers"].insert().values(
            name="O", url="https://x/?sub={subid}", payout_minor=100, currency="USD",
        )).inserted_primary_key[0]

    # Create a stream within the campaign.
    r = client.post(f"/campaigns/{cid}/streams/new", data={
        "name": "S1", "mode": "without_rotation", "output_type": "offer",
        "offer_id": str(oid), "is_active": "true",
    }, follow_redirects=False)
    assert r.status_code == 303

    with transaction(app.state.engine) as conn:
        m = conn.engine._opentracker_metadata
        sid = conn.execute(
            select(m.tables["cmp_streams"].c.id).where(m.tables["cmp_streams"].c.campaign_id == cid)
        ).scalar()

    # Open the stream editor.
    form = client.get(f"/streams/{sid}")
    assert form.status_code == 200
    assert "S1" in form.text

    # Add a filter condition (country IN [RU, US]).
    r = client.post(f"/streams/{sid}/filters/new", data={
        "field": "country", "op": "in", "value": '["RU", "US"]',
    }, follow_redirects=False)
    assert r.status_code == 303

    # The filter shows up on the stream page.
    form = client.get(f"/streams/{sid}")
    assert "country" in form.text
    assert "RU" in form.text

    # Delete the filter.
    with transaction(app.state.engine) as conn:
        m = conn.engine._opentracker_metadata
        fid = conn.execute(
            select(m.tables["cmp_stream_filters"].c.id).where(
                m.tables["cmp_stream_filters"].c.stream_id == sid
            )
        ).scalar()
    r = client.post(f"/filters/{fid}/delete", follow_redirects=False)
    assert r.status_code == 303


# ---------------------------------------------------------------------------
# Offers / Landings / Networks / Sources list pages render
# ---------------------------------------------------------------------------

def test_offers_page(client):
    assert client.get("/offers").status_code == 200


def test_landings_page(client):
    assert client.get("/landings").status_code == 200


def test_networks_page(client):
    assert client.get("/networks").status_code == 200


def test_sources_page(client):
    assert client.get("/sources").status_code == 200


def test_offer_create(client, app):
    r = client.post("/offers/new", data={
        "name": "New Offer", "url": "https://o.example/?sub={subid}",
        "payout_minor": "2.50", "currency": "USD", "is_active": "true",
    }, follow_redirects=False)
    assert r.status_code == 303
    payout = _col(app.state.engine, "cat_offers", "payout_minor", by_col="name", by_val="New Offer")
    assert payout == 250  # 2.50 -> 250 minor


# ---------------------------------------------------------------------------
# i18n
# ---------------------------------------------------------------------------

def test_locale_switch_sets_cookie(client):
    r = client.get("/set-locale/en", follow_redirects=False)
    assert r.status_code == 303
    assert "lang=en" in r.headers.get("set-cookie", "")


def test_locale_switch_rejects_external_referer(client):
    r = client.get(
        "/set-locale/en",
        headers={"Referer": "https://attacker.example/phishing"},
        follow_redirects=False,
    )
    assert r.headers["location"] == "/"


def test_locale_switch_normalizes_cookie(client):
    r = client.get("/set-locale/unsupported", follow_redirects=False)
    assert "lang=ru" in r.headers.get("set-cookie", "")


def test_english_translation_renders(client):
    # Set the cookie then load the dashboard — "Dashboard" is the EN label.
    client.get("/set-locale/en")
    r = client.get("/")
    assert "Dashboard" in r.text


def test_russian_translation_renders(client):
    client.get("/set-locale/ru")
    r = client.get("/")
    assert "Дашборд" in r.text
