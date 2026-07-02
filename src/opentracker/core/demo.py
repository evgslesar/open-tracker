from __future__ import annotations

import json
import random
import secrets
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.engine import Connection

from opentracker.core.naming import unique_slug
from opentracker.core.schema import utcnow


def _table(connection: Connection, name: str):
    return connection.engine._opentracker_metadata.tables[name]


def seed_demo_data(connection: Connection) -> None:
    """Seed a couple of campaigns with synthetic clicks + conversions.

    Full-featured seeder lands in Stage 12; this minimal version exists so the
    dashboard has something to chart right after install.
    """
    campaigns_t = _table(connection, "cmp_campaigns")
    streams_t = _table(connection, "cmp_streams")
    offers_t = _table(connection, "cat_offers")
    networks_t = _table(connection, "cat_affiliate_networks")
    sources_t = _table(connection, "cat_traffic_sources")
    clicks_t = _table(connection, "clicks")
    conv_t = _table(connection, "conversions")

    if connection.execute(select(campaigns_t.c.id).limit(1)).first():
        return  # already seeded

    # Affiliate network + traffic source
    net_id = connection.execute(
        networks_t.insert().values(
            name="Demo Network",
            slug=unique_slug(connection, "Demo Network", table="cat_affiliate_networks"),
            offer_url_param="sub_id_1",
            postback_template=(
                "https://tracker.example.com/postback"
                "?subid={click_id}&payout={payout}&status={status}"
            ),
        )
    ).inserted_primary_key[0]

    src_id = connection.execute(
        sources_t.insert().values(
            name="ExoClick (demo)",
            slug=unique_slug(connection, "ExoClick demo", table="cat_traffic_sources"),
            source_param="source", keyword_param="keyword", creative_param="creative",
        )
    ).inserted_primary_key[0]

    # Offers
    offer_ids = []
    for i, name in enumerate(["Offer A", "Offer B", "Offer C", "Offer D"]):
        oid = connection.execute(
            offers_t.insert().values(
                name=name, affiliate_network_id=net_id,
                url=f"https://offer{i + 1}.example.com/?sub_id_1={{subid}}",
                payout_minor=random.choice([500, 1000, 1500, 2000, 2500]),
                currency="USD",
            )
        ).inserted_primary_key[0]
        offer_ids.append(oid)

    # Two campaigns, three streams each
    campaign_ids = []
    for ci, cname in enumerate(["Push Campaign", "Native Campaign"]):
        cid = connection.execute(
            campaigns_t.insert().values(
                name=cname, slug=unique_slug(connection, cname),
                traffic_source_id=src_id, is_active=True,
            )
        ).inserted_primary_key[0]
        campaign_ids.append(cid)
        for si in range(3):
            offer_id = offer_ids[(ci + si) % len(offer_ids)]
            connection.execute(
                streams_t.insert().values(
                    campaign_id=cid, name=f"Stream {si + 1}", position=si,
                    mode="without_rotation", output_type="offer",
                    offer_id=offer_id, redirect_type="http302",
                )
            )

    # Synthetic clicks + conversions over the last 30 days
    countries = ["RU", "US", "DE", "BR", "IN", "GB", "FR"]
    oss = ["Windows", "Android", "iOS", "macOS"]
    browsers = ["Chrome", "Safari", "Firefox", "Edge"]
    device_types = ["desktop", "mobile", "tablet"]
    now = utcnow()
    streams_by_campaign = {
        cid: [r._mapping["id"] for r in connection.execute(
            select(streams_t.c.id).where(streams_t.c.campaign_id == cid)
        ).all()]
        for cid in campaign_ids
    }

    click_count = 0
    for day_offset in range(30, 0, -1):
        day = (now - timedelta(days=day_offset)).date()
        daily = random.randint(40, 200)
        for _ in range(daily):
            cid = random.choice(campaign_ids)
            sid = random.choice(streams_by_campaign[cid])
            oid = connection.execute(
                select(streams_t.c.offer_id).where(streams_t.c.id == sid)
            ).scalar()
            country = random.choice(countries)
            os_name = random.choice(oss)
            browser = random.choice(browsers)
            dtype = random.choice(device_types)
            click_id = secrets.token_urlsafe(16)[:20]
            ts = now - timedelta(days=day_offset, hours=random.randint(0, 23))
            is_bot = random.random() < 0.05
            connection.execute(clicks_t.insert().values(
                id=click_id, campaign_id=cid, stream_id=sid, offer_id=oid,
                occurred_at=ts, date=day,
                source=random.choice(["push", "native", "pop", "banner"]),
                keyword=f"kw{random.randint(1, 12)}",
                creative=f"cr{random.randint(1, 8)}",
                ip=f"203.0.113.{random.randint(1, 254)}",
                geo_json=json.dumps({"country": country, "city": "—", "isp": "Demo ISP"}),
                device_json=json.dumps({"os": os_name, "browser": browser, "device_type": dtype}),
                user_agent="DemoUA/1.0",
                is_bot=is_bot, is_unique=random.random() < 0.7,
                cost_minor=random.choice([10, 20, 30, 50]),
            ))
            click_count += 1
            # ~6% conversion rate
            if not is_bot and random.random() < 0.06:
                payout = random.choice([500, 1000, 1500, 2000, 2500])
                connection.execute(conv_t.insert().values(
                    click_id=click_id, transaction_id=secrets.token_urlsafe(12),
                    campaign_id=cid, offer_id=oid,
                    occurred_at=ts, date=day,
                    status=random.choice(["sale", "lead", "sale", "sale"]),
                    payout_minor=payout, currency="USD",
                ))
    # silence unused var lint in case no conversions
    _ = click_count
