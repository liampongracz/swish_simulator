"""One check on a game and how it came out, as it is written in ops.game_loads."""

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Check:
    """One check on a game and how it came out."""

    name: str
    ok: bool
    detail: Any = None

    def as_json(self) -> dict[str, Any]:
        found: dict[str, Any] = {"check": self.name, "ok": self.ok}
        if self.detail is not None:
            found["detail"] = self.detail
        return found
