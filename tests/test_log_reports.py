from __future__ import annotations

import json

import pytest

from opentracker.db import transaction


@pytest.fixture(scope="module")
def engine():
    from opentracker.web.app import create_app
    return create_app().state.engine


def _run(engine, fn):
    with transaction(engine) as fn_conn:
        return fn(fn_conn)


def _seed_logs(conn):
    m = conn.engine._opentracker_metadata
    for tname in (
        "conversions", "clicks", "stats_clicks_daily", "stats_conversions_daily",
        "visitors", "cmp_streams", "cmp_campaigns", "cat_offers",
        "cat_affiliate_networks",
    ):
        conn.execute(m.tables[tname].delete())

    from datetime import date

    from opentracker.core.schema import utcnow

    net_id = conn.execute(m.tables["cat_affiliate_networks"].insert().values(
        name="N", slug="n", offer_url_param="sub_id_1",
    )).inserted_primary_key[0]
    offer_id = conn.execute(m.tables["cat_offers"].insert().values(
        name="O", affiliate_network_id=net_id, url="https://o", payout_minor=100,
    )).inserted_primary_key[0]
    cid = conn.execute(m.tables["cmp_campaigns"].insert().values(
        name="C", slug="c", is_active=True,
    )).inserted_primary_key[0]
    sid = conn.execute(m.tables["cmp_streams"].insert().values(
        campaign_id=cid, name="S", position=0, output_type="offer", offer_id=offer_id,
    )).inserted_primary_key[0]
    ts = utcnow()
    d = date(2026, 3, 10)
    conn.execute(m.tables["clicks"].insert().values(
        id="CLICK_LOG_1", campaign_id=cid, stream_id=sid, offer_id=offer_id,
        occurred_at=ts, date=d, ip="1.2.3.4",
        geo_json=json.dumps({"country": "RU"}),
        sub_id_1="SUB_A", is_bot=False, is_unique=True, cost_minor=0,
    ))
    conn.execute(m.tables["clicks"].insert().values(
        id="CLICK_LOG_2", campaign_id=cid, stream_id=sid, offer_id=offer_id,
        occurred_at=ts, date=d, ip="5.6.7.8",
        geo_json=json.dumps({"country": "US"}),
        sub_id_1="SUB_B", is_bot=True, is_unique=False, cost_minor=0,
    ))
    conn.execute(m.tables["conversions"].insert().values(
        click_id="CLICK_LOG_1", transaction_id="TX1", campaign_id=cid,
        offer_id=offer_id, occurred_at=ts, date=d, status="sale",
        payout_minor=1500, currency="USD", sub_id_1="SUB_A",
    ))
    return cid, sid, d


def test_click_log_filters_country_and_sub_id(engine):
    from opentracker.core.click_log import ClickLogFilters, count_clicks, list_clicks

    setup = _run(engine, _seed_logs)
    cid, _sid, d = setup
    filters = ClickLogFilters(campaign_id=cid, country="RU", sub_id="SUB_A", date_from=d, date_to=d)
    rows = _run(engine, lambda c: list_clicks(c, filters=filters))
    assert len(rows) == 1
    assert rows[0]["id"] == "CLICK_LOG_1"
    total = _run(engine, lambda c: count_clicks(c, filters=filters))
    assert total == 1


def test_click_log_is_unique_filter(engine):
    from opentracker.core.click_log import ClickLogFilters, list_clicks

    setup = _run(engine, _seed_logs)
    cid, _sid, _d = setup
    filters = ClickLogFilters(campaign_id=cid, is_unique=True)
    rows = _run(engine, lambda c: list_clicks(c, filters=filters))
    assert len(rows) == 1
    assert rows[0]["is_unique"] is True


def test_conversion_log_filters(engine):
    from opentracker.core.conversion_log import ConversionLogFilters, list_conversions

    setup = _run(engine, _seed_logs)
    cid, sid, d = setup
    filters = ConversionLogFilters(
        campaign_id=cid, stream_id=sid, status="sale",
        click_id="CLICK_LOG_1", date_from=d, date_to=d,
    )
    rows = _run(engine, lambda c: list_conversions(c, filters=filters))
    assert len(rows) == 1
    assert rows[0]["revenue"] == "15.00"
    assert rows[0]["stream_id"] == sid


def test_clicks_to_csv_and_xlsx(engine):
    from opentracker.core.click_log import ClickLogFilters, clicks_to_csv, list_clicks
    from opentracker.core.export import rows_to_xlsx

    _run(engine, _seed_logs)
    rows = _run(engine, lambda c: list_clicks(c, filters=ClickLogFilters(), limit=10))
    csv_text = clicks_to_csv(rows)
    assert "CLICK_LOG_1" in csv_text
    assert "sub_id_1" in csv_text
    xlsx = rows_to_xlsx(rows, sheet_name="Clicks")
    assert len(xlsx) > 100
