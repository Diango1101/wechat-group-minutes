from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest

from wechat_minutes.ingest import read_messages


class IngestTests(unittest.TestCase):
    def test_jsonl_field_aliases(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "chat.jsonl"
            path.write_text(
                json.dumps({"chat_name": "项目群", "created_at": "2026-11-05 10:00:00", "from": "Raw Sender", "text": "已完成"}, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
            messages = list(read_messages(path))
        self.assertEqual(len(messages), 1)
        self.assertEqual(messages[0].group, "项目群")
        self.assertEqual(messages[0].sender, "Raw Sender")
        self.assertEqual(messages[0].content, "已完成")

    def test_txt_multiline_and_filename_group(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "项目群.txt"
            path.write_text(
                "2026-11-05 10:00:00 Raw Sender: 先处理接口\n第二行补充\n2026-11-05 10:05:00 Second Raw Sender: 收到\n",
                encoding="utf-8",
            )
            messages = list(read_messages(path))
        self.assertEqual(len(messages), 2)
        self.assertEqual(messages[0].group, "项目群")
        self.assertEqual(messages[0].content, "先处理接口\n第二行补充")
        self.assertEqual(messages[1].sender, "Second Raw Sender")

