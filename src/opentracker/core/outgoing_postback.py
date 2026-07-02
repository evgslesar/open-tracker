from __future__ import annotations

import json
import logging
from typing import Any

from sqlalchemy import desc, select
from sqlalchemy.engine import Connection

from opentracker.core.placeholders import substitute

logger = logging.getLogger(__name__)

_DEFAULT_STATUS_FILTER = ("sale", "lead", "rebill")


def _table(connection: Connection, name: str):
    return connection.engine._opentracker_metadata.tables[name]


def resolve_external_id(
    connection: Connection,
    *,
    traffic_source_id: int | None,
    params: dict[str, str],
) -> str | None:
    """Read the traffic-source click id from inbound campaign URL params."""
    param_name = "external_id"
    if traffic_source_id is not None:
        sources = _table(connection, "cat_traffic_sources")
        row = connection.execute(
            select(sources.c.external_id_param)
            .where(sources.c.id == traffic_source_id)
            .limit(1)
        ).first()
        if row and row[0]:
            param_name = row[0]
    val = params.get(param_name) or params.get("external_id")
    return val if val else None


def status_allowed(status: str, filter_raw: str | list | None) -> bool:
    """Return True when conversion status should trigger outgoing postback."""
    if not filter_raw:
        return status in _DEFAULT_STATUS_FILTER
    if isinstance(filter_raw, str):
        try:
            filter_raw = json.loads(filter_raw)
        except (ValueError, TypeError):
            return status in _DEFAULT_STATUS_FILTER
    if isinstance(filter_raw, list):
        if not filter_raw:
            # Explicitly saved with zero statuses selected: never fire.
            return False
        return status in filter_raw
    return True


def _macro_context_from_click(
    click_m: dict,
    *,
    campaign_name: str,
    status: str,
    payout_minor: int,
    currency: str,
    transaction_id: str,
) -> dict[str, Any]:
    ctx: dict[str, Any] = {
        "campaign_id": click_m.get("campaign_id"),
        "campaign_name": campaign_name,
        "stream_id": click_m.get("stream_id"),
        "offer_id": click_m.get("offer_id"),
        "landing_id": click_m.get("landing_id"),
        "source": click_m.get("source"),
        "keyword": click_m.get("keyword"),
        "creative": click_m.get("creative"),
        "external_id": click_m.get("external_id") or "",
        "sub_id_1": click_m.get("sub_id_1"),
        "sub_id_2": click_m.get("sub_id_2"),
        "sub_id_3": click_m.get("sub_id_3"),
        "status": status,
        "transaction_id": transaction_id,
        "payout_minor": str(payout_minor),
        "revenue": f"{payout_minor / 100:.2f}",
        "currency": currency,
    }
    raw_subs = click_m.get("sub_ids_json")
    if raw_subs:
        try:
            extra = json.loads(raw_subs) if isinstance(raw_subs, str) else raw_subs
            if isinstance(extra, dict):
                ctx.update(extra)
        except (ValueError, TypeError):
            pass
    for blob_key, fields in (
        ("geo_json", ("country", "region", "city")),
        ("device_json", ("browser", "os", "device_type")),
    ):
        raw = click_m.get(blob_key)
        if not raw:
            continue
        try:
            data = json.loads(raw) if isinstance(raw, str) else raw
            if isinstance(data, dict):
                for field in fields:
                    ctx[field] = data.get(field)
        except (ValueError, TypeError):
            pass
    return ctx


def fire_outgoing_postback(
    connection: Connection,
    *,
    conversion_id: int,
    click_id: str,
    campaign_id: int,
    status: str,
    payout_minor: int,
    currency: str,
    transaction_id: str,
) -> None:
    """Fire HTTP GET to the campaign's traffic source (best-effort)."""
    campaigns = _table(connection, "cmp_campaigns")
    campaign = connection.execute(
        select(
            campaigns.c.traffic_source_id,
            campaigns.c.name,
        ).where(campaigns.c.id == campaign_id).limit(1)
    ).first()
    if campaign is None or campaign._mapping["traffic_source_id"] is None:
        return

    source_id = campaign._mapping["traffic_source_id"]
    sources = _table(connection, "cat_traffic_sources")
    source = connection.execute(
        select(sources).where(sources.c.id == source_id).limit(1)
    ).first()
    if source is None:
        return

    sm = source._mapping
    template = (sm.get("outgoing_postback_url") or "").strip()
    if not template:
        return
    if not status_allowed(status, sm.get("outgoing_status_filter")):
        return

    clicks = _table(connection, "clicks")
    click_row = connection.execute(
        select(clicks).where(clicks.c.id == click_id).limit(1)
    ).first()
    if click_row is None:
        return

    ctx = _macro_context_from_click(
        dict(click_row._mapping),
        campaign_name=campaign._mapping["name"] or "",
        status=status,
        payout_minor=payout_minor,
        currency=currency,
        transaction_id=transaction_id,
    )
    url = substitute(template, click_id, ctx)

    response_code: int | None = None
    error: str | None = None
    try:
        import httpx

        resp = httpx.get(url, timeout=10, follow_redirects=True)
        response_code = resp.status_code
    except Exception as exc:  # noqa: BLE001 - best-effort postback, never crash the caller
        error = str(exc)
        logger.warning("outgoing postback failed: %s", exc)

    log = _table(connection, "outgoing_postbacks")
    connection.execute(log.insert().values(
        traffic_source_id=source_id,
        conversion_id=conversion_id,
        click_id=click_id,
        campaign_id=campaign_id,
        status=status,
        request_url=url,
        response_code=response_code,
        error=error,
    ))


def list_outgoing_postbacks(
    connection: Connection,
    *,
    traffic_source_id: int | None = None,
    limit: int = 50,
) -> list[dict]:
    """Return recent outgoing postback log entries."""
    log = _table(connection, "outgoing_postbacks")
    q = select(log).order_by(desc(log.c.id)).limit(limit)
    if traffic_source_id is not None:
        q = q.where(log.c.traffic_source_id == traffic_source_id)
    rows = connection.execute(q).all()
    return [dict(r._mapping) for r in rows]
