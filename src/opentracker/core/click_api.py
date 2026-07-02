from __future__ import annotations

import secrets

from sqlalchemy import select
from sqlalchemy.engine import Connection

from opentracker.core.ingest import IngestResult


def new_click_api_token() -> str:
    return secrets.token_urlsafe(32)


def lookup_campaign_by_token(connection: Connection, token: str):
    campaigns = connection.engine._opentracker_metadata.tables["cmp_campaigns"]
    return connection.execute(
        select(campaigns).where(
            (campaigns.c.click_api_token == token) & campaigns.c.is_active.is_(True)
        ).limit(1)
    ).first()


def ensure_click_api_token(connection: Connection, campaign_id: int) -> str:
    """Return the campaign Click API token, generating one if missing."""
    campaigns = connection.engine._opentracker_metadata.tables["cmp_campaigns"]
    row = connection.execute(
        select(campaigns.c.click_api_token).where(campaigns.c.id == campaign_id).limit(1)
    ).first()
    if row and row[0]:
        return row[0]
    token = new_click_api_token()
    connection.execute(
        campaigns.update().where(campaigns.c.id == campaign_id).values(
            click_api_token=token,
        )
    )
    return token


def build_v3_payload(
    result: IngestResult,
    campaign_m,
    *,
    include_info: bool = True,
    include_log: bool = False,
    force_redirect_offer: bool = False,
    existing_cookie: str | None = None,
) -> dict:
    """Build a Keitaro-compatible Click API v3 JSON response."""
    target_url = result.target_url
    headers: list[str] = []
    body: str | None = None
    status: str | None = None
    content_type = "text/html; charset=utf-8"

    if result.status == "redirect" and target_url:
        if force_redirect_offer:
            body = target_url
            content_type = "text/plain; charset=utf-8"
        else:
            code = 301 if result.redirect_type == "http301" else 302
            status = str(code)
            headers = [f"Location: {target_url}"]
    elif result.status == "blank":
        body = ""
    elif result.status == "text":
        body = "Conversion tracked."
    elif result.status == "not_found":
        status = "404"
        body = "Not found"

    uniqueness_cookie = result.click_id or existing_cookie
    cookies_ttl = int(campaign_m.get("cookie_ttl_hours") or 24)

    payload: dict = {
        "body": body,
        "contentType": content_type,
        "headers": headers,
        "uniqueness_cookie": uniqueness_cookie,
        "cookies_ttl": cookies_ttl,
    }
    if status is not None:
        payload["status"] = status

    if include_log and result.traffic_log:
        payload["log"] = result.traffic_log

    if include_info:
        is_unique = bool(result.is_unique) if result.is_unique is not None else True
        info: dict = {
            "campaign_id": result.campaign_id,
            "stream_id": result.stream_id,
            "sub_id": result.click_id,
            "landing_id": result.landing_id,
            "offer_id": result.offer_id,
            "is_bot": result.is_bot,
            "uniqueness": {
                "campaign": is_unique,
                "stream": is_unique,
                "global": is_unique,
            },
        }
        if target_url:
            info["url"] = target_url
            info["type"] = "location" if result.status == "redirect" else result.status
        payload["info"] = info

    return payload
