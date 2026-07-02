from __future__ import annotations

import ipaddress
from pathlib import Path
from threading import local

from opentracker.config import get_settings

# GeoIP detection via MaxMind GeoLite2 .mmdb databases.
#
# Each result is a plain dict ready to be stored on clicks.geo_json:
#   {country, country_name, region, city, isp, org, asn, connection_type,
#    is_anonymous_proxy, is_anonymous, timezone}
#
# If no database is present (no download yet) every field is None/empty so the
# tracker still works — only geo filtering becomes inactive. This is the same
# graceful-degradation approach Keitaro uses before GeoIP is configured.

_READER: local = local()


def _databases() -> dict[str, Path]:
    geoip_dir = Path(get_settings().geoip_dir)
    return {
        "city": geoip_dir / "GeoLite2-City.mmdb",
        "asn": geoip_dir / "GeoLite2-ASN.mmdb",
        # Optional paid/anonymous-IP database; absent in the free GeoLite2 set.
        "anon": geoip_dir / "GeoIP2-Anonymous-IP.mmdb",
    }


def _get_reader(path: Path):
    """Return a cached MMDB reader for `path`, or None if the file is missing.

    Readers are cached on a thread-local so we don't reopen the DB per click.
    """
    cache = getattr(_READER, "cache", None)
    if cache is None:
        cache = {}
        _READER.cache = cache
    cached = cache.get(str(path))
    if cached is not None:
        return cached
    if not path.exists():
        cache[str(path)] = None
        return None
    import maxminddb

    reader = maxminddb.open_database(str(path), maxminddb.MMAP_EXT)
    cache[str(path)] = reader
    return reader


def _is_public_ip(ip: str | None) -> bool:
    if not ip:
        return False
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    # Skip loopback / private / link-local / unspecified — these never resolve
    # to meaningful geo and would crash the MMDB lookup on some lib versions.
    return not (addr.is_loopback or addr.is_private or addr.is_link_local or addr.is_unspecified)


def detect(ip: str | None) -> dict:
    """Resolve geo/ISP/ASN info for an IP address.

    Returns a dict with normalized keys (all present, possibly None). Safe to
    call when no .mmdb files are installed — returns all-None then.
    """
    result = {
        "country": None,
        "country_name": None,
        "region": None,
        "city": None,
        "isp": None,
        "org": None,
        "asn": None,
        "connection_type": None,
        "is_anonymous_proxy": False,
        "is_anonymous": False,
        "timezone": None,
    }
    if not _is_public_ip(ip):
        return result

    dbs = _databases()

    city_reader = _get_reader(dbs["city"])
    if city_reader is not None:
        try:
            rec = city_reader.get(ip)
        except Exception:
            rec = None
        if rec:
            country = rec.get("country")
            if country:
                result["country"] = country.get("iso_code")
                names = country.get("names") or {}
                result["country_name"] = names.get("en") or names.get("ru")
            subdivisions = rec.get("subdivisions")
            if subdivisions:
                subs = subdivisions.get("subdivisions") or []
                if subs:
                    sub = subs[0]
                    result["region"] = (sub.get("names") or {}).get("en")
            city = rec.get("city")
            if city:
                result["city"] = (city.get("names") or {}).get("en")
            location = rec.get("location")
            if location:
                result["timezone"] = location.get("time_zone")
            traits = rec.get("traits") or {}
            if traits.get("is_anonymous_proxy"):
                result["is_anonymous_proxy"] = True

    asn_reader = _get_reader(dbs["asn"])
    if asn_reader is not None:
        try:
            rec = asn_reader.get(ip)
        except Exception:
            rec = None
        if rec:
            asn = rec.get("autonomous_system_number")
            if asn is not None:
                result["asn"] = str(asn)
            org = rec.get("autonomous_system_organization")
            if org:
                result["org"] = org
                # GeoLite2-ASN only carries org; mirror it into isp so the ISP
                # filter has something to match against when the City ISP field
                # is absent (free databases).
                if not result["isp"]:
                    result["isp"] = org

    anon_reader = _get_reader(dbs["anon"])
    if anon_reader is not None:
        try:
            rec = anon_reader.get(ip)
        except Exception:
            rec = None
        if rec and rec.get("is_anonymous"):
            result["is_anonymous"] = True

    return result


def is_proxy_or_vpn(ip: str | None) -> bool:
    """Convenience flag used by the bot/proxy filter."""
    return detect(ip).get("is_anonymous_proxy") or detect(ip).get("is_anonymous")


def has_database() -> bool:
    """True if at least one GeoLite2 database is installed."""
    return any(path.exists() for path in _databases().values())


def close_readers() -> None:
    """Close cached MMDB readers (used on app shutdown / tests)."""
    cache = getattr(_READER, "cache", None)
    if not cache:
        return
    for reader in cache.values():
        if reader is not None:
            try:
                reader.close()
            except Exception:
                pass
    cache.clear()
