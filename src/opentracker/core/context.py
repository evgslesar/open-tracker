from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class RequestContext:
    user_id: int
    user_name: str
    user_email: str
    is_admin: bool
    role: str = "manager"
    avatar_color: str = "#F59E0B"

    @property
    def can_write(self) -> bool:
        return self.role in ("admin", "manager")

    @property
    def can_delete(self) -> bool:
        return self.role == "admin"
