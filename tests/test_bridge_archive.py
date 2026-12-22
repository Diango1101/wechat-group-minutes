from __future__ import annotations

from datetime import datetime
import hashlib
from pathlib import Path
import shutil
import stat
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from wechat_minutes.bridge_archive import BridgeArchiveError, read_bridge_archive


SAMPLE = "·Raw Sender\n2026年11月5日 10:07\n第一行\n第二行\n·Second Raw Sender\n2026年11月5日 10:07\n收到\n"


class BridgeArchiveTests(unittest.TestCase):
    def setUp(self) -> None:
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name) / "Example Group的聊天.zip"

    def archive(self, entries: dict[str, str | bytes] | None = None, *, compression: int = zipfile.ZIP_STORED) -> Path:
        with zipfile.ZipFile(self.path, "w", compression=compression) as archive:
            for name, content in (entries or {"聊天记录.txt": SAMPLE}).items():
                # Preserve intentionally unsafe raw paths on Windows, where
                # ZipInfo construction otherwise normalizes backslashes.
                entry = zipfile.ZipInfo()
                entry.filename = entry.orig_filename = name
                entry.compress_type = compression
                archive.writestr(entry, content)
        return self.path

    def test_bom_crlf_multiline_and_provenance(self) -> None:
        raw = ("\ufeff" + SAMPLE.replace("\n", "\r\n")).encode("utf-8")
        result = read_bridge_archive(self.archive({"nested/聊天记录.txt": raw, "image.jpg": b"image"}))
        self.assertEqual(result.group_name, "Example Group")
        self.assertEqual(result.time_precision, "minute")
        self.assertEqual(result.group_source, "archive_filename")
        self.assertEqual(result.source_sha256, hashlib.sha256(raw).hexdigest())
        self.assertEqual(len(result.messages), 2)
        self.assertEqual(result.messages[0].time, datetime(2026, 11, 5, 10, 7))
        self.assertEqual(result.messages[0].content, "第一行\n第二行")
        self.assertEqual(result.messages[1].sender, "Second Raw Sender")
        self.assertEqual(sorted(p.name for p in Path(self.folder.name).iterdir()), [self.path.name])

    def test_preferred_transcript_and_single_txt_fallback(self) -> None:
        result = read_bridge_archive(self.archive({"noise.txt": "not a transcript", "聊天记录.txt": SAMPLE}))
        self.assertEqual(len(result.messages), 2)
        result = read_bridge_archive(self.archive({"export.TXT": SAMPLE}))
        self.assertEqual(len(result.messages), 2)

    def test_ids_keep_same_minute_duplicates_and_survive_rename(self) -> None:
        record = "·Raw Sender\n2026年11月5日 10:07\n收到\n"
        self.archive({"聊天记录.txt": record * 2})
        original = read_bridge_archive(self.path, group_name="固定群名")
        renamed = self.path.with_name("renamed.zip")
        shutil.copyfile(self.path, renamed)
        other = read_bridge_archive(renamed, group_name="固定群名")
        self.assertNotEqual(original.messages[0].source_id, original.messages[1].source_id)
        self.assertNotEqual(original.messages[0].identity, original.messages[1].identity)
        self.assertEqual(original.messages, other.messages)
        self.assertEqual(original.group_source, "caller")

    def test_rejects_ambiguous_or_missing_txt(self) -> None:
        for entries in ({"a.txt": SAMPLE, "b.txt": SAMPLE}, {"x/聊天记录.txt": SAMPLE, "y/聊天记录.txt": SAMPLE}, {"image.jpg": b"data"}):
            with self.subTest(entries=list(entries)), self.assertRaises(BridgeArchiveError):
                read_bridge_archive(self.archive(entries))

    def test_rejects_invalid_or_ambiguous_records(self) -> None:
        for body in ("", "前言\n" + SAMPLE, SAMPLE + "·Third Raw Sender\n非日期\n内容\n", SAMPLE.replace("11月5日", "13月5日"), SAMPLE.replace("10:07", "25:07"), "·\n2026年1月1日 10:00\n内容\n", "·Raw Sender\n2026年1月1日 10:00\n", "·Raw Sender\n2026年1月1日 10:00\n正文\n·正文里的歧义列表\n", b"\xff"):
            with self.subTest(body=repr(body)), self.assertRaises(BridgeArchiveError):
                read_bridge_archive(self.archive({"聊天记录.txt": body}))

    def test_rejects_unsafe_paths_even_for_ignored_attachments(self) -> None:
        for name in ("../evil.jpg", "/evil.jpg", "C:/evil.jpg", "dir\\evil.jpg", "dir/../evil.jpg", "dir/./evil.jpg", "dir//evil.jpg", "evil:stream.jpg", "evil\x01.jpg"):
            with self.subTest(name=name), self.assertRaises(BridgeArchiveError):
                read_bridge_archive(self.archive({"聊天记录.txt": SAMPLE, name: b"data"}))

    def test_rejects_symlink(self) -> None:
        self.archive()
        entry = zipfile.ZipInfo("link.jpg")
        entry.create_system = 3
        entry.external_attr = (stat.S_IFLNK | 0o777) << 16
        with zipfile.ZipFile(self.path, "a") as archive:
            archive.writestr(entry, "outside.jpg")
        with self.assertRaisesRegex(BridgeArchiveError, "符号链接"):
            read_bridge_archive(self.path)

    def test_enforces_size_count_and_compression_budgets(self) -> None:
        for constant, limit in (("MAX_TEXT_BYTES", 10), ("MAX_TOTAL_BYTES", 10), ("MAX_ARCHIVE_ENTRIES", 0)):
            with self.subTest(constant=constant):
                self.archive()
                with patch("wechat_minutes.bridge_archive." + constant, limit), self.assertRaises(BridgeArchiveError):
                    read_bridge_archive(self.path)
        self.archive({"聊天记录.txt": SAMPLE, "bomb.txt": "x" * 100_000}, compression=zipfile.ZIP_DEFLATED)
        with self.assertRaisesRegex(BridgeArchiveError, "压缩比例"):
            read_bridge_archive(self.path)

    def test_invalid_zip_and_group_name(self) -> None:
        self.path.write_bytes(b"not a zip")
        with self.assertRaises(BridgeArchiveError):
            read_bridge_archive(self.path)
        self.archive()
        for group in ("", " ", "群\n名"):
            with self.subTest(group=group), self.assertRaises(BridgeArchiveError):
                read_bridge_archive(self.path, group_name=group)

    def test_rejects_corrupt_selected_text(self) -> None:
        self.archive()
        raw = self.path.read_bytes()
        self.path.write_bytes(raw.replace("第一行".encode(), "改一行".encode(), 1))
        with self.assertRaisesRegex(BridgeArchiveError, "读取失败"):
            read_bridge_archive(self.path)


if __name__ == "__main__":
    unittest.main()
