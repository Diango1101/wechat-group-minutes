from __future__ import annotations

from datetime import datetime
from pathlib import Path
import tempfile
import unittest

from wechat_minutes.models import Message
from wechat_minutes.store import MessageStore, period_start


class StoreTests(unittest.TestCase):
    def test_period_boundary(self) -> None:
        self.assertEqual(
            period_start(datetime(2026, 11, 5, 23, 59), 24),
            datetime(2026, 11, 5, 0, 0),
        )
        self.assertEqual(
            period_start(datetime(2026, 11, 6, 0, 0), 24),
            datetime(2026, 11, 6, 0, 0),
        )

    def test_allowlist_and_duplicate_records(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            store = MessageStore(Path(folder) / "messages.sqlite3")
            messages = [
                Message("项目群", datetime(2026, 11, 5, 10), "Raw Sender", "完成了", "export:row1"),
                Message("项目群", datetime(2026, 11, 5, 10), "Raw Sender", "完成了", "export:row2"),
                Message("闲聊群", datetime(2026, 11, 5, 10), "Second Raw Sender", "早上好"),
            ]
            changed = store.add_messages(messages, {"项目群": "项目群"}, 24)
            duplicate = store.add_messages(messages, {"项目群": "项目群"}, 24)
            rows = store.messages_for_period("项目群", datetime(2026, 11, 5), 24)
            store.close()
        self.assertEqual(changed, {("项目群", datetime(2026, 11, 5))})
        self.assertEqual(duplicate, set())
        self.assertEqual(len(rows), 2)

