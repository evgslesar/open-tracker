from __future__ import annotations

import json
import secrets
from dataclasses import dataclass
from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation

from sqlalchemy import select
from sqlalchemy.engine import Connection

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

    raw_status = (_pick(params, _STATUS_ALIASES) or "sale").lower().strip()
    status = _STATUS_MAP.get(raw_status, "sale")

    payout_raw = _pick(params, _PAYOUT_ALIASES) or "0"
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
        # Passthrough for attribution (optional).
        "sub_id_1": _pick(params, ("sub_id_1", "sub1", "aff_sub")),
        "source": _pick(params, ("source",)),
    }


# ---------------------------------------------------------------------------
# Processing
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class PostbackResult:
    """Outcome of a postback. created=False means a duplicate (deduped)."""
    created: bool
    conversion_id: int | None
    click_id: str | None
    reason: str  # "ok" / "duplicate" / "click_not_found" / "no_click_id"


def process_postback(connection: Connection, params: dict[str, str]) -> PostbackResult:
    """Record a conversion from an S2S postback.

    Idempotent: a (click_id, transaction_id) pair is only recorded once. Returns
    a PostbackResult so the web layer can answer the network with the right HTTP
    status (200 for ok/duplicate, 404/422 for click_not_found).
    """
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

    # Idempotency check: has this (click_id, transaction_id) been seen?
    conversions = _table(connection, "conversions")
    existing = connection.execute(
        select(conversions.c.id).where(
            (conversions.c.click_id == click_id)
            & (conversions.c.transaction_id == payload["transaction_id"])
        ).limit(1)
    ).first()
    if existing:
        return PostbackResult(False, existing._mapping["id"], click_id, "duplicate")

    ts = utcnow()
    result = connection.execute(conversions.insert().values(
        click_id=click_id,
        transaction_id=payload["transaction_id"],
        campaign_id=campaign_id,
        offer_id=cm["offer_id"],
        occurred_at=ts,
        date=ts.date(),
        status=payload["status"],
        payout_minor=payload["payout_minor"],
        currency=payload["currency"],
        sub_id_1=payload["sub_id_1"] or cm["source"],
        source=cm["source"],
        raw_json=json.dumps(params, ensure_ascii=False, default=str),
    ))
    conversion_id = result.inserted_primary_key[0]

    _bump_conversion_totals(
        connection,
        date_=ts.date(),
        campaign_id=campaign_id,
        status=payload["status"],
        payout_minor=payload["payout_minor"],
    )
    from opentracker.core.webhooks import notify_conversion
    notify_conversion(
        connection,
        conversion_id=conversion_id,
        click_id=click_id,
        campaign_id=campaign_id,
        status=payload["status"],
        payout_minor=payload["payout_minor"],
    )
    from opentracker.core.outgoing_postback import fire_outgoing_postback
    fire_outgoing_postback(
        connection,
        conversion_id=conversion_id,
        click_id=click_id,
        campaign_id=campaign_id,
        status=payload["status"],
        payout_minor=payload["payout_minor"],
        currency=payload["currency"],
        transaction_id=payload["transaction_id"],
    )
    from opentracker.core.capi import fire_capi_events
    fire_capi_events(
        connection,
        conversion_id=conversion_id,
        click_id=click_id,
        campaign_id=campaign_id,
        stream_id=cm["stream_id"],
        status=payload["status"],
        payout_minor=payload["payout_minor"],
        currency=payload["currency"],
    )
    return PostbackResult(True, conversion_id, click_id, "ok")


def _bump_conversion_totals(
    connection: Connection,
    *,
    date_,
    campaign_id: int,
    status: str,
    payout_minor: int,
) -> None:
    """Increment stats_conversions_daily (open-erp reg_*_totals style).

    Only non-reject conversions count toward revenue; rejects are tracked in
    their own row (status bucket) so the stats layer can report reject rates.
    """
    totals = _table(connection, "stats_conversions_daily")
    revenue = payout_minor if status != "reject" else 0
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
            conversions=totals.c.conversions + 1,
            revenue_minor=totals.c.revenue_minor + revenue,
        ))
    else:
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
