from __future__ import annotations

import json
from typing import Annotated

from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.engine import Connection

from opentracker.core.context import RequestContext
from opentracker.core.naming import unique_slug
from opentracker.db import transaction

# Admin CRUD for the tracker entities. Kept in its own module so web/app.py
# stays focused on the public (click/postback) + read-only routes. Each entity
# gets a list/create/edit/delete flow; streams additionally carry filter
# conditions edited via the visual filter editor.


def _table(conn: Connection, name: str):
    return conn.engine._opentracker_metadata.tables[name]


def _select(conn: Connection, name: str):
    """Shorthand for select(_table(conn, name)) to keep list-views compact."""
    return select(_table(conn, name))


def register_admin_routes(app: FastAPI) -> None:
    _campaign_routes(app)
    _stream_routes(app)
    _offer_routes(app)
    _landing_routes(app)
    _network_routes(app)
    _source_routes(app)
    _click_log_routes(app)
    _domain_routes(app)
    _settings_routes(app)


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------

def _toast(path: str, message: str) -> RedirectResponse:
    from urllib.parse import quote
    sep = "&" if "?" in path else "?"
    return RedirectResponse(f"{path}{sep}toast={quote(message)}", status_code=303)


def _load_campaign_options(conn: Connection) -> dict:
    """Lookups needed by the campaign form (sources, domains)."""
    src_t = _table(conn, "cat_traffic_sources")
    sources = list(
        conn.execute(_select(conn, "cat_traffic_sources").order_by(src_t.c.name)).mappings()
    )
    dom_t = _table(conn, "cat_domains")
    domains = list(conn.execute(_select(conn, "cat_domains").order_by(dom_t.c.domain)).mappings())
    return {"sources": sources, "domains": domains}


def _load_stream_options(conn: Connection) -> dict:
    off_t = _table(conn, "cat_offers")
    offers = list(conn.execute(
        _select(conn, "cat_offers").where(off_t.c.is_active.is_(True)).order_by(off_t.c.name)
    ).mappings())
    land_t = _table(conn, "cat_landings")
    landings = list(conn.execute(
        _select(conn, "cat_landings")
        .where(land_t.c.is_active.is_(True)).order_by(land_t.c.name)
    ).mappings())
    return {"offers": offers, "landings": landings}


# ---------------------------------------------------------------------------
# Campaigns
# ---------------------------------------------------------------------------

def _campaign_routes(app: FastAPI) -> None:
    @app.get("/campaigns", response_class=HTMLResponse)
    def campaigns_list(request: Request, context: CurrentContext):
        engine = app.state.engine
        with transaction(engine) as conn:
            cmp_t = _table(conn, "cmp_campaigns")
            rows = list(
                conn.execute(_select(conn, "cmp_campaigns").order_by(cmp_t.c.id.desc())).mappings()
            )
        return _render(request, "campaigns/list.html", context, {"campaigns": rows})

    @app.get("/campaigns/new", response_class=HTMLResponse)
    def campaign_new(request: Request, context: CurrentContext):
        engine = app.state.engine
        with transaction(engine) as conn:
            opts = _load_campaign_options(conn)
        return _render(request, "campaigns/form.html", context, {"campaign": None, **opts})

    @app.post("/campaigns/new")
    def campaign_create(
        request: Request, context: WriteContext,
        name: str = Form(...), slug: str = Form(""),
        traffic_source_id: int = Form(None), domain_id: int = Form(None),
        default_action: str = Form("404"), uniqueness_mode: str = Form("cookie"),
        cookie_ttl_hours: int = Form(24), is_active: bool = Form(False),
        trafficback_url: str = Form(""),
        notes: str = Form(""),
    ):
        engine = app.state.engine
        with transaction(engine) as conn:
            campaigns = _table(conn, "cmp_campaigns")
            final_slug = unique_slug(conn, slug or name)
            cid = conn.execute(campaigns.insert().values(
                name=name, slug=final_slug,
                traffic_source_id=traffic_source_id, domain_id=domain_id,
                default_action=default_action, uniqueness_mode=uniqueness_mode,
                cookie_ttl_hours=cookie_ttl_hours, is_active=is_active,
                trafficback_url=trafficback_url or None,
                notes=notes or None, created_by=context.user_id,
            )).inserted_primary_key[0]
            from opentracker.core.audit import log_audit

            log_audit(
                conn, user_id=context.user_id, object_type="campaign",
                object_id=cid, operation="create",
                after={"name": name, "slug": final_slug},
            )
        return _toast("/campaigns", "Кампания создана")

    @app.get("/campaigns/{campaign_id}", response_class=HTMLResponse)
    def campaign_edit(
        request: Request, campaign_id: int,
        context: CurrentContext,
    ):
        engine = app.state.engine
        with transaction(engine) as conn:
            cmp_t = _table(conn, "cmp_campaigns")
            campaign = conn.execute(
                _select(conn, "cmp_campaigns").where(cmp_t.c.id == campaign_id)
            ).mappings().first()
            streams = list(conn.execute(
                select(_table(conn, "cmp_streams"))
                .where(_table(conn, "cmp_streams").c.campaign_id == campaign_id)
                .order_by(_table(conn, "cmp_streams").c.position)
            ).mappings())
            opts = _load_campaign_options(conn)
            stream_opts = _load_stream_options(conn)
        if campaign is None:
            return HTMLResponse("Not found", status_code=404)
        return _render(request, "campaigns/form.html", context, {
            "campaign": campaign, "streams": streams, **opts, **stream_opts,
        })

    @app.post("/campaigns/{campaign_id}")
    def campaign_update(
        request: Request, campaign_id: int,
        context: WriteContext,
        name: str = Form(...), slug: str = Form(""),
        traffic_source_id: int = Form(None), domain_id: int = Form(None),
        default_action: str = Form("404"), uniqueness_mode: str = Form("cookie"),
        cookie_ttl_hours: int = Form(24), is_active: bool = Form(False),
        trafficback_url: str = Form(""),
        notes: str = Form(""),
    ):
        engine = app.state.engine
        with transaction(engine) as conn:
            campaigns = _table(conn, "cmp_campaigns")
            final_slug = unique_slug(conn, slug or name, exclude_id=campaign_id)
            conn.execute(campaigns.update().where(campaigns.c.id == campaign_id).values(
                name=name, slug=final_slug,
                traffic_source_id=traffic_source_id, domain_id=domain_id,
                default_action=default_action, uniqueness_mode=uniqueness_mode,
                cookie_ttl_hours=cookie_ttl_hours, is_active=is_active,
                trafficback_url=trafficback_url or None,
                notes=notes or None,
            ))
        return _toast(f"/campaigns/{campaign_id}", "Кампания сохранена")

    @app.post("/campaigns/{campaign_id}/delete")
    def campaign_delete(campaign_id: int, context: DeleteContext):
        engine = app.state.engine
        with transaction(engine) as conn:
            streams = _table(conn, "cmp_streams")
            filters = _table(conn, "cmp_stream_filters")
            for s in conn.execute(
                select(streams.c.id).where(streams.c.campaign_id == campaign_id)
            ).all():
                conn.execute(filters.delete().where(filters.c.stream_id == s._mapping["id"]))
            conn.execute(streams.delete().where(streams.c.campaign_id == campaign_id))
            conn.execute(_table(conn, "cmp_campaigns").delete().where(
                _table(conn, "cmp_campaigns").c.id == campaign_id))
            from opentracker.core.audit import log_audit

            log_audit(
                conn, user_id=context.user_id, object_type="campaign",
                object_id=campaign_id, operation="delete",
            )
        return _toast("/campaigns", "Кампания удалена")


# ---------------------------------------------------------------------------
# Streams (within a campaign)
# ---------------------------------------------------------------------------

def _stream_routes(app: FastAPI) -> None:
    @app.post("/campaigns/{campaign_id}/streams/new")
    def stream_create(
        request: Request, campaign_id: int,
        context: WriteContext,
        name: str = Form("Stream"), mode: str = Form("without_rotation"),
        output_type: str = Form("offer"), offer_id: int = Form(None),
        landing_id: int = Form(None), redirect_type: str = Form("http302"),
        is_active: bool = Form(False),
    ):
        engine = app.state.engine
        with transaction(engine) as conn:
            streams = _table(conn, "cmp_streams")
            max_pos = conn.execute(
                select(streams.c.position).where(streams.c.campaign_id == campaign_id)
                .order_by(streams.c.position.desc()).limit(1)
            ).scalar() or -1
            conn.execute(streams.insert().values(
                campaign_id=campaign_id, name=name, position=max_pos + 1,
                mode=mode, output_type=output_type, offer_id=offer_id,
                landing_id=landing_id, redirect_type=redirect_type,
                is_active=is_active,
            ))
        return _toast(f"/campaigns/{campaign_id}", "Поток добавлен")

    @app.post("/streams/{stream_id}/delete")
    def stream_delete(stream_id: int, context: DeleteContext):
        engine = app.state.engine
        with transaction(engine) as conn:
            streams = _table(conn, "cmp_streams")
            row = conn.execute(
                select(streams.c.campaign_id).where(streams.c.id == stream_id)
            ).first()
            cid = row._mapping["campaign_id"] if row else None
            conn.execute(_table(conn, "cmp_stream_filters").delete().where(
                _table(conn, "cmp_stream_filters").c.stream_id == stream_id))
            conn.execute(streams.delete().where(streams.c.id == stream_id))
        return _toast(f"/campaigns/{cid}" if cid else "/campaigns", "Поток удалён")

    @app.post("/streams/{stream_id}/filters/new")
    def filter_add(
        stream_id: int, context: WriteContext,
        field: str = Form(...), op: str = Form(...),
        value: str = Form(""), is_negate: bool = Form(False),
    ):
        engine = app.state.engine
        with transaction(engine) as conn:
            sf = _table(conn, "cmp_stream_filters")
            max_pos = conn.execute(
                select(sf.c.position).where(sf.c.stream_id == stream_id)
                .order_by(sf.c.position.desc()).limit(1)
            ).scalar() or -1
            # value stored as JSON so the filter engine can decode lists/numbers.
            parsed = _parse_filter_value(value)
            conn.execute(sf.insert().values(
                stream_id=stream_id, position=max_pos + 1, field=field, op=op,
                value=json.dumps(parsed, ensure_ascii=False) if parsed is not None else "",
                is_negate=is_negate,
            ))
        return _toast(f"/streams/{stream_id}", "Условие добавлено")

    @app.post("/filters/{filter_id}/delete")
    def filter_delete(filter_id: int, context: DeleteContext):
        engine = app.state.engine
        with transaction(engine) as conn:
            sf = _table(conn, "cmp_stream_filters")
            row = conn.execute(select(sf.c.stream_id).where(sf.c.id == filter_id)).first()
            sid = row._mapping["stream_id"] if row else None
            conn.execute(sf.delete().where(sf.c.id == filter_id))
        return _toast(f"/streams/{sid}" if sid else "/campaigns", "Условие удалено")

    @app.get("/streams/{stream_id}", response_class=HTMLResponse)
    def stream_edit(
        request: Request, stream_id: int,
        context: CurrentContext,
    ):
        engine = app.state.engine
        with transaction(engine) as conn:
            streams = _table(conn, "cmp_streams")
            stream = conn.execute(
                select(streams).where(streams.c.id == stream_id)
            ).mappings().first()
            filters = list(conn.execute(
                select(_table(conn, "cmp_stream_filters"))
                .where(_table(conn, "cmp_stream_filters").c.stream_id == stream_id)
                .order_by(_table(conn, "cmp_stream_filters").c.position)
            ).mappings())
            stream_opts = _load_stream_options(conn)
        if stream is None:
            return HTMLResponse("Not found", status_code=404)
        return _render(request, "campaigns/stream.html", context, {
            "stream": stream, "filters": filters,
            "field_options": _FILTER_FIELDS, "op_options": _FILTER_OPS,
            **stream_opts,
        })


_FILTER_FIELDS = [
    ("country", "Страна"), ("region", "Регион"), ("city", "Город"),
    ("isp", "ISP"), ("asn", "ASN"), ("connection_type", "Тип соединения"),
    ("os", "ОС"), ("os_version", "Версия ОС"),
    ("browser", "Браузер"), ("browser_version", "Версия браузера"),
    ("device_type", "Тип устройства"), ("brand", "Бренд"), ("language", "Язык"),
    ("is_anonymous_proxy", "Анонимный прокси"), ("is_anonymous", "VPN/Tor"),
    ("ua", "User-Agent"), ("ip", "IP"),
    ("keyword", "Ключевик"), ("source", "Источник"), ("creative", "Креатив"),
    ("sub_id_1", "Sub ID 1"), ("sub_id_2", "Sub ID 2"), ("sub_id_3", "Sub ID 3"),
    ("hour", "Час"), ("dow", "День недели"),
]

_FILTER_OPS = [
    ("eq", "равно"), ("ne", "не равно"), ("in", "в списке"),
    ("not_in", "не в списке"), ("contains", "содержит"), ("regex", "регэксп"),
    ("gt", "больше"), ("lt", "меньше"), ("range", "диапазон"),
    ("version_min", "версия ≥"), ("version_max", "версия ≤"),
    ("ip_in", "IP/CIDR"),
]


def _parse_filter_value(raw: str):
    """Try to JSON-decode the raw value; fall back to the plain string."""
    raw = (raw or "").strip()
    if not raw:
        return ""
    try:
        return json.loads(raw)
    except ValueError:
        return raw


# ---------------------------------------------------------------------------
# Offers / Landings / Networks / Sources (simple list + create)
# ---------------------------------------------------------------------------

def _offer_routes(app: FastAPI) -> None:
    @app.get("/offers", response_class=HTMLResponse)
    def offers_list(request: Request, context: CurrentContext):
        engine = app.state.engine
        with transaction(engine) as conn:
            rows = list(conn.execute(
                select(_table(conn, "cat_offers")).order_by(_table(conn, "cat_offers").c.id.desc())
            ).mappings())
        return _render(request, "offers/list.html", context, {"offers": rows})

    @app.post("/offers/new")
    def offer_create(
        request: Request, context: WriteContext,
        name: str = Form(...), affiliate_network_id: int = Form(None),
        url: str = Form(...), payout_minor: float = Form(0),
        currency: str = Form("USD"), is_active: bool = Form(False),
        notes: str = Form(""),
    ):
        engine = app.state.engine
        with transaction(engine) as conn:
            conn.execute(_table(conn, "cat_offers").insert().values(
                name=name, affiliate_network_id=affiliate_network_id, url=url,
                payout_minor=int(round(payout_minor * 100)), currency=currency[:3].upper(),
                is_active=is_active, notes=notes or None,
            ))
        return _toast("/offers", "Оффер создан")

    @app.post("/offers/{offer_id}/delete")
    def offer_delete(offer_id: int, context: DeleteContext):
        engine = app.state.engine
        with transaction(engine) as conn:
            conn.execute(_table(conn, "cat_offers").delete().where(
                _table(conn, "cat_offers").c.id == offer_id))
        return _toast("/offers", "Оффер удалён")

    @app.post("/offers/{offer_id}/health-check")
    def offer_health_check(offer_id: int, context: WriteContext):
        from opentracker.core.offers import check_offer_health

        engine = app.state.engine
        with transaction(engine) as conn:
            result = check_offer_health(conn, offer_id)
        status = "OK" if result.get("ok") else result.get("detail", "fail")
        return _toast("/offers", f"Health: {status}")


def _landing_routes(app: FastAPI) -> None:
    @app.get("/landings", response_class=HTMLResponse)
    def landings_list(request: Request, context: CurrentContext):
        engine = app.state.engine
        with transaction(engine) as conn:
            land_t = _table(conn, "cat_landings")
            rows = list(
                conn.execute(_select(conn, "cat_landings").order_by(land_t.c.id.desc())).mappings()
            )
        return _render(request, "landings/list.html", context, {"landings": rows})

    @app.post("/landings/new")
    def landing_create(
        request: Request, context: WriteContext,
        name: str = Form(...), url: str = Form(...),
        offer_id: int = Form(None), is_active: bool = Form(False),
        notes: str = Form(""),
    ):
        engine = app.state.engine
        with transaction(engine) as conn:
            conn.execute(_table(conn, "cat_landings").insert().values(
                name=name, url=url, offer_id=offer_id,
                is_active=is_active, notes=notes or None,
            ))
        return _toast("/landings", "Лендинг создан")

    @app.post("/landings/{landing_id}/delete")
    def landing_delete(landing_id: int, context: DeleteContext):
        engine = app.state.engine
        with transaction(engine) as conn:
            conn.execute(_table(conn, "cat_landings").delete().where(
                _table(conn, "cat_landings").c.id == landing_id))
        return _toast("/landings", "Лендинг удалён")


def _network_routes(app: FastAPI) -> None:
    @app.get("/networks", response_class=HTMLResponse)
    def networks_list(request: Request, context: CurrentContext):
        engine = app.state.engine
        from opentracker.core.integrations import list_network_presets
        with transaction(engine) as conn:
            rows = list(conn.execute(
                select(_table(conn, "cat_affiliate_networks")).order_by(
                    _table(conn, "cat_affiliate_networks").c.id.desc())
            ).mappings())
        return _render(request, "networks/list.html", context, {
            "networks": rows,
            "preset_items": [p.__dict__ for p in list_network_presets()],
        })

    @app.post("/networks/new")
    def network_create(
        request: Request, context: WriteContext,
        name: str = Form(...), offer_url_param: str = Form("sub_id_1"),
        postback_template: str = Form(""), notes: str = Form(""),
    ):
        engine = app.state.engine
        with transaction(engine) as conn:
            conn.execute(_table(conn, "cat_affiliate_networks").insert().values(
                name=name, slug=unique_slug(conn, name, table="cat_affiliate_networks"),
                offer_url_param=offer_url_param,
                postback_template=postback_template or None, notes=notes or None,
            ))
        return _toast("/networks", "Сеть создана")

    @app.post("/networks/{network_id}/delete")
    def network_delete(network_id: int, context: DeleteContext):
        engine = app.state.engine
        with transaction(engine) as conn:
            conn.execute(_table(conn, "cat_affiliate_networks").delete().where(
                _table(conn, "cat_affiliate_networks").c.id == network_id))
        return _toast("/networks", "Сеть удалена")


def _source_routes(app: FastAPI) -> None:
    @app.get("/sources", response_class=HTMLResponse)
    def sources_list(request: Request, context: CurrentContext):
        engine = app.state.engine
        from opentracker.core.integrations import list_traffic_source_presets
        with transaction(engine) as conn:
            rows = list(conn.execute(
                select(_table(conn, "cat_traffic_sources")).order_by(
                    _table(conn, "cat_traffic_sources").c.id.desc())
            ).mappings())
        return _render(request, "sources/list.html", context, {
            "sources": rows,
            "preset_items": [p.__dict__ for p in list_traffic_source_presets()],
        })

    @app.post("/sources/new")
    def source_create(
        request: Request, context: WriteContext,
        name: str = Form(...), source_param: str = Form("source"),
        keyword_param: str = Form("keyword"), creative_param: str = Form("creative"),
        sub_id_params: str = Form(""),
        cost_sync_json: str = Form(""),
        api_key: str = Form(""), notes: str = Form(""),
    ):
        engine = app.state.engine
        subs = [s.strip() for s in sub_id_params.split(",") if s.strip()] or None
        cost_sync = cost_sync_json.strip() or None
        with transaction(engine) as conn:
            conn.execute(_table(conn, "cat_traffic_sources").insert().values(
                name=name, slug=unique_slug(conn, name, table="cat_traffic_sources"),
                source_param=source_param, keyword_param=keyword_param,
                creative_param=creative_param,
                sub_id_params=subs,
                cost_sync_json=cost_sync,
                api_key=api_key or None, notes=notes or None,
            ))
        return _toast("/sources", "Источник создан")

    @app.post("/sources/{source_id}/delete")
    def source_delete(source_id: int, context: DeleteContext):
        engine = app.state.engine
        with transaction(engine) as conn:
            conn.execute(_table(conn, "cat_traffic_sources").delete().where(
                _table(conn, "cat_traffic_sources").c.id == source_id))
        return _toast("/sources", "Источник удалён")


def _click_log_routes(app: FastAPI) -> None:
    @app.get("/clicks", response_class=HTMLResponse)
    def clicks_list(
        request: Request,
        context: CurrentContext,
        campaign_id: int | None = None,
        stream_id: int | None = None,
        is_bot: str | None = None,
    ):
        from opentracker.core.click_log import list_clicks

        engine = app.state.engine
        bot_filter = None
        if is_bot == "1":
            bot_filter = True
        elif is_bot == "0":
            bot_filter = False
        with transaction(engine) as conn:
            clicks = list_clicks(
                conn,
                campaign_id=campaign_id,
                stream_id=stream_id,
                is_bot=bot_filter,
                limit=100,
            )
            campaigns = list(conn.execute(
                _select(conn, "cmp_campaigns").order_by(_table(conn, "cmp_campaigns").c.name)
            ).mappings())
        return _render(request, "clicks/list.html", context, {
            "clicks": clicks,
            "campaigns": campaigns,
            "filters": {
                "campaign_id": campaign_id,
                "stream_id": stream_id,
                "is_bot": is_bot or "",
            },
        })

    @app.get("/clicks/export.csv")
    def clicks_export_csv(
        request: Request,
        context: CurrentContext,
        campaign_id: int | None = None,
        stream_id: int | None = None,
        is_bot: str | None = None,
    ):
        from fastapi.responses import Response

        from opentracker.core.click_log import clicks_to_csv, list_clicks

        bot_filter = None
        if is_bot == "1":
            bot_filter = True
        elif is_bot == "0":
            bot_filter = False
        engine = app.state.engine
        with transaction(engine) as conn:
            rows = list_clicks(
                conn,
                campaign_id=campaign_id,
                stream_id=stream_id,
                is_bot=bot_filter,
                limit=5000,
            )
        csv_text = clicks_to_csv(rows)
        return Response(
            content=csv_text,
            media_type="text/csv",
            headers={"Content-Disposition": 'attachment; filename="clicks.csv"'},
        )


def _domain_routes(app: FastAPI) -> None:
    @app.get("/domains", response_class=HTMLResponse)
    def domains_list(request: Request, context: CurrentContext):
        engine = app.state.engine
        with transaction(engine) as conn:
            dom_t = _table(conn, "cat_domains")
            rows = list(conn.execute(
                _select(conn, "cat_domains").order_by(dom_t.c.domain)
            ).mappings())
        return _render(request, "domains/list.html", context, {"domains": rows})

    @app.post("/domains/new")
    def domain_create(
        request: Request, context: WriteContext,
        domain: str = Form(...), kind: str = Form("tracking"),
        ssl_enabled: bool = Form(False), is_default: bool = Form(False),
    ):
        engine = app.state.engine
        with transaction(engine) as conn:
            conn.execute(_table(conn, "cat_domains").insert().values(
                domain=domain.strip().lower(),
                kind=kind,
                ssl_enabled=ssl_enabled,
                is_default=is_default,
            ))
        return _toast("/domains", "Домен добавлен")

    @app.post("/domains/{domain_id}/delete")
    def domain_delete(domain_id: int, context: DeleteContext):
        engine = app.state.engine
        with transaction(engine) as conn:
            conn.execute(_table(conn, "cat_domains").delete().where(
                _table(conn, "cat_domains").c.id == domain_id))
        return _toast("/domains", "Домен удалён")


def _settings_routes(app: FastAPI) -> None:
    @app.get("/settings", response_class=HTMLResponse)
    def settings_page(request: Request, context: CurrentContext):
        from opentracker.core.webhooks import get_webhook_url

        engine = app.state.engine
        with transaction(engine) as conn:
            webhook_url = get_webhook_url(conn)
        return _render(request, "settings/form.html", context, {
            "webhook_url": webhook_url or "",
        })

    @app.post("/settings")
    def settings_save(
        request: Request, context: WriteContext,
        webhook_url: str = Form(""),
    ):
        from opentracker.core.webhooks import set_webhook_url

        engine = app.state.engine
        with transaction(engine) as conn:
            set_webhook_url(conn, webhook_url.strip() or None)
        return _toast("/settings", "Настройки сохранены")


# ---------------------------------------------------------------------------
# Template rendering + auth dependency (mirrors web/app.py conventions)
# ---------------------------------------------------------------------------

def _render(request: Request, template: str, context: RequestContext, extra: dict) -> HTMLResponse:
    from opentracker.web.app import _base_context, templates
    data = _base_context(request, context)
    data.update(extra)
    return templates.TemplateResponse(request, template, data)


# Auth dependency (mirrors web/app.py current_context). Defined at module level
# so `Annotated[RequestContext, Depends(current_context)]` resolves cleanly even
# under `from __future__ import annotations` (the engine is read off the request).
from fastapi import Depends  # noqa: E402

from opentracker.core.security import (  # noqa: E402
    AuthenticationError,
    load_user_context,
)


async def current_context(request: Request) -> RequestContext:
    user_id = request.session.get("user_id")
    if user_id is None:
        raise AuthenticationError("Not authenticated")
    with transaction(request.app.state.engine) as conn:
        return load_user_context(conn, int(user_id))


async def write_context(request: Request) -> RequestContext:
    ctx = await current_context(request)
    from opentracker.core.security import require_write_access
    require_write_access(ctx)
    return ctx


async def delete_context(request: Request) -> RequestContext:
    ctx = await current_context(request)
    from opentracker.core.security import require_delete_access
    require_delete_access(ctx)
    return ctx


CurrentContext = Annotated[RequestContext, Depends(current_context)]
WriteContext = Annotated[RequestContext, Depends(write_context)]
DeleteContext = Annotated[RequestContext, Depends(delete_context)]
