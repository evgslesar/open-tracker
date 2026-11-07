from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import (
    JSON,
    Boolean,
    Column,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    MetaData,
    String,
    Table,
    Text,
    UniqueConstraint,
)
from sqlalchemy.engine import Engine

# ---------------------------------------------------------------------------
# Money is stored as INTEGER minor units (kopecks/cents) — same convention as
# open-erp. Payouts/costs/revenue are kept exact and only divided by 100 at the
# presentation layer (reports, charts, Jinja `money` filter).
# ---------------------------------------------------------------------------


def utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


# ---------------------------------------------------------------------------
# System tables
# ---------------------------------------------------------------------------

def system_tables(metadata: MetaData) -> None:
    Table(
        "sys_users",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("email", String(255), nullable=False, unique=True),
        Column("name", String(255), nullable=False),
        Column("password_hash", String(255), nullable=True),
        Column("avatar_color", String(7), nullable=False, default="#F59E0B"),
        Column("is_active", Boolean, default=True, nullable=False),
        Column("role", String(20), nullable=False, default="manager"),  # admin / manager / viewer
        # API token for the Admin API (/api/v1/*).
        Column("api_token", String(64), nullable=True, unique=True, index=True),
        Column("created_at", DateTime, default=utcnow, nullable=False),
        Column("updated_at", DateTime, default=utcnow, onupdate=utcnow, nullable=False),
    )

    Table(
        "sys_audit_log",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("occurred_at", DateTime, default=utcnow, nullable=False),
        Column("user_id", Integer, nullable=True),
        Column("object_type", String(120), nullable=False),
        Column("object_id", Integer, nullable=True),
        Column("operation", String(80), nullable=False),  # create/update/delete/postback
        Column("before_json", Text, nullable=True),
        Column("after_json", Text, nullable=True),
        Index("ix_audit_object_time", "object_type", "occurred_at"),
        Index("ix_audit_user_time", "user_id", "occurred_at"),
    )

    Table(
        "sys_operation_log",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("occurred_at", DateTime, default=utcnow, nullable=False),
        Column("user_id", Integer, nullable=True),
        Column("operation", String(80), nullable=False),
        Column("object_type", String(120), nullable=True),
        Column("object_id", Integer, nullable=True),
        Column("details", Text, nullable=True),
    )

    # Generic key-value settings store (tracker-level config).
    Table(
        "sys_settings",
        metadata,
        Column("key", String(100), primary_key=True),
        Column("value", Text, nullable=True),
        Column("updated_at", DateTime, default=utcnow, onupdate=utcnow, nullable=False),
    )

    # User-defined report metrics (formula over #clicks, #conversions, …).
    Table(
        "sys_custom_metrics",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("slug", String(80), nullable=False, unique=True),
        Column("label", String(255), nullable=False),
        Column("formula", Text, nullable=False),
        # percent / number / currency
        Column("format", String(20), nullable=False, default="number"),
        Column("is_builtin", Boolean, default=False, nullable=False),
        Column("created_at", DateTime, default=utcnow, nullable=False),
    )

    # Named conversion types (sale/lead/reject/rebill + custom).
    Table(
        "sys_conversion_types",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("slug", String(40), nullable=False, unique=True),
        Column("label", String(255), nullable=False),
        Column("is_builtin", Boolean, default=False, nullable=False),
        Column("created_at", DateTime, default=utcnow, nullable=False),
    )


# ---------------------------------------------------------------------------
# Catalog tables (cat_*)
# ---------------------------------------------------------------------------

def catalog_tables(metadata: MetaData) -> None:
    # --- Traffic sources (inbound ad networks that send clicks + spend) ---
    Table(
        "cat_traffic_sources",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("name", String(255), nullable=False),
        Column("slug", String(100), nullable=False, unique=True),
        # Parameter-name templates for parsing inbound campaign URL params.
        Column("source_param", String(50), default="source"),
        Column("keyword_param", String(50), default="keyword"),
        Column("creative_param", String(50), default="creative"),
        Column("sub_id_params", JSON, nullable=True),  # ["sub_id_1", ...]
        # Cost auto-import config (API endpoint + field mapping), JSON.
        Column("cost_sync_json", Text, nullable=True),
        # API token used by cost auto-import (kept separate from cost_sync_json
        # so the token never ends up echoed in templates/logs).
        Column("api_key", String(255), nullable=True),
        # Outgoing S2S postback to the traffic source on conversion.
        Column("outgoing_postback_url", Text, nullable=True),
        Column("outgoing_status_filter", Text, nullable=True),  # JSON ["sale","lead"]
        Column("external_id_param", String(50), nullable=False, default="external_id"),
        Column("notes", Text, nullable=True),
        Column("created_at", DateTime, default=utcnow, nullable=False),
        Column("updated_at", DateTime, default=utcnow, onupdate=utcnow, nullable=False),
    )

    # --- Affiliate networks (outbound offers that receive click_id + fire postback) ---
    Table(
        "cat_affiliate_networks",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("name", String(255), nullable=False),
        Column("slug", String(100), nullable=False, unique=True),
        # Template: how {subid}/{click_id} is injected into the offer URL.
        Column("offer_url_param", String(50), default="sub_id_1"),
        # Template of the postback URL the network should call back to the tracker.
        Column("postback_template", Text, nullable=True),
        Column("api_key", String(255), nullable=True),
        Column("notes", Text, nullable=True),
        Column("created_at", DateTime, default=utcnow, nullable=False),
        Column("updated_at", DateTime, default=utcnow, onupdate=utcnow, nullable=False),
    )

    # --- Domains (tracking / mirror domains) ---
    Table(
        "cat_domains",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("domain", String(255), nullable=False, unique=True),
        # "tracking" (serves /click) / "mirror" (mirrors a remote site) / "landing"
        Column("kind", String(20), nullable=False, default="tracking"),
        Column("ssl_enabled", Boolean, default=False, nullable=False),
        Column("is_default", Boolean, default=False, nullable=False),
        Column("created_at", DateTime, default=utcnow, nullable=False),
    )

    # --- Offers (final destination on an affiliate network) ---
    Table(
        "cat_offers",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("name", String(255), nullable=False),
        Column(
            "affiliate_network_id", ForeignKey("cat_affiliate_networks.id"),
            nullable=True, index=True,
        ),
        Column("url", Text, nullable=False),
        # Macros in url like {subid} are substituted at redirect time.
        Column("payout_minor", Integer, nullable=False, default=0),  # expected payout, minor units
        Column("currency", String(3), nullable=False, default="USD"),
        Column("countries", JSON, nullable=True),  # ["RU", "US"] informational
        Column("is_active", Boolean, default=True, nullable=False),
        Column("health_ok", Boolean, nullable=True),
        Column("health_checked_at", DateTime, nullable=True),
        # Conversion cap (daily limit with optional fallback offer).
        Column("cap_daily", Integer, nullable=True),
        Column("cap_timezone", String(64), nullable=True, default="UTC"),
        Column("alternative_offer_id", ForeignKey("cat_offers.id"), nullable=True),
        Column("allow_upsells", Boolean, default=False, nullable=False),
        Column("notes", Text, nullable=True),
        Column("created_at", DateTime, default=utcnow, nullable=False),
        Column("updated_at", DateTime, default=utcnow, onupdate=utcnow, nullable=False),
    )

    # --- Landing pages (pre-sale pages hosted by the media buyer) ---
    Table(
        "cat_landings",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("name", String(255), nullable=False),
        Column("url", Text, nullable=False),
        # Optional offer that the landing ultimately forwards to.
        Column("offer_id", ForeignKey("cat_offers.id"), nullable=True, index=True),
        # redirect = 302 to url; preload = proxy remote HTML; local = hosted ZIP.
        Column("landing_type", String(20), nullable=False, default="redirect"),
        Column("is_local", Boolean, default=False, nullable=False),
        Column("health_ok", Boolean, nullable=True),
        Column("health_checked_at", DateTime, nullable=True),
        Column("is_active", Boolean, default=True, nullable=False),
        Column("notes", Text, nullable=True),
        Column("created_at", DateTime, default=utcnow, nullable=False),
        Column("updated_at", DateTime, default=utcnow, onupdate=utcnow, nullable=False),
    )

    # --- Landing/Offer groups (bundle landings + offers used by a stream) ---
    Table(
        "cat_groups",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("name", String(255), nullable=False),
        # rotation mode within the group: "weight" / "ab" / "sequence"
        Column("mode", String(20), nullable=False, default="weight"),
        Column("created_at", DateTime, default=utcnow, nullable=False),
        Column("updated_at", DateTime, default=utcnow, onupdate=utcnow, nullable=False),
    )

    Table(
        "cat_group_items",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("group_id", ForeignKey("cat_groups.id"), nullable=False, index=True),
        # item_type: "landing" / "offer"; landing_id XOR offer_id set accordingly.
        Column("item_type", String(20), nullable=False),
        Column("landing_id", ForeignKey("cat_landings.id"), nullable=True),
        Column("offer_id", ForeignKey("cat_offers.id"), nullable=True),
        Column("weight", Integer, nullable=False, default=50),  # 0..100
        Column("position", Integer, nullable=False, default=0),
        Index("ix_group_items_group", "group_id"),
    )


# ---------------------------------------------------------------------------
# Campaign tables (cmp_*)
# ---------------------------------------------------------------------------

def campaign_tables(metadata: MetaData) -> None:
    Table(
        "cmp_campaigns",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("name", String(255), nullable=False),
        Column("slug", String(100), nullable=False, unique=True),
        Column(
            "traffic_source_id", ForeignKey("cat_traffic_sources.id"),
            nullable=True, index=True,
        ),
        Column("domain_id", ForeignKey("cat_domains.id"), nullable=True),
        # Action type when no stream matches: "404" / "blank" / "text" / "redirect"
        Column("default_action", String(20), nullable=False, default="404"),
        Column("default_action_url", Text, nullable=True),
        Column("trafficback_url", Text, nullable=True),
        # Cookies & uniqueness config.
        Column("cookie_ttl_hours", Integer, nullable=False, default=24),
        # uniqueness mode: "cookie" / "ip" / "ip_ua" / "fingerprint"
        Column("uniqueness_mode", String(20), nullable=False, default="cookie"),
        # User binding: returning visitors keep the same stream/LP/offer in A/B splits.
        Column("binding_enabled", Boolean, default=False, nullable=False),
        # Click API v3 token (KClient / server-side ingest).
        Column("click_api_token", String(64), nullable=True, unique=True, index=True),
        # Traffic cost model: none / cpc / cpa / revshare / auto (core/costs.py).
        # cost_value_minor is minor units for cpc/cpa and basis points for
        # revshare (3000 = 30% of the payout).
        Column("cost_model", String(20), nullable=False, default="none"),
        Column("cost_value_minor", Integer, nullable=False, default=0),
        Column("is_active", Boolean, default=True, nullable=False),
        Column("notes", Text, nullable=True),
        Column("tags", JSON, nullable=True),
        Column("created_by", Integer, nullable=True),
        Column("created_at", DateTime, default=utcnow, nullable=False),
        Column("updated_at", DateTime, default=utcnow, onupdate=utcnow, nullable=False),
    )

    Table(
        "cmp_streams",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("campaign_id", ForeignKey("cmp_campaigns.id"), nullable=False, index=True),
        Column("name", String(255), nullable=False),
        Column("position", Integer, nullable=False, default=0),
        # Stream type: forced (priority intercept) / regular / default (catch-all)
        Column("stream_type", String(20), nullable=False, default="regular"),
        # Stream mode: "without_rotation" (first match wins) / "weight" / "ab"
        Column("mode", String(20), nullable=False, default="without_rotation"),
        # Filter combination: and (all match) / or (any match).
        Column("filter_logic", String(10), nullable=False, default="and"),
        # Stream output: "redirect" / "landing" / "offer" / "group" / "action" / "integration"
        Column("output_type", String(20), nullable=False, default="offer"),
        # Optional single target depending on output_type:
        Column("offer_id", ForeignKey("cat_offers.id"), nullable=True),
        Column("landing_id", ForeignKey("cat_landings.id"), nullable=True),
        Column("group_id", ForeignKey("cat_groups.id"), nullable=True),
        Column("integration_id", ForeignKey("cmp_integrations.id"), nullable=True),
        # Action target for output_type=action
        Column("action", String(20), nullable=True),  # 404 / blank / text / redirect
        Column("action_url", Text, nullable=True),
        Column("action_text", Text, nullable=True),
        # Redirect method for the final hop.
        Column("redirect_type", String(20), nullable=False, default="http302"),
        # Caps (limits) — when reached, the stream is skipped in rotation.
        Column("cap_clicks", Integer, nullable=True),
        Column("cap_visitors", Integer, nullable=True),
        Column("cap_period", String(10), nullable=False, default="total"),  # total/hour/day
        # Schedule window (JSON: {"dow": [0..6], "hours": [0..23]}); empty = always.
        Column("schedule_json", Text, nullable=True),
        Column("health_ok", Boolean, nullable=True),
        Column("health_checked_at", DateTime, nullable=True),
        # Action when health check fails: none / disable / webhook
        Column("health_action", String(20), nullable=False, default="none"),
        Column("is_active", Boolean, default=True, nullable=False),
        Column("created_at", DateTime, default=utcnow, nullable=False),
        Column("updated_at", DateTime, default=utcnow, onupdate=utcnow, nullable=False),
        Index("ix_streams_campaign_position", "campaign_id", "position"),
    )

    # Reusable filter conditions attached to a stream. Each row is one condition;
    # conditions within a stream are AND-ed (matches Keitaro stream semantics).
    # condition_json: {"field": "country", "op": "in", "value": ["RU","US"]}
    Table(
        "cmp_stream_filters",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("stream_id", ForeignKey("cmp_streams.id"), nullable=False, index=True),
        Column("position", Integer, nullable=False, default=0),
        # country/region/isp/asn/os/browser/device_type/proxy/ua/ip/keyword/...
        Column("field", String(40), nullable=False),
        Column("op", String(20), nullable=False),  # eq/ne/in/not_in/regex/range/gt/lt
        Column("value", Text, nullable=True),  # JSON-encoded operand
        Column("is_negate", Boolean, default=False, nullable=False),
    )

    # Per-stream rotation weights for multiple offers/landings (when output uses a set).
    Table(
        "cmp_stream_targets",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("stream_id", ForeignKey("cmp_streams.id"), nullable=False, index=True),
        Column("target_type", String(20), nullable=False),  # offer / landing
        Column("offer_id", ForeignKey("cat_offers.id"), nullable=True),
        Column("landing_id", ForeignKey("cat_landings.id"), nullable=True),
        Column("weight", Integer, nullable=False, default=50),
        Column("position", Integer, nullable=False, default=0),
    )

    # Configurable integrations (webhook / CAPI / GTM) attachable to a stream.
    Table(
        "cmp_integrations",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("name", String(255), nullable=False),
        Column("kind", String(40), nullable=False),  # webhook / facebook_capi / gtm
        Column("config_json", Text, nullable=False),
        # NULL = fires for every campaign's conversions; set = scoped to one
        # campaign, so separate ad accounts don't receive each other's events.
        Column("campaign_id", ForeignKey("cmp_campaigns.id"), nullable=True, index=True),
        Column("is_active", Boolean, default=True, nullable=False),
        Column("created_at", DateTime, default=utcnow, nullable=False),
        Column("updated_at", DateTime, default=utcnow, onupdate=utcnow, nullable=False),
    )


# ---------------------------------------------------------------------------
# Event tables: clicks, visitors, conversions
# ---------------------------------------------------------------------------

def event_tables(metadata: MetaData) -> None:
    # --- Raw clicks. id IS the click_id / subid (URL-safe token). ---
    Table(
        "clicks",
        metadata,
        Column("id", String(32), primary_key=True),  # click_id / subid
        Column("campaign_id", ForeignKey("cmp_campaigns.id"), nullable=False, index=True),
        Column("stream_id", ForeignKey("cmp_streams.id"), nullable=True),
        Column("offer_id", ForeignKey("cat_offers.id"), nullable=True),
        Column("landing_id", ForeignKey("cat_landings.id"), nullable=True),
        Column("visitor_id", ForeignKey("visitors.id"), nullable=True, index=True),
        Column("occurred_at", DateTime, default=utcnow, nullable=False),
        Column("date", Date, nullable=False, index=True),  # date(occurred_at) for fast grouping
        # Source attribution
        Column("source", String(255), nullable=True),
        Column("keyword", String(255), nullable=True),
        Column("creative", String(255), nullable=True),
        Column("sub_id_1", String(255), nullable=True, index=True),
        Column("sub_id_2", String(255), nullable=True, index=True),
        Column("sub_id_3", String(255), nullable=True, index=True),
        Column("sub_ids_json", Text, nullable=True),  # sub_id_4..30 as JSON
        Column("external_id", String(255), nullable=True, index=True),
        # Detection results
        Column("ip", String(45), nullable=True, index=True),
        Column("geo_json", Text, nullable=True),  # {country,region,city,isp,asn,...}
        Column("device_json", Text, nullable=True),  # {device_type,os,browser,...}
        Column("user_agent", Text, nullable=True),
        Column("referer", Text, nullable=True),
        Column("language", String(20), nullable=True),
        Column("is_bot", Boolean, default=False, nullable=False),
        Column("bot_reason", String(120), nullable=True),
        Column("is_unique", Boolean, default=True, nullable=False),
        # Cost per click in minor units (imported from traffic source).
        Column("cost_minor", Integer, nullable=False, default=0),
        Index("ix_clicks_campaign_date", "campaign_id", "date"),
        Index("ix_clicks_stream", "stream_id"),
    )

    # --- Visitors (uniqueness aggregate). ---
    Table(
        "visitors",
        metadata,
        Column("id", String(32), primary_key=True),
        Column("first_seen_at", DateTime, default=utcnow, nullable=False),
        Column("last_seen_at", DateTime, default=utcnow, nullable=False),
        Column("ip", String(45), nullable=True, index=True),
        Column("ua_hash", String(64), nullable=True, index=True),
        Column("cookie_hash", String(64), nullable=True, index=True),
        Column("country", String(2), nullable=True),
        Column("click_count", Integer, nullable=False, default=0),
        UniqueConstraint("ip", "ua_hash", name="uq_visitors_ip_ua"),
    )

    # Per-campaign visitor binding for stable A/B splits (stream / offer / landing).
    Table(
        "cmp_visitor_bindings",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("visitor_id", ForeignKey("visitors.id"), nullable=False, index=True),
        Column("campaign_id", ForeignKey("cmp_campaigns.id"), nullable=False, index=True),
        Column("bound_stream_id", ForeignKey("cmp_streams.id"), nullable=False),
        Column("bound_offer_id", ForeignKey("cat_offers.id"), nullable=True),
        Column("bound_landing_id", ForeignKey("cat_landings.id"), nullable=True),
        Column("bound_at", DateTime, default=utcnow, nullable=False),
        UniqueConstraint("visitor_id", "campaign_id", name="uq_visitor_campaign_binding"),
    )

    # --- Conversions (S2S postback). transaction_id dedups. ---
    Table(
        "conversions",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("click_id", ForeignKey("clicks.id"), nullable=False, index=True),
        Column("transaction_id", String(255), nullable=False),
        Column("campaign_id", ForeignKey("cmp_campaigns.id"), nullable=False, index=True),
        Column("offer_id", ForeignKey("cat_offers.id"), nullable=True),
        Column("occurred_at", DateTime, default=utcnow, nullable=False),
        Column("date", Date, nullable=False, index=True),
        # status: sale / lead / reject / rebill
        Column("status", String(20), nullable=False, default="sale"),
        # Revenue/payout in minor units (positive; reject may carry 0 or negative adjustment).
        Column("payout_minor", Integer, nullable=False, default=0),
        # CPA / RevShare traffic cost this conversion added to its click
        # (kept so a status change can reverse it exactly).
        Column("cost_minor", Integer, nullable=False, default=0),
        Column("currency", String(3), nullable=False, default="USD"),
        Column("sub_id_1", String(255), nullable=True),
        Column("source", String(255), nullable=True),
        Column("raw_json", Text, nullable=True),
        Column("created_at", DateTime, default=utcnow, nullable=False),
        # Idempotency: one conversion per (click_id, transaction_id).
        UniqueConstraint("click_id", "transaction_id", name="uq_conv_click_tid"),
        Index("ix_conv_campaign_date", "campaign_id", "date"),
    )

    # --- Traffic log — step-by-step stream resolution for debugging. ---
    Table(
        "traffic_logs",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("campaign_id", ForeignKey("cmp_campaigns.id"), nullable=False, index=True),
        Column("stream_id", ForeignKey("cmp_streams.id"), nullable=True),
        Column("click_id", String(32), nullable=True),
        Column("is_dry_run", Boolean, default=False, nullable=False),
        Column("params_json", Text, nullable=True),
        Column("steps_json", Text, nullable=False),
        Column("ip", String(45), nullable=True),
        Column("user_agent", Text, nullable=True),
        Column("created_at", DateTime, default=utcnow, nullable=False),
        Index("ix_traffic_logs_campaign", "campaign_id", "created_at"),
    )

    # --- Outgoing postback log (S2S back to traffic source). ---
    Table(
        "outgoing_postbacks",
        metadata,
        Column("id", Integer, primary_key=True),
        Column(
            "traffic_source_id", ForeignKey("cat_traffic_sources.id"),
            nullable=True, index=True,
        ),
        Column("conversion_id", ForeignKey("conversions.id"), nullable=True, index=True),
        Column("click_id", String(32), nullable=True),
        Column("campaign_id", ForeignKey("cmp_campaigns.id"), nullable=True),
        Column("status", String(20), nullable=True),
        Column("request_url", Text, nullable=False),
        Column("response_code", Integer, nullable=True),
        Column("error", Text, nullable=True),
        Column("created_at", DateTime, default=utcnow, nullable=False),
        Index("ix_outgoing_postbacks_source", "traffic_source_id", "created_at"),
    )

    # --- CAPI / server-side ad network event log ---
    Table(
        "capi_events",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("integration_id", ForeignKey("cmp_integrations.id"), nullable=True, index=True),
        Column("conversion_id", ForeignKey("conversions.id"), nullable=True, index=True),
        Column("click_id", String(32), nullable=True),
        Column("kind", String(40), nullable=False),
        Column("request_url", Text, nullable=True),
        Column("request_body", Text, nullable=True),
        Column("response_code", Integer, nullable=True),
        Column("error", Text, nullable=True),
        Column("created_at", DateTime, default=utcnow, nullable=False),
        Index("ix_capi_events_integration", "integration_id", "created_at"),
    )


# ---------------------------------------------------------------------------
# Aggregation tables (totals) — incremented at click/postback time,
# same idea as open-erp reg_*_totals: keep a pre-computed aggregate so that
# reports over long periods do not scan the raw tables.
# ---------------------------------------------------------------------------

def totals_tables(metadata: MetaData) -> None:
    # Clicks bucketed by (campaign, date).
    Table(
        "stats_clicks_daily",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("date", Date, nullable=False),
        Column("campaign_id", ForeignKey("cmp_campaigns.id"), nullable=False),
        Column("stream_id", ForeignKey("cmp_streams.id"), nullable=True),
        Column("clicks", Integer, nullable=False, default=0),
        Column("unique_clicks", Integer, nullable=False, default=0),
        Column("bots", Integer, nullable=False, default=0),
        Column("cost_minor", Integer, nullable=False, default=0),
        UniqueConstraint("date", "campaign_id", "stream_id", name="uq_clicks_daily"),
        Index("ix_clicks_daily_date", "date"),
    )

    # Conversions bucketed by (campaign, date, status).
    Table(
        "stats_conversions_daily",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("date", Date, nullable=False),
        Column("campaign_id", ForeignKey("cmp_campaigns.id"), nullable=False),
        Column("status", String(20), nullable=False, default="sale"),
        Column("conversions", Integer, nullable=False, default=0),
        Column("revenue_minor", Integer, nullable=False, default=0),
        UniqueConstraint("date", "campaign_id", "status", name="uq_conv_daily"),
        Index("ix_conv_daily_date", "date"),
    )

    # Optional stored 1x1 transparent pixel for image-tracking fallback.
    Table(
        "sys_assets",
        metadata,
        Column("name", String(100), primary_key=True),
        Column("content_type", String(100), nullable=False),
        Column("data", LargeBinary, nullable=False),
    )


def build_metadata() -> MetaData:
    metadata = MetaData()
    system_tables(metadata)
    catalog_tables(metadata)
    campaign_tables(metadata)
    event_tables(metadata)
    totals_tables(metadata)
    return metadata


def create_all(engine: Engine) -> MetaData:
    metadata = build_metadata()
    metadata.create_all(engine)
    sync_schema_columns(engine, metadata)
    migrate_stream_types(engine)
    migrate_click_api_tokens(engine)
    migrate_landing_types(engine)
    seed_builtin_metrics(engine)
    engine._opentracker_metadata = metadata
    return metadata


def migrate_stream_types(engine: Engine) -> None:
    """Backfill stream_type for existing databases (last stream → default)."""
    from sqlalchemy import inspect, text

    inspector = inspect(engine)
    if not inspector.has_table("cmp_streams"):
        return
    existing = {col["name"] for col in inspector.get_columns("cmp_streams")}
    with engine.begin() as conn:
        if "stream_type" not in existing:
            conn.execute(text(
                "ALTER TABLE cmp_streams ADD COLUMN stream_type VARCHAR(20) "
                "NOT NULL DEFAULT 'regular'"
            ))
        campaigns_with_default = {
            row[0]
            for row in conn.execute(text(
                "SELECT DISTINCT campaign_id FROM cmp_streams WHERE stream_type = 'default'"
            )).fetchall()
        }
        for (campaign_id,) in conn.execute(text(
            "SELECT DISTINCT campaign_id FROM cmp_streams"
        )).fetchall():
            if campaign_id in campaigns_with_default:
                continue
            last = conn.execute(text(
                "SELECT id FROM cmp_streams WHERE campaign_id = :cid "
                "ORDER BY position DESC LIMIT 1"
            ), {"cid": campaign_id}).fetchone()
            if last:
                conn.execute(text(
                    "UPDATE cmp_streams SET stream_type = 'default' WHERE id = :id"
                ), {"id": last[0]})


def migrate_click_api_tokens(engine: Engine) -> None:
    """Backfill click_api_token for campaigns that do not have one yet."""
    import secrets

    from sqlalchemy import inspect, text

    inspector = inspect(engine)
    if not inspector.has_table("cmp_campaigns"):
        return
    existing = {col["name"] for col in inspector.get_columns("cmp_campaigns")}
    if "click_api_token" not in existing:
        return
    with engine.begin() as conn:
        rows = conn.execute(text(
            "SELECT id FROM cmp_campaigns WHERE click_api_token IS NULL OR click_api_token = ''"
        )).fetchall()
        for (campaign_id,) in rows:
            token = secrets.token_urlsafe(32)
            conn.execute(text(
                "UPDATE cmp_campaigns SET click_api_token = :token WHERE id = :id"
            ), {"token": token, "id": campaign_id})


def migrate_landing_types(engine: Engine) -> None:
    """Backfill landing_type from legacy is_local flag."""
    from sqlalchemy import inspect, text

    inspector = inspect(engine)
    if not inspector.has_table("cat_landings"):
        return
    existing = {col["name"] for col in inspector.get_columns("cat_landings")}
    if "landing_type" not in existing:
        return
    with engine.begin() as conn:
        conn.execute(text(
            "UPDATE cat_landings SET landing_type = 'local' "
            "WHERE is_local = 1 AND (landing_type IS NULL OR landing_type = 'redirect')"
        ))


def seed_builtin_metrics(engine: Engine) -> None:
    """Insert default conversion types and uCR metric if missing."""
    from sqlalchemy import inspect, select

    inspector = inspect(engine)
    if not inspector.has_table("sys_conversion_types"):
        return
    metadata = build_metadata()
    conv_types = metadata.tables["sys_conversion_types"]
    metrics = metadata.tables.get("sys_custom_metrics")
    builtins_types = [
        ("sale", "Sale"),
        ("lead", "Lead"),
        ("reject", "Reject"),
        ("rebill", "Rebill"),
    ]
    with engine.begin() as conn:
        for slug, label in builtins_types:
            exists = conn.execute(
                select(conv_types.c.slug).where(conv_types.c.slug == slug).limit(1)
            ).first()
            if not exists:
                conn.execute(conv_types.insert().values(
                    slug=slug, label=label, is_builtin=True,
                ))
        if metrics is not None:
            ucr = conn.execute(
                select(metrics.c.slug).where(metrics.c.slug == "ucr").limit(1)
            ).first()
            if not ucr:
                conn.execute(metrics.insert().values(
                    slug="ucr",
                    label="uCR",
                    formula="#conversions / #unique_clicks * 100",
                    format="percent",
                    is_builtin=True,
                ))


def sync_schema_columns(engine: Engine, metadata: MetaData) -> None:
    """Add columns that exist in metadata but are missing from the live database.

    SQLAlchemy ``create_all()`` only creates new tables; it does not alter existing
    ones. This lightweight sync keeps older SQLite files working after schema
  changes without requiring Alembic.
    """
    from sqlalchemy import inspect, text

    inspector = inspect(engine)
    with engine.begin() as conn:
        for table_name, table in metadata.tables.items():
            if not inspector.has_table(table_name):
                continue
            existing = {col["name"] for col in inspector.get_columns(table_name)}
            for col in table.columns:
                if col.name in existing:
                    continue
                type_sql = col.type.compile(dialect=engine.dialect)
                nullable = " NULL" if col.nullable else " NOT NULL"
                default_sql = ""
                if col.default is not None:
                    arg = getattr(col.default, "arg", None)
                    # bool before int: bool is an int subclass. TRUE/FALSE
                    # literals work on both SQLite (3.23+) and PostgreSQL.
                    if isinstance(arg, bool):
                        default_sql = f" DEFAULT {'TRUE' if arg else 'FALSE'}"
                    elif isinstance(arg, str):
                        default_sql = f" DEFAULT '{arg}'"
                    elif isinstance(arg, (int, float)):
                        default_sql = f" DEFAULT {arg}"
                ddl = (
                    f"ALTER TABLE {table_name} ADD COLUMN {col.name} "
                    f"{type_sql}{nullable}{default_sql}"
                )
                conn.execute(text(ddl))
