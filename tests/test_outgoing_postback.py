from __future__ import annotations

from unittest.mock import MagicMock, patch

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


def _seed_outgoing_setup(conn, *, outgoing_url: str, status_filter: str | None = None):
    m = conn.engine._opentracker_metadata
    for tname in (
        "outgoing_postbacks", "conversions", "clicks", "stats_clicks_daily",
        "stats_conversions_daily", "visitors", "cmp_stream_filters", "cmp_streams",
        "cmp_campaigns", "cat_offers", "cat_affiliate_networks", "cat_traffic_sources",
    ):
        conn.execute(m.tables[tname].delete())

    source_id = conn.execute(m.tables["cat_traffic_sources"].insert().values(
        name="ExoClick", slug="exoclick",
        outgoing_postback_url=outgoing_url,
        outgoing_status_filter=status_filter,
        external_id_param="external_id",
    )).inserted_primary_key[0]
    net_id = conn.execute(m.tables["cat_affiliate_networks"].insert().values(
        name="N", slug="n", offer_url_param="sub_id_1",
    )).inserted_primary_key[0]
    offer_id = conn.execute(m.tables["cat_offers"].insert().values(
        name="O", affiliate_network_id=net_id, url="https://o/{subid}", payout_minor=500,
    )).inserted_primary_key[0]
    cid = conn.execute(m.tables["cmp_campaigns"].insert().values(
        name="Camp", slug="camp", is_active=True, traffic_source_id=source_id,
    )).inserted_primary_key[0]
    sid = conn.execute(m.tables["cmp_streams"].insert().values(
        campaign_id=cid, name="S", position=0, output_type="offer", offer_id=offer_id,
    )).inserted_primary_key[0]
    from opentracker.core.schema import utcnow
    conn.execute(m.tables["clicks"].insert().values(
        id="CLICK_OUT_1", campaign_id=cid, stream_id=sid, offer_id=offer_id,
        external_id="SRC_CLICK_99",
        occurred_at=utcnow(), date=utcnow().date(), ip="203.0.113.1",
    ))
    return source_id, cid


def test_resolve_external_id_uses_source_param(conn):
    from opentracker.core.outgoing_postback import resolve_external_id

    def _setup(c):
        m = c.engine._opentracker_metadata
        c.execute(m.tables["cat_traffic_sources"].delete())
        sid = c.execute(m.tables["cat_traffic_sources"].insert().values(
            name="FB", slug="fb", external_id_param="fbclid",
        )).inserted_primary_key[0]
        return sid

    source_id = _run(conn, _setup)
    ext = _run(conn, lambda c: resolve_external_id(
        c, traffic_source_id=source_id, params={"fbclid": "FB123"},
    ))
    assert ext == "FB123"


def test_outgoing_postback_fires_with_external_id_and_revenue(conn):
    from opentracker.core.postback import process_postback

    template = "https://source.example.com/pb?ext={external_id}&rev={revenue}&cid={click_id}"
    _run(conn, lambda c: _seed_outgoing_setup(c, outgoing_url=template))

    mock_resp = MagicMock()
    mock_resp.status_code = 200
    with patch("httpx.get", return_value=mock_resp) as mock_get:
        _run(conn, lambda c: process_postback(
            c, {"click_id": "CLICK_OUT_1", "payout": "12.50", "status": "sale", "tid": "TX1"},
        ))

    mock_get.assert_called_once()
    called_url = mock_get.call_args[0][0]
    assert "ext=SRC_CLICK_99" in called_url
    assert "rev=12.50" in called_url
    assert "cid=CLICK_OUT_1" in called_url

    n = _query(conn, lambda c: c.execute(
        select(func.count()).select_from(
            c.engine._opentracker_metadata.tables["outgoing_postbacks"]
        )
    ).scalar())
    assert n == 1


def test_outgoing_postback_skips_reject_by_default(conn):
    from opentracker.core.postback import process_postback

    template = "https://source.example.com/pb?ext={external_id}"
    _run(conn, lambda c: _seed_outgoing_setup(c, outgoing_url=template))

    with patch("httpx.get") as mock_get:
        _run(conn, lambda c: process_postback(
            c, {"click_id": "CLICK_OUT_1", "payout": "5", "status": "rejected", "tid": "TX2"},
        ))
    mock_get.assert_not_called()


def test_outgoing_postback_not_fired_on_duplicate(conn):
    from opentracker.core.postback import process_postback

    template = "https://source.example.com/pb?ext={external_id}"
    _run(conn, lambda c: _seed_outgoing_setup(c, outgoing_url=template))

    with patch("httpx.get", return_value=MagicMock(status_code=200)) as mock_get:
        _run(conn, lambda c: process_postback(
            c, {"click_id": "CLICK_OUT_1", "payout": "10", "status": "sale", "tid": "TX3"},
        ))
        _run(conn, lambda c: process_postback(
            c, {"click_id": "CLICK_OUT_1", "payout": "10", "status": "sale", "tid": "TX3"},
        ))
    assert mock_get.call_count == 1


def test_status_allowed_custom_filter():
    from opentracker.core.outgoing_postback import status_allowed

    assert status_allowed("sale", '["sale"]') is True
    assert status_allowed("lead", '["sale"]') is False
    assert status_allowed("reject", None) is False
    assert status_allowed("sale", "[]") is False
