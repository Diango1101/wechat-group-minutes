from __future__ import annotations

from datetime import datetime
from pathlib import Path
import tempfile
import unittest

from wechat_minutes.app import Settings, _member_context_for_group, _process_file
from wechat_minutes.models import Message
from wechat_minutes.store import MessageStore


class FakeSummarizer:
    def __init__(self) -> None:
        self.calls = 0
        self.fail_once = True
        self.groups: list[str] = []
        self.senders: list[list[str]] = []
        self.contexts: list[tuple[str, ...]] = []

    def summarize(self, group, start, period_hours, dimensions, messages, group_context=()):
        self.calls += 1
        self.groups.append(group)
        self.senders.append([message.sender for message in messages])
        self.contexts.append(group_context)
        if self.fail_once:
            self.fail_once = False
            raise RuntimeError("test model unavailable")
        return "讨论主题\n已完成接口联调"


class AppTests(unittest.TestCase):
    def test_member_context_includes_only_matching_group_aliases(self) -> None:
        member_context = (("target group", (("Member D", "同事"),)),)
        group_names = (
            ("target group", (("Member D", "Member D"), ("Member D", "Member D"))),
            ("another group", (("别群昵称", "别群成员"),)),
        )
        target_context = _member_context_for_group(
            "TARGET GROUP", member_context, group_names,
        )
        other_context = _member_context_for_group(
            "another group", member_context, group_names,
        )

        self.assertIn("Member D：同事", target_context)
        self.assertIn('"Member D": "Member D"', target_context[-1])
        self.assertIn('"Member D": "Member D"', target_context[-1])
        self.assertNotIn("别群昵称", "\n".join(target_context))
        self.assertNotIn("Member D", "\n".join(other_context))
        self.assertIn('"别群昵称": "别群成员"', other_context[-1])

    def test_sender_display_name_mapping_does_not_change_raw_message(self) -> None:
        message = Message("群", datetime(2026, 11, 5), "Solkatt", "hello")
        settings = Settings(
            input_dir=Path("inbox"), output_dir=Path("minutes"), database=Path("data.sqlite3"),
            groups=("群",), dimensions=("事件分类",), period_hours=24, poll_seconds=1,
            stable_seconds=0, llm_url="http://127.0.0.1:11434/api/chat", llm_model="fake",
            llm_timeout=5, allow_remote=False,
            group_sender_names=(("群", (("solkatt", "雨涵"), ("mia🍀🌟🌊", "雨涵"))),),
        )
        from wechat_minutes.app import _display_sender

        self.assertEqual(_display_sender(message.sender, "群", settings.group_sender_names), "雨涵")
        self.assertEqual(message.sender, "Solkatt")
        self.assertEqual(_display_sender("unknown", "群", settings.group_sender_names), "unknown")

    def test_group_sender_mapping_only_applies_to_matching_group(self) -> None:
        from wechat_minutes.app import _display_sender

        mappings = (("target group", (("alias", "统一称呼"),)),)
        self.assertEqual(_display_sender("Alias", "TARGET GROUP", mappings), "统一称呼")
        self.assertEqual(_display_sender("Alias", "another group", mappings), "Alias")
        self.assertEqual(_display_sender("Alias"), "Alias")

    def test_allowlist_export_and_summary_retry(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            input_dir = root / "inbox"
            input_dir.mkdir()
            path = input_dir / "export.jsonl"
            path.write_text(
                '{"group":"项目群","time":"2026-11-05 10:00:00","sender":"Raw Sender","content":"接口联调完成"}\n'
                '{"group":"闲聊群","time":"2026-11-05 10:01:00","sender":"Second Raw Sender","content":"早上好"}\n',
                encoding="utf-8",
            )
            settings = Settings(
                input_dir=input_dir,
                output_dir=root / "minutes",
                database=root / "data" / "messages.sqlite3",
                groups=("项目群",),
                dimensions=("讨论主题",),
                period_hours=24,
                poll_seconds=1,
                stable_seconds=0,
                llm_url="http://127.0.0.1:11434/api/chat",
                llm_model="fake",
                llm_timeout=5,
                allow_remote=False,
                group_sender_names=(("项目群", (("Raw Sender", "Member A"),)),),
                group_member_context=(("项目群", (("Member A", "同事"),)),),
            )
            summarizer = FakeSummarizer()
            store = MessageStore(settings.database)
            _process_file(path, settings, store, summarizer)
            stat = path.stat()
            self.assertFalse(store.file_is_current(path, stat.st_size, stat.st_mtime_ns))
            _process_file(path, settings, store, summarizer)
            rows = store.messages_for_period("项目群", datetime(2026, 11, 5), 24)
            output = list(settings.output_dir.glob("*.txt"))
            output_text = output[0].read_text(encoding="utf-8")
            store.close()

        self.assertEqual(len(rows), 1)
        self.assertEqual(summarizer.calls, 2)
        self.assertEqual(summarizer.groups, ["项目群", "项目群"])
        self.assertEqual(summarizer.senders, [["Raw Sender"], ["Raw Sender"]])
        self.assertEqual(len(summarizer.contexts), 2)
        for context in summarizer.contexts:
            self.assertEqual(context[0], "Member A：同事")
            self.assertEqual(len(context), 2)
            self.assertIn("昵称词典", context[1])
            self.assertIn('"Raw Sender": "Member A"', context[1])
        self.assertEqual(rows[0].sender, "Raw Sender")
        self.assertEqual(len(output), 1)
        self.assertIn("已完成接口联调", output_text)

    def test_unrecognized_nonempty_file_is_not_marked_imported(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            input_dir = root / "inbox"
            input_dir.mkdir()
            path = input_dir / "unknown.txt"
            path.write_text("This is not a recognized message export.\n", encoding="utf-8")
            settings = Settings(
                input_dir=input_dir,
                output_dir=root / "minutes",
                database=root / "data" / "messages.sqlite3",
                groups=("项目群",),
                dimensions=("讨论主题",),
                period_hours=24,
                poll_seconds=1,
                stable_seconds=0,
                llm_url="http://127.0.0.1:11434/api/chat",
                llm_model="fake",
                llm_timeout=5,
                allow_remote=False,
            )
            store = MessageStore(settings.database)
            result = _process_file(path, settings, store, FakeSummarizer())
            stat = path.stat()
            current = store.file_is_current(path, stat.st_size, stat.st_mtime_ns)
            store.close()
        self.assertFalse(current)
        self.assertEqual(result, "invalid")

