from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
import zipfile

from wechat_minutes.app import Settings, _process_file, load_settings, run
from wechat_minutes.ingest import ImportFormatError, read_messages
from wechat_minutes.store import MessageStore


TRANSCRIPT = "·Raw Sender\n2026年11月5日 10:07\n中午吃面\n·Raw Sender\n2026年11月5日 10:07\n中午吃面\n"


class BridgeImportTests(unittest.TestCase):
    def setUp(self) -> None:
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        self.inbox = self.root / "inbox"
        self.inbox.mkdir()
        self.settings = Settings(
            input_dir=self.inbox, output_dir=self.root / "minutes",
            database=self.root / "messages.sqlite3", groups=("Example Group",),
            dimensions=("事件",), period_hours=24, poll_seconds=1,
            stable_seconds=0, llm_url="http://127.0.0.1:11434/api/chat",
            llm_model="fake", llm_timeout=5, allow_remote=False,
            bridge_group_by_filename=(("export.zip", "Example Group"),),
        )

    def write_zip(self, filename: str = "export.zip", body: str = TRANSCRIPT) -> Path:
        path = self.inbox / filename
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr("聊天记录.txt", body)
        return path

    def test_zip_reader_override_and_format_error(self) -> None:
        path = self.write_zip()
        messages = list(read_messages(path, zip_group_name="Example Group"))
        self.assertEqual([message.group for message in messages], ["Example Group"] * 2)
        self.write_zip(body="unsupported text")
        with self.assertRaises(ImportFormatError):
            list(read_messages(path))

    def test_once_imports_explicitly_mapped_zip_and_reimport_is_idempotent(self) -> None:
        path = self.write_zip()
        summarizer = Mock()
        summarizer.summarize.return_value = "- 午餐提议：吃面，尚未形成决定。"
        with patch("wechat_minutes.app.OllamaSummarizer", return_value=summarizer):
            run(self.settings, once=True)
            # Same transcript in a renamed ZIP keeps its fixed group and IDs.
            renamed = self.write_zip("renamed.zip")
            settings = replace(self.settings, bridge_group_by_filename=(
                ("export.zip", "Example Group"), ("renamed.zip", "Example Group"),
            ))
            run(settings, once=True)
        store = MessageStore(settings.database)
        try:
            messages = store.messages_for_period("Example Group", datetime(2026, 11, 5), 24)
            self.assertEqual(len(messages), 2)
            for imported in (path, renamed):
                info = imported.stat()
                self.assertTrue(store.file_is_current(imported, info.st_size, info.st_mtime_ns))
        finally:
            store.close()
        self.assertEqual(summarizer.summarize.call_args.args[0], "Example Group")
        self.assertIn("尚未形成决定", (settings.output_dir / "Example Group_20261105_0000.txt").read_text(encoding="utf-8"))

    def test_unmapped_zip_is_rejected_even_when_filename_matches_allowed_group(self) -> None:
        path = self.write_zip("Example Group的聊天.zip")
        store = MessageStore(self.settings.database)
        summarizer = Mock()
        try:
            result = _process_file(path, self.settings, store, summarizer)
            self.assertEqual(result, "invalid")
            self.assertEqual(store.messages_for_period("Example Group", datetime(2026, 11, 5), 24), [])
            info = path.stat()
            self.assertFalse(store.file_is_current(path, info.st_size, info.st_mtime_ns))
        finally:
            store.close()
        summarizer.summarize.assert_not_called()

    def test_configuration_canonicalizes_mapping_and_rejects_other_groups(self) -> None:
        config = self.root / "config.toml"
        base = '[monitor]\ngroups = ["Target"]\ndimensions = ["Events"]\n'
        config.write_text(base + '[bridge.group_by_filename]\n"EXPORT.ZIP" = "target"\n', encoding="utf-8")
        settings = load_settings(config)
        self.assertEqual(settings.bridge_group_by_filename, (("export.zip", "Target"),))
        for mapping in ('"export.zip" = "other"', '"../export.zip" = "Target"', '"export.txt" = "Target"', '"export.zip" = "Target"\n"EXPORT.ZIP" = "Target"'):
            with self.subTest(mapping=mapping):
                config.write_text(base + '[bridge.group_by_filename]\n' + mapping + '\n', encoding="utf-8")
                with self.assertRaises(ValueError):
                    load_settings(config)

    def test_global_sender_mapping_is_rejected(self) -> None:
        config = self.root / "sender-config.toml"
        base = '[monitor]\ngroups = ["Target"]\ndimensions = ["Events"]\n'
        config.write_text(
            base + '[monitor.sender_names]\n"Mia" = "雨涵"\n"mia" = "雨涵"\n',
            encoding="utf-8",
        )
        with self.assertRaisesRegex(ValueError, "必须按群配置"):
            load_settings(config)

    def test_group_sender_mapping_is_scoped_and_rejects_alias_conflicts(self) -> None:
        config = self.root / "group-sender-config.toml"
        base = '[monitor]\ngroups = ["Target"]\ndimensions = ["Events"]\n'
        config.write_text(
            base + '[monitor.group_sender_names."Target"]\n"Alias" = "Display"\n',
            encoding="utf-8",
        )
        settings = load_settings(config)
        self.assertEqual(settings.group_sender_names, (("target", (("alias", "Display"),)),))
        config.write_text(
            base + '[monitor.group_sender_names."Target"]\n"Alias" = "Display"\n"alias" = "Other"\n',
            encoding="utf-8",
        )
        with self.assertRaisesRegex(ValueError, "不能指向不同的人"):
            load_settings(config)

    def test_group_member_context_is_loaded_and_scoped(self) -> None:
        from wechat_minutes.app import _member_context_for_group

        config = self.root / "member-context-config.toml"
        base = '[monitor]\ngroups = ["Target"]\ndimensions = ["Events"]\n'
        config.write_text(
            base
            + '[monitor.group_member_context."Target"]\n"Raw Sender" = "同事"\n',
            encoding="utf-8",
        )
        settings = load_settings(config)
        self.assertEqual(
            _member_context_for_group("target", settings.group_member_context),
            ("raw sender：同事",),
        )
        self.assertEqual(_member_context_for_group("other", settings.group_member_context), ())


if __name__ == "__main__":
    unittest.main()
