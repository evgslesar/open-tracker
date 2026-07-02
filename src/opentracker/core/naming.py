from __future__ import annotations

import re
import unicodedata

from sqlalchemy import func, select
from sqlalchemy.engine import Connection

_SLUG_RE = re.compile(r"[^a-z0-9]+")


def slugify(value: str) -> str:
    """Lowercase ASCII slug from arbitrary text. Falls back to 'campaign' if empty."""
    value = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode("ascii")
    slug = _SLUG_RE.sub("-", value.lower()).strip("-")
    return slug or "campaign"


def unique_slug(
    connection: Connection, name: str, *,
    table: str = "cmp_campaigns", exclude_id: int | None = None,
) -> str:
    """Return a slug unique within the given table's `slug` column.

    `exclude_id` skips the row being edited, so updating a record's own slug
    doesn't collide with itself.
    """
    base = slugify(name)
    candidates = _table(connection, table)
    slug = base
    n = 2
    while True:
        q = select(candidates.c.id).where(candidates.c.slug == slug)
        if exclude_id is not None:
            q = q.where(candidates.c.id != exclude_id)
        if not connection.execute(q.limit(1)).first():
            break
        slug = f"{base}-{n}"
        n += 1
    return slug


def _table(connection: Connection, name: str):
    return connection.engine._opentracker_metadata.tables[name]


# Silence unused import lint for func (kept for callers extending queries).
_ = func
