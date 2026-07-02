from __future__ import annotations

import pytest
from sqlalchemy import select


@pytest.fixture(scope="module")
def app():
    from opentracker.web.app import create_app
    return create_app()


# ---------------------------------------------------------------------------
# Rate limiter (unit)
# ---------------------------------------------------------------------------

def test_ratelimit_under_ceiling_passes():
    from opentracker.core.ratelimit import is_limited, reset

    reset()
    for _ in range(5):
        assert is_limited("k", "ip1", max_hits=5, window_seconds=60) is False


def test_ratelimit_over_ceiling_blocks():
    from opentracker.core.ratelimit import is_limited, reset

    reset()
    for _ in range(3):
        assert is_limited("k", "ip2", max_hits=3, window_seconds=60) is False
    # 4th hit is blocked.
    assert is_limited("k", "ip2", max_hits=3, window_seconds=60) is True


def test_ratelimit_keys_are_independent():
    from opentracker.core.ratelimit import is_limited, reset

    reset()
    assert is_limited("click", "a", max_hits=1, window_seconds=60) is False
    assert is_limited("click", "a", max_hits=1, window_seconds=60) is True
    # Different identifier unaffected.
    assert is_limited("click", "b", max_hits=1, window_seconds=60) is False
    # Different namespace unaffected.
    assert is_limited("postback", "a", max_hits=1, window_seconds=60) is False


# ---------------------------------------------------------------------------
# Audit log — campaign create/delete writes to sys_audit_log
# ---------------------------------------------------------------------------

@pytest.fixture()
def client(app):
    from fastapi.testclient import TestClient
    with TestClient(app) as c:
        c.post("/login", data={"email": "admin@example.local", "password": "admin", "next": "/"})
        yield c


def _audit_count(engine, object_type: str, operation: str) -> int:
    from opentracker.db import transaction

    with transaction(engine) as conn:
        m = conn.engine._opentracker_metadata
        t = m.tables["sys_audit_log"]
        return conn.execute(
            select(t).where((t.c.object_type == object_type) & (t.c.operation == operation))
        ).all().__len__()


def test_campaign_create_writes_audit(client, app):
    before = _audit_count(app.state.engine, "campaign", "create")
    client.post("/campaigns/new", data={"name": "Audited", "slug": "audited", "is_active": "true"})
    after = _audit_count(app.state.engine, "campaign", "create")
    assert after == before + 1


def test_campaign_delete_writes_audit(client, app):
    client.post("/campaigns/new", data={
        "name": "Del Audited", "slug": "del-aud", "is_active": "true",
    })
    from opentracker.db import transaction

    with transaction(app.state.engine) as conn:
        m = conn.engine._opentracker_metadata
        cmp_t = m.tables["cmp_campaigns"]
        cid = conn.execute(select(cmp_t.c.id).where(cmp_t.c.slug == "del-aud")).scalar()
    before = _audit_count(app.state.engine, "campaign", "delete")
    client.post(f"/campaigns/{cid}/delete")
    after = _audit_count(app.state.engine, "campaign", "delete")
    assert after == before + 1


# ---------------------------------------------------------------------------
# Click API (Admin API)
# ---------------------------------------------------------------------------

@pytest.fixture()
def token(app):
    from opentracker.core.security import generate_api_token
    from opentracker.db import transaction

    with transaction(app.state.engine) as conn:
        m = conn.engine._opentracker_metadata
        users = m.tables["sys_users"]
        uid = conn.execute(
            select(users.c.id).where(users.c.email == "admin@example.local")
        ).scalar()
        return generate_api_token(conn, uid)


def test_click_api_returns_visitor_data(client, app, token):
    h = {"Authorization": f"Bearer {token}"}
    from opentracker.db import transaction

    # Seed a campaign + offer + stream so /click actually records a click.
    with transaction(app.state.engine) as conn:
        m = conn.engine._opentracker_metadata
        oid = conn.execute(m.tables["cat_offers"].insert().values(
            name="O", url="https://o/?sub={subid}", payout_minor=100, currency="USD",
        )).inserted_primary_key[0]
        cid = conn.execute(m.tables["cmp_campaigns"].insert().values(
            name="C", slug="click-api-test", is_active=True,
        )).inserted_primary_key[0]
        conn.execute(m.tables["cmp_streams"].insert().values(
            campaign_id=cid, name="S", position=0, output_type="offer",
            offer_id=oid, redirect_type="http302",
        ))
    # Reset the rate limiter so the click isn't accidentally blocked.
    from opentracker.core.ratelimit import reset as rl_reset
    rl_reset()
    client.get("/click/click-api-test", headers={"User-Agent": "Mozilla/5.0 Chrome"},
               follow_redirects=False)
    with transaction(app.state.engine) as conn:
        m = conn.engine._opentracker_metadata
        click_id = conn.execute(
            select(m.tables["clicks"].c.id).order_by(m.tables["clicks"].c.id.desc()).limit(1)
        ).scalar()
    r = client.get(f"/api/v1/clicks/{click_id}", headers=h)
    assert r.status_code == 200
    body = r.json()
    assert body["id"] == click_id
    assert "geo_json" in body and "device_json" in body


def test_click_api_unknown_404(client, app, token):
    r = client.get("/api/v1/clicks/NOPE", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 404
