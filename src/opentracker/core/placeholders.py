from __future__ import annotations

import json
import random
import re
from datetime import datetime
from urllib.parse import quote

from opentracker.core.schema import utcnow

# Placeholder engine for offer URLs, landings, outgoing postbacks.
#
# Syntax:
#   {name}           — URL-encoded value
#   {_name}          — raw value (no encoding)
#   {random:lo,hi}   — random integer in [lo, hi]
#   {date:strftime}  — current datetime formatted (e.g. Y-m-d)

_MACRO_RE = re.compile(r"\{(_?)([a-zA-Z0-9_]+)(?::([^}]*))?\}")


def build_values(click_id: str, context: dict) -> dict[str, str]:
    """Flat map of placeholder name → string value."""
    values: dict[str, str] = {
        "subid": click_id,
        "click_id": click_id,
        "external_id": _str(context.get("external_id")),
        "status": _str(context.get("status")),
        "transaction_id": _str(context.get("transaction_id")),
        "revenue": _str(context.get("revenue")),
        "payout_minor": _str(context.get("payout_minor")),
        "currency": _str(context.get("currency")),
        "campaign_id": _str(context.get("campaign_id")),
        "campaign_name": _str(context.get("campaign_name")),
        "source": _str(context.get("source")),
        "keyword": _str(context.get("keyword")),
        "creative": _str(context.get("creative")),
        "stream_id": _str(context.get("stream_id")),
        "offer_id": _str(context.get("offer_id")),
        "landing_id": _str(context.get("landing_id")),
        "offer": _str(context.get("offer")),
        "country": _str(context.get("country")),
        "region": _str(context.get("region")),
        "city": _str(context.get("city")),
        "browser": _str(context.get("browser")),
        "os": _str(context.get("os")),
        "device_type": _str(context.get("device_type")),
    }
    for i in range(1, 31):
        values[f"sub_id_{i}"] = _str(context.get(f"sub_id_{i}"))
    return values


def _str(value) -> str:
    if value is None:
        return ""
    return str(value)


_CLICK_ROW_FIELDS = (
    "campaign_id", "stream_id", "offer_id", "landing_id",
    "source", "keyword", "creative", "sub_id_1", "sub_id_2", "sub_id_3",
)
_CLICK_BLOB_FIELDS = (
    ("geo_json", ("country", "region", "city")),
    ("device_json", ("browser", "os", "device_type")),
)


def _json_dict(raw) -> dict:
    if not raw:
        return {}
    if isinstance(raw, dict):
        return raw
    try:
        data = json.loads(raw)
    except (ValueError, TypeError):
        return {}
    return data if isinstance(data, dict) else {}


def context_from_click_row(click_m) -> dict:
    """Rebuild the placeholder context from a persisted `clicks` row.

    Shared by LP API, landing serving and outgoing postbacks so every place
    that re-renders macros after the click sees the same values.
    """
    ctx: dict = {field: click_m.get(field) for field in _CLICK_ROW_FIELDS}
    ctx["external_id"] = click_m.get("external_id") or ""
    ctx.update(_json_dict(click_m.get("sub_ids_json")))
    for blob_key, fields in _CLICK_BLOB_FIELDS:
        data = _json_dict(click_m.get(blob_key))
        for field in fields:
            if field in data:
                ctx[field] = data[field]
    return ctx


def substitute(
    text: str,
    click_id: str,
    context: dict,
    *,
    now: datetime | None = None,
) -> str:
    """Replace placeholders in *text* using click_id and context."""
    if not text or "{" not in text:
        return text
    ts = now or utcnow()
    values = build_values(click_id, context)

    def _replace(match: re.Match[str]) -> str:
        raw = match.group(1) == "_"
        name = match.group(2)
        arg = match.group(3)

        if name == "random":
            val = _random_value(arg)
        elif name == "date":
            val = _date_value(ts, arg)
        else:
            if name not in values:
                return match.group(0)
            val = values[name]

        if val is None:
            return match.group(0)
        return val if raw else quote(val, safe="")

    return _MACRO_RE.sub(_replace, text)


def _random_value(arg: str | None) -> str | None:
    if not arg:
        return None
    parts = arg.split(",", 1)
    if len(parts) != 2:
        return None
    try:
        lo, hi = int(parts[0].strip()), int(parts[1].strip())
    except ValueError:
        return None
    if lo > hi:
        lo, hi = hi, lo
    return str(random.randint(lo, hi))


def _date_value(ts: datetime, fmt: str | None) -> str | None:
    if not fmt:
        return None
    try:
        return ts.strftime(_php_date_format(fmt))
    except ValueError:
        return None


# Keitaro-style date tokens (PHP) → strftime.
_PHP_DATE_CHARS = {
    "Y": "%Y",
    "m": "%m",
    "d": "%d",
    "H": "%H",
    "i": "%M",
    "s": "%S",
}


def _php_date_format(fmt: str) -> str:
    out: list[str] = []
    for ch in fmt:
        out.append(_PHP_DATE_CHARS.get(ch, ch))
    return "".join(out)


# Documented macro names for user-manual / admin help.
KNOWN_MACROS = [
    "subid", "click_id", "external_id", "campaign_id", "campaign_name",
    "source", "keyword", "creative",
    *[f"sub_id_{i}" for i in range(1, 31)],
    "country", "region", "city", "browser", "os", "device_type",
    "stream_id", "offer_id", "landing_id", "offer",
    "status", "transaction_id", "revenue", "payout_minor", "currency",
    "random:min,max", "date:Y-m-d",
]
