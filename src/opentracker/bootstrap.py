from __future__ import annotations

from sqlalchemy import Engine

from opentracker.config import get_settings
from opentracker.core.schema import create_all
from opentracker.core.security import hash_password
from opentracker.db import create_db_engine, transaction
from opentracker.i18n import compile_translation_catalogs


def init_engine() -> tuple[Engine, object]:
    """Initialize the database engine and create tables.

    Returns (engine, metadata). Ensures a default admin user exists.
    """
    compile_translation_catalogs()
    settings = get_settings()
    engine = create_db_engine(settings.database_url)
    metadata = create_all(engine)
    with transaction(engine) as conn:
        _ensure_admin(conn)
    return engine, metadata


def _ensure_admin(conn) -> None:
    from sqlalchemy import select

    users = conn.engine._opentracker_metadata.tables["sys_users"]
    existing = conn.execute(
        select(users.c.id).where(users.c.email == "admin@example.local").limit(1)
    ).first()
    if existing:
        return
    conn.execute(
        users.insert().values(
            email="admin@example.local",
            name="Admin",
            password_hash=hash_password("admin"),
            role="admin",
            avatar_color="#F59E0B",
        )
    )
