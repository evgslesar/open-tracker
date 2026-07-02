from __future__ import annotations

import json
from dataclasses import dataclass, field

from sqlalchemy import desc, select
from sqlalchemy.engine import Connection


def _table(connection: Connection, name: str):
    return connection.engine._opentracker_metadata.tables[name]


@dataclass
class TrafficLog:
    """Collects step-by-step stream-resolution decisions for debugging."""

    steps: list[str] = field(default_factory=list)

    def record(self, line: str) -> None:
        self.steps.append(line)

    def checking_stream(self, stream_id: int, name: str) -> None:
        self.record(f'Checking stream #{stream_id} "{name}"')

    def stream_rejected(self, stream_id: int, reason: str) -> None:
        self.record(f"  → {reason}: rejected")

    def stream_eligible(self, stream_id: int) -> None:
        self.record("  → eligible")

    def stream_accepted(self, stream_id: int, name: str) -> None:
        self.record(f"Stream #{stream_id} \"{name}\" → accepted")

    def info(self, message: str) -> None:
        self.record(message)

    def to_list(self) -> list[str]:
        return list(self.steps)


def save_traffic_log(
    connection: Connection,
    *,
    campaign_id: int,
    stream_id: int | None,
    click_id: str | None,
    is_dry_run: bool,
    params: dict[str, str],
    steps: list[str],
    ip: str | None = None,
    user_agent: str | None = None,
) -> int:
    """Persist a traffic log entry for the admin UI."""
    tl = _table(connection, "traffic_logs")
    result = connection.execute(
        tl.insert().values(
            campaign_id=campaign_id,
            stream_id=stream_id,
            click_id=click_id,
            is_dry_run=is_dry_run,
            params_json=json.dumps(params, ensure_ascii=False),
            steps_json=json.dumps(steps, ensure_ascii=False),
            ip=ip,
            user_agent=user_agent,
        )
    )
    return result.inserted_primary_key[0]


def list_traffic_logs(
    connection: Connection,
    campaign_id: int,
    *,
    limit: int = 50,
) -> list[dict]:
    """Return the most recent traffic log entries for a campaign."""
    tl = _table(connection, "traffic_logs")
    rows = connection.execute(
        select(tl)
        .where(tl.c.campaign_id == campaign_id)
        .order_by(desc(tl.c.id))
        .limit(limit)
    ).all()
    items = []
    for row in rows:
        m = dict(row._mapping)
        for key in ("params_json", "steps_json"):
            if m.get(key):
                try:
                    m[key] = json.loads(m[key])
                except (ValueError, TypeError):
                    pass
        items.append(m)
    return items
