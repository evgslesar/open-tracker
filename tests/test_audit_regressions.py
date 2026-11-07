from __future__ import annotations

import io
import itertools
import json
import zipfile
from datetime import UTC, datetime

import pytest
from sqlalchemy import select

# Regression tests for bugs fixed during the code audit. Each test names the
# behaviour that used to be wrong.

_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/120"
_seq = itertools.count(1)


@pytest.fixture(scope="module")
def app():
    from opentracker.web.app import create_app
    return create_app()


@pytest.fixture()
def engine(app):
    return app.state.engine


def _run(engine, fn):
    from opentracker.db import transaction
    with transaction(engine) as c:
        return fn(c)


def _t(c, name):
    return c.engine._opentracker_metadata.tables[name]


def _reset(c):
    for tname in (
        "conversions", "clicks", "stats_clicks_daily", "stats_conversions_daily",
        "visitors", "cmp_stream_filters", "cmp_stream_targets", "cmp_streams",
        "cmp_campaigns", "cat_landings", "cat_offers", "cat_affiliate_networks",
    ):
        c.execute(_t(c, tname).delete())


def _offer(c, *, url="https://offer.example.com/?s={subid}", **values):
    n = next(_seq)
    net_id = c.execute(_t(c, "cat_affiliate_networks").insert().values(
        name=f"N{n}", slug=f"n-{n}", offer_url_param="s",
    )).inserted_primary_key[0]
    return c.execute(_t(c, "cat_offers").insert().values(
        name="O", affiliate_network_id=net_id, url=url, payout_minor=1000, **values,
    )).inserted_primary_key[0]


def _campaign(c, *, slug="reg", with_stream=True, **values):
    defaults = {"is_active": True, "default_action": "404", "uniqueness_mode": "cookie"}
    cid = c.execute(_t(c, "cmp_campaigns").insert().values(
        name=slug, slug=slug, **{**defaults, **values},
    )).inserted_primary_key[0]
    sid = None
    if with_stream:
        sid = c.execute(_t(c, "cmp_streams").insert().values(
            campaign_id=cid, name="S", position=0, mode="without_rotation",
            output_type="offer", offer_id=_offer(c),
        )).inserted_primary_key[0]
    return cid, sid


def _uniques(engine) -> list[bool]:
    return _run(engine, lambda c: [
        bool(r[0]) for r in c.execute(
            select(_t(c, "clicks").c.is_unique).order_by(_t(c, "clicks").c.occurred_at)
        ).all()
    ])


# ---------------------------------------------------------------------------
# Campaign default action when no stream matches
# ---------------------------------------------------------------------------

def test_no_stream_falls_back_to_campaign_default_action(app, engine):
    from fastapi.testclient import TestClient

    _run(engine, lambda c: (_reset(c), _campaign(c, with_stream=False, default_action="blank")))
    with TestClient(app) as client:
        r = client.get("/click/reg", headers={"User-Agent": _UA}, follow_redirects=False)
    assert r.status_code == 200
    assert "location" not in r.headers


# ---------------------------------------------------------------------------
# Click uniqueness
# ---------------------------------------------------------------------------

def test_ip_uniqueness_ignores_user_agent(app, engine):
    from fastapi.testclient import TestClient

    _run(engine, lambda c: (_reset(c), _campaign(c, uniqueness_mode="ip")))
    for ua in (_UA, _UA + " Edg/120"):
        with TestClient(app) as client:  # fresh cookie jar each time
            client.get("/click/reg", follow_redirects=False,
                       headers={"User-Agent": ua, "X-Forwarded-For": "198.51.100.7"})
    assert _uniques(engine) == [True, False]


def test_cookie_uniqueness_repeat_visit(app, engine):
    from fastapi.testclient import TestClient

    _run(engine, lambda c: (_reset(c), _campaign(c, uniqueness_mode="cookie")))
    with TestClient(app) as client:
        client.get("/click/reg", headers={"User-Agent": _UA}, follow_redirects=False)
        client.get("/click/reg", headers={"User-Agent": _UA}, follow_redirects=False)
    assert _uniques(engine) == [True, False]


# ---------------------------------------------------------------------------
# Filters: numeric-looking values decoded from JSON
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(("op", "actual", "expected", "passes"), [
    ("eq", "123", 123, True),
    ("eq", "123", 123.0, True),
    ("eq", "0123", 123, False),
    ("ne", "123", 123, False),
    ("in", "7", [7, 8], True),
    ("not_in", "7", [7, 8], False),
    ("eq", "RU", "ru", False),  # strings stay case-sensitive
])
def test_filter_equality_tolerates_json_numbers(op, actual, expected, passes):
    from opentracker.core import filters

    cond = {"field": "sub_id_1", "op": op, "value": expected}
    assert filters.evaluate_condition(cond, {"sub_id_1": actual}) is passes


# ---------------------------------------------------------------------------
# Reports
# ---------------------------------------------------------------------------

def test_group_by_is_validated():
    from opentracker.core.stats import normalize_group_by

    assert normalize_group_by("bogus; DROP TABLE clicks") == "date"
    assert normalize_group_by("device") == "device_type"
    assert normalize_group_by(" Country ") == "country"


def test_geo_report_includes_conversions_and_cost(engine):
    from opentracker.core.stats import distribution

    today = datetime.now(UTC).date()

    def seed(c):
        _reset(c)
        cid, sid = _campaign(c)
        now = datetime.now(UTC)
        for click_id, country, cost in (("G1", "DE", 30), ("G2", "DE", 30), ("G3", "FR", 40)):
            c.execute(_t(c, "clicks").insert().values(
                id=click_id, campaign_id=cid, stream_id=sid, occurred_at=now, date=today,
                ip="203.0.113.9", is_bot=False, is_unique=True, cost_minor=cost,
                geo_json=json.dumps({"country": country}),
            ))
        c.execute(_t(c, "conversions").insert().values(
            click_id="G1", transaction_id="T", campaign_id=cid, occurred_at=now,
            date=today, status="sale", payout_minor=500,
        ))

    _run(engine, seed)
    payload = _run(engine, lambda c: distribution(
        c, group_by="country", date_from=today.isoformat(), date_to=today.isoformat(),
    ))
    rows = {r["key"]: r for r in payload["rows"]}
    assert rows["DE"]["clicks"] == 2
    assert rows["DE"]["conversions"] == 1
    assert rows["DE"]["revenue_minor"] == 500
    assert rows["DE"]["profit_minor"] == 440
    assert rows["DE"]["cpa"] == 60
    assert rows["FR"]["conversions"] == 0
    assert rows["FR"]["cpc"] == 40


# ---------------------------------------------------------------------------
# Custom metrics: formulas go through the AST whitelist, never executed
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("formula", [
    "__import__('os').system('echo pwned')",
    "9**9**9",
    "#clicks.__class__",
    "#unknown + 1",
    "1 / 0",
])
def test_custom_metric_rejects_unsafe_formulas(formula):
    from opentracker.core.custom_metrics import evaluate_formula

    assert evaluate_formula(formula, {"clicks": 10.0}) is None


def test_custom_metric_negative_operand():
    from opentracker.core.custom_metrics import evaluate_formula

    assert evaluate_formula("#profit * 2", {"profit": -150.0}) == -300.0


# ---------------------------------------------------------------------------
# Health monitor
# ---------------------------------------------------------------------------

def test_health_stream_without_url_is_ok(engine):
    from opentracker.core.health_monitor import check_stream_health

    def seed(c):
        _reset(c)
        cid, _ = _campaign(c, with_stream=False)
        return c.execute(_t(c, "cmp_streams").insert().values(
            campaign_id=cid, name="404", position=0, output_type="action", action="404",
            health_action="disable",
        )).inserted_primary_key[0]

    sid = _run(engine, seed)
    result = _run(engine, lambda c: check_stream_health(c, sid))
    assert result.ok is True
    assert result.detail == "no_checkable_url"
    assert result.action_taken is None


def test_health_rotation_with_one_dead_offer_stays_ok(engine, monkeypatch):
    from opentracker.core import health_monitor

    probed: list[str] = []

    def fake_check(url, **_kw):
        probed.append(url)
        return ("dead" not in url, "200" if "dead" not in url else "HTTP 500")

    monkeypatch.setattr(health_monitor, "check_url", fake_check)

    def seed(c):
        _reset(c)
        cid, _ = _campaign(c, with_stream=False)
        sid = c.execute(_t(c, "cmp_streams").insert().values(
            campaign_id=cid, name="Rot", position=0, mode="weight", output_type="offer",
        )).inserted_primary_key[0]
        for url in ("https://live.example.com/", "https://dead.example.com/"):
            c.execute(_t(c, "cmp_stream_targets").insert().values(
                stream_id=sid, target_type="offer", offer_id=_offer(c, url=url), weight=50,
            ))
        return sid

    sid = _run(engine, seed)
    cache: dict = {}
    result = _run(engine, lambda c: health_monitor.check_stream_health(c, sid, url_cache=cache))
    assert result.ok is True
    assert result.detail.startswith("1/2 ok")
    # A second check in the same run reuses the cached probes.
    _run(engine, lambda c: health_monitor.check_stream_health(c, sid, url_cache=cache))
    assert len(probed) == 2


# ---------------------------------------------------------------------------
# Landing ZIP upload
# ---------------------------------------------------------------------------

def _zip(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    return buf.getvalue()


@pytest.fixture()
def landing_dir():
    import shutil

    from opentracker.core.landing_serve import landing_storage_dir

    path = landing_storage_dir(424242)
    yield path
    shutil.rmtree(path, ignore_errors=True)


@pytest.mark.parametrize("bad_upload", [
    b"definitely not a zip",
    "zip-slip",
])
def test_bad_zip_keeps_existing_landing(landing_dir, bad_upload):
    from opentracker.core.landing_serve import extract_landing_zip

    assert extract_landing_zip(424242, _zip({"index.html": b"<h1>v1</h1>"}))["ok"] is True
    if bad_upload == "zip-slip":
        bad_upload = _zip({"../escape.html": b"x"})
    result = extract_landing_zip(424242, bad_upload)
    assert result["ok"] is False
    assert (landing_dir / "index.html").read_bytes() == b"<h1>v1</h1>"


def test_zip_replaces_previous_files(landing_dir):
    from opentracker.core.landing_serve import extract_landing_zip

    extract_landing_zip(424242, _zip({"index.html": b"v1", "old.css": b"x"}))
    result = extract_landing_zip(424242, _zip({"index.html": b"v2"}))
    assert result == {"ok": True, "files": 1, "has_index": True}
    assert not (landing_dir / "old.css").exists()


# ---------------------------------------------------------------------------
# LP API
# ---------------------------------------------------------------------------

def test_lp_register_click_rejects_paused_campaign(engine):
    from opentracker.core.landings import lp_register_click

    _run(engine, lambda c: (_reset(c), _campaign(c, slug="paused", is_active=False)))
    click_id = _run(engine, lambda c: lp_register_click(
        c, campaign_slug="paused", params={}, ip="203.0.113.1",
        user_agent=_UA, accept_language=None, referer=None,
    ))
    assert click_id is None


# ---------------------------------------------------------------------------
# Conversion caps
# ---------------------------------------------------------------------------

def test_capped_alternative_is_not_used(engine):
    from opentracker.core.conversion_cap import filter_capped_targets, resolve_capped_offer

    def seed(c):
        _reset(c)
        cid, sid = _campaign(c)
        alt = _offer(c, cap_daily=1)
        main = _offer(c, cap_daily=1, alternative_offer_id=alt)
        now = datetime.now(UTC)
        for n, offer_id in enumerate((main, alt)):
            click_id = f"CAP{n}"
            c.execute(_t(c, "clicks").insert().values(
                id=click_id, campaign_id=cid, stream_id=sid, offer_id=offer_id,
                occurred_at=now, date=now.date(), ip="203.0.113.2",
            ))
            c.execute(_t(c, "conversions").insert().values(
                click_id=click_id, transaction_id=click_id, campaign_id=cid,
                offer_id=offer_id, occurred_at=now, date=now.date(), status="sale",
            ))
        return main

    main = _run(engine, seed)
    # Single-offer stream: nowhere better to go, keep the original offer.
    assert _run(engine, lambda c: resolve_capped_offer(c, main)) == main
    # Rotation: the capped offer drops out instead of swapping to a capped alt.
    targets = [{"target_type": "offer", "offer_id": main, "weight": 100}]
    assert _run(engine, lambda c: filter_capped_targets(c, targets)) == []


# ---------------------------------------------------------------------------
# Rate limiter
# ---------------------------------------------------------------------------

def test_rate_limiter_sweeps_idle_buckets(monkeypatch):
    from opentracker.core import ratelimit

    clock = [1_000_000.0]
    monkeypatch.setattr(ratelimit.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(ratelimit, "_last_sweep", clock[0])
    ratelimit.reset()
    try:
        for n in range(50):
            ratelimit.is_limited("test", f"ip-{n}", max_hits=5, window_seconds=60)
        assert ratelimit.bucket_count() == 50
        clock[0] += ratelimit._SWEEP_INTERVAL_SECONDS + 1
        ratelimit.is_limited("test", "fresh", max_hits=5, window_seconds=60)
        assert ratelimit.bucket_count() == 1
    finally:
        ratelimit.reset()


def test_rate_limiter_limits_and_recovers(monkeypatch):
    from opentracker.core import ratelimit

    clock = [2_000_000.0]
    monkeypatch.setattr(ratelimit.time, "monotonic", lambda: clock[0])
    ratelimit.reset()
    try:
        hits = [ratelimit.is_limited("t", "ip", max_hits=2, window_seconds=10) for _ in range(3)]
        assert hits == [False, False, True]
        clock[0] += 11
        assert ratelimit.is_limited("t", "ip", max_hits=2, window_seconds=10) is False
    finally:
        ratelimit.reset()
