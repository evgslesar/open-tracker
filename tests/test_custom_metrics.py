from __future__ import annotations

import pytest


@pytest.fixture(scope="module")
def app():
    from opentracker.web.app import create_app
    return create_app()


@pytest.fixture()
def conn(app):
    return app.state.engine


def _run(engine, fn):
    from opentracker.db import transaction
    with transaction(engine) as c:
        return fn(c)


def test_evaluate_ucr_formula():
    from opentracker.core.custom_metrics import evaluate_formula, format_metric_value

    val = evaluate_formula(
        "#conversions / #unique_clicks * 100",
        {"conversions": 10, "unique_clicks": 200, "clicks": 300, "revenue": 0, "cost": 0},
    )
    assert val == pytest.approx(5.0)
    assert format_metric_value(val, "percent") == "5.00%"


def test_builtin_ucr_in_stats(app, conn):
    from opentracker.core.stats import build_chart_payload

    payload = _run(conn, lambda c: build_chart_payload(c))
    slugs = [k.get("slug") for k in payload["kpis"] if "slug" in k]
    labels = [k["label"] for k in payload["kpis"]]
    assert "uCR" in labels or "ucr" in slugs


def test_create_custom_metric(app, conn):
    from opentracker.core.custom_metrics import create_custom_metric, list_custom_metrics

    mid = _run(conn, lambda c: create_custom_metric(
        c, slug="rpc", label="RPC", formula="#revenue / #clicks", format="currency",
    ))
    assert mid
    metrics = _run(conn, list_custom_metrics)
    assert any(m["slug"] == "rpc" for m in metrics)
