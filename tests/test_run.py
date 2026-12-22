from __future__ import annotations

from datetime import datetime
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from wechat_minutes.app import Settings, run
from wechat_minutes.store import MessageStore


class RunTests(unittest.TestCase):
    def test_once_imports_existing_file_and_writes_summary(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            input_dir = root / "inbox"
            input_dir.mkdir()
            path = input_dir / "export.jsonl"
            path.write_text(
                '{"group":"target-group","time":"2026-11-05 10:00:00",'
                '"sender":"Alice","content":"Lunch at noon","message_id":"one"}\n'
                '{"group":"other-group","time":"2026-11-05 10:01:00",'
                '"sender":"Bob","content":"Other chat","message_id":"two"}\n',
                encoding="utf-8",
            )
            settings = Settings(
                input_dir=input_dir,
                output_dir=root / "minutes",
                database=root / "data" / "messages.sqlite3",
                groups=("target-group",),
                dimensions=("Events",),
                period_hours=24,
                poll_seconds=1,
                stable_seconds=3,
                llm_url="http://127.0.0.1:11434/api/chat",
                llm_model="fake",
                llm_timeout=5,
                allow_remote=False,
            )
            summarizer = Mock()
            summarizer.summarize.return_value = "## Events\n- Lunch at noon"
            with patch("wechat_minutes.app.OllamaSummarizer", return_value=summarizer):
                run(settings, once=True)

            store = MessageStore(settings.database)
            try:
                messages = store.messages_for_period("target-group", datetime(2026, 11, 5), 24)
                other_messages = store.messages_for_period("other-group", datetime(2026, 11, 5), 24)
                stat = path.stat()
                self.assertTrue(store.file_is_current(path, stat.st_size, stat.st_mtime_ns))
            finally:
                store.close()

            self.assertEqual([message.content for message in messages], ["Lunch at noon"])
            self.assertEqual(other_messages, [])
            summarizer.summarize.assert_called_once()
            self.assertEqual(summarizer.summarize.call_args.args[0], "target-group")
            output = settings.output_dir / "target-group_20261105_0000.txt"
            self.assertIn("Lunch at noon", output.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
