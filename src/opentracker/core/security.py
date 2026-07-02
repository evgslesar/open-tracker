from __future__ import annotations

import secrets

import bcrypt
from sqlalchemy import select
from sqlalchemy.engine import Connection

from opentracker.core.context import RequestContext

AVATAR_COLORS = [
    "#F59E0B", "#3B82F6", "#10B981", "#8B5CF6",
    "#EC4899", "#EF4444", "#14B8A6", "#F97316",
]


class PermissionDenied(RuntimeError):
    pass


class AuthenticationError(RuntimeError):
    pass


def _table(connection: Connection, name: str):
    return connection.engine._opentracker_metadata.tables[name]


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def verify_password(password: str, password_hash: str | None) -> bool:
    if not password_hash:
        return False
    return bcrypt.checkpw(password.encode("utf-8"), password_hash.encode("utf-8"))


def authenticate(connection: Connection, email: str, password: str) -> dict:
    users = _table(connection, "sys_users")
    row = connection.execute(
        select(users).where(users.c.email == email).limit(1)
    ).first()
    if row is None or not row._mapping["is_active"]:
        raise AuthenticationError("Invalid credentials")
    if not verify_password(password, row._mapping["password_hash"]):
        raise AuthenticationError("Invalid credentials")
    return dict(row._mapping)


def load_user_context(connection: Connection, user_id: int) -> RequestContext:
    users = _table(connection, "sys_users")
    row = connection.execute(
        select(users).where(users.c.id == user_id).limit(1)
    ).first()
    if row is None or not row._mapping["is_active"]:
        raise AuthenticationError("User is not available")
    return RequestContext(
        user_id=int(row._mapping["id"]),
        user_name=row._mapping["name"],
        user_email=row._mapping["email"],
        is_admin=row._mapping["role"] == "admin",
        role=row._mapping["role"] or "manager",
        avatar_color=row._mapping["avatar_color"],
    )


def require_write_access(context: RequestContext) -> None:
    if not context.can_write:
        raise PermissionDenied("Read-only access")


def require_delete_access(context: RequestContext) -> None:
    if not context.can_delete:
        raise PermissionDenied("Delete not permitted")


def set_user_password(connection: Connection, email: str, password: str) -> None:
    users = _table(connection, "sys_users")
    row = connection.execute(
        select(users.c.id).where(users.c.email == email).limit(1)
    ).first()
    if row is None:
        raise ValueError(f"User not found: {email}")
    password_hash = hash_password(password)
    connection.execute(
        users.update().where(users.c.email == email).values(password_hash=password_hash)
    )


def generate_api_token(connection: Connection, user_id: int) -> str:
    users = _table(connection, "sys_users")
    token = secrets.token_urlsafe(32)
    connection.execute(
        users.update().where(users.c.id == user_id).values(api_token=token)
    )
    return token


def get_user_by_token(connection: Connection, token: str) -> dict | None:
    users = _table(connection, "sys_users")
    row = connection.execute(
        select(users).where(users.c.api_token == token).limit(1)
    ).first()
    if row is None or not row._mapping["is_active"]:
        return None
    return dict(row._mapping)


def next_avatar_color(connection: Connection) -> str:
    users = _table(connection, "sys_users")
    from sqlalchemy import func
    count = connection.execute(select(func.count()).select_from(users)).scalar() or 0
    return AVATAR_COLORS[count % len(AVATAR_COLORS)]
