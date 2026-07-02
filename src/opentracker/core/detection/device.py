from __future__ import annotations

import ua_parser

# User-Agent parsing. We use the `ua_parser` library (regex-based, offline, no
# network) — the Python port of the same ua-parser project used across the
# tracking ecosystem. Result shape mirrors what we store on clicks.device_json:
#   {device_type, brand, model, os, os_version, browser, browser_version, language}
#
# ua_parser 1.0+ exposes a module-level `parse()` backed by a lazily-loaded
# best-available resolver (regex on CPython). We call it directly per parse.


def _device_type(family: str | None, os_family: str | None, ua: str) -> str:
    """Coarse device classification: desktop / mobile / tablet / tv / bot / other."""
    ua_lower = (ua or "").lower()
    if "bot" in ua_lower or "crawler" in ua_lower or "spider" in ua_lower:
        return "bot"
    if "ipad" in ua_lower or "tablet" in ua_lower or "playbook" in ua_lower:
        return "tablet"
    if os_family in {"Android", "iOS"} and "mobile" not in ua_lower and "tablet" in ua_lower:
        return "tablet"
    if os_family in {"Windows", "Mac OS X", "macOS", "Linux", "Chrome OS", "FreeBSD"}:
        if os_family in {"Windows", "Mac OS X", "macOS", "Chrome OS"} or (
            os_family == "Linux" and "android" not in ua_lower
        ):
            return "desktop"
    if family in {"iPhone", "iPod"} or os_family == "iOS":
        return "mobile"
    if os_family == "Android":
        return "mobile"
    # Fallback heuristic.
    if "mobile" in ua_lower:
        return "mobile"
    return "other"


def detect(user_agent: str | None, accept_language: str | None = None) -> dict:
    """Parse a User-Agent string into structured device info.

    Returns a dict with normalized keys (all present, possibly None). The
    language is parsed from Accept-Language (highest-quality tag, lowercased).
    """
    result = {
        "device_type": None,
        "brand": None,
        "model": None,
        "os": None,
        "os_version": None,
        "browser": None,
        "browser_version": None,
        "language": None,
    }
    ua = user_agent or ""

    if not ua.strip():
        return result

    parsed = ua_parser.parse(ua)

    device = parsed.device
    os_ = parsed.os
    ua_ = parsed.user_agent

    os_family = os_.family if os_ else None
    result["device_type"] = _device_type(device.family if device else None, os_family, ua)
    result["brand"] = device.brand if device and device.brand else None
    result["model"] = device.model if device and device.model else None
    result["os"] = os_family
    if os_ and (os_.major or os_.minor):
        parts = [str(p) for p in (os_.major, os_.minor, os_.patch) if p]
        result["os_version"] = ".".join(parts)
    result["browser"] = ua_.family if ua_ and ua_.family != "Other" else None
    if ua_ and ua_.major:
        parts = [str(p) for p in (ua_.major, ua_.minor, ua_.patch) if p]
        result["browser_version"] = ".".join(parts)

    result["language"] = _parse_language(accept_language)
    return result


def _parse_language(accept_language: str | None) -> str | None:
    """Extract the highest-quality language tag from Accept-Language.

    'ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7' -> 'ru'
    """
    if not accept_language:
        return None
    best_tag = None
    best_q = -1.0
    for part in accept_language.split(","):
        part = part.strip()
        if not part:
            continue
        if ";q=" in part:
            tag, q = part.split(";q=", 1)
            try:
                qv = float(q)
            except ValueError:
                qv = 1.0
        else:
            tag, qv = part, 1.0
        if qv <= 0:
            continue
        if qv > best_q:
            best_q = qv
            best_tag = tag.strip()
    if not best_tag:
        return None
    # Normalize to short lowercased code (ru-RU -> ru) for filtering.
    return best_tag.replace("-", "_").split("_")[0].lower() or None
