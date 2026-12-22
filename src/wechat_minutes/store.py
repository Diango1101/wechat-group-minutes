from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
import sqlite3

from .models import Message, parse_datetime


def period_start(timestamp: datetime, period_hours: int) -> datetime:
    if period_hours <= 0:
        raise ValueError("period_hours must be positive")
    epoch = datetime(1970, 1, 1)
    seconds = (timestamp - epoch).total_seconds()
    width = period_hours * 3600
    return epoch + timedelta(seconds=int(seconds // width) * width)


class MessageStore:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(
            """
            CREATE TABLE IF NOT EXISTS messages (
                identity TEXT PRIMARY KEY,
                group_name TEXT NOT NULL,
                created_at TEXT NOT NULL,
                sender TEXT NOT NULL,
                content TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS messages_group_time
                ON messages(group_name, created_at);
            CREATE TABLE IF NOT EXISTS imported_files (
                path TEXT PRIMARY KEY,
                size INTEGER NOT NULL,
                mtime_ns INTEGER NOT NULL
            );
            """
        )
        self.db.commit()

    def close(self) -> None:
        self.db.close()

    def file_is_current(self, path: Path, size: int, mtime_ns: int) -> bool:
        row = self.db.execute(
            "SELECT size, mtime_ns FROM imported_files WHERE path = ?", (str(path.resolve()),)
        ).fetchone()
        return row == (size, mtime_ns)

    def mark_file(self, path: Path, size: int, mtime_ns: int) -> None:
        self.db.execute(
            "INSERT INTO imported_files(path, size, mtime_ns) VALUES(?, ?, ?) "
            "ON CONFLICT(path) DO UPDATE SET size=excluded.size, mtime_ns=excluded.mtime_ns",
            (str(path.resolve()), size, mtime_ns),
        )
        self.db.commit()

    def add_messages(
        self,
        messages: list[Message],
        groups: dict[str, str],
        period_hours: int,
    ) -> set[tuple[str, datetime]]:
        changed: set[tuple[str, datetime]] = set()
        for message in messages:
            group_key = message.group.casefold()
            canonical = groups.get(group_key)
            if canonical is None:
                continue
            cursor = self.db.execute(
                "INSERT OR IGNORE INTO messages(identity, group_name, created_at, sender, content) "
                "VALUES(?, ?, ?, ?, ?)",
                (
                    message.identity,
                    canonical,
                    message.time.isoformat(timespec="seconds"),
                    message.sender,
                    message.content,
                ),
            )
            if cursor.rowcount:
                changed.add((canonical, period_start(message.time, period_hours)))
        self.db.commit()
        return changed

    def messages_for_period(
        self, group: str, start: datetime, period_hours: int
    ) -> list[Message]:
        end = start + timedelta(hours=period_hours)
        rows = self.db.execute(
            "SELECT group_name, created_at, sender, content FROM messages "
            "WHERE group_name = ? AND created_at >= ? AND created_at < ? "
            "ORDER BY created_at, sender",
            (
                group,
                start.isoformat(timespec="seconds"),
                end.isoformat(timespec="seconds"),
            ),
        ).fetchall()
        return [Message(row[0], parse_datetime(row[1]), row[2], row[3]) for row in rows]

