from __future__ import annotations

import pytest
from fastapi.testclient import TestClient


@pytest.fixture(scope="module")
def app():
    from opentracker.web.app import create_app

    return create_app()


@pytest.fixture(scope="module")
def client(app):
    with TestClient(app) as c:
        yield c


def _login(client):
    r = client.post(
        "/login",
        data={"email": "admin@example.local", "password": "admin", "next": "/"},
        follow_redirects=False,
    )
    assert r.status_code == 303


def test_health(client):
    assert client.get("/health").json() == {"status": "ok"}


def test_login_redirect_when_not_authed(client):
    r = client.get("/", follow_redirects=False)
    assert r.status_code in (303, 307)


def test_dashboard_after_login(client):
    _login(client)
    r = client.get("/", follow_redirects=False)
    assert r.status_code == 200
    assert "Дашборд".encode() in r.content or "Дашборд" in r.text


def test_stats_page(client):
    _login(client)
    r = client.get("/stats")
    assert r.status_code == 200
    assert "Статистика" in r.text


def test_stats_json_api(client):
    _login(client)
    r = client.get("/api/stats/activity-data?group_by=country")
    assert r.status_code == 200
    data = r.json()
    assert "kpis" in data and "trend" in data and "rows" in data


def test_campaigns_list(client):
    _login(client)
    r = client.get("/campaigns")
    assert r.status_code == 200
    # Page renders either campaign rows or the empty-state placeholder.
    assert "Кампании" in r.text
