from __future__ import annotations

import logging
from dataclasses import dataclass

import httpx
from sqlalchemy import select
from sqlalchemy.engine import Connection

from opentracker.core.schema import utcnow

logger = logging.getLogger(__name__)

HEALTH_SETTINGS_KEY = "health_failure_webhook_url"
DEFAULT_TIMEOUT = 10


def _table(connection: Connection, name: str):
    return connection.engine._opentracker_metadata.tables[name]


@dataclass(frozen=True)
class HealthCheckResult:
    entity_type: str  # offer / landing / stream
    entity_id: int
    url: str
    ok: bool
    detail: str
    action_taken: str | None = None


def check_url(url: str, *, timeout: float = DEFAULT_TIMEOUT) -> tuple[bool, str]:
    """HEAD-check a URL; fall back to GET when HEAD is not allowed."""
    if not url or not url.startswith("http"):
        return False, "invalid_url"
    try:
        resp = httpx.head(url, timeout=timeout, follow_redirects=True)
        if resp.status_code == 405:
            resp = httpx.get(url, timeout=timeout, follow_redirects=True)
        ok = resp.status_code < 400
        return ok, f"HTTP {resp.status_code}"
    except httpx.HTTPError as exc:
        return False, str(exc)
    except Exception as exc:  # noqa: BLE001 - best-effort network probe, never crash the caller
        return False, str(exc)


def check_local_landing(landing_id: int) -> tuple[bool, str]:
    from opentracker.core.landing_serve import _local_index_path

    index = _local_index_path(landing_id)
    if index is None:
        return False, "index.html missing"
    return True, "local ok"


def get_health_webhook_url(connection: Connection) -> str | None:
    settings = _table(connection, "sys_settings")
    row = connection.execute(
        select(settings.c.value).where(settings.c.key == HEALTH_SETTINGS_KEY).limit(1)
    ).first()
    if row and row[0]:
        return str(row[0]).strip() or None
    return None


def set_health_webhook_url(connection: Connection, url: str | None) -> None:
    settings = _table(connection, "sys_settings")
    if not url:
        connection.execute(settings.delete().where(settings.c.key == HEALTH_SETTINGS_KEY))
        return
    existing = connection.execute(
        select(settings.c.key).where(settings.c.key == HEALTH_SETTINGS_KEY).limit(1)
    ).first()
    if existing:
        connection.execute(
            settings.update().where(settings.c.key == HEALTH_SETTINGS_KEY).values(value=url)
        )
    else:
        connection.execute(
            settings.insert().values(key=HEALTH_SETTINGS_KEY, value=url)
        )


def _notify_health_webhook(
    connection: Connection,
    *,
    entity_type: str,
    entity_id: int,
    url: str,
    detail: str,
) -> None:
    webhook = get_health_webhook_url(connection)
    if not webhook:
        return
    payload = {
        "event": "health_failure",
        "entity_type": entity_type,
        "entity_id": entity_id,
        "url": url,
        "detail": detail,
    }
    try:
        httpx.post(webhook, json=payload, timeout=10)
    except Exception as exc:  # noqa: BLE001 - best-effort notification, never crash the caller
        logger.warning("health webhook failed: %s", exc)


def _apply_stream_action(
    connection: Connection,
    stream_id: int,
    action: str,
    *,
    entity_type: str,
    url: str,
    detail: str,
) -> str | None:
    if action == "disable":
        streams = _table(connection, "cmp_streams")
        connection.execute(
            streams.update().where(streams.c.id == stream_id).values(is_active=False)
        )
        return "disabled"
    if action == "webhook":
        _notify_health_webhook(
            connection,
            entity_type=entity_type,
            entity_id=stream_id,
            url=url,
            detail=detail,
        )
        return "webhook"
    return None


def check_offer_health(
    connection: Connection,
    offer_id: int,
    *,
    url_cache: dict[str, tuple[bool, str]] | None = None,
) -> HealthCheckResult:
    offers = _table(connection, "cat_offers")
    row = connection.execute(
        select(offers).where(offers.c.id == offer_id).limit(1)
    ).first()
    if row is None:
        return HealthCheckResult("offer", offer_id, "", False, "not_found")
    url = row._mapping["url"]
    ok, detail = _probe(url, None, url_cache)
    checked_at = utcnow()
    connection.execute(
        offers.update().where(offers.c.id == offer_id).values(
            health_ok=ok,
            health_checked_at=checked_at,
        )
    )
    return HealthCheckResult("offer", offer_id, url, ok, detail)


def check_landing_health(
    connection: Connection,
    landing_id: int,
    *,
    url_cache: dict[str, tuple[bool, str]] | None = None,
) -> HealthCheckResult:
    landings = _table(connection, "cat_landings")
    row = connection.execute(
        select(landings).where(landings.c.id == landing_id).limit(1)
    ).first()
    if row is None:
        return HealthCheckResult("landing", landing_id, "", False, "not_found")
    url, local_landing_id = _landing_probe(row._mapping)
    ok, detail = _probe(url, local_landing_id, url_cache)
    checked_at = utcnow()
    connection.execute(
        landings.update().where(landings.c.id == landing_id).values(
            health_ok=ok,
            health_checked_at=checked_at,
        )
    )
    return HealthCheckResult("landing", landing_id, url, ok, detail)


def check_stream_health(
    connection: Connection,
    stream_id: int,
    *,
    url_cache: dict[str, tuple[bool, str]] | None = None,
) -> HealthCheckResult:
    """Probe every destination a stream can send traffic to.

    The stream is unhealthy only when none of its destinations works (a
    rotation with one dead offer still converts; per-offer health is tracked
    by check_offer_health). Streams without any URL (404 / blank / text
    actions) are reported ok and never trigger the health action.
    """
    streams = _table(connection, "cmp_streams")
    row = connection.execute(
        select(streams).where(streams.c.id == stream_id).limit(1)
    ).first()
    if row is None:
        return HealthCheckResult("stream", stream_id, "", False, "not_found")
    m = row._mapping
    url, ok, detail = _resolve_stream_target_health(connection, m, url_cache=url_cache)
    checked_at = utcnow()
    connection.execute(
        streams.update().where(streams.c.id == stream_id).values(
            health_ok=ok,
            health_checked_at=checked_at,
        )
    )
    action_taken = None
    if not ok:
        action = m.get("health_action") or "none"
        action_taken = _apply_stream_action(
            connection,
            stream_id,
            action,
            entity_type="stream",
            url=url,
            detail=detail,
        )
    return HealthCheckResult("stream", stream_id, url, ok, detail, action_taken)


def _landing_probe(landing_m) -> tuple[str, int | None]:
    """Return (url, local_landing_id) for a landing row."""
    landing_type = landing_m.get("landing_type") or (
        "local" if landing_m.get("is_local") else "redirect"
    )
    if landing_type == "local":
        return f"local://landing/{landing_m['id']}", landing_m["id"]
    return landing_m["url"], None


def _stream_destinations(connection: Connection, stream_m) -> list[tuple[str, int | None]]:
    """All (url, local_landing_id) pairs a stream may route to, deduplicated."""
    offer_ids: list[int] = []
    landing_ids: list[int] = []
    if stream_m.get("offer_id"):
        offer_ids.append(stream_m["offer_id"])
    if stream_m.get("landing_id"):
        landing_ids.append(stream_m["landing_id"])

    targets = _table(connection, "cmp_stream_targets")
    for t in connection.execute(
        select(targets.c.target_type, targets.c.offer_id, targets.c.landing_id)
        .where(targets.c.stream_id == stream_m["id"])
    ).all():
        if t.target_type == "landing" and t.landing_id:
            landing_ids.append(t.landing_id)
        elif t.offer_id:
            offer_ids.append(t.offer_id)

    if (stream_m.get("output_type") == "group") and stream_m.get("group_id"):
        items = _table(connection, "cat_group_items")
        for it in connection.execute(
            select(items.c.item_type, items.c.offer_id, items.c.landing_id)
            .where(items.c.group_id == stream_m["group_id"])
        ).all():
            if it.item_type == "landing" and it.landing_id:
                landing_ids.append(it.landing_id)
            elif it.offer_id:
                offer_ids.append(it.offer_id)

    destinations: list[tuple[str, int | None]] = []
    if offer_ids:
        offers = _table(connection, "cat_offers")
        for (url,) in connection.execute(
            select(offers.c.url).where(offers.c.id.in_(set(offer_ids)))
        ).all():
            destinations.append((url, None))
    if landing_ids:
        landings = _table(connection, "cat_landings")
        for lrow in connection.execute(
            select(landings).where(landings.c.id.in_(set(landing_ids)))
        ).all():
            destinations.append(_landing_probe(lrow._mapping))
    if stream_m.get("action_url"):
        destinations.append((stream_m["action_url"], None))

    seen: set[str] = set()
    unique: list[tuple[str, int | None]] = []
    for url, local_id in destinations:
        if url and url not in seen:
            seen.add(url)
            unique.append((url, local_id))
    return unique


def _probe(
    url: str,
    local_landing_id: int | None,
    url_cache: dict[str, tuple[bool, str]] | None,
) -> tuple[bool, str]:
    if local_landing_id is not None:
        return check_local_landing(local_landing_id)
    if url_cache is not None and url in url_cache:
        return url_cache[url]
    result = check_url(url)
    if url_cache is not None:
        url_cache[url] = result
    return result


def _resolve_stream_target_health(
    connection: Connection,
    stream_m: dict,
    *,
    url_cache: dict[str, tuple[bool, str]] | None = None,
) -> tuple[str, bool, str]:
    destinations = _stream_destinations(connection, stream_m)
    if not destinations:
        return "", True, "no_checkable_url"
    results = [
        (url, *_probe(url, local_id, url_cache)) for url, local_id in destinations
    ]
    failed = [r for r in results if not r[1]]
    if len(results) == 1:
        return results[0]
    if not failed:
        return results[0][0], True, f"{len(results)}/{len(results)} ok"
    ok_n = len(results) - len(failed)
    url, _ok, detail = failed[0]
    return url, ok_n > 0, f"{ok_n}/{len(results)} ok; {url}: {detail}"


def check_all_health(connection: Connection) -> list[HealthCheckResult]:
    """Run health checks on all active offers, landings, and streams.

    URL probes are cached for the run, so a stream pointing at an offer that
    was just checked does not hit the network again.
    """
    results: list[HealthCheckResult] = []
    url_cache: dict[str, tuple[bool, str]] = {}
    offers = _table(connection, "cat_offers")
    for row in connection.execute(
        select(offers.c.id).where(offers.c.is_active.is_(True))
    ).all():
        results.append(check_offer_health(connection, row[0], url_cache=url_cache))
    landings = _table(connection, "cat_landings")
    for row in connection.execute(
        select(landings.c.id).where(landings.c.is_active.is_(True))
    ).all():
        results.append(check_landing_health(connection, row[0], url_cache=url_cache))
    streams = _table(connection, "cmp_streams")
    for row in connection.execute(
        select(streams.c.id).where(streams.c.is_active.is_(True))
    ).all():
        results.append(check_stream_health(connection, row[0], url_cache=url_cache))
    return results


def health_summary(results: list[HealthCheckResult]) -> dict:
    ok_n = sum(1 for r in results if r.ok)
    fail_n = len(results) - ok_n
    return {
        "total": len(results),
        "ok": ok_n,
        "failed": fail_n,
        "results": [
            {
                "entity_type": r.entity_type,
                "entity_id": r.entity_id,
                "url": r.url,
                "ok": r.ok,
                "detail": r.detail,
                "action_taken": r.action_taken,
            }
            for r in results
        ],
    }
