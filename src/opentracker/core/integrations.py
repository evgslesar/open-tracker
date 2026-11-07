from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.engine import Connection

# Integrations layer.
#
# Two concerns:
#   1. Presets — catalogued affiliate-network and traffic-source templates
#      (offer-URL macro + postback template, cost-sync config) that a user picks
#      from when creating a network/source. This is the "select network -> macro
#      auto-applied" UX Keitaro ships.
#   2. Cost auto-import — pull daily spend from a traffic source's API and write
#      it onto clicks/campaigns so ROI is live.

_TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "integrations" / "templates"


def _table(connection: Connection, name: str):
    return connection.engine._opentracker_metadata.tables[name]


# ---------------------------------------------------------------------------
# Preset loading
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class NetworkPreset:
    slug: str
    name: str
    offer_url_param: str
    offer_macro: str
    postback_template: str
    param_aliases: dict[str, list[str]]


@dataclass(frozen=True)
class TrafficSourcePreset:
    slug: str
    name: str
    source_param: str
    keyword_param: str
    creative_param: str
    sub_id_params: list[str]
    cost_sync: dict[str, Any]
    click_id_param: str | None = None


def _load_json(filename: str) -> dict:
    path = _TEMPLATES_DIR / filename
    return json.loads(path.read_text(encoding="utf-8"))


def list_network_presets() -> list[NetworkPreset]:
    data = _load_json("affiliate_networks.json")
    return [
        NetworkPreset(
            slug=n["slug"],
            name=n["name"],
            offer_url_param=n.get("offer_url_param", "sub_id_1"),
            offer_macro=n.get("offer_macro", "{subid}"),
            postback_template=n.get("postback_template", ""),
            param_aliases=n.get("param_aliases", {}),
        )
        for n in data.get("networks", [])
    ]


def list_traffic_source_presets() -> list[TrafficSourcePreset]:
    data = _load_json("traffic_sources.json")
    return [
        TrafficSourcePreset(
            slug=s["slug"],
            name=s["name"],
            source_param=s.get("source_param", "source"),
            keyword_param=s.get("keyword_param", "keyword"),
            creative_param=s.get("creative_param", "creative"),
            sub_id_params=s.get("sub_id_params", []),
            cost_sync=s.get("cost_sync", {"kind": "manual"}),
            click_id_param=s.get("click_id_param"),
        )
        for s in data.get("sources", [])
    ]


def get_network_preset(slug: str) -> NetworkPreset | None:
    for p in list_network_presets():
        if p.slug == slug:
            return p
    return None


def get_traffic_source_preset(slug: str) -> TrafficSourcePreset | None:
    for p in list_traffic_source_presets():
        if p.slug == slug:
            return p
    return None


# ---------------------------------------------------------------------------
# Applying a preset: create a network/source row from a preset
# ---------------------------------------------------------------------------

def create_network_from_preset(
    connection: Connection,
    *,
    preset_slug: str,
    name: str | None = None,
    postback_base_url: str = "",
) -> int | None:
    """Insert a cat_affiliate_networks row populated from a preset.

    `postback_base_url` (e.g. https://tracker.example.com) is prefixed to the
    postback template so the user can copy-paste the full URL into the network.
    Returns the new network id, or None if the preset is unknown.
    """
    preset = get_network_preset(preset_slug)
    if preset is None:
        return None
    from opentracker.core.naming import unique_slug

    networks = _table(connection, "cat_affiliate_networks")
    postback = preset.postback_template
    if postback and postback_base_url and not postback.startswith("http"):
        postback = postback_base_url.rstrip("/") + postback
    result = networks.insert().values(
        name=name or preset.name,
        slug=unique_slug(connection, name or preset.name, table="cat_affiliate_networks"),
        offer_url_param=preset.offer_url_param,
        postback_template=postback or None,
    )
    return connection.execute(result).inserted_primary_key[0]


def create_source_from_preset(
    connection: Connection,
    *,
    preset_slug: str,
    name: str | None = None,
    api_key: str | None = None,
) -> int | None:
    """Insert a cat_traffic_sources row from a preset. Returns id or None."""
    preset = get_traffic_source_preset(preset_slug)
    if preset is None:
        return None
    from opentracker.core.naming import unique_slug

    sources = _table(connection, "cat_traffic_sources")
    cost_sync = dict(preset.cost_sync)
    result = sources.insert().values(
        name=name or preset.name,
        slug=unique_slug(connection, name or preset.name, table="cat_traffic_sources"),
        source_param=preset.source_param,
        keyword_param=preset.keyword_param,
        creative_param=preset.creative_param,
        sub_id_params=preset.sub_id_params,
        cost_sync_json=json.dumps(cost_sync) if cost_sync.get("kind") != "manual" else None,
    )
    nid = connection.execute(result).inserted_primary_key[0]
    if api_key:
        connection.execute(
            sources.update().where(sources.c.id == nid).values(api_key=api_key)
        )
    return nid


# ---------------------------------------------------------------------------
# Building copy-paste URLs for the user
# ---------------------------------------------------------------------------

def build_offer_url(template_url: str, network_preset: NetworkPreset | None) -> str:
    """Append the network's click-id param+macro to an offer URL template.

    e.g. https://merchant.com/?aff=myid  ->  ...&sub_id_1={subid}
    The redirect layer substitutes {subid} at click time.
    """
    if network_preset is None:
        return template_url
    param = network_preset.offer_url_param
    macro = network_preset.offer_macro
    sep = "&" if "?" in template_url else "?"
    # Don't double-append if the param is already present.
    if param in template_url:
        return template_url
    return f"{template_url}{sep}{param}={macro}"


def build_postback_url(network_preset: NetworkPreset | None, base_url: str) -> str:
    """Full postback URL the user pastes into the affiliate network."""
    if network_preset is None or not network_preset.postback_template:
        return base_url.rstrip("/") + "/postback"
    tpl = network_preset.postback_template
    if tpl.startswith("http"):
        return tpl
    return base_url.rstrip("/") + tpl


# ---------------------------------------------------------------------------
# Cost auto-import
# ---------------------------------------------------------------------------

def import_costs(
    connection: Connection,
    *,
    source_id: int,
    date_from: str,
    date_to: str,
) -> dict:
    """Pull daily spend from a traffic source's API and apply to campaign totals.

    This is a best-effort MVP: real APIs need per-vendor request shapes, OAuth,
    pagination, timezone handling. We fetch via the configured endpoint and map
    the documented fields. Failures are reported, never raised, so a scheduled
    cost-import job keeps running.
    """
    import httpx

    sources = _table(connection, "cat_traffic_sources")
    src = connection.execute(
        select(sources).where(sources.c.id == source_id).limit(1)
    ).first()
    if src is None:
        return {"ok": False, "error": "source_not_found"}
    m = src._mapping
    cost_sync = _parse_cost_sync(m.get("cost_sync_json"))
    if cost_sync.get("kind") != "api":
        return {"ok": False, "error": "no_api_config", "kind": cost_sync.get("kind")}
    api_key = m.get("api_key") or ""
    endpoint = cost_sync.get("api_endpoint", "")
    if not endpoint or not api_key:
        return {"ok": False, "error": "missing_endpoint_or_key"}

    params = {"date_from": date_from, "date_to": date_to}
    headers: dict[str, str] = {}
    if cost_sync.get("auth") == "header":
        headers[cost_sync.get("token_param", "Authorization")] = api_key
    else:
        params[cost_sync.get("token_param", "token")] = api_key

    try:
        resp = httpx.get(endpoint, params=params, headers=headers, timeout=20)
        data = resp.json()
    except (httpx.HTTPError, ValueError) as exc:
        return {"ok": False, "error": "fetch_failed", "detail": str(exc)}

    rows = _extract_cost_rows(data, cost_sync)
    # Sum per (campaign, day) first: sources often split a day by zone/creative,
    # and update_campaign_costs() sets (not adds) the day's total.
    own_campaigns = _source_campaign_ids(connection, source_id)
    daily: dict[tuple[int, str], int] = {}
    for row in rows:
        campaign_id = _to_int(row.get("campaign_id"))
        cost_minor = _to_minor(row.get("cost_sync_cost"))
        date_ = row.get("date")
        if campaign_id in own_campaigns and date_ and cost_minor:
            key = (campaign_id, str(date_)[:10])
            daily[key] = daily.get(key, 0) + cost_minor
    applied = 0
    for (campaign_id, date_), cost_minor in daily.items():
        if _apply_cost(connection, campaign_id=campaign_id, date_=date_, cost_minor=cost_minor):
            applied += 1
    return {"ok": True, "rows_fetched": len(rows), "applied": applied}


def _parse_cost_sync(raw: str | None) -> dict:
    if not raw:
        return {"kind": "manual"}
    try:
        return json.loads(raw)
    except (ValueError, TypeError):
        return {"kind": "manual"}


def _extract_cost_rows(data: Any, cost_sync: dict) -> list[dict]:
    """Best-effort extraction of per-campaign daily cost rows from an API body.

    Networks return wildly different shapes; we look for a list of objects and
    map the configured field names. campaign_id is optional (cost may be
    source-wide, in which case `applied` stays 0 and the user gets the count).
    """
    container = data
    if isinstance(data, dict):
        for key in ("data", "results", "items", "rows"):
            if isinstance(data.get(key), list):
                container = data[key]
                break
    if not isinstance(container, list):
        return []
    cost_field = cost_sync.get("cost_field", "cost")
    clicks_field = cost_sync.get("clicks_field", "clicks")
    date_field = cost_sync.get("date_field", "date")
    rows = []
    for item in container:
        if not isinstance(item, dict):
            continue
        rows.append({
            "campaign_id": item.get("campaign_id") or item.get("cid"),
            "cost_sync_cost": item.get(cost_field),
            "clicks": item.get(clicks_field),
            "date": item.get(date_field),
        })
    return rows


def _to_minor(value: Any) -> int:
    if value is None:
        return 0
    try:
        return int(round(float(value) * 100))
    except (TypeError, ValueError):
        return 0


def _to_int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _source_campaign_ids(connection: Connection, source_id: int) -> set[int]:
    """Campaigns attached to the source — imported rows may only touch these."""
    campaigns = _table(connection, "cmp_campaigns")
    return {
        r[0] for r in connection.execute(
            select(campaigns.c.id).where(campaigns.c.traffic_source_id == source_id)
        ).all()
    }


def _apply_cost(connection: Connection, *, campaign_id: int, date_, cost_minor: int) -> bool:
    """Set a campaign's spend for one day, spread over that day's clicks.

    Delegates to costs.update_campaign_costs(), which overwrites (so a
    re-import of the same day does not double the spend) and writes to
    clicks.cost_minor, where every report reads cost from.
    """
    from opentracker.core.costs import update_campaign_costs

    result = update_campaign_costs(
        connection,
        campaign_id=campaign_id,
        date_from=date_,
        date_to=date_,
        total_cost_minor=cost_minor,
    )
    return bool(result.get("ok"))
