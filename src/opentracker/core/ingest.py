from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from sqlalchemy import select
from sqlalchemy.engine import Connection

from opentracker.core import clicks as clicks_mod
from opentracker.core import streams


def _table(connection: Connection, name: str):
    return connection.engine._opentracker_metadata.tables[name]


@dataclass(frozen=True)
class IngestResult:
    """Outcome of handling an incoming click."""
    status: str  # "redirect" / "not_found" / "blank" / "text"
    target_url: str | None
    click_id: str | None
    campaign_id: int | None
    stream_id: int | None
    is_bot: bool
    redirect_type: str = "http302"


class ClickIngestor(Protocol):
    """Interface decoupling the web layer from the click-write implementation.

    MVP ships SyncIngestor; a QueuedIngestor (background worker / batch) can be
    added later without changing the /click route.
    """

    def handle(
        self,
        connection: Connection,
        *,
        campaign_slug: str,
        params: dict[str, str],
        ip: str | None,
        user_agent: str | None,
        accept_language: str | None,
        referer: str | None,
        cookie_hash: str | None = None,
    ) -> IngestResult: ...


class SyncIngestor:
    """Synchronous ingester: detects, resolves the stream, writes, redirects."""

    def handle(
        self,
        connection: Connection,
        *,
        campaign_slug: str,
        params: dict[str, str],
        ip: str | None,
        user_agent: str | None,
        accept_language: str | None,
        referer: str | None,
        cookie_hash: str | None = None,
    ) -> IngestResult:
        campaigns = _table(connection, "cmp_campaigns")
        campaign = connection.execute(
            select(campaigns).where(
                (campaigns.c.slug == campaign_slug) & campaigns.c.is_active.is_(True)
            ).limit(1)
        ).first()
        if campaign is None:
            return IngestResult("not_found", None, None, None, None, False, "http302")

        campaign_m = campaign._mapping
        campaign_id = campaign_m["id"]
        context = clicks_mod.build_click_context(
            campaign_id=campaign_id,
            params=params,
            ip=ip,
            user_agent=user_agent,
            accept_language=accept_language,
            referer=referer,
            cookie_hash=cookie_hash,
        )
        context["campaign_id"] = campaign_id

        # Resolve the stream for this visitor.
        resolution = streams.resolve_stream(connection, campaign_id, context)

        # Even bots and unmatched clicks get recorded (for stats), but bots are
        # not redirected to an offer.
        stream_id = resolution.stream_id
        click_id = clicks_mod.record_click(
            connection,
            campaign_id=campaign_id,
            stream_id=stream_id,
            offer_id=resolution.offer_id,
            landing_id=resolution.landing_id,
            context=context,
            cost_minor=0,
            uniqueness_mode=campaign_m["uniqueness_mode"] or "cookie",
        )

        is_bot = bool(context.get("is_bot"))
        redirect_type = resolution.redirect_type or "http302"

        # Bots are logged for stats but must not be sent to an offer/landing.
        if is_bot:
            return IngestResult(
                "blank", None, click_id, campaign_id, stream_id, is_bot, redirect_type
            )

        # Decide the redirect target.
        no_target = resolution.offer_id is None and resolution.landing_id is None
        if resolution.output_type == "action" or no_target:
            return self._action_result(
                campaign_m, resolution, click_id, campaign_id, stream_id, is_bot, context
            )

        target_url = self._resolve_target_url(connection, resolution, click_id, context)
        if target_url is None:
            return self._action_result(
                campaign_m, resolution, click_id, campaign_id, stream_id, is_bot, context
            )

        return IngestResult(
            "redirect", target_url, click_id, campaign_id, stream_id, is_bot, redirect_type
        )

    def _resolve_target_url(
        self, connection: Connection, resolution: streams.StreamResolution,
        click_id: str, context: dict,
    ) -> str | None:
        if resolution.offer_id is not None:
            offers = _table(connection, "cat_offers")
            row = connection.execute(
                select(offers.c.url).where(offers.c.id == resolution.offer_id).limit(1)
            ).first()
            if row is None:
                return None
            return clicks_mod.substitute_macros(row[0], click_id, context)
        if resolution.landing_id is not None:
            landings = _table(connection, "cat_landings")
            row = connection.execute(
                select(landings.c.url).where(landings.c.id == resolution.landing_id).limit(1)
            ).first()
            if row is None:
                return None
            return clicks_mod.substitute_macros(row[0], click_id, context)
        return None

    def _action_result(
        self, campaign_m, resolution, click_id, campaign_id, stream_id, is_bot, context
    ) -> IngestResult:
        redirect_type = resolution.redirect_type or "http302"
        action = resolution.action or campaign_m["default_action"] or "404"
        if action == "redirect" and (resolution.action_url or campaign_m["default_action_url"]):
            url = resolution.action_url or campaign_m["default_action_url"]
            url = clicks_mod.substitute_macros(url, click_id, context)
            return IngestResult(
                "redirect", url, click_id, campaign_id, stream_id, is_bot, redirect_type
            )
        if action == "404" and campaign_m.get("trafficback_url"):
            url = clicks_mod.substitute_macros(campaign_m["trafficback_url"], click_id, context)
            return IngestResult(
                "redirect", url, click_id, campaign_id, stream_id, is_bot, redirect_type
            )
        if action == "blank":
            return IngestResult(
                "blank", None, click_id, campaign_id, stream_id, is_bot, redirect_type
            )
        if action == "text":
            return IngestResult(
                "text", None, click_id, campaign_id, stream_id, is_bot, redirect_type
            )
        return IngestResult(
            "not_found", None, click_id, campaign_id, stream_id, is_bot, redirect_type
        )
