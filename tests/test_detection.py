from __future__ import annotations

from opentracker.core.detection import bot, device, geoip

# ---------------------------------------------------------------------------
# device.detect
# ---------------------------------------------------------------------------

def test_device_windows_desktop():
    d = device.detect(
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/120.0.0.0 Safari/537.36",
        "en-US,en;q=0.9",
    )
    assert d["device_type"] == "desktop"
    assert d["os"] == "Windows"
    assert d["browser"] == "Chrome"
    assert d["language"] == "en"


def test_device_iphone_mobile():
    d = device.detect(
        "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
        "AppleWebKit/605.1.15 Version/17.0 Mobile/15E148 Safari/604.1",
        "ru-RU,ru;q=0.9",
    )
    assert d["device_type"] == "mobile"
    assert d["os"] == "iOS"
    assert d["language"] == "ru"


def test_device_android_mobile():
    d = device.detect(
        "Mozilla/5.0 (Linux; Android 13; Pixel 7) AppleWebKit/537.36 "
        "Chrome/120.0.0.0 Mobile Safari/537.36",
    )
    assert d["device_type"] == "mobile"
    assert d["os"] == "Android"


def test_device_empty_ua():
    d = device.detect("")
    assert d["device_type"] is None
    assert d["os"] is None


def test_device_language_q_values():
    assert device._parse_language("ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7") == "ru"
    assert device._parse_language("fr;q=0.5,de;q=0.9") == "de"
    assert device._parse_language(None) is None
    assert device._parse_language("") is None


# ---------------------------------------------------------------------------
# bot.detect
# ---------------------------------------------------------------------------

def test_bot_googlebot():
    r = bot.detect("Googlebot/2.1 (+http://www.google.com/bot.html)", "8.8.8.8")
    assert r["is_bot"] is True
    assert "ua_blocklist" in r["bot_reason"]


def test_bot_python_requests():
    r = bot.detect("python-requests/2.31", "8.8.8.8")
    assert r["is_bot"] is True


def test_bot_real_browser_not_bot():
    r = bot.detect(
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/120.0 Safari/537.36",
        "8.8.8.8",
    )
    assert r["is_bot"] is False
    assert r["bot_reason"] is None


def test_bot_empty_ua_flagged():
    r = bot.detect("", "8.8.8.8")
    assert r["is_bot"] is True
    assert "empty_ua" in r["bot_reason"]


def test_bot_js_challenge_signal():
    # Real UA but no JS execution -> flagged.
    r = bot.detect(
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/120.0 Safari/537.36",
        "8.8.8.8",
        has_js=False,
    )
    assert "no_js" in r["bot_reason"]


def test_bot_proxy_signal_uses_geo():
    geo = {"is_anonymous_proxy": True, "is_anonymous": False}
    r = bot.detect(
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/120.0 Safari/537.36",
        "203.0.113.1",
        geo=geo,
    )
    # A proxy flag alone raises the score but doesn't cross the 0.5 bot
    # threshold — only combined with another signal does it flag as bot.
    assert "anonymous_proxy" in r["bot_reason"]
    assert r["score"] >= 0.4
    # Combined with no-JS, the proxy pushes it over the threshold.
    r2 = bot.detect(
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/120.0 Safari/537.36",
        "203.0.113.1",
        geo=geo,
        has_js=False,
    )
    assert r2["is_bot"] is True


# ---------------------------------------------------------------------------
# geoip.detect (graceful when no .mmdb installed)
# ---------------------------------------------------------------------------

def test_geoip_private_ip_returns_empty():
    r = geoip.detect("127.0.0.1")
    assert r["country"] is None
    assert r["is_anonymous_proxy"] is False


def test_geoip_result_shape():
    r = geoip.detect("8.8.8.8")
    # All expected keys present even without a database.
    for key in ("country", "region", "city", "isp", "asn", "is_anonymous_proxy"):
        assert key in r


def test_geoip_has_database_flag_is_bool():
    assert isinstance(geoip.has_database(), bool)
