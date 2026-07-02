from __future__ import annotations

import json

from sqlalchemy import insert
from sqlalchemy.engine import Connection


def _table(connection: Connection, name: str):
    return connection.engine._opentracker_metadata.tables[name]


def log_audit(
    connection: Connection,
    *,
    user_id: int | None,
    object_type: str,
    object_id: int | None,
    operation: str,
    before: dict | None = None,
    after: dict | None = None,
) -> None:
    table = _table(connection, "sys_audit_log")
    connection.execute(
        insert(table).values(
            user_id=user_id,
            object_type=object_type,
            object_id=object_id,
            operation=operation,
            before_json=json.dumps(before, ensure_ascii=False, default=str) if before else None,
            after_json=json.dumps(after, ensure_ascii=False, default=str) if after else None,
        )
    )
