from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request
from sqlalchemy import desc, select
from sqlalchemy.engine import Connection
from sqlalchemy.exc import IntegrityError
from starlette.status import (
    HTTP_401_UNAUTHORIZED,
    HTTP_404_NOT_FOUND,
    HTTP_409_CONFLICT,
    HTTP_422_UNPROCESSABLE_CONTENT,
)

from opentracker.core.context import RequestContext
from opentracker.core.naming import unique_slug
from opentracker.core.security import (
    PermissionDenied,
    get_user_by_token,
    require_delete_access,
    require_write_access,
)
from opentracker.db import transaction

# Admin API (REST JSON, Bearer-token auth). Mirrors the Keitaro Admin API
# surface so external automation / scripts can manage campaigns, read clicks &
# conversions, and pull reports without a browser session.
#
# Auth: `Authorization: Bearer <api_token>`. Tokens are per-user and generated
# via `opentracker make-token <email>`. A token resolves to a user context; the
# user's role gates nothing extra in the MVP (single-admin), but the hook is in
# place for future RBAC.


def _table(conn: Connection, name: str):
    return conn.engine._opentracker_metadata.tables[name]


# ---------------------------------------------------------------------------
# Auth dependency
# ---------------------------------------------------------------------------

async def api_user(request: Request) -> RequestContext:
    auth = request.headers.get("authorization", "")
    token = ""
    if auth.lower().startswith("bearer "):
        token = auth[7:].strip()
    if not token:
        raise HTTPException(HTTP_401_UNAUTHORIZED, "missing bearer token")
    engine = request.app.state.engine
    with transaction(engine) as conn:
        user = get_user_by_token(conn, token)
    if user is None:
        raise HTTPException(HTTP_401_UNAUTHORIZED, "invalid token")
    return RequestContext(
        user_id=user["id"],
        user_name=user["name"],
        user_email=user["email"],
        is_admin=user["role"] == "admin",
        role=user.get("role") or "manager",
        avatar_color=user["avatar_color"],
    )


ApiUser = Annotated[RequestContext, Depends(api_user)]


# ---------------------------------------------------------------------------
# Serialization helpers — flatten a row to JSON, money stays in minor units.
# ---------------------------------------------------------------------------

_JSON_COLS = ("tags", "sub_id_params", "countries")


def _row_to_dict(row) -> dict:
    m = dict(row._mapping)
    # JSON columns come back as str from SQLite; decode them for the API.
    import json

    for k in _JSON_COLS:
        if k in m and isinstance(m[k], str) and m[k]:
            try:
                m[k] = json.loads(m[k])
            except ValueError:
                pass
    # Datetime/date -> ISO string for JSON.
    from datetime import date as _date
    from datetime import datetime as _dt

    for k, v in list(m.items()):
        if isinstance(v, _dt):
            m[k] = v.isoformat()
        elif isinstance(v, _date):
            m[k] = v.isoformat()
    return m


def _list_rows(conn: Connection, name: str, *, limit: int, offset: int, where=None) -> list[dict]:
    t = _table(conn, name)
    q = select(t)
    if where is not None:
        q = q.where(where)
    q = q.order_by(desc(t.c.id)).limit(limit).offset(offset)
    return [_row_to_dict(r) for r in conn.execute(q).all()]


def _one(conn: Connection, name: str, row_id: int) -> dict | None:
    t = _table(conn, name)
    row = conn.execute(select(t).where(t.c.id == row_id).limit(1)).first()
    return _row_to_dict(row) if row else None


# ---------------------------------------------------------------------------
# Router
# ---------------------------------------------------------------------------

router = APIRouter(prefix="/api/v1", tags=["admin"])


@router.get("/whoami")
def whoami(user: ApiUser):
    return {
        "id": user.user_id, "name": user.user_name,
        "email": user.user_email, "is_admin": user.is_admin,
    }


# ---- Campaigns ----

@router.get("/campaigns")
def campaigns_list(
    user: ApiUser, request: Request,
    limit: int = Query(50, le=500), offset: int = Query(0, ge=0),
):
    with transaction(request.app.state.engine) as conn:
        return {"items": _list_rows(conn, "cmp_campaigns", limit=limit, offset=offset)}


@router.get("/campaigns/{campaign_id}")
def campaign_get(user: ApiUser, request: Request, campaign_id: int):
    with transaction(request.app.state.engine) as conn:
        row = _one(conn, "cmp_campaigns", campaign_id)
    if row is None:
        raise HTTPException(HTTP_404_NOT_FOUND, "campaign not found")
    return row


@router.post("/campaigns")
def campaign_create(user: ApiUser, request: Request, body: dict):
    try:
        require_write_access(user)
    except PermissionDenied as exc:
        raise HTTPException(403, str(exc)) from exc
    required = ("name",)
    if not all(body.get(k) for k in required):
        raise HTTPException(HTTP_422_UNPROCESSABLE_CONTENT, "name required")
    with transaction(request.app.state.engine) as conn:
        from opentracker.core.click_api import new_click_api_token

        campaigns = _table(conn, "cmp_campaigns")
        slug = unique_slug(conn, body.get("slug") or body["name"])
        result = conn.execute(campaigns.insert().values(
            name=body["name"], slug=slug,
            traffic_source_id=body.get("traffic_source_id"),
            domain_id=body.get("domain_id"),
            default_action=body.get("default_action", "404"),
            uniqueness_mode=body.get("uniqueness_mode", "cookie"),
            cookie_ttl_hours=body.get("cookie_ttl_hours", 24),
            binding_enabled=body.get("binding_enabled", False),
            click_api_token=new_click_api_token(),
            is_active=body.get("is_active", True),
            notes=body.get("notes"),
            trafficback_url=body.get("trafficback_url"),
            created_by=user.user_id,
            **_cost_values(body),
        ))
        cid = result.inserted_primary_key[0]
        return _one(conn, "cmp_campaigns", cid)


def _minor_units(value, field: str) -> int:
    """A non-negative integer amount in minor units, or 422."""
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise HTTPException(
            HTTP_422_UNPROCESSABLE_CONTENT, f"{field} must be a non-negative integer"
        )
    return value


def _cost_values(body: dict) -> dict:
    """cost_model / cost_value_minor columns present in a request body."""
    from opentracker.core.costs import COST_MODELS

    values: dict = {}
    if "cost_model" in body:
        if body["cost_model"] not in COST_MODELS:
            raise HTTPException(
                HTTP_422_UNPROCESSABLE_CONTENT,
                f"cost_model must be one of {', '.join(COST_MODELS)}",
            )
        values["cost_model"] = body["cost_model"]
    if "cost_value_minor" in body:
        values["cost_value_minor"] = _minor_units(body["cost_value_minor"], "cost_value_minor")
    return values


@router.patch("/campaigns/{campaign_id}")
def campaign_update(user: ApiUser, request: Request, campaign_id: int, body: dict):
    try:
        require_write_access(user)
    except PermissionDenied as exc:
        raise HTTPException(403, str(exc)) from exc
    engine = request.app.state.engine
    with transaction(engine) as conn:
        campaigns = _table(conn, "cmp_campaigns")
        if _one(conn, "cmp_campaigns", campaign_id) is None:
            raise HTTPException(HTTP_404_NOT_FOUND, "campaign not found")
        values = {}
        for k in ("name", "traffic_source_id", "domain_id", "default_action",
                  "uniqueness_mode", "cookie_ttl_hours", "binding_enabled", "is_active", "notes",
                  "trafficback_url"):
            if k in body:
                values[k] = body[k]
        if "slug" in body:
            values["slug"] = unique_slug(conn, body["slug"], exclude_id=campaign_id)
        values.update(_cost_values(body))
        if values:
            conn.execute(campaigns.update().where(campaigns.c.id == campaign_id).values(**values))
        return _one(conn, "cmp_campaigns", campaign_id)


@router.post("/campaigns/{campaign_id}/costs")
def campaign_update_costs(user: ApiUser, request: Request, campaign_id: int, body: dict):
    """Set the total traffic cost for a date range (spread over its clicks).

    Body: {"date_from": "YYYY-MM-DD", "date_to": "YYYY-MM-DD", "cost_minor": int}.
    """
    from opentracker.core.costs import update_campaign_costs

    try:
        require_write_access(user)
    except PermissionDenied as exc:
        raise HTTPException(403, str(exc)) from exc
    cost_minor = _minor_units(body.get("cost_minor"), "cost_minor")
    with transaction(request.app.state.engine) as conn:
        if _one(conn, "cmp_campaigns", campaign_id) is None:
            raise HTTPException(HTTP_404_NOT_FOUND, "campaign not found")
        result = update_campaign_costs(
            conn, campaign_id=campaign_id,
            date_from=body.get("date_from"), date_to=body.get("date_to"),
            total_cost_minor=cost_minor,
        )
    if not result["ok"]:
        raise HTTPException(HTTP_422_UNPROCESSABLE_CONTENT, result["error"])
    return result


@router.delete("/campaigns/{campaign_id}")
def campaign_delete(user: ApiUser, request: Request, campaign_id: int):
    try:
        require_delete_access(user)
    except PermissionDenied as exc:
        raise HTTPException(403, str(exc)) from exc
    engine = request.app.state.engine
    try:
        with transaction(engine) as conn:
            if _one(conn, "cmp_campaigns", campaign_id) is None:
                raise HTTPException(HTTP_404_NOT_FOUND, "campaign not found")
            streams = _table(conn, "cmp_streams")
            filters = _table(conn, "cmp_stream_filters")
            for s in conn.execute(
                select(streams.c.id).where(streams.c.campaign_id == campaign_id)
            ).all():
                conn.execute(filters.delete().where(filters.c.stream_id == s._mapping["id"]))
            conn.execute(streams.delete().where(streams.c.campaign_id == campaign_id))
            conn.execute(_table(conn, "cmp_campaigns").delete().where(
                _table(conn, "cmp_campaigns").c.id == campaign_id))
    except IntegrityError as exc:
        raise HTTPException(
            HTTP_409_CONFLICT, "campaign is referenced by existing tracking data"
        ) from exc
    return {"deleted": campaign_id}


# ---- Streams ----

@router.get("/campaigns/{campaign_id}/streams")
def streams_list(user: ApiUser, request: Request, campaign_id: int):
    engine = request.app.state.engine
    with transaction(engine) as conn:
        streams = _table(conn, "cmp_streams")
        rows = conn.execute(
            select(streams).where(streams.c.campaign_id == campaign_id)
            .order_by(streams.c.position)
        ).all()
        return {"items": [_row_to_dict(r) for r in rows]}


@router.post("/campaigns/{campaign_id}/streams")
def stream_create(user: ApiUser, request: Request, campaign_id: int, body: dict):
    try:
        require_write_access(user)
    except PermissionDenied as exc:
        raise HTTPException(403, str(exc)) from exc
    if not body.get("name"):
        raise HTTPException(HTTP_422_UNPROCESSABLE_CONTENT, "name required")
    engine = request.app.state.engine
    with transaction(engine) as conn:
        if _one(conn, "cmp_campaigns", campaign_id) is None:
            raise HTTPException(HTTP_404_NOT_FOUND, "campaign not found")
        streams = _table(conn, "cmp_streams")
        max_pos = conn.execute(
            select(streams.c.position).where(streams.c.campaign_id == campaign_id)
            .order_by(desc(streams.c.position)).limit(1)
        ).scalar() or -1
        result = conn.execute(streams.insert().values(
            campaign_id=campaign_id, name=body["name"], position=max_pos + 1,
            stream_type=body.get("stream_type", "regular"),
            mode=body.get("mode", "without_rotation"),
            output_type=body.get("output_type", "offer"),
            offer_id=body.get("offer_id"), landing_id=body.get("landing_id"),
            redirect_type=body.get("redirect_type", "http302"),
            is_active=body.get("is_active", True),
        ))
        return _one(conn, "cmp_streams", result.inserted_primary_key[0])


@router.get("/campaigns/{campaign_id}/simulate")
def campaign_simulate(
    user: ApiUser, request: Request, campaign_id: int,
    log: bool = Query(True),
):
    """Dry-run click ingest for a campaign — no click/stats writes."""
    from opentracker.core.ingest import SyncIngestor
    from opentracker.core.traffic_log import TrafficLog

    engine = request.app.state.engine
    raw_params = {k: v for k, v in request.query_params.items()}
    for key in ("log", "campaign_id"):
        raw_params.pop(key, None)
    overrides: dict = {}
    country_param = raw_params.pop("country", None)
    if country_param:
        overrides["country"] = country_param.strip().upper()
    with transaction(engine) as conn:
        campaigns = _table(conn, "cmp_campaigns")
        campaign = conn.execute(
            select(campaigns).where(campaigns.c.id == campaign_id).limit(1)
        ).first()
        if campaign is None:
            raise HTTPException(HTTP_404_NOT_FOUND, "campaign not found")
        slug = campaign._mapping["slug"]
        traffic_log = TrafficLog() if log else None
        client_ip = (
            request.headers.get("x-forwarded-for")
            or (request.client.host if request.client else None)
        )
        result = SyncIngestor().handle(
            conn,
            campaign_slug=slug,
            params=raw_params,
            ip=client_ip,
            user_agent=request.headers.get("user-agent"),
            accept_language=request.headers.get("accept-language"),
            referer=request.headers.get("referer"),
            dry_run=True,
            traffic_log=traffic_log,
            persist_traffic_log=True,
            context_overrides=overrides or None,
        )
    return {
        "status": result.status,
        "target_url": result.target_url,
        "campaign_id": result.campaign_id,
        "stream_id": result.stream_id,
        "offer_id": result.offer_id,
        "landing_id": result.landing_id,
        "is_bot": result.is_bot,
        "dry_run": True,
        "log": result.traffic_log or [],
    }


@router.get("/campaigns/{campaign_id}/traffic-logs")
def campaign_traffic_logs(
    user: ApiUser, request: Request, campaign_id: int,
    limit: int = Query(50, le=200),
):
    from opentracker.core.traffic_log import list_traffic_logs

    with transaction(request.app.state.engine) as conn:
        if _one(conn, "cmp_campaigns", campaign_id) is None:
            raise HTTPException(HTTP_404_NOT_FOUND, "campaign not found")
        return {"items": list_traffic_logs(conn, campaign_id, limit=limit)}


# ---- Offers ----

@router.get("/offers")
def offers_list(
    user: ApiUser, request: Request,
    limit: int = Query(50, le=500), offset: int = Query(0, ge=0),
):
    with transaction(request.app.state.engine) as conn:
        return {"items": _list_rows(conn, "cat_offers", limit=limit, offset=offset)}


@router.post("/offers")
def offer_create(user: ApiUser, request: Request, body: dict):
    try:
        require_write_access(user)
    except PermissionDenied as exc:
        raise HTTPException(403, str(exc)) from exc
    if not body.get("name") or not body.get("url"):
        raise HTTPException(HTTP_422_UNPROCESSABLE_CONTENT, "name and url required")
    engine = request.app.state.engine
    with transaction(engine) as conn:
        offers = _table(conn, "cat_offers")
        # Accept payout in major units (e.g. 1.50) from the API; convert to minor.
        payout = body.get("payout_minor", body.get("payout", 0))
        if isinstance(payout, float):
            payout = int(round(payout * 100))
        result = conn.execute(offers.insert().values(
            name=body["name"], url=body["url"],
            affiliate_network_id=body.get("affiliate_network_id"),
            payout_minor=payout,
            currency=body.get("currency", "USD"),
            countries=body.get("countries"),
            is_active=body.get("is_active", True),
            notes=body.get("notes"),
            cap_daily=body.get("cap_daily"),
            cap_timezone=body.get("cap_timezone", "UTC"),
            alternative_offer_id=body.get("alternative_offer_id"),
            allow_upsells=body.get("allow_upsells", False),
        ))
        return _one(conn, "cat_offers", result.inserted_primary_key[0])


# ---- Clicks / Conversions (read-only via API) ----

@router.get("/clicks")
def clicks_list(
    user: ApiUser, request: Request,
    campaign_id: int = Query(None), limit: int = Query(50, le=500), offset: int = Query(0, ge=0),
):
    where = None
    if campaign_id is not None:
        where = _table_q(request, "clicks").c.campaign_id == campaign_id
    with transaction(request.app.state.engine) as conn:
        return {"items": _list_rows(conn, "clicks", limit=limit, offset=offset, where=where)}


def _table_q(request: Request, name: str):
    """Resolve a table object before building a where-clause (engine-bound)."""
    # Materialize metadata via a throwaway connection-free lookup.
    return request.app.state.metadata.tables[name]


@router.get("/conversions")
def conversions_list(
    user: ApiUser, request: Request,
    campaign_id: int = Query(None), limit: int = Query(50, le=500), offset: int = Query(0, ge=0),
):
    where = None
    if campaign_id is not None:
        where = _table_q(request, "conversions").c.campaign_id == campaign_id
    with transaction(request.app.state.engine) as conn:
        return {"items": _list_rows(conn, "conversions", limit=limit, offset=offset, where=where)}


# ---- Click API — server-side visitor data for integrations ----

@router.get("/clicks/{click_id}")
def click_get(user: ApiUser, request: Request, click_id: str):
    """Return full visitor data for a click (geo/device/source + the offer it
    was routed to). External integrations use this to personalize landings.
    """
    import json as _json

    engine = request.app.state.engine
    with transaction(engine) as conn:
        clicks = _table(conn, "clicks")
        row = conn.execute(select(clicks).where(clicks.c.id == click_id).limit(1)).first()
        if row is None:
            raise HTTPException(HTTP_404_NOT_FOUND, "click not found")
        data = _row_to_dict(row)
        # Decode the JSON blobs for convenience.
        for blob in ("geo_json", "device_json"):
            if data.get(blob):
                try:
                    data[blob] = _json.loads(data[blob])
                except (ValueError, TypeError):
                    pass
    return data


# ---- Reports ----

@router.get("/reports/stats")
def report_stats(
    user: ApiUser, request: Request,
    campaign_id: int = Query(None), group_by: str = Query("date"),
    date_from: str = Query(None), date_to: str = Query(None),
    date_mode: str = Query("conversion"),
):
    from opentracker.core.stats import build_chart_payload

    with transaction(request.app.state.engine) as conn:
        return build_chart_payload(
            conn,
            campaign_id=campaign_id,
            date_from=date_from,
            date_to=date_to,
            group_by=group_by,
            date_mode=date_mode,
        )


@router.get("/reports/drilldown")
def report_drilldown(
    user: ApiUser, request: Request,
    campaign_id: int = Query(None),
    date_from: str = Query(None), date_to: str = Query(None),
    date_mode: str = Query("conversion"),
    levels: str = Query("campaign,stream,offer"),
):
    from opentracker.core.stats import build_drilldown_payload

    with transaction(request.app.state.engine) as conn:
        return build_drilldown_payload(
            conn,
            levels=levels,
            campaign_id=campaign_id,
            date_from=date_from,
            date_to=date_to,
            date_mode=date_mode,
        )


@router.get("/reports/summary")
def report_summary(user: ApiUser, request: Request):
    from opentracker.core.stats import dashboard_summary

    with transaction(request.app.state.engine) as conn:
        return dashboard_summary(conn)


def register_api_routes(app: FastAPI) -> None:
    app.include_router(router)
