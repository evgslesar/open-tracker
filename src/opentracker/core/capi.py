from __future__ import annotations

import hashlib
import json
import logging
import re
import time
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.engine import Connection

logger = logging.getLogger(__name__)

_CAPI_KINDS = frozenset({"facebook_capi", "google_ads", "tiktok"})

_STATUS_EVENT_MAP = {
    "facebook_capi": {
        "sale": "Purchase",
        "lead": "Lead",
        "rebill": "Purchase",
        "reject": None,
    },
    "google_ads": {
        "sale": "purchase",
        "lead": "lead",
        "rebill": "purchase",
        "reject": None,
    },
    "tiktok": {
        "sale": "CompletePayment",
        "lead": "SubmitForm",
        "rebill": "CompletePayment",
        "reject": None,
    },
}


def _table(connection: Connection, name: str):
    return connection.engine._opentracker_metadata.tables[name]


def _parse_config(raw: str | dict | None) -> dict:
    if not raw:
        return {}
    if isinstance(raw, dict):
        return raw
    try:
        return json.loads(raw)
    except (ValueError, TypeError):
        return {}


def _log_event(
    connection: Connection,
    *,
    integration_id: int | None,
    conversion_id: int,
    click_id: str,
    kind: str,
    request_url: str | None,
    request_body: str | None,
    response_code: int | None,
    error: str | None,
) -> None:
    capi = _table(connection, "capi_events")
    connection.execute(capi.insert().values(
        integration_id=integration_id,
        conversion_id=conversion_id,
        click_id=click_id,
        kind=kind,
        request_url=request_url,
        request_body=request_body,
        response_code=response_code,
        error=error,
    ))


def _integrations_for_click(
    connection: Connection, stream_id: int | None, campaign_id: int | None
) -> list[dict]:
    """Integrations that should fire for this conversion.

    An integration with no ``campaign_id`` is account-wide and fires for
    every campaign. One scoped to a ``campaign_id`` only fires for that
    campaign's own conversions, so separate ad accounts/pixels configured
    for different campaigns don't receive each other's events.
    """
    integrations = _table(connection, "cmp_integrations")
    conds = [
        integrations.c.is_active.is_(True),
        integrations.c.kind.in_(tuple(_CAPI_KINDS)),
    ]
    if campaign_id is not None:
        conds.append(
            integrations.c.campaign_id.is_(None) | (integrations.c.campaign_id == campaign_id)
        )
    else:
        conds.append(integrations.c.campaign_id.is_(None))
    rows = list(connection.execute(select(integrations).where(*conds)).mappings().all())
    if stream_id is not None:
        streams = _table(connection, "cmp_streams")
        stream = connection.execute(
            select(streams.c.integration_id).where(streams.c.id == stream_id).limit(1)
        ).first()
        if stream and stream[0]:
            sid = stream[0]
            stream_int = connection.execute(
                select(integrations).where(integrations.c.id == sid).limit(1)
            ).mappings().first()
            if stream_int and stream_int["kind"] in _CAPI_KINDS:
                if not any(r["id"] == stream_int["id"] for r in rows):
                    rows.append(stream_int)
    return [dict(r) for r in rows]


def fire_capi_events(
    connection: Connection,
    *,
    conversion_id: int,
    click_id: str,
    campaign_id: int,
    stream_id: int | None,
    status: str,
    payout_minor: int,
    currency: str,
) -> list[dict]:
    """Send server-side conversion events to configured ad network integrations."""
    clicks = _table(connection, "clicks")
    click_row = connection.execute(
        select(clicks).where(clicks.c.id == click_id).limit(1)
    ).mappings().first()
    if click_row is None:
        return []

    integrations = _integrations_for_click(connection, stream_id, campaign_id)
    results = []
    for integration in integrations:
        kind = integration["kind"]
        config = _parse_config(integration.get("config_json"))
        status_filter = config.get("status_filter")
        if status_filter and status not in status_filter:
            continue
        event_name = (_STATUS_EVENT_MAP.get(kind) or {}).get(status)
        if event_name is None:
            continue
        handler = {
            "facebook_capi": _send_facebook,
            "google_ads": _send_google,
            "tiktok": _send_tiktok,
        }.get(kind)
        if handler is None:
            continue
        result = handler(
            connection,
            integration_id=integration["id"],
            conversion_id=conversion_id,
            click_id=click_id,
            click_m=dict(click_row),
            config=config,
            event_name=event_name,
            payout_minor=payout_minor,
            currency=currency,
        )
        results.append(result)
    return results


def _send_facebook(
    connection: Connection,
    *,
    integration_id: int,
    conversion_id: int,
    click_id: str,
    click_m: dict,
    config: dict,
    event_name: str,
    payout_minor: int,
    currency: str,
) -> dict:
    pixel_id = config.get("pixel_id", "")
    access_token = config.get("access_token", "")
    if not pixel_id or not access_token:
        _log_event(
            connection,
            integration_id=integration_id,
            conversion_id=conversion_id,
            click_id=click_id,
            kind="facebook_capi",
            request_url=None,
            request_body=None,
            response_code=None,
            error="missing pixel_id or access_token",
        )
        return {"ok": False, "kind": "facebook_capi", "error": "missing_config"}

    url = f"https://graph.facebook.com/v18.0/{pixel_id}/events"
    event_time = int(time.time())
    user_data: dict[str, Any] = {}
    if click_m.get("ip"):
        user_data["client_ip_address"] = click_m["ip"]
    if click_m.get("user_agent"):
        user_data["client_user_agent"] = click_m["user_agent"]
    if click_m.get("external_id"):
        user_data["external_id"] = _hash_sha256(click_m["external_id"])

    body = {
        "data": [{
            "event_name": event_name,
            "event_time": event_time,
            "event_id": f"{click_id}:{conversion_id}",
            "action_source": "website",
            "user_data": user_data,
            "custom_data": {
                "currency": currency,
                "value": payout_minor / 100,
            },
        }],
        "access_token": access_token,
    }
    return _post_capi(
        connection,
        integration_id=integration_id,
        conversion_id=conversion_id,
        click_id=click_id,
        kind="facebook_capi",
        url=url,
        body=body,
    )


def _send_google(
    connection: Connection,
    *,
    integration_id: int,
    conversion_id: int,
    click_id: str,
    click_m: dict,
    config: dict,
    event_name: str,
    payout_minor: int,
    currency: str,
) -> dict:
    conversion_id_param = config.get("conversion_id") or config.get("conversion_action_id")
    api_secret = config.get("api_secret", "")
    measurement_id = config.get("measurement_id", "")
    if not conversion_id_param or not api_secret or not measurement_id:
        _log_event(
            connection,
            integration_id=integration_id,
            conversion_id=conversion_id,
            click_id=click_id,
            kind="google_ads",
            request_url=None,
            request_body=None,
            response_code=None,
            error="missing measurement_id, api_secret or conversion_id",
        )
        return {"ok": False, "kind": "google_ads", "error": "missing_config"}

    url = (
        f"https://www.google-analytics.com/mp/collect"
        f"?measurement_id={measurement_id}&api_secret={api_secret}"
    )
    body = {
        "client_id": click_m.get("external_id") or click_id,
        "events": [{
            "name": event_name,
            "params": {
                "transaction_id": str(conversion_id),
                "value": payout_minor / 100,
                "currency": currency,
                "conversion_action": conversion_id_param,
            },
        }],
    }
    return _post_capi(
        connection,
        integration_id=integration_id,
        conversion_id=conversion_id,
        click_id=click_id,
        kind="google_ads",
        url=url,
        body=body,
    )


def _send_tiktok(
    connection: Connection,
    *,
    integration_id: int,
    conversion_id: int,
    click_id: str,
    click_m: dict,
    config: dict,
    event_name: str,
    payout_minor: int,
    currency: str,
) -> dict:
    pixel_code = config.get("pixel_code") or config.get("pixel_id", "")
    access_token = config.get("access_token", "")
    if not pixel_code or not access_token:
        _log_event(
            connection,
            integration_id=integration_id,
            conversion_id=conversion_id,
            click_id=click_id,
            kind="tiktok",
            request_url=None,
            request_body=None,
            response_code=None,
            error="missing pixel_code or access_token",
        )
        return {"ok": False, "kind": "tiktok", "error": "missing_config"}

    url = "https://business-api.tiktok.com/open_api/v1.3/event/track/"
    body = {
        "pixel_code": pixel_code,
        "event": event_name,
        "event_id": f"{click_id}:{conversion_id}",
        "timestamp": int(time.time()),
        "context": {
            "ip": click_m.get("ip"),
            "user_agent": click_m.get("user_agent"),
        },
        "properties": {
            "currency": currency,
            "value": payout_minor / 100,
            "content_id": click_id,
        },
    }
    headers = {"Access-Token": access_token, "Content-Type": "application/json"}
    return _post_capi(
        connection,
        integration_id=integration_id,
        conversion_id=conversion_id,
        click_id=click_id,
        kind="tiktok",
        url=url,
        body=body,
        headers=headers,
    )


def _hash_sha256(value: str) -> str:
    return hashlib.sha256(value.strip().lower().encode()).hexdigest()


_SECRET_KEYS = ("access_token", "api_secret")
_SECRET_QUERY_RE = re.compile(
    r"(access_token|api_secret)=[^&]*", re.IGNORECASE
)


def _redact_secrets(body: dict) -> dict:
    """Mask access-token/api-secret fields before persisting to the log table."""

    def _mask(value: Any) -> Any:
        if isinstance(value, dict):
            return {
                k: ("***" if k in _SECRET_KEYS else _mask(v)) for k, v in value.items()
            }
        if isinstance(value, list):
            return [_mask(v) for v in value]
        return value

    return _mask(body)


def _redact_url(url: str) -> str:
    return _SECRET_QUERY_RE.sub(r"\1=***", url)


def _post_capi(
    connection: Connection,
    *,
    integration_id: int,
    conversion_id: int,
    click_id: str,
    kind: str,
    url: str,
    body: dict,
    headers: dict | None = None,
) -> dict:
    body_text = json.dumps(_redact_secrets(body), ensure_ascii=False, default=str)
    logged_url = _redact_url(url)
    try:
        resp = httpx.post(url, json=body, headers=headers or {}, timeout=15)
        _log_event(
            connection,
            integration_id=integration_id,
            conversion_id=conversion_id,
            click_id=click_id,
            kind=kind,
            request_url=logged_url,
            request_body=body_text,
            response_code=resp.status_code,
            error=None if resp.status_code < 400 else resp.text[:500],
        )
        return {"ok": resp.status_code < 400, "kind": kind, "status_code": resp.status_code}
    except Exception as exc:  # noqa: BLE001 - best-effort CAPI call, never crash the caller
        _log_event(
            connection,
            integration_id=integration_id,
            conversion_id=conversion_id,
            click_id=click_id,
            kind=kind,
            request_url=logged_url,
            request_body=body_text,
            response_code=None,
            error=str(exc),
        )
        logger.warning("CAPI %s failed: %s", kind, exc)
        return {"ok": False, "kind": kind, "error": str(exc)}
