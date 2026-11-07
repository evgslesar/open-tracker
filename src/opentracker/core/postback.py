from __future__ import annotations

import json
import secrets
from dataclasses import dataclass
from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation

from sqlalchemy import select
from sqlalchemy.engine import Connection

from opentracker.core.costs import (
    add_click_cost,
    campaign_cost_settings,
    conversion_cost_minor,
)
from opentracker.core.schema import utcnow


def _table(connection: Connection, name: str):
    return connection.engine._opentracker_metadata.tables[name]


# ---------------------------------------------------------------------------
# Parameter normalization
# ---------------------------------------------------------------------------
#
# Affiliate networks call back with wildly inconsistent parameter names. We
# accept the common aliases and normalize them before processing. This mirrors
# Keitaro's "postback parameters" mapping.

_CLICK_ID_ALIASES = ("subid", "click_id", "clickid", "sub_id", "sub_id_1")
_TID_ALIASES = ("transaction_id", "tid", "tx_id", "order_id", "conversion_id")
_PAYOUT_ALIASES = ("payout", "cost", "sum", "revenue", "amount", "price")
_STATUS_ALIASES = ("status", "state", "goal_status")
_CURRENCY_ALIASES = ("currency", "cur")


# Conversion statuses we recognize. Networks vary; we collapse to a small set.
_STATUS_MAP = {
    # sale / approved
    "sale": "sale", "approved": "sale", "paid": "sale", "complete": "sale",
    "confirmed": "sale", "1": "sale", "lead": "lead",
    # lead / pending
    "pending": "lead", "trial": "lead", "2": "lead",
    "hold": "lead", "on_hold": "lead", "processing": "lead",
    # reject / declined / chargeback
    "reject": "reject", "rejected": "reject", "declined": "reject",
    "refunded": "reject", "chargeback": "reject", "trash": "reject",
    "3": "reject", "rejected_lead": "reject",
    # rebill
    "rebill": "rebill", "recurring": "rebill", "upsell": "rebill",
}


def _pick(params: dict[str, str], aliases: tuple[str, ...]) -> str | None:
    for key in aliases:
        if key in params:
            val = params[key]
            if val not in (None, ""):
                return str(val)
        for pkey, val in params.items():
            if pkey.casefold() == key.casefold():
                if val not in (None, ""):
                    return str(val)
    return None


def parse_postback_params(params: dict[str, str]) -> dict:
    """Normalize raw query/form params into a typed postback payload."""
    click_id = _pick(params, _CLICK_ID_ALIASES)
    transaction_id = _pick(params, _TID_ALIASES)
    # Fallback: if no explicit transaction_id, synthesize one from click_id so
    # duplicate postbacks for the same click still dedupe.
    if not transaction_id:
        transaction_id = click_id or secrets.token_urlsafe(12)

    raw_status_value = _pick(params, _STATUS_ALIASES)
    raw_status = (raw_status_value or "sale").lower().strip()
    status = _STATUS_MAP.get(raw_status, "sale")

    payout_raw_value = _pick(params, _PAYOUT_ALIASES)
    payout_raw = payout_raw_value or "0"
    try:
        payout = Decimal(payout_raw)
        if not payout.is_finite():
            raise InvalidOperation
        payout_minor = int(
            (payout * 100).quantize(Decimal("1"), rounding=ROUND_HALF_EVEN)
        )
    except (InvalidOperation, ValueError, OverflowError):
        payout_minor = 0

    currency = (_pick(params, _CURRENCY_ALIASES) or "USD").upper()[:3]

    return {
        "click_id": click_id,
        "transaction_id": transaction_id,
        "status": status,
        "payout_minor": payout_minor,
        "currency": currency,
        # Whether the network sent these explicitly: a repeat postback without
        # them must not reset a known status/payout to the defaults.
        "has_status": raw_status_value is not None,
        "has_payout": payout_raw_value is not None,
        # Passthrough for attribution (optional).
        "sub_id_1": _pick(params, ("sub_id_1", "sub1", "aff_sub")),
        "source": _pick(params, ("source",)),
    }


# ---------------------------------------------------------------------------
# Postback secret
# ---------------------------------------------------------------------------
#
# Optional shared secret (sys_settings.postback_secret). When set, /postback
# and /pixel.gif only accept requests carrying ?key=<secret>, so a leaked
# click_id is not enough to forge conversions.

POSTBACK_SECRET_KEY = "postback_secret"
_SECRET_ALIASES = ("key", "secret", "token")


def get_postback_secret(connection: Connection) -> str | None:
    settings = _table(connection, "sys_settings")
    row = connection.execute(
        select(settings.c.value).where(settings.c.key == POSTBACK_SECRET_KEY).limit(1)
    ).first()
    if row and row[0]:
        return str(row[0]).strip() or None
    return None


def set_postback_secret(connection: Connection, secret: str | None) -> None:
    settings = _table(connection, "sys_settings")
    connection.execute(settings.delete().where(settings.c.key == POSTBACK_SECRET_KEY))
    if secret and secret.strip():
        connection.execute(
            settings.insert().values(key=POSTBACK_SECRET_KEY, value=secret.strip())
        )


def _secret_ok(connection: Connection, params: dict[str, str]) -> bool:
    expected = get_postback_secret(connection)
    if not expected:
        return True
    provided = _pick(params, _SECRET_ALIASES) or ""
    return secrets.compare_digest(provided.encode(), expected.encode())


def _without_secret(params: dict[str, str]) -> dict[str, str]:
    """Raw params as stored on the conversion, minus the shared secret."""
    return {k: v for k, v in params.items() if k.casefold() not in _SECRET_ALIASES}


# ---------------------------------------------------------------------------
# Processing
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class PostbackResult:
    """Outcome of a postback. created=False means no new conversion row."""
    created: bool
    conversion_id: int | None
    click_id: str | None
    # "ok" / "updated" / "duplicate" / "click_not_found" / "no_click_id" / "forbidden"
    reason: str


def process_postback(connection: Connection, params: dict[str, str]) -> PostbackResult:
    """Record a conversion from an S2S postback.

    Idempotent: a (click_id, transaction_id) pair is only recorded once. A
    repeat with a different status or payout (lead -> sale, sale -> reject,
    payout correction) updates the existing conversion and moves its totals
    instead of creating a second one. Returns a PostbackResult so the web
    layer can answer the network with the right HTTP status.
    """
    if not _secret_ok(connection, params):
        return PostbackResult(False, None, None, "forbidden")
    payload = parse_postback_params(params)
    click_id = payload["click_id"]
    if not click_id:
        return PostbackResult(False, None, None, "no_click_id")

    clicks = _table(connection, "clicks")
    click_row = connection.execute(
        select(
            clicks.c.id, clicks.c.campaign_id, clicks.c.offer_id,
            clicks.c.source, clicks.c.stream_id,
        )
        .where(clicks.c.id == click_id)
        .limit(1)
    ).first()
    if click_row is None:
        return PostbackResult(False, None, click_id, "click_not_found")

    cm = click_row._mapping
    campaign_id = cm["campaign_id"]
    cost_settings = campaign_cost_settings(connection, campaign_id)

    # Idempotency check: has this (click_id, transaction_id) been seen?
    conversions = _table(connection, "conversions")
    existing = connection.execute(
        select(conversions).where(
            (conversions.c.click_id == click_id)
            & (conversions.c.transaction_id == payload["transaction_id"])
        ).limit(1)
    ).first()
    if existing:
        return _update_conversion(
            connection, existing._mapping, payload, cm, cost_settings,
        )

    ts = utcnow()
    cost_minor = conversion_cost_minor(
        cost_settings, status=payload["status"], payout_minor=payload["payout_minor"],
    )
    result = connection.execute(conversions.insert().values(
        click_id=click_id,
        transaction_id=payload["transaction_id"],
        campaign_id=campaign_id,
        offer_id=cm["offer_id"],
        occurred_at=ts,
        date=ts.date(),
        status=payload["status"],
        payout_minor=payload["payout_minor"],
        cost_minor=cost_minor,
        currency=payload["currency"],
        sub_id_1=payload["sub_id_1"] or cm["source"],
        source=cm["source"],
        raw_json=json.dumps(_without_secret(params), ensure_ascii=False, default=str),
    ))
    conversion_id = result.inserted_primary_key[0]
    add_click_cost(connection, click_id=click_id, delta_minor=cost_minor)

    _bump_conversion_totals(
        connection,
        date_=ts.date(),
        campaign_id=campaign_id,
        status=payload["status"],
        payout_minor=payload["payout_minor"],
    )
    _notify_conversion(
        connection,
        conversion_id=conversion_id,
        click_m=cm,
        status=payload["status"],
        payout_minor=payload["payout_minor"],
        currency=payload["currency"],
        transaction_id=payload["transaction_id"],
    )
    return PostbackResult(True, conversion_id, click_id, "ok")


def _update_conversion(
    connection: Connection,
    conv_m,
    payload: dict,
    click_m,
    cost_settings: dict,
) -> PostbackResult:
    """Apply a status / payout change carried by a repeated postback."""
    click_id = click_m["id"]
    old_status = conv_m["status"]
    old_payout = int(conv_m["payout_minor"] or 0)
    new_status = payload["status"] if payload["has_status"] else old_status
    new_payout = payload["payout_minor"] if payload["has_payout"] else old_payout
    if new_status == old_status and new_payout == old_payout:
        return PostbackResult(False, conv_m["id"], click_id, "duplicate")

    old_cost = int(conv_m.get("cost_minor") or 0)
    new_cost = conversion_cost_minor(
        cost_settings, status=new_status, payout_minor=new_payout,
    )
    conversions = _table(connection, "conversions")
    connection.execute(
        conversions.update().where(conversions.c.id == conv_m["id"]).values(
            status=new_status, payout_minor=new_payout, cost_minor=new_cost,
        )
    )
    add_click_cost(connection, click_id=click_id, delta_minor=new_cost - old_cost)

    # Move the conversion between daily buckets (kept on its original date).
    _bump_conversion_totals(
        connection,
        date_=conv_m["date"],
        campaign_id=conv_m["campaign_id"],
        status=old_status,
        payout_minor=old_payout,
        sign=-1,
    )
    _bump_conversion_totals(
        connection,
        date_=conv_m["date"],
        campaign_id=conv_m["campaign_id"],
        status=new_status,
        payout_minor=new_payout,
    )
    if new_status != old_status:
        _notify_conversion(
            connection,
            conversion_id=conv_m["id"],
            click_m=click_m,
            status=new_status,
            payout_minor=new_payout,
            currency=conv_m["currency"] or payload["currency"],
            transaction_id=conv_m["transaction_id"],
        )
    return PostbackResult(False, conv_m["id"], click_id, "updated")


def _notify_conversion(
    connection: Connection,
    *,
    conversion_id: int,
    click_m,
    status: str,
    payout_minor: int,
    currency: str,
    transaction_id: str,
) -> None:
    """Fan a conversion (or status change) out to webhook, S2S and CAPI."""
    from opentracker.core.capi import fire_capi_events
    from opentracker.core.outgoing_postback import fire_outgoing_postback
    from opentracker.core.webhooks import notify_conversion

    click_id = click_m["id"]
    campaign_id = click_m["campaign_id"]
    notify_conversion(
        connection,
        conversion_id=conversion_id,
        click_id=click_id,
        campaign_id=campaign_id,
        status=status,
        payout_minor=payout_minor,
    )
    fire_outgoing_postback(
        connection,
        conversion_id=conversion_id,
        click_id=click_id,
        campaign_id=campaign_id,
        status=status,
        payout_minor=payout_minor,
        currency=currency,
        transaction_id=transaction_id,
    )
    fire_capi_events(
        connection,
        conversion_id=conversion_id,
        click_id=click_id,
        campaign_id=campaign_id,
        stream_id=click_m["stream_id"],
        status=status,
        payout_minor=payout_minor,
        currency=currency,
    )


def _bump_conversion_totals(
    connection: Connection,
    *,
    date_,
    campaign_id: int,
    status: str,
    payout_minor: int,
    sign: int = 1,
) -> None:
    """Increment (sign=1) or decrement (sign=-1) stats_conversions_daily.

    Only non-reject conversions count toward revenue; rejects are tracked in
    their own row (status bucket) so the stats layer can report reject rates.
    """
    totals = _table(connection, "stats_conversions_daily")
    revenue = (payout_minor if status != "reject" else 0) * sign
    row = connection.execute(
        select(totals.c.id).where(
            (totals.c.date == date_)
            & (totals.c.campaign_id == campaign_id)
            & (totals.c.status == status)
        ).limit(1)
    ).first()

    if row:
        rid = row._mapping["id"]
        connection.execute(totals.update().where(totals.c.id == rid).values(
            conversions=totals.c.conversions + sign,
            revenue_minor=totals.c.revenue_minor + revenue,
        ))
    elif sign > 0:
        connection.execute(totals.insert().values(
            date=date_,
            campaign_id=campaign_id,
            status=status,
            conversions=1,
            revenue_minor=revenue,
        ))


# ---------------------------------------------------------------------------
# Pixel / JS tracking fallback (image conversion pixel)
# ---------------------------------------------------------------------------

TRANSPARENT_GIF = (
    b"GIF89a\x01\x00\x01\x00\x80\x00\x00\xff\xff\xff\x00\x00\x00"
    b"!\xf9\x04\x01\x00\x00\x00\x00,\x00\x00\x00\x00\x01\x00\x01\x00\x00\x02\x02D\x01\x00;"
)
