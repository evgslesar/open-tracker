from __future__ import annotations

import logging

from sqlalchemy import select
from sqlalchemy.engine import Connection

logger = logging.getLogger(__name__)

WEBHOOK_SETTINGS_KEY = "conversion_webhook_url"


def _table(connection: Connection, name: str):
    return connection.engine._opentracker_metadata.tables[name]


def get_webhook_url(connection: Connection) -> str | None:
    settings = _table(connection, "sys_settings")
    row = connection.execute(
        select(settings.c.value).where(settings.c.key == WEBHOOK_SETTINGS_KEY).limit(1)
    ).first()
    if row is None or not row[0]:
        return None
    return str(row[0]).strip() or None


def set_webhook_url(connection: Connection, url: str | None) -> None:
    settings = _table(connection, "sys_settings")
    key = WEBHOOK_SETTINGS_KEY
    if not url:
        connection.execute(settings.delete().where(settings.c.key == key))
        return
    existing = connection.execute(
        select(settings.c.key).where(settings.c.key == key).limit(1)
    ).first()
    if existing:
        connection.execute(
            settings.update().where(settings.c.key == key).values(value=url)
        )
    else:
        connection.execute(settings.insert().values(key=key, value=url))


def notify_conversion(
    connection: Connection,
    *,
    conversion_id: int,
    click_id: str,
    campaign_id: int,
    status: str,
    payout_minor: int,
) -> None:
    """POST conversion payload to the configured webhook URL (best-effort)."""
    url = get_webhook_url(connection)
    if not url:
        return
    import httpx

    payload = {
        "conversion_id": conversion_id,
        "click_id": click_id,
        "campaign_id": campaign_id,
        "status": status,
        "payout_minor": payout_minor,
    }
    try:
        httpx.post(url, json=payload, timeout=10)
    except Exception as exc:  # noqa: BLE001 - best-effort notification, never crash the caller
        logger.warning("conversion webhook failed: %s", exc)
