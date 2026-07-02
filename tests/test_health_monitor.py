from __future__ import annotations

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


def test_check_url_ok():
    from opentracker.core.health_monitor import check_url

    mock_resp = MagicMock()
    mock_resp.status_code = 200
    with patch("httpx.head", return_value=mock_resp):
        ok, detail = check_url("https://example.com")
    assert ok is True
    assert "200" in detail


def test_check_offer_health_persists(app, conn):
    from opentracker.core.health_monitor import check_offer_health

    def _seed(c):
        m = c.engine._opentracker_metadata
        c.execute(m.tables["cat_offers"].delete())
        return c.execute(m.tables["cat_offers"].insert().values(
            name="O", url="https://example.com", is_active=True,
        )).inserted_primary_key[0]

    offer_id = _run(conn, _seed)
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    with patch("httpx.head", return_value=mock_resp):
        result = _run(conn, lambda c: check_offer_health(c, offer_id))
    assert result.ok is True
    assert result.entity_type == "offer"


def test_stream_health_disable_action(app, conn):
    from opentracker.core.health_monitor import check_stream_health

    def _seed(c):
        m = c.engine._opentracker_metadata
        for t in ("cmp_streams", "cmp_campaigns", "cat_offers"):
            c.execute(m.tables[t].delete())
        oid = c.execute(m.tables["cat_offers"].insert().values(
            name="O", url="https://down.example.com", is_active=True,
        )).inserted_primary_key[0]
        cid = c.execute(m.tables["cmp_campaigns"].insert().values(
            name="C", slug="hc", is_active=True,
        )).inserted_primary_key[0]
        sid = c.execute(m.tables["cmp_streams"].insert().values(
            campaign_id=cid, name="S", position=0, output_type="offer",
            offer_id=oid, health_action="disable", is_active=True,
        )).inserted_primary_key[0]
        return sid

    stream_id = _run(conn, _seed)
    mock_resp = MagicMock()
    mock_resp.status_code = 503
    with patch("httpx.head", return_value=mock_resp):
        result = _run(conn, lambda c: check_stream_health(c, stream_id))
    assert result.ok is False
    assert result.action_taken == "disabled"

    def _is_active(c):
        from sqlalchemy import select
        streams = c.engine._opentracker_metadata.tables["cmp_streams"]
        row = c.execute(
            select(streams.c.is_active).where(streams.c.id == stream_id).limit(1)
        ).first()
        return row[0] if row else None

    assert _run(conn, _is_active) is False


def test_check_health_cli(app, conn):
    from typer.testing import CliRunner

    from opentracker.cli import app as cli_app

    runner = CliRunner()
    result = runner.invoke(cli_app, ["check-health"])
    assert result.exit_code == 0
    assert "Checked" in result.stdout
