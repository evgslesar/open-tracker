from __future__ import annotations

import json
from datetime import date, datetime
from unittest.mock import MagicMock, patch

import pytest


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


def _seed_capi(conn):
    m = conn.engine._opentracker_metadata
    for t in ("capi_events", "conversions", "clicks", "cmp_integrations",
              "cmp_streams", "cmp_campaigns"):
        conn.execute(m.tables[t].delete())
    iid = conn.execute(m.tables["cmp_integrations"].insert().values(
        name="FB", kind="facebook_capi", is_active=True,
        config_json=json.dumps({
            "pixel_id": "123",
            "access_token": "tok",
            "status_filter": ["sale"],
        }),
    )).inserted_primary_key[0]
    cid = conn.execute(m.tables["cmp_campaigns"].insert().values(
        name="C", slug="capi", is_active=True,
    )).inserted_primary_key[0]
    click_id = "capiclick01"
    d = date(2026, 1, 1)
    conn.execute(m.tables["clicks"].insert().values(
        id=click_id, campaign_id=cid, stream_id=None,
        occurred_at=datetime(2026, 1, 1), date=d,
        ip="1.2.3.4", user_agent="test", is_bot=False,
    ))
    conv_id = conn.execute(m.tables["conversions"].insert().values(
        click_id=click_id, transaction_id="t1", campaign_id=cid,
        occurred_at=datetime(2026, 1, 1), date=d, status="sale",
        payout_minor=500, currency="USD",
    )).inserted_primary_key[0]
    return iid, conv_id, click_id, cid


def test_fire_facebook_capi(app, conn):
    from opentracker.core.capi import fire_capi_events

    iid, conv_id, click_id, cid = _run(conn, _seed_capi)
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.text = "ok"
    with patch("httpx.post", return_value=mock_resp) as post:
        results = _run(conn, lambda c: fire_capi_events(
            c,
            conversion_id=conv_id,
            click_id=click_id,
            campaign_id=cid,
            stream_id=None,
            status="sale",
            payout_minor=500,
            currency="USD",
        ))
    assert len(results) == 1
    assert results[0]["ok"] is True
    post.assert_called_once()

    def _log_count(c):
        from sqlalchemy import func, select
        capi = c.engine._opentracker_metadata.tables["capi_events"]
        row = c.execute(select(func.count()).select_from(capi)).scalar()
        return row or 0

    assert _run(conn, _log_count) >= 1


def test_capi_integration_scoped_to_other_campaign_does_not_fire(app, conn):
    """An integration scoped to campaign A must not fire for campaign B's conversions."""
    from opentracker.core.capi import fire_capi_events

    def _seed(c):
        iid, conv_id, click_id, cid = _seed_capi(c)
        m = c.engine._opentracker_metadata
        other_cid = c.execute(m.tables["cmp_campaigns"].insert().values(
            name="Other", slug="capi-other", is_active=True,
        )).inserted_primary_key[0]
        c.execute(m.tables["cmp_integrations"].update().where(
            m.tables["cmp_integrations"].c.id == iid
        ).values(campaign_id=other_cid))
        return iid, conv_id, click_id, cid, other_cid

    iid, conv_id, click_id, cid, other_cid = _run(conn, _seed)
    with patch("httpx.post") as post:
        results = _run(conn, lambda c: fire_capi_events(
            c,
            conversion_id=conv_id,
            click_id=click_id,
            campaign_id=cid,
            stream_id=None,
            status="sale",
            payout_minor=500,
            currency="USD",
        ))
    assert results == []
    post.assert_not_called()

    with patch("httpx.post", return_value=MagicMock(status_code=200, text="ok")) as post2:
        results2 = _run(conn, lambda c: fire_capi_events(
            c,
            conversion_id=conv_id,
            click_id=click_id,
            campaign_id=other_cid,
            stream_id=None,
            status="sale",
            payout_minor=500,
            currency="USD",
        ))
    assert len(results2) == 1
    post2.assert_called_once()


def test_capi_global_integration_fires_for_any_campaign(app, conn):
    """An integration with no campaign_id (global) fires for every campaign."""
    from opentracker.core.capi import fire_capi_events

    iid, conv_id, click_id, cid = _run(conn, _seed_capi)
    with patch("httpx.post", return_value=MagicMock(status_code=200, text="ok")) as post:
        results = _run(conn, lambda c: fire_capi_events(
            c,
            conversion_id=conv_id,
            click_id=click_id,
            campaign_id=cid,
            stream_id=None,
            status="sale",
            payout_minor=500,
            currency="USD",
        ))
    assert len(results) == 1
    post.assert_called_once()


def test_capi_skips_reject_status(app, conn):
    from opentracker.core.capi import fire_capi_events

    _, conv_id, click_id, cid = _run(conn, _seed_capi)
    with patch("httpx.post") as post:
        results = _run(conn, lambda c: fire_capi_events(
            c,
            conversion_id=conv_id,
            click_id=click_id,
            campaign_id=cid,
            stream_id=None,
            status="reject",
            payout_minor=0,
            currency="USD",
        ))
    assert results == []
    post.assert_not_called()
