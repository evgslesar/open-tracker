from __future__ import annotations

import io
import zipfile
from datetime import date, datetime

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


def _seed_preload_campaign(conn):
    m = conn.engine._opentracker_metadata
    for t in ("clicks", "cmp_streams", "cmp_campaigns", "cat_landings", "cat_offers"):
        conn.execute(m.tables[t].delete())
    offer_id = conn.execute(m.tables["cat_offers"].insert().values(
        name="O", url="https://merchant.example.com/?sub={subid}", payout_minor=100,
    )).inserted_primary_key[0]
    landing_id = conn.execute(m.tables["cat_landings"].insert().values(
        name="LP", url="https://lp.example.com/page?c={subid}",
        landing_type="preload", is_active=True,
    )).inserted_primary_key[0]
    cid = conn.execute(m.tables["cmp_campaigns"].insert().values(
        name="C", slug="preload-c", is_active=True,
    )).inserted_primary_key[0]
    sid = conn.execute(m.tables["cmp_streams"].insert().values(
        campaign_id=cid, name="S", position=0, output_type="landing",
        landing_id=landing_id, redirect_type="http302",
    )).inserted_primary_key[0]
    click_id = "clkpreload01"
    d = date(2026, 1, 1)
    conn.execute(m.tables["clicks"].insert().values(
        id=click_id, campaign_id=cid, stream_id=sid,
        offer_id=offer_id, landing_id=landing_id,
        occurred_at=datetime(2026, 1, 1), date=d, is_bot=False,
    ))
    return click_id, landing_id


def test_resolve_landing_target_preload_returns_serve_url(app, conn):
    from opentracker.core.landing_serve import resolve_landing_target, serve_url_for_click

    click_id, landing_id = _run(conn, _seed_preload_campaign)
    url = _run(conn, lambda c: resolve_landing_target(
        c, landing_id=landing_id, click_id=click_id, context={},
    ))
    assert url == serve_url_for_click(click_id)


def test_extract_landing_zip(app, conn):
    from opentracker.core.landing_serve import _local_index_path, extract_landing_zip

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("index.html", "<html><body>hi {offer}</body></html>")
    info = extract_landing_zip(999, buf.getvalue())
    assert info["ok"] is True
    assert info["has_index"] is True
    assert _local_index_path(999) is not None


def test_serve_local_landing(app, conn):
    from opentracker.core.landing_serve import extract_landing_zip, serve_landing

    click_id, landing_id = _run(conn, _seed_preload_campaign)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("index.html", "<html><body>offer={offer}</body></html>")
    extract_landing_zip(landing_id, buf.getvalue())
    _run(conn, lambda c: c.execute(
        c.engine._opentracker_metadata.tables["cat_landings"].update()
        .where(c.engine._opentracker_metadata.tables["cat_landings"].c.id == landing_id)
        .values(landing_type="local", is_local=True)
    ))
    result = _run(conn, lambda c: serve_landing(c, click_id=click_id))
    assert result.status == "ok"
    assert b"offer=" in result.body


def test_serve_local_landing_injects_static_base_href(app, conn):
    from opentracker.core.landing_serve import extract_landing_zip, serve_landing

    click_id, landing_id = _run(conn, _seed_preload_campaign)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(
            "index.html",
            '<html><head><link href="style.css"></head><body>hi</body></html>',
        )
        zf.writestr("style.css", "body{color:red}")
    extract_landing_zip(landing_id, buf.getvalue())
    _run(conn, lambda c: c.execute(
        c.engine._opentracker_metadata.tables["cat_landings"].update()
        .where(c.engine._opentracker_metadata.tables["cat_landings"].c.id == landing_id)
        .values(landing_type="local", is_local=True)
    ))
    result = _run(conn, lambda c: serve_landing(c, click_id=click_id))
    assert result.status == "ok"
    assert f'<base href="/lp/static/{landing_id}/">'.encode() in result.body


def test_lp_static_serves_asset_without_click_id(app, conn):
    from fastapi.testclient import TestClient

    _, landing_id = _run(conn, _seed_preload_campaign)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("index.html", "<html></html>")
        zf.writestr("style.css", "body{color:red}")
    from opentracker.core.landing_serve import extract_landing_zip
    extract_landing_zip(landing_id, buf.getvalue())
    _run(conn, lambda c: c.execute(
        c.engine._opentracker_metadata.tables["cat_landings"].update()
        .where(c.engine._opentracker_metadata.tables["cat_landings"].c.id == landing_id)
        .values(landing_type="local")
    ))
    with TestClient(app) as client:
        r = client.get(f"/lp/static/{landing_id}/style.css")
    assert r.status_code == 200
    assert b"color:red" in r.content


def test_lp_static_blocks_path_traversal(app, conn):
    from fastapi.testclient import TestClient

    with TestClient(app) as client:
        r = client.get("/lp/static/999999/../../etc/passwd")
    assert r.status_code in (404, 400)


def test_extract_landing_zip_rejects_zip_slip():
    from opentracker.core.landing_serve import extract_landing_zip

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("../../evil.txt", "pwned")
    info = extract_landing_zip(998, buf.getvalue())
    assert info["ok"] is False


def test_lp_serve_http(app, conn):
    from fastapi.testclient import TestClient

    click_id, landing_id = _run(conn, _seed_preload_campaign)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("index.html", "<html><body>local</body></html>")
    from opentracker.core.landing_serve import extract_landing_zip
    extract_landing_zip(landing_id, buf.getvalue())
    _run(conn, lambda c: c.execute(
        c.engine._opentracker_metadata.tables["cat_landings"].update()
        .where(c.engine._opentracker_metadata.tables["cat_landings"].c.id == landing_id)
        .values(landing_type="local")
    ))
    with TestClient(app) as client:
        r = client.get("/lp/serve", params={"click_id": click_id})
    assert r.status_code == 200
    assert b"local" in r.content
