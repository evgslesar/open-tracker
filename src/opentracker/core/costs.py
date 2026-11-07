from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation

from sqlalchemy import and_, func, select
from sqlalchemy.engine import Connection

# Traffic cost tracking (Voluum / BeMob style cost models).
#
# Campaign-level model (cmp_campaigns.cost_model + cost_value_minor):
#
#   none      — no automatic cost; use update_campaign_costs() / cost import.
#   cpc       — fixed cost per click (cost_value_minor, minor units).
#   cpa       — fixed cost per sale/lead conversion (minor units).
#   revshare  — share of the conversion payout (cost_value_minor = basis
#               points, 3000 = 30%).
#   auto      — per-click cost passed by the traffic source in the click URL
#               (?cost={cost} macro), in currency units.
#
# All costs land on clicks.cost_minor (and the stats_clicks_daily mirror), so
# every report dimension sees spend without extra joins.

COST_MODELS = ("none", "cpc", "cpa", "revshare", "auto")
AUTO_COST_PARAMS = ("cost", "cpc")
_CPA_STATUSES = frozenset({"sale", "lead"})
_REVSHARE_STATUSES = frozenset({"sale", "lead", "rebill"})
_BASIS_POINTS = 10_000


def _table(connection: Connection, name: str):
    return connection.engine._opentracker_metadata.tables[name]


def normalize_cost_model(raw: str | None) -> str:
    value = (raw or "none").strip().lower()
    return value if value in COST_MODELS else "none"


def parse_money_minor(raw) -> int | None:
    """Parse a decimal amount in currency units into minor units (>= 0)."""
    if raw is None:
        return None
    text = str(raw).strip().replace(",", ".")
    if not text:
        return None
    try:
        amount = Decimal(text)
    except InvalidOperation:
        return None
    if not amount.is_finite() or amount < 0:
        return None
    return int((amount * 100).quantize(Decimal("1"), rounding=ROUND_HALF_EVEN))


def cost_settings_from_input(model: str | None, value) -> dict:
    """Campaign cost columns from user input (admin form / API).

    ``value`` is in currency units for cpc/cpa and in percent for revshare;
    both scale by 100 (minor units / basis points). none and auto carry no
    fixed value.
    """
    cost_model = normalize_cost_model(model)
    value_minor = parse_money_minor(value) or 0
    if cost_model in ("none", "auto"):
        value_minor = 0
    elif cost_model == "revshare":
        value_minor = min(value_minor, _BASIS_POINTS)
    return {"cost_model": cost_model, "cost_value_minor": value_minor}


def click_cost_minor(campaign_m: Mapping, params: Mapping[str, str]) -> int:
    """Cost of a single click under the campaign's cost model."""
    model = normalize_cost_model(campaign_m.get("cost_model"))
    if model == "cpc":
        return max(int(campaign_m.get("cost_value_minor") or 0), 0)
    if model == "auto":
        for name in AUTO_COST_PARAMS:
            value = parse_money_minor(params.get(name))
            if value is not None:
                return value
    return 0


def conversion_cost_minor(campaign_m: Mapping, *, status: str, payout_minor: int) -> int:
    """Traffic cost a conversion adds to its click (CPA / RevShare models)."""
    model = normalize_cost_model(campaign_m.get("cost_model"))
    value = max(int(campaign_m.get("cost_value_minor") or 0), 0)
    if model == "cpa" and status in _CPA_STATUSES:
        return value
    if model == "revshare" and status in _REVSHARE_STATUSES and payout_minor > 0:
        return payout_minor * value // _BASIS_POINTS
    return 0


def campaign_cost_settings(connection: Connection, campaign_id: int) -> dict:
    campaigns = _table(connection, "cmp_campaigns")
    row = connection.execute(
        select(campaigns.c.cost_model, campaigns.c.cost_value_minor)
        .where(campaigns.c.id == campaign_id).limit(1)
    ).first()
    if row is None:
        return {"cost_model": "none", "cost_value_minor": 0}
    return dict(row._mapping)


def add_click_cost(connection: Connection, *, click_id: str, delta_minor: int) -> None:
    """Add (or subtract) cost on one click and its daily aggregate row."""
    if not delta_minor:
        return
    clicks = _table(connection, "clicks")
    row = connection.execute(
        select(clicks.c.date, clicks.c.campaign_id, clicks.c.stream_id)
        .where(clicks.c.id == click_id).limit(1)
    ).first()
    if row is None:
        return
    connection.execute(
        clicks.update().where(clicks.c.id == click_id)
        .values(cost_minor=clicks.c.cost_minor + delta_minor)
    )
    totals = _table(connection, "stats_clicks_daily")
    connection.execute(
        totals.update().where(_daily_row_match(totals, row.date, row.campaign_id, row.stream_id))
        .values(cost_minor=totals.c.cost_minor + delta_minor)
    )


def _daily_row_match(totals, date_, campaign_id, stream_id):
    stream_cond = (
        totals.c.stream_id == stream_id if stream_id is not None
        else totals.c.stream_id.is_(None)
    )
    return and_(totals.c.date == date_, totals.c.campaign_id == campaign_id, stream_cond)


def _as_date(value) -> date | None:
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value).strip()[:10])
    except (TypeError, ValueError):
        return None


def update_campaign_costs(
    connection: Connection,
    *,
    campaign_id: int,
    date_from,
    date_to,
    total_cost_minor: int,
) -> dict:
    """Set the total traffic cost of a campaign for a date range.

    The amount is spread evenly over the range's non-bot clicks (integer
    shares, the remainder goes one minor unit at a time to the earliest
    clicks), replacing whatever click cost was there before, so re-running
    the update or a cost import for the same days is idempotent. CPA /
    RevShare cost already attributed by conversions is preserved on top.
    """
    frm, to = _as_date(date_from), _as_date(date_to)
    if frm is None or to is None:
        return {"ok": False, "error": "invalid_date"}
    if frm > to:
        frm, to = to, frm
    total_cost_minor = int(total_cost_minor)
    if total_cost_minor < 0:
        return {"ok": False, "error": "negative_cost"}

    clicks = _table(connection, "clicks")
    conversions = _table(connection, "conversions")
    in_range = and_(
        clicks.c.campaign_id == campaign_id,
        clicks.c.date >= frm,
        clicks.c.date <= to,
    )
    billable = and_(in_range, clicks.c.is_bot.is_(False))
    n_clicks = connection.execute(
        select(func.count()).select_from(clicks).where(billable)
    ).scalar() or 0
    if not n_clicks:
        return {"ok": False, "error": "no_clicks"}

    share, remainder = divmod(total_cost_minor, n_clicks)
    conversion_cost = (
        select(func.coalesce(func.sum(conversions.c.cost_minor), 0))
        .where(conversions.c.click_id == clicks.c.id)
        .scalar_subquery()
    )
    # Bots carry no traffic cost (reports exclude them, so spend would vanish).
    connection.execute(
        clicks.update().where(and_(in_range, clicks.c.is_bot.is_(True)))
        .values(cost_minor=conversion_cost)
    )
    connection.execute(
        clicks.update().where(billable).values(cost_minor=share + conversion_cost)
    )
    if remainder:
        extra_ids = [
            r[0] for r in connection.execute(
                select(clicks.c.id).where(billable)
                .order_by(clicks.c.occurred_at, clicks.c.id).limit(remainder)
            ).all()
        ]
        for start in range(0, len(extra_ids), 500):
            connection.execute(
                clicks.update().where(clicks.c.id.in_(extra_ids[start:start + 500]))
                .values(cost_minor=clicks.c.cost_minor + 1)
            )
    _resync_daily_costs(connection, campaign_id=campaign_id, date_from=frm, date_to=to)
    return {"ok": True, "clicks": n_clicks, "cost_minor": total_cost_minor}


def _resync_daily_costs(
    connection: Connection, *, campaign_id: int, date_from: date, date_to: date,
) -> None:
    """Rebuild stats_clicks_daily.cost_minor from the clicks it aggregates."""
    clicks = _table(connection, "clicks")
    totals = _table(connection, "stats_clicks_daily")
    rows = connection.execute(
        select(clicks.c.date, clicks.c.stream_id, func.sum(clicks.c.cost_minor))
        .where(
            clicks.c.campaign_id == campaign_id,
            clicks.c.date >= date_from,
            clicks.c.date <= date_to,
        )
        .group_by(clicks.c.date, clicks.c.stream_id)
    ).all()
    for date_, stream_id, cost in rows:
        connection.execute(
            totals.update().where(_daily_row_match(totals, date_, campaign_id, stream_id))
            .values(cost_minor=int(cost or 0))
        )
