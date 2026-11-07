from __future__ import annotations

import mimetypes
import re
import shutil
import zipfile
import zlib
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path

import httpx
from sqlalchemy import select
from sqlalchemy.engine import Connection

from opentracker.config import get_settings
from opentracker.core import clicks as clicks_mod
from opentracker.core.landings import macro_context_for_click, offer_url_for
from opentracker.core.placeholders import substitute

PRELOAD_TIMEOUT_SECONDS = 9
# Upload guards against zip bombs: a landing is a handful of HTML/CSS/images.
MAX_ZIP_MEMBERS = 2000
MAX_ZIP_UNPACKED_BYTES = 100 * 1024 * 1024
_BASE_HREF_RE = re.compile(
    r"(<base\s[^>]*href\s*=\s*)(['\"])(.*?)\2",
    re.IGNORECASE,
)


def _table(connection: Connection, name: str):
    return connection.engine._opentracker_metadata.tables[name]


def landing_storage_dir(landing_id: int) -> Path:
    base = get_settings().data_dir / "landings" / str(landing_id)
    base.mkdir(parents=True, exist_ok=True)
    return base


def _is_safe_zip_member(dest: Path, name: str) -> bool:
    """Reject zip-slip entries (absolute paths / `..` escaping the dest dir)."""
    if not name or name.startswith(("/", "\\")):
        return False
    dest = dest.resolve()
    resolved = (dest / name).resolve()
    return resolved == dest or dest in resolved.parents


def extract_landing_zip(landing_id: int, zip_bytes: bytes) -> dict:
    """Unpack a landing ZIP into data/landings/{id}/. Returns {ok, files, error}.

    The archive is fully validated (readable, no zip-slip, bounded size)
    before the landing's current files are touched, so a broken upload never
    wipes a working landing.
    """
    dest = landing_storage_dir(landing_id)
    try:
        zf = zipfile.ZipFile(BytesIO(zip_bytes))
    except zipfile.BadZipFile as exc:
        return {"ok": False, "error": str(exc)}
    with zf:
        members = zf.infolist()
        unsafe = [m.filename for m in members if not _is_safe_zip_member(dest, m.filename)]
        if unsafe:
            return {"ok": False, "error": f"unsafe path in archive: {unsafe[0]}"}
        if len(members) > MAX_ZIP_MEMBERS:
            return {"ok": False, "error": f"too many files in archive (>{MAX_ZIP_MEMBERS})"}
        if sum(m.file_size for m in members) > MAX_ZIP_UNPACKED_BYTES:
            return {"ok": False, "error": "archive is too large when unpacked"}
        try:
            corrupted = zf.testzip()
        except (zipfile.BadZipFile, NotImplementedError, OSError, zlib.error) as exc:
            return {"ok": False, "error": f"corrupted archive: {exc}"}
        if corrupted is not None:
            return {"ok": False, "error": f"corrupted archive: {corrupted}"}
        _clear_dir(dest)
        zf.extractall(dest)
    files = [p for p in dest.rglob("*") if p.is_file()]
    has_index = any(p.name.lower() == "index.html" for p in files)
    return {"ok": True, "files": len(files), "has_index": has_index}


def _clear_dir(path: Path) -> None:
    for child in path.iterdir():
        if child.is_dir():
            shutil.rmtree(child)
        else:
            child.unlink()


def serve_url_for_click(click_id: str) -> str:
    return f"/lp/serve?click_id={click_id}"


@dataclass(frozen=True)
class ServeResult:
    status: str  # ok / click_not_found / landing_not_found / fetch_error
    content_type: str = "text/html"
    body: bytes = b""
    detail: str = ""


def serve_landing(
    connection: Connection,
    *,
    click_id: str,
    asset_path: str | None = None,
) -> ServeResult:
    """Serve a preload/local landing for a click (proxy or static files)."""
    clicks = _table(connection, "clicks")
    click_row = connection.execute(
        select(clicks).where(clicks.c.id == click_id).limit(1)
    ).first()
    if click_row is None:
        return ServeResult("click_not_found")

    click_m = click_row._mapping
    landing_id = click_m["landing_id"]
    if landing_id is None:
        return ServeResult("landing_not_found", detail="no_landing_on_click")

    landings = _table(connection, "cat_landings")
    landing = connection.execute(
        select(landings).where(landings.c.id == landing_id).limit(1)
    ).first()
    if landing is None:
        return ServeResult("landing_not_found")

    lm = landing._mapping
    landing_type = lm.get("landing_type") or ("local" if lm.get("is_local") else "redirect")
    if landing_type == "redirect":
        return ServeResult("landing_not_found", detail="redirect_type")

    if asset_path and landing_type == "local":
        return _serve_local_asset(lm["id"], asset_path)

    context = macro_context_for_click(connection, click_m)
    offer_url = offer_url_for(
        connection, click_m["offer_id"], click_m["id"], click_m, context=context,
    ) or ""
    context["offer"] = offer_url

    if landing_type == "local":
        return _serve_local_index(lm["id"], click_id, context, offer_url)
    return _serve_preload(lm["url"], click_id, context, offer_url)


def _serve_preload(
    url: str,
    click_id: str,
    context: dict,
    offer_url: str,
) -> ServeResult:
    fetch_url = substitute(url, click_id, context)
    try:
        resp = httpx.get(
            fetch_url,
            timeout=PRELOAD_TIMEOUT_SECONDS,
            follow_redirects=True,
            headers={"User-Agent": "OpenTracker/1.0"},
        )
        if resp.status_code >= 400:
            return ServeResult(
                "fetch_error",
                detail=f"HTTP {resp.status_code}",
            )
        html = resp.text
    except httpx.HTTPError as exc:
        return ServeResult("fetch_error", detail=str(exc))
    except Exception as exc:  # noqa: BLE001 - proxy the remote page, never crash the visitor
        return ServeResult("fetch_error", detail=str(exc))

    html = substitute(html, click_id, {**context, "offer": offer_url})
    html = _rewrite_base_href(html, fetch_url)
    html = _inject_lp_adapter(html, click_id)
    return ServeResult("ok", body=html.encode("utf-8"))


def _rewrite_base_href(html: str, page_url: str) -> str:
    from urllib.parse import urlparse

    parsed = urlparse(page_url)
    base = f"{parsed.scheme}://{parsed.netloc}/"
    return _apply_base_href(html, base)


def _apply_base_href(html: str, base: str) -> str:
    """Insert/replace <base href> so the browser resolves relative asset URLs."""
    if _BASE_HREF_RE.search(html):
        return _BASE_HREF_RE.sub(rf"\1\2{base}\2", html, count=1)
    return f'<base href="{base}">\n' + html


def _inject_lp_adapter(html: str, click_id: str) -> str:
    script = (
        f'<script>window.OT_CLICK_ID="{click_id}";'
        f'window.OT_LP_VISIT="/lp/visit?click_id={click_id}";</script>'
    )
    if "</head>" in html.lower():
        idx = html.lower().index("</head>")
        return html[:idx] + script + html[idx:]
    return script + html


def _local_index_path(landing_id: int) -> Path | None:
    base = landing_storage_dir(landing_id)
    for candidate in (base / "index.html", base / "Index.html"):
        if candidate.is_file():
            return candidate
    for path in base.rglob("index.html"):
        return path
    return None


def _serve_local_index(
    landing_id: int,
    click_id: str,
    context: dict,
    offer_url: str,
) -> ServeResult:
    index = _local_index_path(landing_id)
    if index is None:
        return ServeResult("fetch_error", detail="index.html not found")
    html = index.read_text(encoding="utf-8", errors="replace")
    html = substitute(html, click_id, {**context, "offer": offer_url})
    # Relative CSS/JS/image URLs in the uploaded ZIP must resolve against the
    # static-asset route, not the /lp/serve page URL they were fetched from.
    html = _apply_base_href(html, f"/lp/static/{landing_id}/")
    html = _inject_lp_adapter(html, click_id)
    return ServeResult("ok", body=html.encode("utf-8"))


def _serve_local_asset(landing_id: int, asset_path: str) -> ServeResult:
    base = landing_storage_dir(landing_id).resolve()
    target = (base / asset_path).resolve()
    if not (target == base or base in target.parents) or not target.is_file():
        return ServeResult("fetch_error", detail="asset_not_found")
    ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
    return ServeResult("ok", content_type=ctype, body=target.read_bytes())


def serve_local_asset(connection: Connection, *, landing_id: int, asset_path: str) -> ServeResult:
    """Serve a static asset for a local landing, independent of any click.

    Assets are shared by every visitor of the landing, so this does not
    require (or trust) a click_id вЂ” only path-traversal-safe file lookup
    scoped to the landing's own storage directory.
    """
    landings = _table(connection, "cat_landings")
    row = connection.execute(
        select(landings).where(landings.c.id == landing_id).limit(1)
    ).first()
    if row is None:
        return ServeResult("landing_not_found")
    m = row._mapping
    landing_type = m.get("landing_type") or ("local" if m.get("is_local") else "redirect")
    if landing_type != "local":
        return ServeResult("landing_not_found", detail="not_local")
    return _serve_local_asset(landing_id, asset_path)


def resolve_landing_target(
    connection: Connection,
    *,
    landing_id: int,
    click_id: str,
    context: dict,
) -> str | None:
    """Return redirect URL for a landing (external URL or internal serve path)."""
    landings = _table(connection, "cat_landings")
    row = connection.execute(
        select(landings).where(landings.c.id == landing_id).limit(1)
    ).first()
    if row is None:
        return None
    m = row._mapping
    landing_type = m.get("landing_type") or ("local" if m.get("is_local") else "redirect")
    if landing_type in ("preload", "local"):
        return serve_url_for_click(click_id)
    return clicks_mod.substitute_macros(m["url"], click_id, context)
