from __future__ import annotations

from datetime import UTC, datetime

import pytest

from opentracker.db import transaction


@pytest.fixture(scope="module")
def engine():
    from opentracker.web.app import create_app
    return create_app().state.engine


def _run(engine, fn):
    with transaction(engine) as conn:
        return fn(conn)


def _setup_cap_campaign(conn):
    m = conn.engine._opentracker_metadata
    for tname in (
        "cmp_visitor_bindings", "conversions", "clicks", "stats_clicks_daily",
        "stats_conversions_daily", "visitors", "cmp_stream_filters",
        "cmp_stream_targets", "cmp_streams", "cmp_campaigns", "cat_group_items",
        "cat_groups", "cat_landings", "cat_offers", "cat_affiliate_networks",
        "cat_traffic_sources",
    ):
        conn.execute(m.tables[tname].delete())

    net_id = conn.execute(m.tables["cat_affiliate_networks"].insert().values(
        name="Net", slug="net", offer_url_param="sub_id_1",
    )).inserted_primary_key[0]
    offer_primary = conn.execute(m.tables["cat_offers"].insert().values(
        name="Primary", affiliate_network_id=net_id,
        url="https://primary.example.com/?id={subid}",
        payout_minor=1000, currency="USD",
        cap_daily=2, cap_timezone="UTC",
    )).inserted_primary_key[0]
    offer_alt = conn.execute(m.tables["cat_offers"].insert().values(
        name="Alternative", affiliate_network_id=net_id,
        url="https://alt.example.com/?id={subid}",
        payout_minor=1000, currency="USD",
    )).inserted_primary_key[0]
    conn.execute(m.tables["cat_offers"].update().where(
        m.tables["cat_offers"].c.id == offer_primary
    ).values(alternative_offer_id=offer_alt))

    cid = conn.execute(m.tables["cmp_campaigns"].insert().values(
        name="Cap", slug="cap-test", is_active=True, default_action="404",
    )).inserted_primary_key[0]
    conn.execute(m.tables["cmp_streams"].insert().values(
        campaign_id=cid, name="S1", position=0, mode="without_rotation",
        output_type="offer", offer_id=offer_primary,
    ))
    return cid, offer_primary, offer_alt


def _seed_conversions(conn, click_id: str, campaign_id: int, offer_id: int, count: int):
    m = conn.engine._opentracker_metadata
    now = datetime.now(UTC).replace(tzinfo=None)
    today = now.date()
    for i in range(count):
        conn.execute(m.tables["conversions"].insert().values(
            click_id=click_id,
            transaction_id=f"tid-{offer_id}-{i}",
            campaign_id=campaign_id,
            offer_id=offer_id,
            occurred_at=now,
            date=today,
            status="sale",
            payout_minor=1000,
            currency="USD",
        ))


def test_resolve_capped_offer_uses_alternative(engine):
    from opentracker.core.conversion_cap import is_offer_at_cap, resolve_capped_offer
    from opentracker.core.streams import resolve_stream

    setup = _run(engine, _setup_cap_campaign)
    cid, offer_primary, offer_alt = setup

    def _seed(conn):
        conn.execute(conn.engine._opentracker_metadata.tables["clicks"].insert().values(
            id="clickcap01", campaign_id=cid, offer_id=offer_primary,
            occurred_at=datetime.now(UTC).replace(tzinfo=None),
            date=datetime.now(UTC).date(), is_bot=False, is_unique=True,
        ))
        _seed_conversions(conn, "clickcap01", cid, offer_primary, 2)

    _run(engine, _seed)
    assert _run(engine, lambda c: is_offer_at_cap(c, offer_primary))
    assert _run(engine, lambda c: resolve_capped_offer(c, offer_primary)) == offer_alt

    context = {"hour": 12, "dow": 3, "ip": "9.9.9.9", "ua": "CapTest"}
    res = _run(engine, lambda c: resolve_stream(c, cid, context))
    assert res.offer_id == offer_alt


def test_cap_excludes_rebill_when_allow_upsells(engine):
    from opentracker.core.conversion_cap import count_daily_conversions, is_offer_at_cap

    def _setup(conn):
        m = conn.engine._opentracker_metadata
        for tname in (
            "conversions", "clicks", "cmp_visitor_bindings", "cmp_stream_targets",
            "cmp_stream_filters", "cmp_streams", "cmp_campaigns",
            "cat_offers", "cat_affiliate_networks",
        ):
            conn.execute(m.tables[tname].delete())
        net_id = conn.execute(m.tables["cat_affiliate_networks"].insert().values(
            name="N", slug="n", offer_url_param="s",
        )).inserted_primary_key[0]
        oid = conn.execute(m.tables["cat_offers"].insert().values(
            name="O", affiliate_network_id=net_id, url="https://x.com",
            cap_daily=2, allow_upsells=True,
        )).inserted_primary_key[0]
        cid = conn.execute(m.tables["cmp_campaigns"].insert().values(
            name="C", slug="c", is_active=True,
        )).inserted_primary_key[0]
        conn.execute(m.tables["clicks"].insert().values(
            id="c1", campaign_id=cid, offer_id=oid,
            occurred_at=datetime.now(UTC).replace(tzinfo=None),
            date=datetime.now(UTC).date(), is_bot=False, is_unique=True,
        ))
        now = datetime.now(UTC).replace(tzinfo=None)
        today = now.date()
        for i, status in enumerate(("sale", "rebill")):
            conn.execute(m.tables["conversions"].insert().values(
                click_id="c1", transaction_id=f"t{i}", campaign_id=cid, offer_id=oid,
                occurred_at=now, date=today, status=status, payout_minor=100, currency="USD",
            ))
        return oid, cid

    oid, cid = _run(engine, _setup)
    count = _run(engine, lambda c: count_daily_conversions(
        c, oid, timezone="UTC", allow_upsells=True,
    ))
    assert count == 1
    assert not _run(engine, lambda c: is_offer_at_cap(c, oid))

    def _add_sale(conn):
        now = datetime.now(UTC).replace(tzinfo=None)
        conn.execute(conn.engine._opentracker_metadata.tables["conversions"].insert().values(
            click_id="c1", transaction_id="t-extra", campaign_id=cid, offer_id=oid,
            occurred_at=now, date=now.date(), status="sale", payout_minor=100, currency="USD",
        ))

    _run(engine, _add_sale)
    assert _run(engine, lambda c: is_offer_at_cap(c, oid))


def test_rotation_drops_capped_offers_without_alternative(engine):
    """When every rotation target is capped and none has a usable alternative,
    the stream must not fall back to serving a capped offer."""
    from opentracker.core.streams import _pick_stream_target

    def _setup(conn):
        m = conn.engine._opentracker_metadata
        for tname in (
            "conversions", "clicks", "cmp_stream_targets", "cmp_streams",
            "cmp_campaigns", "cat_offers", "cat_affiliate_networks",
        ):
            conn.execute(m.tables[tname].delete())
        net_id = conn.execute(m.tables["cat_affiliate_networks"].insert().values(
            name="N", slug="n", offer_url_param="s",
        )).inserted_primary_key[0]
        offers = []
        for i in range(2):
            oid = conn.execute(m.tables["cat_offers"].insert().values(
                name=f"O{i}", affiliate_network_id=net_id, url="https://x.com",
                cap_daily=1,
            )).inserted_primary_key[0]
            offers.append(oid)
        cid = conn.execute(m.tables["cmp_campaigns"].insert().values(
            name="C", slug="rot-cap", is_active=True,
        )).inserted_primary_key[0]
        sid = conn.execute(m.tables["cmp_streams"].insert().values(
            campaign_id=cid, name="S", position=0, mode="weight",
            output_type="offer",
        )).inserted_primary_key[0]
        for oid in offers:
            conn.execute(m.tables["cmp_stream_targets"].insert().values(
                stream_id=sid, target_type="offer", offer_id=oid, weight=50,
            ))
        now = datetime.now(UTC).replace(tzinfo=None)
        for i, oid in enumerate(offers):
            conn.execute(m.tables["clicks"].insert().values(
                id=f"rc{i}", campaign_id=cid, offer_id=oid,
                occurred_at=now, date=now.date(), is_bot=False, is_unique=True,
            ))
            conn.execute(m.tables["conversions"].insert().values(
                click_id=f"rc{i}", transaction_id=f"trc{i}", campaign_id=cid,
                offer_id=oid, occurred_at=now, date=now.date(),
                status="sale", payout_minor=100, currency="USD",
            ))
        return sid, offers

    sid, offers = _run(engine, _setup)

    def _targets(conn):
        from opentracker.core.streams import fetch_stream_targets
        return fetch_stream_targets(conn, sid)

    targets = _run(engine, _targets)
    result = _run(engine, lambda c: _pick_stream_target(c, targets))
    assert result == (None, None)


def test_ingest_redirects_to_alternative_when_capped(engine):
    from opentracker.core.ingest import SyncIngestor

    setup = _run(engine, _setup_cap_campaign)
    cid, offer_primary, offer_alt = setup

    def _seed(conn):
        conn.execute(conn.engine._opentracker_metadata.tables["clicks"].insert().values(
            id="clickcap02", campaign_id=cid, offer_id=offer_primary,
            occurred_at=datetime.now(UTC).replace(tzinfo=None),
            date=datetime.now(UTC).date(), is_bot=False, is_unique=True,
        ))
        _seed_conversions(conn, "clickcap02", cid, offer_primary, 2)

    _run(engine, _seed)

    with transaction(engine) as conn:
        result = SyncIngestor().handle(
            conn,
            campaign_slug="cap-test",
            params={},
            ip="8.8.8.8",
            user_agent="CapIngestTest",
            accept_language="en",
            referer=None,
        )
    assert result.status == "redirect"
    assert result.target_url and "alt.example.com" in result.target_url
    assert result.offer_id == offer_alt
