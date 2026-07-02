from __future__ import annotations

import pytest

from opentracker.core import filters

# ---------------------------------------------------------------------------
# Single-condition operator tests (parametrized)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "op, actual, expected, expected_pass",
    [
        ("eq", "RU", "RU", True),
        ("eq", "RU", "US", False),
        ("eq", None, "RU", False),  # missing data never passes positive op
        ("ne", "RU", "US", True),
        ("ne", "RU", "RU", False),
        ("in", "RU", ["RU", "US"], True),
        ("in", "DE", ["RU", "US"], False),
        ("not_in", "DE", ["RU", "US"], True),
        ("contains", "Mozilla/5.0", "mozilla", True),
        ("contains", "Chrome", "firefox", False),
        ("regex", "Googlebot/2.1", r"bot", True),
        ("regex", "Chrome", r"bot", False),
        ("gt", 10, 5, True),
        ("gt", 5, 10, False),
        ("lt", 5, 10, True),
        ("range", 15, [10, 20], True),
        ("range", 25, [10, 20], False),
        ("range", None, [10, 20], False),
    ],
)
def test_operator(op, actual, expected, expected_pass):
    cond = {"field": "x", "op": op, "value": expected}
    assert filters.evaluate_condition(cond, {"x": actual}) is expected_pass


def test_negate_inverts_result():
    cond = {"field": "country", "op": "eq", "value": "RU", "is_negate": True}
    assert filters.evaluate_condition(cond, {"country": "RU"}) is False
    assert filters.evaluate_condition(cond, {"country": "US"}) is True


# ---------------------------------------------------------------------------
# Version operators (OS / browser version filtering)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "op, actual, expected, expected_pass",
    [
        ("version_min", "13.0", "13", True),
        ("version_min", "12.1", "13", False),
        ("version_min", "13.0.1", "13.0", True),
        ("version_max", "12.4", "13", True),
        ("version_max", "14.0", "13", False),
    ],
)
def test_version_operators(op, actual, expected, expected_pass):
    cond = {"field": "os_version", "op": op, "value": expected}
    assert filters.evaluate_condition(cond, {"os_version": actual}) is expected_pass


# ---------------------------------------------------------------------------
# IP / CIDR matching
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "actual, expected, expected_pass",
    [
        ("192.168.1.5", "192.168.1.0/24", True),
        ("192.168.2.5", "192.168.1.0/24", False),
        ("10.0.0.1", ["10.0.0.0/8", "172.16.0.0/12"], True),
        ("8.8.8.8", ["10.0.0.0/8", "172.16.0.0/12"], False),
        ("203.0.113.42", "203.0.113.42", True),  # single IP
    ],
)
def test_ip_in(actual, expected, expected_pass):
    cond = {"field": "ip", "op": "ip_in", "value": expected}
    assert filters.evaluate_condition(cond, {"ip": actual}) is expected_pass


def test_ip_in_invalid_ip_fails():
    cond = {"field": "ip", "op": "ip_in", "value": "10.0.0.0/8"}
    assert filters.evaluate_condition(cond, {"ip": "not-an-ip"}) is False


# ---------------------------------------------------------------------------
# AND / OR semantics over condition groups
# ---------------------------------------------------------------------------

def test_all_conditions_anded():
    conds = [
        {"field": "country", "op": "eq", "value": "RU"},
        {"field": "device_type", "op": "eq", "value": "mobile"},
    ]
    ctx = {"country": "RU", "device_type": "mobile"}
    assert filters.evaluate(conds, ctx) is True
    ctx2 = {"country": "RU", "device_type": "desktop"}
    assert filters.evaluate(conds, ctx2) is False


def test_empty_conditions_match_everything():
    assert filters.evaluate([], {"country": "RU"}) is True
    assert filters.evaluate([], {}) is True


def test_any_conditions_ored():
    conds = [
        {"field": "country", "op": "eq", "value": "RU"},
        {"field": "country", "op": "eq", "value": "US"},
    ]
    assert filters.evaluate_any(conds, {"country": "US"}) is True
    assert filters.evaluate_any(conds, {"country": "DE"}) is False


# ---------------------------------------------------------------------------
# Realistic stream scenarios
# ---------------------------------------------------------------------------

def test_geo_and_device_filter():
    """Stream targets RU mobile traffic only."""
    conds = [
        {"field": "country", "op": "in", "value": ["RU"]},
        {"field": "device_type", "op": "eq", "value": "mobile"},
    ]
    assert filters.evaluate(conds, {"country": "RU", "device_type": "mobile"}) is True
    assert filters.evaluate(conds, {"country": "RU", "device_type": "desktop"}) is False
    assert filters.evaluate(conds, {"country": "US", "device_type": "mobile"}) is False


def test_proxy_block_filter():
    """Stream excludes anonymized connections."""
    conds = [{"field": "is_anonymous_proxy", "op": "eq", "value": False}]
    assert filters.evaluate(conds, {"is_anonymous_proxy": False}) is True
    assert filters.evaluate(conds, {"is_anonymous_proxy": True}) is False
    # Negate form: block known proxies.
    conds_block = [
        {"field": "is_anonymous_proxy", "op": "eq", "value": True, "is_negate": True}
    ]
    assert filters.evaluate(conds_block, {"is_anonymous_proxy": False}) is True


def test_value_decoded_from_json_string():
    """Conditions loaded from the DB arrive as JSON-encoded strings."""
    cond = {"field": "country", "op": "in", "value": '["RU", "US"]'}
    assert filters.evaluate_condition(cond, {"country": "RU"}) is True
    assert filters.evaluate_condition(cond, {"country": "DE"}) is False


def test_unknown_operator_fails_safe():
    cond = {"field": "country", "op": "bogus", "value": "RU"}
    assert filters.evaluate_condition(cond, {"country": "RU"}) is False


@pytest.mark.parametrize(
    "actual, expected_pass",
    [
        (None, True),
        ("", True),
        ("  ", True),
        ([], True),
        ({}, True),
        ("RU", False),
        (0, False),
    ],
)
def test_is_empty_operator(actual, expected_pass):
    cond = {"field": "source", "op": "is_empty", "value": ""}
    assert filters.evaluate_condition(cond, {"source": actual}) is expected_pass


def test_is_empty_aliases():
    for op in ("empty", "@empty"):
        cond = {"field": "keyword", "op": op, "value": ""}
        assert filters.evaluate_condition(cond, {"keyword": None}) is True
        assert filters.evaluate_condition(cond, {"keyword": "x"}) is False


def test_uniqueness_field_campaign_scope():
    cond = {"field": "uniqueness", "op": "eq", "value": "unique:campaign"}
    assert filters.evaluate_condition(cond, {"uniqueness_campaign": True}) is True
    assert filters.evaluate_condition(cond, {"uniqueness_campaign": False}) is False


def test_uniqueness_field_non_unique_stream():
    cond = {"field": "uniqueness", "op": "eq", "value": "non_unique:stream"}
    assert filters.evaluate_condition(cond, {"uniqueness_stream": False}) is True
    assert filters.evaluate_condition(cond, {"uniqueness_stream": True}) is False


def test_uniqueness_named_field_eq_true():
    cond = {"field": "uniqueness_global", "op": "eq", "value": "true"}
    assert filters.evaluate_condition(cond, {"uniqueness_global": True}) is True
    assert filters.evaluate_condition(cond, {"uniqueness_global": False}) is False


def test_evaluate_stream_filters_or_logic():
    conds = [
        {"field": "source", "op": "eq", "value": "facebook"},
        {"field": "source", "op": "eq", "value": "instagram"},
    ]
    assert filters.evaluate_stream_filters(conds, {"source": "instagram"}, "or") is True
    assert filters.evaluate_stream_filters(conds, {"source": "twitter"}, "or") is False
    assert filters.evaluate_stream_filters(conds, {"source": "instagram"}, "and") is False


def test_first_failed_stream_filter_or():
    conds = [
        {"field": "source", "op": "eq", "value": "facebook"},
        {"field": "source", "op": "eq", "value": "instagram"},
    ]
    assert filters.first_failed_stream_filter(conds, {"source": "instagram"}, "or") is None
    failed = filters.first_failed_stream_filter(conds, {"source": "twitter"}, "or")
    assert failed is conds[0]
