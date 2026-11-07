from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.engine import Connection

from opentracker.core import clicks as clicks_mod
from opentracker.core import streams
from opentracker.core.placeholders import context_from_click_row


def _table(connection: Connection, name: str):
    return connection.engine._opentracker_metadata.tables[name]


# ---------------------------------------------------------------------------
# LP API
# ---------------------------------------------------------------------------
#
# The Landing Page API lets a self-hosted pre-sale page integrate with the
# tracker server-side (no reliance on browser redirects alone). The flow:
#
#   1. Visitor hits the campaign URL -> tracker redirects to the landing with
#      ?click_id=<subid> appended (the landing was chosen by a stream).
#   2. Landing calls LP /visit (server-side) to register the hit and fetch the
#      next offer URL + the click_id to keep around.
#   3. Landing forwards the visitor to the offer (preserving click_id).
#   4. On conversion, the landing calls /postback with the click_id (handled by
#      the regular postback endpoint), OR LP /conversion for convenience.
#
# This mirrors Keitaro's LP API / KClient got_offer + send_conversion pair.


@dataclass(frozen=True)
class VisitResult:
    """Outcome of an LP /visit call."""
    click_id: str | None
    offer_url: str | None
    campaign_id: int | None
    status: str  # "ok" / "click_not_found"


def lp_visit(connection: Connection, *, click_id: str) -> VisitResult:
    """Register a landing visit and return the offer URL to forward to.

    Looks up the click, finds the offer its stream points to, and substitutes
    the click_id macro into the offer URL. The landing then redirects the
    visitor there (or fetches it server-side and proxies).
    """
    clicks = _table(connection, "clicks")
    click_row = connection.execute(
        select(clicks).where(clicks.c.id == click_id).limit(1)
    ).first()
    if click_row is None:
        return VisitResult(None, None, None, "click_not_found")

    m = click_row._mapping
    offer_id = m["offer_id"]

    # If the click's stream had no offer, resolve one now from the campaign.
    if offer_id is None and m["stream_id"] is not None:
        stream_row = connection.execute(
            select(_table(connection, "cmp_streams").c.offer_id)
            .where(_table(connection, "cmp_streams").c.id == m["stream_id"])
            .limit(1)
        ).first()
        if stream_row:
            offer_id = stream_row[0]

    offer_url = offer_url_for(connection, offer_id, click_id, m)
    return VisitResult(click_id, offer_url, m["campaign_id"], "ok")


def macro_context_for_click(connection: Connection, click_m) -> dict:
    """Placeholder context for a persisted click, including campaign_name."""
    ctx = context_from_click_row(click_m)
    campaigns = _table(connection, "cmp_campaigns")
    cmp_row = connection.execute(
        select(campaigns.c.name).where(campaigns.c.id == click_m["campaign_id"]).limit(1)
    ).first()
    if cmp_row:
        ctx["campaign_name"] = cmp_row[0]
    return ctx


def offer_url_for(
    connection: Connection,
    offer_id: int | None,
    click_id: str,
    click_m,
    *,
    context: dict | None = None,
) -> str | None:
    if offer_id is None:
        return None
    offers = _table(connection, "cat_offers")
    row = connection.execute(
        select(offers.c.url).where(offers.c.id == offer_id).limit(1)
    ).first()
    if row is None:
        return None
    if context is None:
        context = macro_context_for_click(connection, click_m)
    return clicks_mod.substitute_macros(row[0], click_id, context)


def lp_register_click(
    connection: Connection,
    *,
    campaign_slug: str,
    params: dict[str, str],
    ip: str | None,
    user_agent: str | None,
    accept_language: str | None,
    referer: str | None,
) -> str | None:
    """Record a click server-side on behalf of a landing and return click_id.

    Used when the landing itself is the campaign entry point (no prior /click
    redirect): the landing's backend calls this to create the click and then
    uses lp_visit to get the offer URL. Returns click_id or None if the
    campaign is unknown or paused (same rule as the /click route).
    """
    campaigns = _table(connection, "cmp_campaigns")
    campaign = connection.execute(
        select(campaigns).where(
            (campaigns.c.slug == campaign_slug) & campaigns.c.is_active.is_(True)
        ).limit(1)
    ).first()
    if campaign is None:
        return None
    cm = campaign._mapping

    context = clicks_mod.build_click_context(
        campaign_id=cm["id"], params=params, ip=ip, user_agent=user_agent,
        accept_language=accept_language, referer=referer,
    )
    context["campaign_id"] = cm["id"]
    resolution = streams.resolve_stream(connection, cm["id"], context)
    from opentracker.core.ingest import _enrich_macro_context, billable_click_cost

    _enrich_macro_context(context, cm, resolution, resolution.stream_id)
    click_id, _is_unique = clicks_mod.record_click(
        connection,
        campaign_id=cm["id"],
        stream_id=resolution.stream_id,
        offer_id=resolution.offer_id,
        landing_id=resolution.landing_id,
        context=context,
        cost_minor=billable_click_cost(cm, params, context),
        uniqueness_mode=cm["uniqueness_mode"] or "cookie",
    )
    return click_id
