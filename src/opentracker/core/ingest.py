from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from sqlalchemy import select
from sqlalchemy.engine import Connection

from opentracker.core import clicks as clicks_mod
from opentracker.core import outgoing_postback, streams
from opentracker.core.binding import load_binding, save_binding
from opentracker.core.costs import click_cost_minor
from opentracker.core.traffic_log import TrafficLog, save_traffic_log


def _table(connection: Connection, name: str):
    return connection.engine._opentracker_metadata.tables[name]


def billable_click_cost(campaign_m, params: dict[str, str], context: dict) -> int:
    """Click cost under the campaign cost model; bots carry no cost because
    reports exclude them (the spend would silently disappear)."""
    if context.get("is_bot"):
        return 0
    return click_cost_minor(campaign_m, params)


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
    offer_id: int | None = None
    landing_id: int | None = None
    traffic_log: list[str] | None = None
    dry_run: bool = False
    is_unique: bool | None = None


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
        dry_run: bool = False,
        traffic_log: TrafficLog | None = None,
        persist_traffic_log: bool = False,
        context_overrides: dict | None = None,
        click_api_token: str | None = None,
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
        dry_run: bool = False,
        traffic_log: TrafficLog | None = None,
        persist_traffic_log: bool = False,
        context_overrides: dict | None = None,
        click_api_token: str | None = None,
    ) -> IngestResult:
        campaigns = _table(connection, "cmp_campaigns")
        if click_api_token:
            campaign = connection.execute(
                select(campaigns).where(
                    (campaigns.c.click_api_token == click_api_token)
                    & campaigns.c.is_active.is_(True)
                ).limit(1)
            ).first()
        else:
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
        if context_overrides:
            context.update(context_overrides)
        context["campaign_id"] = campaign_id
        ext_id = outgoing_postback.resolve_external_id(
            connection,
            traffic_source_id=campaign_m.get("traffic_source_id"),
            params=params,
        )
        if ext_id:
            context["external_id"] = ext_id

        binding = None
        if campaign_m.get("binding_enabled"):
            visitor_id = clicks_mod.find_visitor_id(
                connection,
                ip=ip,
                user_agent=user_agent,
                cookie_hash=cookie_hash,
            )
            if visitor_id:
                binding = load_binding(
                    connection,
                    visitor_id=visitor_id,
                    campaign_id=campaign_id,
                    ttl_hours=int(campaign_m.get("cookie_ttl_hours") or 24),
                )

        # Resolve the stream for this visitor.
        resolution = streams.resolve_stream(
            connection, campaign_id, context, traffic_log=traffic_log, binding=binding,
        )

        stream_id = resolution.stream_id
        _enrich_macro_context(context, campaign_m, resolution, stream_id)
        click_id: str | None = None
        is_unique: bool | None = None
        if not dry_run:
            # Even bots and unmatched clicks get recorded (for stats), but bots are
            # not redirected to an offer.
            click_id, is_unique = clicks_mod.record_click(
                connection,
                campaign_id=campaign_id,
                stream_id=stream_id,
                offer_id=resolution.offer_id,
                landing_id=resolution.landing_id,
                context=context,
                cost_minor=billable_click_cost(campaign_m, params, context),
                uniqueness_mode=campaign_m["uniqueness_mode"] or "cookie",
            )
            if campaign_m.get("binding_enabled") and stream_id is not None:
                visitor_id = clicks_mod.find_visitor_id(
                    connection,
                    ip=ip,
                    user_agent=user_agent,
                    cookie_hash=cookie_hash or click_id,
                )
                if visitor_id and _should_save_binding(connection, stream_id):
                    save_binding(
                        connection,
                        visitor_id=visitor_id,
                        campaign_id=campaign_id,
                        stream_id=stream_id,
                        offer_id=resolution.offer_id,
                        landing_id=resolution.landing_id,
                    )

        log_lines = traffic_log.to_list() if traffic_log else None
        if persist_traffic_log and traffic_log and log_lines:
            save_traffic_log(
                connection,
                campaign_id=campaign_id,
                stream_id=stream_id,
                click_id=click_id,
                is_dry_run=dry_run,
                params=params,
                steps=log_lines,
                ip=ip,
                user_agent=user_agent,
            )

        is_bot = bool(context.get("is_bot"))
        redirect_type = resolution.redirect_type or "http302"

        def _result(**kwargs) -> IngestResult:
            base = dict(
                click_id=click_id,
                campaign_id=campaign_id,
                stream_id=stream_id,
                is_bot=is_bot,
                redirect_type=redirect_type,
                offer_id=resolution.offer_id,
                landing_id=resolution.landing_id,
                traffic_log=log_lines,
                dry_run=dry_run,
                is_unique=is_unique,
            )
            base.update(kwargs)
            return IngestResult(**base)

        # Bots are logged for stats but must not be sent to an offer/landing.
        if is_bot:
            return _result(status="blank", target_url=None)

        # Decide the redirect target.
        no_target = resolution.offer_id is None and resolution.landing_id is None
        if resolution.output_type == "action" or no_target:
            return self._action_result(
                campaign_m, resolution, click_id, campaign_id, stream_id, is_bot, context,
                _result,
            )

        target_url = self._resolve_target_url(connection, resolution, click_id, context)
        if target_url is None:
            return self._action_result(
                campaign_m, resolution, click_id, campaign_id, stream_id, is_bot, context,
                _result,
            )

        return _result(status="redirect", target_url=target_url)

    def _resolve_target_url(
        self, connection: Connection, resolution: streams.StreamResolution,
        click_id: str | None, context: dict,
    ) -> str | None:
        cid = click_id or ""
        if resolution.offer_id is not None:
            offers = _table(connection, "cat_offers")
            row = connection.execute(
                select(offers.c.url).where(offers.c.id == resolution.offer_id).limit(1)
            ).first()
            if row is None:
                return None
            return clicks_mod.substitute_macros(row[0], cid, context)
        if resolution.landing_id is not None:
            from opentracker.core.landing_serve import resolve_landing_target

            return resolve_landing_target(
                connection,
                landing_id=resolution.landing_id,
                click_id=cid,
                context=context,
            )
        return None

    def _action_result(
        self, campaign_m, resolution, click_id, campaign_id, stream_id, is_bot, context,
        make_result,
    ) -> IngestResult:
        action = resolution.action or campaign_m["default_action"] or "404"
        if action == "redirect" and (resolution.action_url or campaign_m["default_action_url"]):
            url = resolution.action_url or campaign_m["default_action_url"]
            url = clicks_mod.substitute_macros(url, click_id or "", context)
            return make_result(status="redirect", target_url=url)
        if action == "404" and campaign_m.get("trafficback_url"):
            tb_url = campaign_m["trafficback_url"]
            url = clicks_mod.substitute_macros(tb_url, click_id or "", context)
            return make_result(status="redirect", target_url=url)
        if action == "blank":
            return make_result(status="blank", target_url=None)
        if action == "text":
            return make_result(status="text", target_url=None)
        return make_result(status="not_found", target_url=None)


def _should_save_binding(connection: Connection, stream_id: int) -> bool:
    """True when the stream uses rotation worth persisting for returning visitors."""
    streams_t = _table(connection, "cmp_streams")
    row = connection.execute(
        select(streams_t).where(streams_t.c.id == stream_id).limit(1)
    ).first()
    if row is None:
        return False
    m = row._mapping
    mode = m["mode"] or "without_rotation"
    if mode in ("weight", "ab"):
        return True
    targets = streams.fetch_stream_targets(connection, stream_id)
    if len(targets) > 1:
        return True
    if m["output_type"] == "group" and m["group_id"]:
        return True
    return False


def _enrich_macro_context(
    context: dict,
    campaign_m,
    resolution: streams.StreamResolution,
    stream_id: int | None,
) -> None:
    """Add routing/meta fields used by placeholder substitution."""
    context["campaign_name"] = campaign_m.get("name") or ""
    context["stream_id"] = stream_id
    context["offer_id"] = resolution.offer_id
    context["landing_id"] = resolution.landing_id
