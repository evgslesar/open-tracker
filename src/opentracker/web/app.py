from __future__ import annotations

import json
from html import escape
from pathlib import Path
from typing import Annotated
from urllib.parse import quote, urlsplit

from fastapi import Depends, FastAPI, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from markupsafe import Markup
from sqlalchemy import select
from starlette.middleware.sessions import SessionMiddleware

from opentracker.bootstrap import init_engine
from opentracker.config import get_settings
from opentracker.core.context import RequestContext
from opentracker.core.security import (
    AuthenticationError,
    PermissionDenied,
    authenticate,
    load_user_context,
    require_write_access,
)
from opentracker.db import transaction
from opentracker.web.locale import select_locale, set_locale_cookie, translator

templates = Jinja2Templates(directory=str(Path(__file__).resolve().parent / "templates"))
templates.env.filters["tojson"] = lambda value: Markup(
    json.dumps(value, ensure_ascii=False)
)


def _money_minor(value: int | None) -> str:
    """Format an integer minor-unit amount as a human-readable string."""
    if value is None:
        value = 0
    sign = "-" if value < 0 else ""
    n = abs(value)
    return f"{sign}{n // 100}.{n % 100:02d}"


templates.env.filters["money"] = _money_minor


def _table(connection, name: str):
    return connection.engine._opentracker_metadata.tables[name]


# ---------------------------------------------------------------------------
# Auth dependency
# ---------------------------------------------------------------------------

async def current_context(request: Request) -> RequestContext:
    user_id = request.session.get("user_id")
    if user_id is None:
        raise AuthenticationError("Not authenticated")
    engine = request.app.state.engine
    with transaction(engine) as conn:
        return load_user_context(conn, int(user_id))


CurrentContext = Annotated[RequestContext, Depends(current_context)]


def safe_redirect_path(next_path: str | None) -> str:
    # Only same-origin relative paths; "//host" and "/\host" are protocol-relative
    # redirects in browsers.
    if (
        not next_path
        or not next_path.startswith("/")
        or next_path.startswith(("//", "/\\"))
    ):
        return "/"
    return next_path


def _referer_path(referer: str | None, host: str | None) -> str:
    """Path + query of a same-host Referer, for "go back" redirects.

    A Referer from another host falls back to "/" (no open redirect).
    """
    if not referer:
        return "/"
    parts = urlsplit(referer)
    if parts.netloc and parts.netloc != (host or ""):
        return "/"
    path = parts.path or "/"
    if parts.query:
        path = f"{path}?{parts.query}"
    return safe_redirect_path(path)


def _optional_int(value: str | int | None) -> int | None:
    if value in (None, ""):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def toast_redirect(path: str, message: str) -> RedirectResponse:
    sep = "&" if "?" in path else "?"
    return RedirectResponse(f"{path}{sep}toast={quote(message)}", status_code=303)


def _wants_json_response(request: Request) -> bool:
    accept = request.headers.get("accept", "")
    return "application/json" in accept and not accept.strip().startswith("text/html")


# ---------------------------------------------------------------------------
# Template context helpers
# ---------------------------------------------------------------------------

def _base_context(request: Request, context: RequestContext | None) -> dict:
    settings = get_settings()
    locale = select_locale(request)
    _ = translator(locale)
    return {
        "request": request,
        "context": context,
        "settings": settings,
        "locale": locale,
        "supported_locales": settings.available_locales,
        "_": _,
    }


def _render(
    request: Request, template: str, *, context: RequestContext,
    extra: dict | None = None,
) -> HTMLResponse:
    data = _base_context(request, context)
    if extra:
        data.update(extra)
    return templates.TemplateResponse(request, template, data)


# ---------------------------------------------------------------------------
# App factory
# ---------------------------------------------------------------------------

def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(title=settings.app_name, docs_url=None, redoc_url=None)
    app.add_middleware(SessionMiddleware, secret_key=settings.secret_key)
    engine, metadata = init_engine()
    app.state.engine = engine
    app.state.metadata = metadata

    app.add_exception_handler(AuthenticationError, _on_auth_error)
    app.add_exception_handler(PermissionDenied, _on_permission_error)

    _register_auth_routes(app)
    _register_misc_routes(app)
    _register_click_routes(app)
    _register_postback_routes(app)
    _register_lp_routes(app)
    # Admin REST API (Bearer-token auth) — mirrors Keitaro Admin API.
    from opentracker.web.api import register_api_routes
    register_api_routes(app)
    _register_dashboard_routes(app)
    _register_integration_routes(app)
    _register_stats_routes(app)
    # Admin CRUD routes (campaigns/streams/offers/landings/networks/sources).
    from opentracker.web.admin import register_admin_routes
    register_admin_routes(app)
    return app


# ---------------------------------------------------------------------------
# Exception handlers
# ---------------------------------------------------------------------------

def _on_auth_error(request: Request, exc: AuthenticationError):
    if request.url.path.startswith("/api/"):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    next_path = request.url.path
    if request.url.query:
        next_path += "?" + request.url.query
    return RedirectResponse(f"/login?next={quote(next_path)}", status_code=303)


def _on_permission_error(request: Request, exc: PermissionDenied):
    if request.url.path.startswith("/api/"):
        return JSONResponse({"error": str(exc)}, status_code=403)
    return HTMLResponse(str(exc), status_code=403)


# ---------------------------------------------------------------------------
# Auth routes
# ---------------------------------------------------------------------------

def _register_auth_routes(app: FastAPI) -> None:
    @app.get("/login", response_class=HTMLResponse)
    def login_form(request: Request, next: str | None = None):
        data = _base_context(request, None)
        data["next_path"] = next or "/"
        return templates.TemplateResponse(request, "login.html", data)

    @app.post("/login")
    def login_submit(
        request: Request,
        email: str = Form(...),
        password: str = Form(...),
        next: str = None,
    ):
        engine = request.app.state.engine
        try:
            with transaction(engine) as conn:
                user = authenticate(conn, email, password)
        except AuthenticationError:
            data = _base_context(request, None)
            _ = data["_"]
            data["error"] = _("Неверный email или пароль")
            data["next_path"] = next or "/"
            return templates.TemplateResponse(request, "login.html", data, status_code=401)
        request.session["user_id"] = user["id"]
        return RedirectResponse(safe_redirect_path(next), status_code=303)

    @app.post("/logout")
    def logout(request: Request):
        request.session.clear()
        return RedirectResponse("/", status_code=303)

    @app.get("/set-locale/{locale}")
    def set_locale(request: Request, locale: str):
        referer = request.headers.get("referer")
        response = RedirectResponse(
            _referer_path(referer, request.headers.get("host")), status_code=303
        )
        set_locale_cookie(response, locale)
        return response


# ---------------------------------------------------------------------------
# Misc routes
# ---------------------------------------------------------------------------

def _register_misc_routes(app: FastAPI) -> None:
    @app.get("/health")
    def health():
        return JSONResponse({"status": "ok"})


# ---------------------------------------------------------------------------
# Click routes — the public, high-traffic inbound path. No auth required.
# ---------------------------------------------------------------------------

def _client_ip(request: Request) -> str | None:
    # Honour the first hop in X-Forwarded-For when present (behind a proxy/LB).
    fwd = request.headers.get("x-forwarded-for")
    if fwd:
        return fwd.split(",")[0].strip()
    return request.client.host if request.client else None


def _register_click_routes(app: FastAPI) -> None:
    _RESERVED_CLICK_PARAMS = frozenset({"log", "dry_run"})

    def _ingest_result_payload(result) -> dict:
        return {
            "status": result.status,
            "target_url": result.target_url,
            "click_id": result.click_id,
            "campaign_id": result.campaign_id,
            "stream_id": result.stream_id,
            "offer_id": result.offer_id,
            "landing_id": result.landing_id,
            "is_bot": result.is_bot,
            "redirect_type": result.redirect_type,
            "dry_run": result.dry_run,
            "log": result.traffic_log or [],
        }

    @app.get("/click/{campaign_slug}")
    def click(request: Request, campaign_slug: str):
        from opentracker.core.ingest import SyncIngestor
        from opentracker.core.ratelimit import is_limited
        from opentracker.core.traffic_log import TrafficLog

        # Flood protection: 600 clicks/min per IP. A high ceiling so legitimate
        # traffic behind a NAT/CDN isn't choked, but a runaway bot loop is.
        ip = _client_ip(request)
        if ip and is_limited("click", ip, max_hits=600, window_seconds=60):
            return JSONResponse({"error": "rate_limited"}, status_code=429)

        engine = request.app.state.engine
        raw_params = {k: v for k, v in request.query_params.items()}
        want_log = raw_params.get("log", "").lower() in ("1", "true", "yes")
        dry_run = raw_params.get("dry_run", "").lower() in ("1", "true", "yes")
        params = {
            k: v for k, v in raw_params.items() if k not in _RESERVED_CLICK_PARAMS
        }
        context_overrides: dict = {}
        country_param = params.pop("country", None)
        if country_param:
            context_overrides["country"] = country_param.strip().upper()
        cookie_hash = request.cookies.get("ot_visitor") or None
        traffic_log = TrafficLog() if (want_log or dry_run) else None
        with transaction(engine) as conn:
            result = SyncIngestor().handle(
                conn,
                campaign_slug=campaign_slug,
                params=params,
                ip=ip,
                user_agent=request.headers.get("user-agent"),
                accept_language=request.headers.get("accept-language"),
                referer=request.headers.get("referer"),
                cookie_hash=cookie_hash,
                dry_run=dry_run,
                traffic_log=traffic_log,
                persist_traffic_log=want_log or dry_run,
                context_overrides=context_overrides or None,
            )

        if dry_run or want_log or _wants_json_response(request):
            return JSONResponse(_ingest_result_payload(result))

        # Set a first-party visitor cookie so uniqueness (cookie mode) works.
        response = _click_response(result)
        if result.click_id and not cookie_hash:
            response.set_cookie(
                "ot_visitor", result.click_id, max_age=60 * 60 * 24 * 30, httponly=True
            )
        return response

    _RESERVED_CLICK_API_PARAMS = frozenset({
        "token", "info", "log", "dry_run", "force_redirect_offer", "uniqueness_cookie",
    })

    @app.get("/click_api/v3")
    def click_api_v3(request: Request):
        from opentracker.core.click_api import build_v3_payload, lookup_campaign_by_token
        from opentracker.core.ingest import SyncIngestor
        from opentracker.core.ratelimit import is_limited
        from opentracker.core.traffic_log import TrafficLog

        ip = _client_ip(request)
        if ip and is_limited("click", ip, max_hits=600, window_seconds=60):
            return JSONResponse({"error": "rate_limited"}, status_code=429)

        raw_params = {k: v for k, v in request.query_params.items()}
        token = raw_params.get("token", "").strip()
        if not token:
            return JSONResponse({"error": "token_required"}, status_code=400)

        want_info = raw_params.get("info", "1").lower() not in ("0", "false", "no")
        want_log = raw_params.get("log", "").lower() in ("1", "true", "yes")
        dry_run = raw_params.get("dry_run", "").lower() in ("1", "true", "yes")
        force_redirect = raw_params.get("force_redirect_offer", "").lower() in (
            "1", "true", "yes",
        )
        params = {
            k: v for k, v in raw_params.items() if k not in _RESERVED_CLICK_API_PARAMS
        }
        context_overrides: dict = {}
        country_param = params.pop("country", None)
        if country_param:
            context_overrides["country"] = country_param.strip().upper()

        cookie_hash = (
            request.cookies.get("ot_visitor")
            or raw_params.get("uniqueness_cookie")
            or None
        )
        traffic_log = TrafficLog() if (want_log or dry_run) else None
        engine = request.app.state.engine
        with transaction(engine) as conn:
            campaign = lookup_campaign_by_token(conn, token)
            if campaign is None:
                return JSONResponse({"error": "campaign_not_found"}, status_code=404)
            campaign_m = campaign._mapping
            result = SyncIngestor().handle(
                conn,
                campaign_slug=campaign_m["slug"],
                params=params,
                ip=ip,
                user_agent=request.headers.get("user-agent"),
                accept_language=request.headers.get("accept-language"),
                referer=request.headers.get("referer"),
                cookie_hash=cookie_hash,
                dry_run=dry_run,
                traffic_log=traffic_log,
                persist_traffic_log=want_log or dry_run,
                context_overrides=context_overrides or None,
                click_api_token=token,
            )
            payload = build_v3_payload(
                result,
                campaign_m,
                include_info=want_info,
                include_log=want_log,
                force_redirect_offer=force_redirect,
                existing_cookie=cookie_hash,
            )

        response = JSONResponse(payload)
        if result.click_id and not cookie_hash:
            ttl = int(campaign_m.get("cookie_ttl_hours") or 24)
            response.set_cookie(
                "ot_visitor", result.click_id, max_age=60 * 60 * ttl, httponly=True,
            )
        return response


def _click_response(result) -> Response:
    redirect_type = getattr(result, "redirect_type", "http302")
    if result.status == "redirect" and result.target_url:
        if redirect_type == "meta_refresh":
            target_url = escape(result.target_url, quote=True)
            html = (
                f'<html><head><meta http-equiv="refresh" '
                f'content="0;url={target_url}"></head></html>'
            )
            return HTMLResponse(html, status_code=200)
        if redirect_type == "js_redirect":
            target_url = json.dumps(result.target_url).replace("<", "\\u003c")
            html = (
                f'<html><body><script>location.href={target_url};'
                "</script></body></html>"
            )
            return HTMLResponse(html, status_code=200)
        code = 301 if redirect_type == "http301" else 302
        return RedirectResponse(result.target_url, status_code=code)
    if result.status == "blank":
        return HTMLResponse("", status_code=200)
    if result.status == "text":
        return HTMLResponse("Conversion tracked.", status_code=200)
    # not_found -> 404 (Keitaro default action).
    return HTMLResponse("Not found", status_code=404)


# ---------------------------------------------------------------------------
# Postback routes — S2S conversion tracking. No auth (called by networks).
# ---------------------------------------------------------------------------

def _register_postback_routes(app: FastAPI) -> None:
    @app.api_route("/postback", methods=["GET", "POST"])
    async def postback(request: Request):
        from opentracker.core.postback import process_postback
        from opentracker.core.ratelimit import is_limited

        engine = request.app.state.engine
        params = {k: v for k, v in request.query_params.items()}
        if request.method == "POST":
            form = await request.form()
            for k, v in form.items():
                params.setdefault(k, str(v))
        # Flood protection on postback: 120/min per source IP. The dedup logic
        # already neutralizes duplicate tids, so this only guards against abuse.
        ip = _client_ip(request)
        if ip and is_limited("postback", ip, max_hits=120, window_seconds=60):
            return JSONResponse({"error": "rate_limited"}, status_code=429)
        with transaction(engine) as conn:
            result = process_postback(conn, params)
        # Networks expect a plain 200 with a short body; they key on the status
        # code, not the body. We return JSON so a human testing manually sees
        # the outcome.
        if result.reason == "click_not_found":
            return JSONResponse(
                {"status": "click_not_found", "click_id": result.click_id},
                status_code=404,
            )
        if result.reason == "no_click_id":
            return JSONResponse({"status": "no_click_id"}, status_code=422)
        if result.reason == "forbidden":
            return JSONResponse({"status": "forbidden"}, status_code=403)
        code = 201 if result.created else 200
        return JSONResponse(
            {
                "status": result.reason,
                "conversion_id": result.conversion_id,
                "click_id": result.click_id,
            },
            status_code=code,
        )

    @app.get("/pixel.gif")
    def pixel(request: Request):
        """1x1 transparent image pixel for client-side conversion tracking."""
        from opentracker.core.postback import TRANSPARENT_GIF, process_postback
        from opentracker.core.ratelimit import is_limited

        engine = request.app.state.engine
        params = {k: v for k, v in request.query_params.items()}
        ip = _client_ip(request)
        # Same flood guard as /postback; the pixel still answers with the GIF so
        # the page never shows a broken image.
        limited = bool(ip) and is_limited("postback", ip, max_hits=120, window_seconds=60)
        if params and not limited:
            with transaction(engine) as conn:
                process_postback(conn, params)
        return Response(
            TRANSPARENT_GIF, media_type="image/gif",
            headers={"Cache-Control": "no-store"},
        )


# ---------------------------------------------------------------------------
# LP API routes — server-side landing-page integration (Keitaro LP API style).
# No auth: landings call these from their own backend.
# ---------------------------------------------------------------------------

def _register_lp_routes(app: FastAPI) -> None:
    @app.get("/lp/visit")
    def lp_visit(click_id: str):
        """Register a landing visit; return the offer URL to forward to."""
        from opentracker.core.landings import lp_visit as _visit

        engine = request_app_engine(app)
        with transaction(engine) as conn:
            result = _visit(conn, click_id=click_id)
        if result.status == "click_not_found":
            return JSONResponse(
                {"status": "click_not_found", "click_id": click_id}, status_code=404
            )
        return JSONResponse({
            "status": "ok",
            "click_id": result.click_id,
            "offer_url": result.offer_url,
            "campaign_id": result.campaign_id,
        })

    @app.post("/lp/register-click")
    async def lp_register_click(request: Request):
        """Create a click server-side on behalf of a landing. Returns click_id.

        Body (JSON) or form: campaign_slug, plus the usual attribution params
        (source/keyword/creative/sub_id_*).
        """
        from opentracker.core.landings import lp_register_click as _reg
        from opentracker.core.ratelimit import is_limited

        engine = request_app_engine(app)
        ip = _client_ip(request)
        if ip and is_limited("lp_register_click", ip, max_hits=120, window_seconds=60):
            return JSONResponse({"error": "rate_limited"}, status_code=429)
        params = {k: v for k, v in request.query_params.items()}
        ct = request.headers.get("content-type", "")
        if "application/json" in ct:
            body = await request.json()
            if isinstance(body, dict):
                params.update({k: str(v) for k, v in body.items()})
        elif "x-www-form-urlencoded" in ct:
            form = await request.form()
            for k, v in form.items():
                params.setdefault(k, str(v))
        campaign_slug = params.pop("campaign_slug", None)
        if not campaign_slug:
            return JSONResponse({"error": "campaign_slug required"}, status_code=422)
        with transaction(engine) as conn:
            click_id = _reg(
                conn, campaign_slug=campaign_slug, params=params,
                ip=ip,
                user_agent=request.headers.get("user-agent"),
                accept_language=request.headers.get("accept-language"),
                referer=request.headers.get("referer"),
            )
        if click_id is None:
            return JSONResponse({"error": "campaign_not_found"}, status_code=404)
        return JSONResponse({"click_id": click_id}, status_code=201)

    @app.get("/lp/serve")
    def lp_serve(click_id: str):
        """Serve preload/local landing HTML for a click (no external redirect)."""
        from opentracker.core.landing_serve import serve_landing

        engine = request_app_engine(app)
        with transaction(engine) as conn:
            result = serve_landing(conn, click_id=click_id)
        if result.status == "click_not_found":
            return HTMLResponse("Click not found", status_code=404)
        if result.status != "ok":
            return HTMLResponse(result.detail or result.status, status_code=502)
        return Response(
            content=result.body,
            media_type=result.content_type,
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/lp/static/{landing_id}/{path:path}")
    def lp_static(landing_id: int, path: str):
        """Static assets for local landings (CSS/JS/images), shared across visitors."""
        from opentracker.core.landing_serve import serve_local_asset

        engine = request_app_engine(app)
        with transaction(engine) as conn:
            result = serve_local_asset(conn, landing_id=landing_id, asset_path=path)
        if result.status != "ok":
            return HTMLResponse(result.detail or "not found", status_code=404)
        return Response(content=result.body, media_type=result.content_type)


def request_app_engine(app: FastAPI):
    """Indirection so the nested route closures resolve `app` at call time."""
    return app.state.engine


# ---------------------------------------------------------------------------
# Dashboard routes
# ---------------------------------------------------------------------------

def _register_dashboard_routes(app: FastAPI) -> None:
    @app.get("/", response_class=HTMLResponse)
    def dashboard(request: Request, context: CurrentContext):
        engine = request.app.state.engine
        from opentracker.core.stats import dashboard_summary

        with transaction(engine) as conn:
            summary = dashboard_summary(conn)
        return _render(
            request, "dashboard.html", context=context, extra={"summary": summary}
        )


# ---------------------------------------------------------------------------
# Stats routes
# ---------------------------------------------------------------------------

def _register_stats_routes(app: FastAPI) -> None:
    @app.get("/stats", response_class=HTMLResponse)
    def stats(
        request: Request,
        context: CurrentContext,
        campaign_id: str | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
        group_by: str = "date",
        date_mode: str = "conversion",
        drilldown: str | None = None,
    ):
        selected_campaign_id = _optional_int(campaign_id)
        engine = request.app.state.engine
        from opentracker.core.stats import build_chart_payload, build_drilldown_payload

        with transaction(engine) as conn:
            chart_data = build_chart_payload(
                conn,
                campaign_id=selected_campaign_id,
                date_from=date_from,
                date_to=date_to,
                group_by=group_by,
                date_mode=date_mode,
            )
            drilldown_data = None
            if drilldown:
                drilldown_data = build_drilldown_payload(
                    conn,
                    levels=drilldown,
                    campaign_id=selected_campaign_id,
                    date_from=date_from,
                    date_to=date_to,
                    date_mode=date_mode,
                )
            campaigns_t = _table(conn, "cmp_campaigns")
            campaigns = list(conn.execute(
                select(campaigns_t.c.id, campaigns_t.c.name).order_by(campaigns_t.c.name)
            ).mappings())
        return _render(
            request,
            "stats.html",
            context=context,
            extra={
                "chart_data": chart_data,
                "drilldown_data": drilldown_data,
                "campaigns": campaigns,
                "filters": {
                    "campaign_id": selected_campaign_id,
                    "date_from": date_from or "",
                    "date_to": date_to or "",
                    "group_by": group_by,
                    "date_mode": date_mode,
                    "drilldown": drilldown or "",
                },
            },
        )

    @app.get("/stats/export.xlsx")
    def stats_export_xlsx(
        request: Request,
        context: CurrentContext,
        campaign_id: str | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
        group_by: str = "date",
        date_mode: str = "conversion",
    ):
        selected_campaign_id = _optional_int(campaign_id)
        from fastapi.responses import Response

        from opentracker.core.export import stats_to_xlsx

        engine = request.app.state.engine
        with transaction(engine) as conn:
            data = stats_to_xlsx(
                conn,
                campaign_id=selected_campaign_id,
                date_from=date_from,
                date_to=date_to,
                group_by=group_by,
                date_mode=date_mode,
            )
        return Response(
            content=data,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": 'attachment; filename="stats.xlsx"'},
        )

    @app.get("/api/stats/activity-data")
    def stats_json(
        request: Request,
        context: CurrentContext,
        campaign_id: str | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
        group_by: str = "date",
        date_mode: str = "conversion",
    ):
        selected_campaign_id = _optional_int(campaign_id)
        engine = request.app.state.engine
        from opentracker.core.stats import build_chart_payload

        with transaction(engine) as conn:
            return JSONResponse(
                build_chart_payload(
                    conn,
                    campaign_id=selected_campaign_id,
                    date_from=date_from,
                    date_to=date_to,
                    group_by=group_by,
                    date_mode=date_mode,
                )
            )

    @app.get("/api/stats/drilldown")
    def stats_drilldown_json(
        request: Request,
        context: CurrentContext,
        campaign_id: str | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
        date_mode: str = "conversion",
        levels: str = "campaign,stream,offer",
    ):
        selected_campaign_id = _optional_int(campaign_id)
        engine = request.app.state.engine
        from opentracker.core.stats import build_drilldown_payload

        with transaction(engine) as conn:
            return JSONResponse(
                build_drilldown_payload(
                    conn,
                    levels=levels,
                    campaign_id=selected_campaign_id,
                    date_from=date_from,
                    date_to=date_to,
                    date_mode=date_mode,
                )
            )


# ---------------------------------------------------------------------------
# Admin CRUD routes live in web/admin.py (campaigns/streams/offers/landings/
# networks/sources). Registered via register_admin_routes() below.
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Integration routes — preset catalogs + apply preset + cost import
# ---------------------------------------------------------------------------

def _register_integration_routes(app: FastAPI) -> None:
    @app.get("/api/integrations/network-presets")
    def network_presets(context: CurrentContext):
        from opentracker.core.integrations import list_network_presets

        return {"presets": [p.__dict__ for p in list_network_presets()]}

    @app.get("/api/integrations/traffic-source-presets")
    def traffic_source_presets(context: CurrentContext):
        from opentracker.core.integrations import list_traffic_source_presets

        return {"presets": [p.__dict__ for p in list_traffic_source_presets()]}

    @app.post("/api/integrations/networks/from-preset")
    def create_network(
        request: Request,
        context: CurrentContext,
        preset_slug: str = Form(...),
        name: str = Form(None),
        postback_base_url: str = Form(""),
    ):
        from opentracker.core.integrations import create_network_from_preset

        try:
            require_write_access(context)
        except PermissionDenied as exc:
            if _wants_json_response(request):
                return JSONResponse({"error": str(exc)}, status_code=403)
            return HTMLResponse(str(exc), status_code=403)

        engine = app.state.engine
        with transaction(engine) as conn:
            nid = create_network_from_preset(
                conn, preset_slug=preset_slug, name=name,
                postback_base_url=postback_base_url,
            )
        if nid is None:
            if _wants_json_response(request):
                return JSONResponse({"error": "unknown_preset"}, status_code=422)
            return toast_redirect("/networks", "Неизвестный пресет")
        if _wants_json_response(request):
            return JSONResponse({"id": nid}, status_code=201)
        label = name or preset_slug
        return toast_redirect("/networks", f"Сеть «{label}» создана из пресета")

    @app.post("/api/integrations/sources/from-preset")
    def create_source(
        request: Request,
        context: CurrentContext,
        preset_slug: str = Form(...),
        name: str = Form(None),
        api_key: str = Form(None),
    ):
        from opentracker.core.integrations import create_source_from_preset

        try:
            require_write_access(context)
        except PermissionDenied as exc:
            if _wants_json_response(request):
                return JSONResponse({"error": str(exc)}, status_code=403)
            return HTMLResponse(str(exc), status_code=403)

        engine = app.state.engine
        with transaction(engine) as conn:
            sid = create_source_from_preset(
                conn, preset_slug=preset_slug, name=name, api_key=api_key,
            )
        if sid is None:
            if _wants_json_response(request):
                return JSONResponse({"error": "unknown_preset"}, status_code=422)
            return toast_redirect("/sources", "Неизвестный пресет")
        if _wants_json_response(request):
            return JSONResponse({"id": sid}, status_code=201)
        label = name or preset_slug
        return toast_redirect("/sources", f"Источник «{label}» создан из пресета")

    @app.post("/api/integrations/cost-import/{source_id}")
    def cost_import(
        context: CurrentContext,
        source_id: int,
        date_from: str = Form(...),
        date_to: str = Form(...),
    ):
        from opentracker.core.integrations import import_costs

        try:
            require_write_access(context)
        except PermissionDenied as exc:
            return JSONResponse({"error": str(exc)}, status_code=403)

        engine = app.state.engine
        with transaction(engine) as conn:
            result = import_costs(
                conn, source_id=source_id, date_from=date_from, date_to=date_to
            )
        code = 200 if result.get("ok") else 422
        return JSONResponse(result, status_code=code)

