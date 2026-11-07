from __future__ import annotations

import json
from typing import Annotated

from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.engine import Connection
from sqlalchemy.exc import IntegrityError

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
    _conversion_log_routes(app)
    _domain_routes(app)
    _settings_routes(app)
    _integration_admin_routes(app)


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------

def _toast(path: str, message: str) -> RedirectResponse:
    from urllib.parse import quote
    base, marker, fragment = path.partition("#")
    sep = "&" if "?" in base else "?"
    target = f"{base}{sep}toast={quote(message)}"
    if marker:
        target = f"{target}#{fragment}"
    return RedirectResponse(target, status_code=303)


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
        cookie_ttl_hours: int = Form(24), binding_enabled: bool = Form(False),
        is_active: bool = Form(False),
        trafficback_url: str = Form(""),
        notes: str = Form(""),
        cost_model: str = Form("none"), cost_value: str = Form(""),
    ):
        from opentracker.core.costs import cost_settings_from_input

        engine = app.state.engine
        with transaction(engine) as conn:
            campaigns = _table(conn, "cmp_campaigns")
            from opentracker.core.click_api import new_click_api_token

            final_slug = unique_slug(conn, slug or name)
            cid = conn.execute(campaigns.insert().values(
                name=name, slug=final_slug,
                traffic_source_id=traffic_source_id, domain_id=domain_id,
                default_action=default_action, uniqueness_mode=uniqueness_mode,
                cookie_ttl_hours=cookie_ttl_hours, binding_enabled=binding_enabled,
                click_api_token=new_click_api_token(),
                is_active=is_active,
                trafficback_url=trafficback_url or None,
                notes=notes or None, created_by=context.user_id,
                **cost_settings_from_input(cost_model, cost_value),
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
            from opentracker.core.click_api import ensure_click_api_token
            from opentracker.core.traffic_log import list_traffic_logs

            click_api_token = ensure_click_api_token(conn, campaign_id)
            campaign = conn.execute(
                _select(conn, "cmp_campaigns").where(cmp_t.c.id == campaign_id)
            ).mappings().first()
            traffic_logs = list_traffic_logs(conn, campaign_id, limit=20)
        if campaign is None:
            return HTMLResponse("Not found", status_code=404)
        return _render(request, "campaigns/form.html", context, {
            "campaign": campaign, "streams": streams, "traffic_logs": traffic_logs,
            "click_api_token": click_api_token,
            **opts, **stream_opts,
        })

    @app.post("/campaigns/{campaign_id}")
    def campaign_update(
        request: Request, campaign_id: int,
        context: WriteContext,
        name: str = Form(...), slug: str = Form(""),
        traffic_source_id: int = Form(None), domain_id: int = Form(None),
        default_action: str = Form("404"), uniqueness_mode: str = Form("cookie"),
        cookie_ttl_hours: int = Form(24), binding_enabled: bool = Form(False),
        is_active: bool = Form(False),
        trafficback_url: str = Form(""),
        notes: str = Form(""),
        cost_model: str = Form("none"), cost_value: str = Form(""),
    ):
        from opentracker.core.costs import cost_settings_from_input

        engine = app.state.engine
        with transaction(engine) as conn:
            campaigns = _table(conn, "cmp_campaigns")
            final_slug = unique_slug(conn, slug or name, exclude_id=campaign_id)
            conn.execute(campaigns.update().where(campaigns.c.id == campaign_id).values(
                name=name, slug=final_slug,
                traffic_source_id=traffic_source_id, domain_id=domain_id,
                default_action=default_action, uniqueness_mode=uniqueness_mode,
                cookie_ttl_hours=cookie_ttl_hours, binding_enabled=binding_enabled,
                is_active=is_active,
                trafficback_url=trafficback_url or None,
                notes=notes or None,
                **cost_settings_from_input(cost_model, cost_value),
            ))
        return _toast(f"/campaigns/{campaign_id}", "Кампания сохранена")

    @app.post("/campaigns/{campaign_id}/costs")
    def campaign_update_costs(
        campaign_id: int, context: WriteContext,
        date_from: str = Form(...), date_to: str = Form(...),
        total_cost: str = Form(...),
    ):
        from opentracker.core.costs import parse_money_minor, update_campaign_costs

        total_minor = parse_money_minor(total_cost)
        if total_minor is None:
            return _toast(f"/campaigns/{campaign_id}", "Некорректная сумма")
        engine = app.state.engine
        with transaction(engine) as conn:
            result = update_campaign_costs(
                conn, campaign_id=campaign_id, date_from=date_from,
                date_to=date_to, total_cost_minor=total_minor,
            )
            if result["ok"]:
                from opentracker.core.audit import log_audit

                log_audit(
                    conn, user_id=context.user_id, object_type="campaign",
                    object_id=campaign_id, operation="update_costs",
                    after={"date_from": date_from, "date_to": date_to,
                           "cost_minor": total_minor},
                )
        if not result["ok"]:
            message = {
                "no_clicks": "Нет кликов за выбранный период",
                "invalid_date": "Некорректная дата",
            }.get(result["error"], "Некорректная сумма")
            return _toast(f"/campaigns/{campaign_id}", message)
        return _toast(f"/campaigns/{campaign_id}", "Расходы обновлены")

    @app.post("/campaigns/{campaign_id}/regenerate-click-token")
    def campaign_regenerate_click_token(campaign_id: int, context: WriteContext):
        from opentracker.core.click_api import new_click_api_token

        engine = app.state.engine
        with transaction(engine) as conn:
            campaigns = _table(conn, "cmp_campaigns")
            conn.execute(campaigns.update().where(campaigns.c.id == campaign_id).values(
                click_api_token=new_click_api_token(),
            ))
        return _toast(f"/campaigns/{campaign_id}", "Click API token обновлён")

    @app.post("/campaigns/{campaign_id}/simulate")
    def campaign_simulate(
        request: Request, campaign_id: int,
        context: CurrentContext,
        country: str = Form(""),
        ip: str = Form(""),
        source: str = Form(""),
        keyword: str = Form(""),
        user_agent: str = Form("Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/120"),
    ):
        from opentracker.core.ingest import SyncIngestor
        from opentracker.core.traffic_log import TrafficLog

        engine = app.state.engine
        params: dict[str, str] = {}
        if source:
            params["source"] = source
        if keyword:
            params["keyword"] = keyword
        overrides: dict = {}
        if country:
            overrides["country"] = country.strip().upper()
        with transaction(engine) as conn:
            cmp_t = _table(conn, "cmp_campaigns")
            campaign = conn.execute(
                select(cmp_t.c.slug).where(cmp_t.c.id == campaign_id).limit(1)
            ).first()
            if campaign is None:
                return HTMLResponse("Not found", status_code=404)
            traffic_log = TrafficLog()
            SyncIngestor().handle(
                conn,
                campaign_slug=campaign._mapping["slug"],
                params=params,
                ip=ip or None,
                user_agent=user_agent or None,
                accept_language=None,
                referer=None,
                dry_run=True,
                traffic_log=traffic_log,
                persist_traffic_log=True,
                context_overrides=overrides or None,
            )
        return _toast(f"/campaigns/{campaign_id}#traffic-log", "Симуляция выполнена")

    @app.post("/campaigns/{campaign_id}/delete")
    def campaign_delete(campaign_id: int, context: DeleteContext):
        engine = app.state.engine
        try:
            with transaction(engine) as conn:
                streams = _table(conn, "cmp_streams")
                filters = _table(conn, "cmp_stream_filters")
                for s in conn.execute(
                    select(streams.c.id).where(streams.c.campaign_id == campaign_id)
                ).all():
                    conn.execute(filters.delete().where(filters.c.stream_id == s._mapping["id"]))
                traffic_logs = _table(conn, "traffic_logs")
                conn.execute(
                    traffic_logs.delete().where(traffic_logs.c.campaign_id == campaign_id)
                )
                conn.execute(streams.delete().where(streams.c.campaign_id == campaign_id))
                conn.execute(_table(conn, "cmp_campaigns").delete().where(
                    _table(conn, "cmp_campaigns").c.id == campaign_id))
                from opentracker.core.audit import log_audit

                log_audit(
                    conn, user_id=context.user_id, object_type="campaign",
                    object_id=campaign_id, operation="delete",
                )
        except IntegrityError:
            return _toast(
                f"/campaigns/{campaign_id}",
                "Нельзя удалить кампанию с кликами или конверсиями",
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
        stream_type: str = Form("regular"),
        output_type: str = Form("offer"), offer_id: int = Form(None),
        landing_id: int = Form(None), redirect_type: str = Form("http302"),
        health_action: str = Form("none"),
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
                stream_type=stream_type or "regular",
                mode=mode, output_type=output_type, offer_id=offer_id,
                landing_id=landing_id, redirect_type=redirect_type,
                health_action=(
                    health_action if health_action in ("none", "disable", "webhook") else "none"
                ),
                is_active=is_active,
            ))
        return _toast(f"/campaigns/{campaign_id}", "Поток добавлен")

    @app.post("/streams/{stream_id}")
    def stream_update(
        stream_id: int, context: WriteContext,
        name: str = Form(...), mode: str = Form("without_rotation"),
        stream_type: str = Form("regular"),
        output_type: str = Form("offer"), offer_id: int = Form(None),
        landing_id: int = Form(None),         redirect_type: str = Form("http302"),
        health_action: str = Form("none"),
        is_active: bool = Form(False),
        filter_logic: str = Form("and"),
    ):
        engine = app.state.engine
        with transaction(engine) as conn:
            streams = _table(conn, "cmp_streams")
            row = conn.execute(
                select(streams.c.campaign_id).where(streams.c.id == stream_id)
            ).first()
            if row is None:
                return HTMLResponse("Not found", status_code=404)
            conn.execute(streams.update().where(streams.c.id == stream_id).values(
                name=name, mode=mode, stream_type=stream_type or "regular",
                output_type=output_type, offer_id=offer_id, landing_id=landing_id,
                redirect_type=redirect_type,
                health_action=(
                    health_action if health_action in ("none", "disable", "webhook") else "none"
                ),
                is_active=is_active,
                filter_logic=filter_logic if filter_logic in ("and", "or") else "and",
            ))
        return _toast(f"/streams/{stream_id}", "Поток сохранён")

    @app.post("/streams/{stream_id}/health-check")
    def stream_health_check(stream_id: int, context: WriteContext):
        from opentracker.core.health_monitor import check_stream_health

        engine = app.state.engine
        with transaction(engine) as conn:
            result = check_stream_health(conn, stream_id)
        status = "OK" if result.ok else result.detail
        if result.action_taken:
            status += f" ({result.action_taken})"
        return _toast(f"/streams/{stream_id}", f"Health: {status}")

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
            "stream_type_options": _STREAM_TYPES,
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
    ("uniqueness", "Уникальность"),
    ("uniqueness_campaign", "Уникальность (кампания)"),
    ("uniqueness_stream", "Уникальность (поток)"),
    ("uniqueness_global", "Уникальность (глобально)"),
]

_STREAM_TYPES = [
    ("regular", "Regular"),
    ("forced", "Forced"),
    ("default", "Default"),
]

_FILTER_OPS = [
    ("eq", "равно"), ("ne", "не равно"), ("in", "в списке"),
    ("not_in", "не в списке"), ("contains", "содержит"), ("regex", "регэксп"),
    ("gt", "больше"), ("lt", "меньше"), ("range", "диапазон"),
    ("version_min", "версия ≥"), ("version_max", "версия ≤"),
    ("ip_in", "IP/CIDR"),
    ("is_empty", "пусто (@empty)"),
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
        from opentracker.core.conversion_cap import offer_cap_info

        with transaction(engine) as conn:
            rows = list(conn.execute(
                select(_table(conn, "cat_offers")).order_by(_table(conn, "cat_offers").c.id.desc())
            ).mappings())
            cap_by_id = {r["id"]: offer_cap_info(conn, r["id"]) for r in rows}
        return _render(request, "offers/list.html", context, {
            "offers": rows, "cap_by_id": cap_by_id,
        })

    @app.post("/offers/new")
    def offer_create(
        request: Request, context: WriteContext,
        name: str = Form(...), affiliate_network_id: int = Form(None),
        url: str = Form(...), payout_minor: float = Form(0),
        currency: str = Form("USD"), is_active: bool = Form(False),
        notes: str = Form(""),
        cap_daily: int | None = Form(default=None), cap_timezone: str = Form("UTC"),
        alternative_offer_id: int | None = Form(default=None), allow_upsells: bool = Form(False),
    ):
        engine = app.state.engine
        with transaction(engine) as conn:
            conn.execute(_table(conn, "cat_offers").insert().values(
                name=name, affiliate_network_id=affiliate_network_id, url=url,
                payout_minor=int(round(payout_minor * 100)), currency=currency[:3].upper(),
                is_active=is_active, notes=notes or None,
                cap_daily=cap_daily if cap_daily and cap_daily > 0 else None,
                cap_timezone=(cap_timezone or "UTC").strip() or "UTC",
                alternative_offer_id=alternative_offer_id or None,
                allow_upsells=allow_upsells,
            ))
        return _toast("/offers", "Оффер создан")

    @app.get("/offers/{offer_id}", response_class=HTMLResponse)
    def offer_edit(request: Request, offer_id: int, context: CurrentContext):
        engine = app.state.engine
        from opentracker.core.conversion_cap import offer_cap_info

        with transaction(engine) as conn:
            offers_t = _table(conn, "cat_offers")
            offer = conn.execute(
                select(offers_t).where(offers_t.c.id == offer_id)
            ).mappings().first()
            if offer is None:
                return HTMLResponse("Not found", status_code=404)
            all_offers = list(conn.execute(
                select(_table(conn, "cat_offers").c.id, _table(conn, "cat_offers").c.name)
                .where(_table(conn, "cat_offers").c.id != offer_id)
                .order_by(_table(conn, "cat_offers").c.name)
            ).mappings())
            cap = offer_cap_info(conn, offer_id)
        return _render(request, "offers/edit.html", context, {
            "offer": offer, "all_offers": all_offers, "cap": cap,
        })

    @app.post("/offers/{offer_id}")
    def offer_update(
        request: Request, offer_id: int, context: WriteContext,
        name: str = Form(...), url: str = Form(...),
        payout_minor: float = Form(0), currency: str = Form("USD"),
        is_active: bool = Form(False), notes: str = Form(""),
        cap_daily: int | None = Form(default=None), cap_timezone: str = Form("UTC"),
        alternative_offer_id: int | None = Form(default=None),
        allow_upsells: bool = Form(False),
    ):
        engine = app.state.engine
        with transaction(engine) as conn:
            offers = _table(conn, "cat_offers")
            conn.execute(offers.update().where(offers.c.id == offer_id).values(
                name=name, url=url,
                payout_minor=int(round(payout_minor * 100)),
                currency=currency[:3].upper(),
                is_active=is_active, notes=notes or None,
                cap_daily=cap_daily if cap_daily and cap_daily > 0 else None,
                cap_timezone=(cap_timezone or "UTC").strip() or "UTC",
                alternative_offer_id=alternative_offer_id or None,
                allow_upsells=allow_upsells,
            ))
        return _toast(f"/offers/{offer_id}", "Оффер сохранён")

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
    async def landing_create(
        request: Request, context: WriteContext,
        name: str = Form(...), url: str = Form(""),
        landing_type: str = Form("redirect"),
        offer_id: int = Form(None), is_active: bool = Form(False),
        notes: str = Form(""),
    ):
        engine = app.state.engine
        with transaction(engine) as conn:
            result = conn.execute(_table(conn, "cat_landings").insert().values(
                name=name,
                url=url or f"https://example.com/lp/{name}",
                landing_type=landing_type,
                is_local=landing_type == "local",
                offer_id=offer_id,
                is_active=is_active,
                notes=notes or None,
            ))
            landing_id = result.inserted_primary_key[0]
            if landing_type == "local":
                form = await request.form()
                upload = form.get("zip_file")
                if upload and hasattr(upload, "read"):
                    from opentracker.core.landing_serve import extract_landing_zip
                    extract_landing_zip(landing_id, await upload.read())
        return _toast("/landings", "Лендинг создан")

    @app.post("/landings/{landing_id}/upload")
    async def landing_upload(landing_id: int, request: Request, context: WriteContext):
        engine = app.state.engine
        form = await request.form()
        upload = form.get("zip_file")
        if not upload or not hasattr(upload, "read"):
            return _toast("/landings", "ZIP не выбран")
        from opentracker.core.landing_serve import extract_landing_zip
        with transaction(engine) as conn:
            info = extract_landing_zip(landing_id, await upload.read())
            if info.get("ok"):
                conn.execute(
                    _table(conn, "cat_landings").update()
                    .where(_table(conn, "cat_landings").c.id == landing_id)
                    .values(landing_type="local", is_local=True)
                )
        msg = f"ZIP: {info.get('files', 0)} files" if info.get("ok") else info.get("error", "fail")
        return _toast("/landings", msg)

    @app.post("/landings/{landing_id}/health-check")
    def landing_health_check(landing_id: int, context: WriteContext):
        from opentracker.core.health_monitor import check_landing_health

        engine = app.state.engine
        with transaction(engine) as conn:
            result = check_landing_health(conn, landing_id)
        status = "OK" if result.ok else result.detail
        return _toast("/landings", f"Health: {status}")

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
        outgoing_postback_url: str = Form(""),
        outgoing_status_filter: str = Form(""),
        external_id_param: str = Form("external_id"),
    ):
        engine = app.state.engine
        subs = [s.strip() for s in sub_id_params.split(",") if s.strip()] or None
        cost_sync = cost_sync_json.strip() or None
        status_filter = outgoing_status_filter.strip() or None
        with transaction(engine) as conn:
            conn.execute(_table(conn, "cat_traffic_sources").insert().values(
                name=name, slug=unique_slug(conn, name, table="cat_traffic_sources"),
                source_param=source_param, keyword_param=keyword_param,
                creative_param=creative_param,
                sub_id_params=subs,
                cost_sync_json=cost_sync,
                api_key=api_key or None, notes=notes or None,
                outgoing_postback_url=outgoing_postback_url.strip() or None,
                outgoing_status_filter=status_filter,
                external_id_param=external_id_param.strip() or "external_id",
            ))
        return _toast("/sources", "Источник создан")

    @app.get("/sources/{source_id}", response_class=HTMLResponse)
    def source_edit(request: Request, source_id: int, context: CurrentContext):
        from opentracker.core.outgoing_postback import list_outgoing_postbacks

        engine = app.state.engine
        with transaction(engine) as conn:
            src_t = _table(conn, "cat_traffic_sources")
            source = conn.execute(
                select(src_t).where(src_t.c.id == source_id)
            ).mappings().first()
            if source is None:
                return HTMLResponse("Not found", status_code=404)
            logs = list_outgoing_postbacks(conn, traffic_source_id=source_id, limit=30)
        return _render(request, "sources/edit.html", context, {
            "source": source, "outgoing_logs": logs,
        })

    @app.post("/sources/{source_id}")
    def source_update(
        source_id: int, context: WriteContext,
        name: str = Form(...), source_param: str = Form("source"),
        keyword_param: str = Form("keyword"), creative_param: str = Form("creative"),
        sub_id_params: str = Form(""),
        cost_sync_json: str = Form(""),
        api_key: str = Form(""),
        notes: str = Form(""),
        outgoing_postback_url: str = Form(""),
        outgoing_status_filter: str = Form(""),
        external_id_param: str = Form("external_id"),
    ):
        engine = app.state.engine
        subs = [s.strip() for s in sub_id_params.split(",") if s.strip()] or None
        cost_sync = cost_sync_json.strip() or None
        status_filter = outgoing_status_filter.strip() or None
        with transaction(engine) as conn:
            src_t = _table(conn, "cat_traffic_sources")
            conn.execute(src_t.update().where(src_t.c.id == source_id).values(
                name=name,
                source_param=source_param, keyword_param=keyword_param,
                creative_param=creative_param,
                sub_id_params=subs,
                cost_sync_json=cost_sync,
                api_key=api_key or None, notes=notes or None,
                outgoing_postback_url=outgoing_postback_url.strip() or None,
                outgoing_status_filter=status_filter,
                external_id_param=external_id_param.strip() or "external_id",
            ))
        return _toast(f"/sources/{source_id}", "Источник сохранён")

    @app.post("/sources/{source_id}/delete")
    def source_delete(source_id: int, context: DeleteContext):
        engine = app.state.engine
        with transaction(engine) as conn:
            conn.execute(_table(conn, "cat_traffic_sources").delete().where(
                _table(conn, "cat_traffic_sources").c.id == source_id))
        return _toast("/sources", "Источник удалён")


def _parse_date(value: str | None):
    from datetime import date as date_cls
    if not value:
        return None
    try:
        return date_cls.fromisoformat(value)
    except ValueError:
        return None


def _optional_bool_triplet(value: str | None) -> bool | None:
    if value == "1":
        return True
    if value == "0":
        return False
    return None


def _optional_int(value: str | int | None) -> int | None:
    if value in (None, ""):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _click_log_routes(app: FastAPI) -> None:
    PAGE_SIZE = 50

    def _filters_from_query(
        campaign_id, stream_id, is_bot, is_unique, country, sub_id,
        click_id, date_from, date_to,
    ):
        from opentracker.core.click_log import ClickLogFilters
        return ClickLogFilters(
            campaign_id=_optional_int(campaign_id),
            stream_id=_optional_int(stream_id),
            is_bot=_optional_bool_triplet(is_bot),
            is_unique=_optional_bool_triplet(is_unique),
            country=(country or "").strip().upper() or None,
            sub_id=(sub_id or "").strip() or None,
            click_id=(click_id or "").strip() or None,
            date_from=_parse_date(date_from),
            date_to=_parse_date(date_to),
        )

    def _filter_query_string(filters, page: int) -> str:
        parts = [f"page={page}"]
        if filters.campaign_id:
            parts.append(f"campaign_id={filters.campaign_id}")
        if filters.stream_id:
            parts.append(f"stream_id={filters.stream_id}")
        if filters.is_bot is True:
            parts.append("is_bot=1")
        elif filters.is_bot is False:
            parts.append("is_bot=0")
        if filters.is_unique is True:
            parts.append("is_unique=1")
        elif filters.is_unique is False:
            parts.append("is_unique=0")
        if filters.country:
            parts.append(f"country={filters.country}")
        if filters.sub_id:
            parts.append(f"sub_id={filters.sub_id}")
        if filters.click_id:
            parts.append(f"click_id={filters.click_id}")
        if filters.date_from:
            parts.append(f"date_from={filters.date_from.isoformat()}")
        if filters.date_to:
            parts.append(f"date_to={filters.date_to.isoformat()}")
        return "&".join(parts)

    @app.get("/clicks", response_class=HTMLResponse)
    def clicks_list(
        request: Request,
        context: CurrentContext,
        campaign_id: str | None = None,
        stream_id: str | None = None,
        is_bot: str | None = None,
        is_unique: str | None = None,
        country: str | None = None,
        sub_id: str | None = None,
        click_id: str | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
        page: int = 1,
    ):
        from opentracker.core.click_log import count_clicks, list_clicks

        page = max(1, page)
        filters = _filters_from_query(
            campaign_id, stream_id, is_bot, is_unique, country,
            sub_id, click_id, date_from, date_to,
        )
        engine = app.state.engine
        with transaction(engine) as conn:
            total = count_clicks(conn, filters=filters)
            clicks = list_clicks(
                conn, filters=filters, limit=PAGE_SIZE,
                offset=(page - 1) * PAGE_SIZE,
            )
            campaigns = list(conn.execute(
                _select(conn, "cmp_campaigns").order_by(_table(conn, "cmp_campaigns").c.name)
            ).mappings())
        total_pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
        export_qs = _filter_query_string(filters, 1).replace("page=1&", "").replace("page=1", "")
        return _render(request, "clicks/list.html", context, {
            "clicks": clicks,
            "campaigns": campaigns,
            "filters": filters,
            "page": page,
            "total": total,
            "total_pages": total_pages,
            "page_size": PAGE_SIZE,
            "filter_qs": _filter_query_string(filters, page),
            "export_qs": export_qs,
        })

    @app.get("/clicks/export.csv")
    def clicks_export_csv(
        request: Request,
        context: CurrentContext,
        campaign_id: str | None = None,
        stream_id: str | None = None,
        is_bot: str | None = None,
        is_unique: str | None = None,
        country: str | None = None,
        sub_id: str | None = None,
        click_id: str | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
    ):
        from fastapi.responses import Response

        from opentracker.core.click_log import clicks_to_csv, list_clicks

        filters = _filters_from_query(
            campaign_id, stream_id, is_bot, is_unique, country,
            sub_id, click_id, date_from, date_to,
        )
        engine = app.state.engine
        with transaction(engine) as conn:
            rows = list_clicks(conn, filters=filters, limit=10000, offset=0)
        csv_text = clicks_to_csv(rows)
        return Response(
            content=csv_text,
            media_type="text/csv",
            headers={"Content-Disposition": 'attachment; filename="clicks.csv"'},
        )

    @app.get("/clicks/export.xlsx")
    def clicks_export_xlsx(
        request: Request,
        context: CurrentContext,
        campaign_id: str | None = None,
        stream_id: str | None = None,
        is_bot: str | None = None,
        is_unique: str | None = None,
        country: str | None = None,
        sub_id: str | None = None,
        click_id: str | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
    ):
        from fastapi.responses import Response

        from opentracker.core.click_log import list_clicks
        from opentracker.core.export import rows_to_xlsx

        filters = _filters_from_query(
            campaign_id, stream_id, is_bot, is_unique, country,
            sub_id, click_id, date_from, date_to,
        )
        engine = app.state.engine
        with transaction(engine) as conn:
            rows = list_clicks(conn, filters=filters, limit=10000, offset=0)
        data = rows_to_xlsx(rows, sheet_name="Clicks")
        return Response(
            content=data,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": 'attachment; filename="clicks.xlsx"'},
        )


def _conversion_log_routes(app: FastAPI) -> None:
    PAGE_SIZE = 50

    def _filters_from_query(
        campaign_id, stream_id, status, click_id, date_from, date_to,
    ):
        from opentracker.core.conversion_log import ConversionLogFilters
        return ConversionLogFilters(
            campaign_id=_optional_int(campaign_id),
            stream_id=_optional_int(stream_id),
            status=(status or "").strip() or None,
            click_id=(click_id or "").strip() or None,
            date_from=_parse_date(date_from),
            date_to=_parse_date(date_to),
        )

    def _filter_query_string(filters, page: int) -> str:
        parts = [f"page={page}"]
        if filters.campaign_id:
            parts.append(f"campaign_id={filters.campaign_id}")
        if filters.stream_id:
            parts.append(f"stream_id={filters.stream_id}")
        if filters.status:
            parts.append(f"status={filters.status}")
        if filters.click_id:
            parts.append(f"click_id={filters.click_id}")
        if filters.date_from:
            parts.append(f"date_from={filters.date_from.isoformat()}")
        if filters.date_to:
            parts.append(f"date_to={filters.date_to.isoformat()}")
        return "&".join(parts)

    @app.get("/conversions", response_class=HTMLResponse)
    def conversions_list(
        request: Request,
        context: CurrentContext,
        campaign_id: str | None = None,
        stream_id: str | None = None,
        status: str | None = None,
        click_id: str | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
        page: int = 1,
    ):
        from opentracker.core.conversion_log import count_conversions, list_conversions

        page = max(1, page)
        filters = _filters_from_query(
            campaign_id, stream_id, status, click_id, date_from, date_to,
        )
        engine = app.state.engine
        with transaction(engine) as conn:
            total = count_conversions(conn, filters=filters)
            conversions = list_conversions(
                conn, filters=filters, limit=PAGE_SIZE,
                offset=(page - 1) * PAGE_SIZE,
            )
            campaigns = list(conn.execute(
                _select(conn, "cmp_campaigns").order_by(_table(conn, "cmp_campaigns").c.name)
            ).mappings())
        total_pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
        export_qs = _filter_query_string(filters, 1).replace("page=1&", "").replace("page=1", "")
        return _render(request, "conversions/list.html", context, {
            "conversions": conversions,
            "campaigns": campaigns,
            "filters": filters,
            "page": page,
            "total": total,
            "total_pages": total_pages,
            "page_size": PAGE_SIZE,
            "filter_qs": _filter_query_string(filters, page),
            "export_qs": export_qs,
        })

    @app.get("/conversions/export.csv")
    def conversions_export_csv(
        request: Request,
        context: CurrentContext,
        campaign_id: str | None = None,
        stream_id: str | None = None,
        status: str | None = None,
        click_id: str | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
    ):
        from fastapi.responses import Response

        from opentracker.core.conversion_log import conversions_to_csv, list_conversions

        filters = _filters_from_query(
            campaign_id, stream_id, status, click_id, date_from, date_to,
        )
        engine = app.state.engine
        with transaction(engine) as conn:
            rows = list_conversions(conn, filters=filters, limit=10000, offset=0)
        return Response(
            content=conversions_to_csv(rows),
            media_type="text/csv",
            headers={"Content-Disposition": 'attachment; filename="conversions.csv"'},
        )

    @app.get("/conversions/export.xlsx")
    def conversions_export_xlsx(
        request: Request,
        context: CurrentContext,
        campaign_id: str | None = None,
        stream_id: str | None = None,
        status: str | None = None,
        click_id: str | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
    ):
        from fastapi.responses import Response

        from opentracker.core.conversion_log import list_conversions
        from opentracker.core.export import rows_to_xlsx

        filters = _filters_from_query(
            campaign_id, stream_id, status, click_id, date_from, date_to,
        )
        engine = app.state.engine
        with transaction(engine) as conn:
            rows = list_conversions(conn, filters=filters, limit=10000, offset=0)
        data = rows_to_xlsx(rows, sheet_name="Conversions")
        return Response(
            content=data,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": 'attachment; filename="conversions.xlsx"'},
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
        from opentracker.core.custom_metrics import list_conversion_types, list_custom_metrics
        from opentracker.core.health_monitor import get_health_webhook_url
        from opentracker.core.postback import get_postback_secret
        from opentracker.core.webhooks import get_webhook_url

        engine = app.state.engine
        with transaction(engine) as conn:
            webhook_url = get_webhook_url(conn)
            health_webhook_url = get_health_webhook_url(conn)
            postback_secret = get_postback_secret(conn)
            metrics = list_custom_metrics(conn)
            conv_types = list_conversion_types(conn)
        return _render(request, "settings/form.html", context, {
            "webhook_url": webhook_url or "",
            "health_webhook_url": health_webhook_url or "",
            "postback_secret": postback_secret or "",
            "custom_metrics": metrics,
            "conversion_types": conv_types,
        })

    @app.post("/settings")
    def settings_save(
        request: Request, context: WriteContext,
        webhook_url: str = Form(""),
        health_webhook_url: str = Form(""),
        postback_secret: str = Form(""),
    ):
        from opentracker.core.health_monitor import set_health_webhook_url
        from opentracker.core.postback import set_postback_secret
        from opentracker.core.webhooks import set_webhook_url

        engine = app.state.engine
        with transaction(engine) as conn:
            set_webhook_url(conn, webhook_url.strip() or None)
            set_health_webhook_url(conn, health_webhook_url.strip() or None)
            set_postback_secret(conn, postback_secret)
        return _toast("/settings", "Настройки сохранены")

    @app.post("/settings/metrics/new")
    def metric_create(
        context: WriteContext,
        slug: str = Form(...),
        label: str = Form(...),
        formula: str = Form(...),
        format: str = Form("number"),
    ):
        from opentracker.core.custom_metrics import create_custom_metric

        engine = app.state.engine
        with transaction(engine) as conn:
            create_custom_metric(conn, slug=slug, label=label, formula=formula, format=format)
        return _toast("/settings", "Метрика создана")

    @app.post("/settings/metrics/{metric_id}/delete")
    def metric_delete(metric_id: int, context: DeleteContext):
        from opentracker.core.custom_metrics import delete_custom_metric

        engine = app.state.engine
        with transaction(engine) as conn:
            ok = delete_custom_metric(conn, metric_id)
        msg = "Метрика удалена" if ok else "Нельзя удалить встроенную метрику"
        return _toast("/settings", msg)


def _integration_admin_routes(app: FastAPI) -> None:
    @app.get("/integrations", response_class=HTMLResponse)
    def integrations_list(request: Request, context: CurrentContext):
        engine = app.state.engine
        with transaction(engine) as conn:
            campaigns = _table(conn, "cmp_campaigns")
            campaign_rows = list(conn.execute(
                select(campaigns.c.id, campaigns.c.name).order_by(campaigns.c.name)
            ).mappings())
            campaign_names = {c["id"]: c["name"] for c in campaign_rows}
            rows = [
                {**r, "campaign_name": campaign_names.get(r["campaign_id"])}
                for r in conn.execute(
                    select(_table(conn, "cmp_integrations")).order_by(
                        _table(conn, "cmp_integrations").c.id.desc())
                ).mappings()
            ]
            capi_log = list(conn.execute(
                select(_table(conn, "capi_events")).order_by(
                    _table(conn, "capi_events").c.id.desc()).limit(50)
            ).mappings())
        return _render(request, "integrations/list.html", context, {
            "integrations": rows,
            "capi_log": capi_log,
            "campaigns": campaign_rows,
        })

    @app.post("/integrations/new")
    def integration_create(
        context: WriteContext,
        name: str = Form(...),
        kind: str = Form(...),
        config_json: str = Form("{}"),
        is_active: bool = Form(False),
        campaign_id: str = Form(""),
    ):
        engine = app.state.engine
        with transaction(engine) as conn:
            conn.execute(_table(conn, "cmp_integrations").insert().values(
                name=name,
                kind=kind,
                config_json=config_json or "{}",
                is_active=is_active,
                campaign_id=int(campaign_id) if campaign_id.strip() else None,
            ))
        return _toast("/integrations", "Интеграция создана")

    @app.post("/integrations/{integration_id}/delete")
    def integration_delete(integration_id: int, context: DeleteContext):
        engine = app.state.engine
        with transaction(engine) as conn:
            conn.execute(_table(conn, "cmp_integrations").delete().where(
                _table(conn, "cmp_integrations").c.id == integration_id))
        return _toast("/integrations", "Интеграция удалена")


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
