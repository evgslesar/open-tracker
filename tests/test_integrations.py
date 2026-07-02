from __future__ import annotations

import json

import pytest

from opentracker.core import integrations


@pytest.fixture(scope="module")
def app():
    from opentracker.web.app import create_app
    return create_app()


@pytest.fixture()
def conn(app):
    return app.state.engine


# ---------------------------------------------------------------------------
# Preset catalogs
# ---------------------------------------------------------------------------

def test_network_presets_loaded():
    presets = integrations.list_network_presets()
    assert len(presets) >= 5
    slugs = {p.slug for p in presets}
    assert "generic" in slugs
    assert "exoclick" in slugs


def test_traffic_source_presets_loaded():
    presets = integrations.list_traffic_source_presets()
    slugs = {p.slug for p in presets}
    assert "generic" in slugs
    assert "facebook" in slugs
    assert "google_ads" in slugs


def test_get_network_preset_by_slug():
    p = integrations.get_network_preset("exoclick")
    assert p is not None
    assert p.offer_url_param == "sub"
    assert p.postback_template  # non-empty


def test_get_unknown_preset_returns_none():
    assert integrations.get_network_preset("does-not-exist") is None
    assert integrations.get_traffic_source_preset("nope") is None


def test_traffic_source_cost_sync_configs():
    exo = integrations.get_traffic_source_preset("exoclick")
    assert exo.cost_sync["kind"] == "api"
    assert exo.cost_sync["api_endpoint"].startswith("https://")
    # Manual-only sources have no endpoint.
    roller = integrations.get_traffic_source_preset("rollerads")
    assert roller.cost_sync["kind"] == "manual"


# ---------------------------------------------------------------------------
# build_offer_url / build_postback_url
# ---------------------------------------------------------------------------

def test_build_offer_url_appends_macro():
    p = integrations.get_network_preset("exoclick")
    url = integrations.build_offer_url("https://merchant.com/?aff=me", p)
    assert "sub={subid}" in url
    assert url.startswith("https://merchant.com/")


def test_build_offer_url_no_double_append():
    p = integrations.get_network_preset("exoclick")
    url = integrations.build_offer_url("https://x.com/?sub=existing", p)
    # The param is already present -> left untouched.
    assert url == "https://x.com/?sub=existing"


def test_build_offer_url_no_preset_passthrough():
    assert integrations.build_offer_url("https://x.com/", None) == "https://x.com/"


def test_build_postback_url():
    p = integrations.get_network_preset("exoclick")
    url = integrations.build_postback_url(p, "https://tracker.example.com")
    assert url.startswith("https://tracker.example.com/")
    assert "{click_id}" in url or "{subid}" in url


def test_build_postback_url_generic_fallback():
    url = integrations.build_postback_url(None, "https://tracker.example.com")
    assert url == "https://tracker.example.com/postback"


# ---------------------------------------------------------------------------
# create_network_from_preset / create_source_from_preset (DB)
# ---------------------------------------------------------------------------

def _run(engine, fn):
    from opentracker.db import transaction
    with transaction(engine) as c:
        return fn(c)


def _query(engine, fn):
    from opentracker.db import transaction
    with transaction(engine) as c:
        return fn(c)


def test_create_network_from_preset(app, conn):
    nid = _run(conn, lambda c: integrations.create_network_from_preset(
        c, preset_slug="propellerads", postback_base_url="https://t.example.com",
    ))
    assert nid is not None
    row = _query(conn, lambda c: c.execute(
        c.engine._opentracker_metadata.tables["cat_affiliate_networks"]
        .select().where(
            c.engine._opentracker_metadata.tables["cat_affiliate_networks"].c.id == nid
        )
    ).first())
    m = row._mapping
    assert m["offer_url_param"] == "sub_id"
    assert m["postback_template"].startswith("https://t.example.com/")


def test_create_source_from_preset(app, conn):
    sid = _run(conn, lambda c: integrations.create_source_from_preset(
        c, preset_slug="exoclick", api_key="KEY123",
    ))
    assert sid is not None
    row = _query(conn, lambda c: c.execute(
        c.engine._opentracker_metadata.tables["cat_traffic_sources"]
        .select().where(
            c.engine._opentracker_metadata.tables["cat_traffic_sources"].c.id == sid
        )
    ).first())
    m = row._mapping
    assert m["api_key"] == "KEY123"
    # cost_sync_json persisted because exoclick is API-based.
    assert m["cost_sync_json"] is not None
    cs = json.loads(m["cost_sync_json"])
    assert cs["kind"] == "api"


def test_create_from_unknown_preset_returns_none(app, conn):
    def _bad(c):
        return integrations.create_network_from_preset(c, preset_slug="nope")

    assert _run(conn, _bad) is None


# ---------------------------------------------------------------------------
# Cost import — graceful failure paths
# ---------------------------------------------------------------------------

def test_import_costs_manual_source_errors(app, conn):
    sid = _run(conn, lambda c: integrations.create_source_from_preset(c, preset_slug="generic"))
    res = _run(conn, lambda c: integrations.import_costs(
        c, source_id=sid, date_from="2026-01-01", date_to="2026-01-02",
    ))
    assert res["ok"] is False
    assert res["error"] in ("no_api_config", "missing_endpoint_or_key")


def test_import_costs_unknown_source(app, conn):
    res = _run(conn, lambda c: integrations.import_costs(
        c, source_id=999999, date_from="2026-01-01", date_to="2026-01-02",
    ))
    assert res["ok"] is False
    assert res["error"] == "source_not_found"


def test_extract_cost_rows_maps_fields():
    cost_sync = {
        "cost_field": "spent", "clicks_field": "clicks", "date_field": "date",
    }
    data = {"results": [
        {"campaign_id": 1, "spent": "1.50", "clicks": 30, "date": "2026-07-01"},
        {"cid": 2, "spent": 2.00, "clicks": 10, "date": "2026-07-01"},
        "not-a-dict",
    ]}
    rows = integrations._extract_cost_rows(data, cost_sync)
    assert len(rows) == 2
    assert rows[0]["cost_sync_cost"] == "1.50"
    assert rows[1]["campaign_id"] == 2


def test_to_minor_handles_bad_input():
    assert integrations._to_minor("1.50") == 150
    assert integrations._to_minor(None) == 0
    assert integrations._to_minor("not-a-number") == 0


def test_network_preset_form_redirects_to_list(app):
    from fastapi.testclient import TestClient

    with TestClient(app) as client:
        client.post("/login", data={
            "email": "admin@example.local", "password": "admin", "next": "/",
        })
        r = client.get("/networks")
    assert r.status_code == 200
    assert 'applyPreset(' in r.text
    assert 'type="button"' in r.text
    assert '/networks/new' in r.text


def test_source_create_with_sub_id_params(app, conn):
    from fastapi.testclient import TestClient

    with TestClient(app) as client:
        client.post("/login", data={
            "email": "admin@example.local", "password": "admin", "next": "/",
        })
        r = client.post("/sources/new", data={
            "name": "Src With Subs",
            "source_param": "src",
            "keyword_param": "kw",
            "creative_param": "cr",
            "sub_id_params": "sub_id_1, sub_id_2",
        }, follow_redirects=False)
    assert r.status_code == 303


def test_source_preset_json_api_still_returns_id(app):
    from fastapi.testclient import TestClient

    with TestClient(app) as client:
        client.post("/login", data={
            "email": "admin@example.local", "password": "admin", "next": "/",
        })
        r = client.post(
            "/api/integrations/sources/from-preset",
            data={"preset_slug": "mgid", "name": "MGID"},
            headers={"Accept": "application/json"},
        )
    assert r.status_code == 201
    assert "id" in r.json()
