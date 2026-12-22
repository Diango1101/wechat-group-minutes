from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import hashlib


def parse_datetime(value: object) -> datetime:
    if isinstance(value, datetime):
        parsed = value
    else:
        text = str(value).strip().replace("Z", "+00:00")
        text = text.replace("年", "-").replace("月", "-").replace("日", "")
        text = text.replace("/", "-")
        parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone().replace(tzinfo=None)
    return parsed


@dataclass(frozen=True, slots=True)
class Message:
    group: str
    time: datetime
    sender: str
    content: str
    source_id: str | None = None

    @property
    def identity(self) -> str:
        fields = (
            self.group,
            self.time.isoformat(timespec="seconds"),
            self.sender,
            self.content,
            self.source_id or "",
        )
        return hashlib.sha256("\0".join(fields).encode("utf-8")).hexdigest()

