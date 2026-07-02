from __future__ import annotations

import re

from opentracker.core.detection import geoip

# Bot / crawler / scraper detection.
#
# This is intentionally a heuristic, layered approach — not a single source of
# truth. Each layer can flag a visitor; we accumulate a score and reasons. The
# click writer then stores (is_bot, bot_reason). This mirrors how Keitaro's
# "Bot Filter" composes UA-blocklists + proxy flags + a JS challenge.

# Known crawler/bot User-Agent substrings (case-insensitive). This is a small,
# curated list — not exhaustive. Users can extend filtering via the UA-regex
# stream filter at runtime.
BOT_UA_PATTERNS = [
    "googlebot", "bingbot", "yandexbot", "baiduspider", "duckduckbot",
    "slurp", "facebookexternalhit", "twitterbot", "linkedinbot",
    "telegrambot", "whatsapp", "applebot", "petalbot", "semrushbot",
    "ahrefsbot", "mj12bot", "dotbot", "bytespider", "crawler", "spider",
    "bot/1", "bot/2", "headless", "phantomjs", "selenium", "puppeteer",
    "python-requests", "python-urllib", "curl/", "wget/", "httpclient",
    "scrapy", "java/", "okhttp", "go-http-client", "apache-httpclient",
]

# Headless / automation signals found in UA or navigator-derived hints.
HEADLESS_PATTERNS = [
    "headless", "phantomjs", "electron", "selenium", "puppeteer",
    "webdriver", "nightmare", "dreamacre",
]

_BOT_RE = re.compile("|".join(re.escape(p) for p in BOT_UA_PATTERNS), re.IGNORECASE)
_HEADLESS_RE = re.compile("|".join(re.escape(p) for p in HEADLESS_PATTERNS), re.IGNORECASE)


def detect(
    user_agent: str | None,
    ip: str | None,
    *,
    geo: dict | None = None,
    has_js: bool | None = None,
) -> dict:
    """Heuristically classify a visitor as bot/human.

    Args:
        user_agent: raw UA string.
        ip: client IP (used for proxy/VPN reputation via GeoIP).
        geo: optional precomputed geo dict (avoids a re-lookup).
        has_js: True if the visitor executed a JS challenge, False if it failed
            or was absent, None to skip the JS signal.

    Returns: {"is_bot": bool, "bot_reason": str|None, "score": float}
    The score is a 0..1 confidence — sum of weighted signals.
    """
    reasons: list[str] = []
    score = 0.0

    ua = user_agent or ""

    # Layer 1: UA blocklist.
    if _BOT_RE.search(ua):
        reasons.append("ua_blocklist")
        score += 0.7

    # Layer 2: headless/automation markers.
    if _HEADLESS_RE.search(ua):
        reasons.append("headless_ua")
        score += 0.5

    # An empty or trivially short UA is a strong bot indicator.
    if len(ua.strip()) < 10:
        reasons.append("empty_ua")
        score += 0.6

    # Layer 3: proxy / VPN / Tor reputation from GeoIP.
    if geo is None and ip is not None:
        geo = geoip.detect(ip)
    if geo:
        if geo.get("is_anonymous_proxy"):
            reasons.append("anonymous_proxy")
            score += 0.4
        if geo.get("is_anonymous"):
            reasons.append("vpn_or_tor")
            score += 0.4

    # Layer 4: JS challenge. Real browsers execute JS; bots usually don't.
    if has_js is False:
        reasons.append("no_js")
        score += 0.3

    is_bot = score >= 0.5
    return {
        "is_bot": is_bot,
        "bot_reason": ", ".join(reasons) if reasons else None,
        "score": round(min(score, 1.0), 3),
    }
