from __future__ import annotations

import ipaddress
import json
import re
from typing import Any

# The filter engine — the heart of the tracker.
#
# A stream carries a list of conditions (one row per condition in
# cmp_stream_filters). By default conditions are AND-ed; set filter_logic=or
# on the stream to match when ANY condition passes. Each condition is:
#
#   {"field": "country", "op": "in", "value": ["RU", "US"], "is_negate": False}
#
# Fields are resolved from a flat click context dict (see build_click_context()
# in clicks.py): country, region, city, isp, asn, os, os_version, browser,
# browser_version, device_type, brand, language, is_anonymous_proxy, ua, ip,
# keyword, source, creative, sub_id_1..sub_id_3, hour, dow (day-of-week).

# Each operator is a predicate: op(actual_value, expected_value) -> bool.
# `expected_value` is the JSON-decoded `value` column from cmp_stream_filters.


def _scalar_text(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def _values_equal(actual: Any, expected: Any) -> bool:
    """Equality tolerant to JSON decoding of the filter value.

    The stored value "123" decodes to the int 123 while the click context holds
    the string "123" (sub_id, keyword, ...): compare scalars by text form so the
    two still match. Strings keep their case-sensitive comparison.
    """
    if actual == expected:
        return True
    if actual is None or expected is None:
        return False
    if isinstance(actual, (dict, list, tuple)) or isinstance(expected, (dict, list, tuple)):
        return False
    return _scalar_text(actual) == _scalar_text(expected)


def _op_eq(actual: Any, expected: Any) -> bool:
    return _values_equal(actual, expected)


def _op_ne(actual: Any, expected: Any) -> bool:
    return not _values_equal(actual, expected)


def _op_in(actual: Any, expected: Any) -> bool:
    if not isinstance(expected, list):
        expected = [expected]
    return any(_values_equal(actual, item) for item in expected)


def _op_not_in(actual: Any, expected: Any) -> bool:
    return not _op_in(actual, expected)


def _op_contains(actual: Any, expected: Any) -> bool:
    if actual is None:
        return False
    return str(expected).lower() in str(actual).lower()


def _op_regex(actual: Any, expected: Any) -> bool:
    if actual is None:
        return False
    try:
        return re.search(str(expected), str(actual)) is not None
    except re.error:
        return False


def _op_gt(actual: Any, expected: Any) -> bool:
    try:
        return float(actual) > float(expected)
    except (TypeError, ValueError):
        return False


def _op_lt(actual: Any, expected: Any) -> bool:
    try:
        return float(actual) < float(expected)
    except (TypeError, ValueError):
        return False


def _op_range(actual: Any, expected: Any) -> bool:
    """Expected: [lo, hi] inclusive. Works for numbers and version strings."""
    if not isinstance(expected, (list, tuple)) or len(expected) != 2:
        return False
    lo, hi = expected
    try:
        v = float(actual)
        return float(lo) <= v <= float(hi)
    except (TypeError, ValueError):
        if actual is None:
            return False
        return str(lo) <= str(actual) <= str(hi)


def _op_version_min(actual: Any, expected: Any) -> bool:
    """actual version >= expected, compared as dotted-numeric tuples."""
    return _version_cmp(actual, expected) >= 0


def _op_version_max(actual: Any, expected: Any) -> bool:
    return _version_cmp(actual, expected) <= 0


def _version_tuple(value: Any) -> tuple[int, ...]:
    if value is None:
        return ()
    parts = re.findall(r"\d+", str(value))
    return tuple(int(p) for p in parts) if parts else ()


def _version_cmp(a: Any, b: Any) -> int:
    ta, tb = _version_tuple(a), _version_tuple(b)
    # Pad to equal length so (13,) > (13,0) is False — they are equal.
    length = max(len(ta), len(tb))
    ta_padded = ta + (0,) * (length - len(ta))
    tb_padded = tb + (0,) * (length - len(tb))
    if ta_padded < tb_padded:
        return -1
    if ta_padded > tb_padded:
        return 1
    return 0


def _op_ip_in(actual: Any, expected: Any) -> bool:
    """actual IP is within expected (single IP, CIDR, or list of either)."""
    if actual is None:
        return False
    networks = _normalize_networks(expected)
    try:
        addr = ipaddress.ip_address(str(actual))
    except ValueError:
        return False
    return any(addr in net for net in networks)


def _op_is_empty(actual: Any, expected: Any) -> bool:
    """True when the field value is missing or blank (Keitaro @empty)."""
    del expected
    if actual is None:
        return True
    if isinstance(actual, str):
        return actual.strip() == ""
    if isinstance(actual, (list, dict, tuple, set)):
        return len(actual) == 0
    return False


_UNIQUENESS_SCOPES = frozenset({"campaign", "stream", "global"})


def _want_is_unique(token: Any) -> bool:
    t = str(token).strip().lower()
    if t in ("non_unique", "non-unique", "repeat", "false", "0", "no"):
        return False
    return True


def _parse_uniqueness_value(expected: Any) -> tuple[str, bool]:
    """Parse expected into (scope, want_unique)."""
    if isinstance(expected, dict):
        scope = str(expected.get("scope", "campaign")).lower()
        want_raw = expected.get("want", expected.get("state", "unique"))
        return scope, _want_is_unique(want_raw)
    s = str(expected).strip().lower()
    if ":" in s:
        left, right = s.split(":", 1)
        left, right = left.strip(), right.strip()
        if right in _UNIQUENESS_SCOPES:
            return right, _want_is_unique(left)
        if left in _UNIQUENESS_SCOPES:
            return left, _want_is_unique(right)
        return right, _want_is_unique(left)
    if s in _UNIQUENESS_SCOPES:
        return s, True
    return "campaign", _want_is_unique(s)


def _evaluate_uniqueness(
    field: str, op_name: str, expected: Any, context: dict
) -> bool:
    if field.startswith("uniqueness_"):
        scope = field[len("uniqueness_") :]
        actual = context.get(f"uniqueness_{scope}")
        if actual is None:
            return False
        want_unique = _want_is_unique(expected)
        if op_name == "ne":
            return actual != want_unique
        return actual == want_unique

    scope, want_unique = _parse_uniqueness_value(expected)
    actual = context.get(f"uniqueness_{scope}")
    if actual is None:
        return False
    if op_name == "ne":
        return actual != want_unique
    return actual == want_unique


def _normalize_networks(expected: Any) -> list[ipaddress._BaseNetwork]:
    items = expected if isinstance(expected, list) else [expected]
    nets: list[ipaddress._BaseNetwork] = []
    for item in items:
        s = str(item).strip()
        if not s:
            continue
        try:
            nets.append(ipaddress.ip_network(s, strict=False))
        except ValueError:
            continue
    return nets


OPERATORS = {
    "eq": _op_eq,
    "ne": _op_ne,
    "in": _op_in,
    "not_in": _op_not_in,
    "contains": _op_contains,
    "regex": _op_regex,
    "gt": _op_gt,
    "lt": _op_lt,
    "range": _op_range,
    "version_min": _op_version_min,
    "version_max": _op_version_max,
    "ip_in": _op_ip_in,
    "is_empty": _op_is_empty,
    "empty": _op_is_empty,
    "@empty": _op_is_empty,
}


def evaluate_condition(condition: dict, context: dict) -> bool:
    """Evaluate a single condition against a flat click context.

    A condition with a field not present in context (or None) fails for
    positive operators, unless the operator is itself a "not" form. Missing
    data should never let a visitor slip into a restricted stream.
    """
    field = condition.get("field")
    op_name = condition.get("op", "eq")
    expected = condition.get("value")
    is_negate = condition.get("is_negate", False)

    op_fn = OPERATORS.get(op_name)
    if op_fn is None:
        return False

    actual = context.get(field)
    # If the expected value is JSON-encoded (came straight from the DB column),
    # decode it once. We tolerate both raw Python values and JSON strings.
    if isinstance(expected, str):
        expected = _maybe_load_json(expected)

    if field == "uniqueness" or (
        isinstance(field, str) and field.startswith("uniqueness_")
    ):
        result = _evaluate_uniqueness(field, op_name, expected, context)
        return (not result) if is_negate else result

    result = op_fn(actual, expected)
    return (not result) if is_negate else result


def _maybe_load_json(value: str) -> Any:
    """Decode a JSON scalar/list/string; fall back to the raw string."""
    stripped = value.strip()
    if not stripped:
        return value
    if stripped[0] in "[{\"0123456789-tnf":
        try:
            return json.loads(stripped)
        except (ValueError, TypeError):
            pass
    return value


def evaluate(conditions: list[dict], context: dict) -> bool:
    """Evaluate ALL conditions (AND semantics). Empty list matches everything."""
    return all(evaluate_condition(c, context) for c in conditions)


def first_failed_condition(conditions: list[dict], context: dict) -> dict | None:
    """Return the first condition that fails, or None if all pass."""
    for condition in conditions:
        if not evaluate_condition(condition, context):
            return condition
    return None


def format_failed_condition(condition: dict) -> str:
    """Human-readable label for a failed filter (for traffic log)."""
    field = condition.get("field", "?")
    op = condition.get("op", "eq")
    if condition.get("is_negate"):
        return f'filter "{field}" (not {op})'
    return f'filter "{field}" ({op})'


def evaluate_any(conditions: list[dict], context: dict) -> bool:
    """OR semantics — any condition passing makes the group match."""
    return any(evaluate_condition(c, context) for c in conditions)


def evaluate_stream_filters(
    conditions: list[dict], context: dict, logic: str = "and"
) -> bool:
    """Evaluate stream filters with AND (default) or OR logic."""
    if not conditions:
        return True
    if (logic or "and").lower() == "or":
        return evaluate_any(conditions, context)
    return evaluate(conditions, context)


def first_failed_stream_filter(
    conditions: list[dict], context: dict, logic: str = "and"
) -> dict | None:
    """Return a failed condition for traffic log, or None when filters pass."""
    if not conditions:
        return None
    if (logic or "and").lower() == "or":
        if evaluate_any(conditions, context):
            return None
        return conditions[0]
    return first_failed_condition(conditions, context)
