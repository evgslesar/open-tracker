from __future__ import annotations

from datetime import datetime
from unittest.mock import patch

from opentracker.core.placeholders import substitute


def test_basic_macros_url_encoded():
    ctx = {
        "campaign_id": 7,
        "campaign_name": "My Camp",
        "source": "push",
        "keyword": "kw 1",
        "stream_id": 3,
        "offer_id": 9,
        "country": "RU",
        "sub_id_5": "fb_click_123",
    }
    out = substitute(
        "https://x.com/?cid={click_id}&s={source}&k={keyword}&"
        "camp={campaign_id}&name={campaign_name}&sid={sub_id_5}&c={country}",
        "CLICK123",
        ctx,
    )
    assert "cid=CLICK123" in out
    assert "s=push" in out
    assert "k=kw%201" in out  # URL-encoded space
    assert "camp=7" in out
    assert "name=My%20Camp" in out
    assert "sid=fb_click_123" in out
    assert "c=RU" in out


def test_raw_macro_without_encoding():
    ctx = {"source": "a/b c"}
    out = substitute("https://x.com/?s={_source}", "ID1", ctx)
    assert out == "https://x.com/?s=a/b c"


def test_subid_alias():
    out = substitute("https://x.com/?sub={subid}", "ABC", {})
    assert out == "https://x.com/?sub=ABC"


def test_external_id():
    out = substitute(
        "https://x.com/?ext={external_id}",
        "X",
        {"external_id": "gclid-99"},
    )
    assert "ext=gclid-99" in out


def test_random_macro():
    with patch("opentracker.core.placeholders.random.randint", return_value=42):
        out = substitute("https://x.com/?r={random:1,100}", "X", {})
    assert out == "https://x.com/?r=42"


def test_date_macro():
    fixed = datetime(2026, 3, 15, 10, 30, 0)
    out = substitute("https://x.com/?d={date:Y-m-d}", "X", {}, now=fixed)
    assert out == "https://x.com/?d=2026-03-15"


def test_unknown_macro_left_intact():
    out = substitute("https://x.com/?x={unknown_macro}", "X", {})
    assert out == "https://x.com/?x={unknown_macro}"


def test_substitute_macros_wrapper():
    from opentracker.core.clicks import substitute_macros

    ctx = {"campaign_id": 7, "source": "push", "keyword": "kw1", "creative": "cr9"}
    out = substitute_macros(
        "https://x.com/?cid={click_id}&s={source}&k={keyword}&c={creative}&camp={campaign_id}",
        "CLICK123",
        ctx,
    )
    assert "cid=CLICK123" in out
    assert "s=push" in out
    assert "k=kw1" in out
    assert "c=cr9" in out
    assert "camp=7" in out
