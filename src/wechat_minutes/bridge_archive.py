"""Read the documented WeChatBridge ZIP format without extracting attachments.

The archive filename is a display-name hint, never a native WeChat group ID.
Callers importing renamed archives should supply a fixed ``group_name`` because
``Message.identity`` also includes that name. A line beginning with ``·`` is
treated as a record boundary; ambiguous or malformed boundaries are rejected
instead of silently turning a broken record into message text.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import hashlib
from pathlib import Path, PurePosixPath
import re
import stat
import zipfile
import zlib

from .models import Message


MAX_TEXT_BYTES = 20 * 1024 * 1024
MAX_ARCHIVE_ENTRIES = 1000
MAX_TOTAL_BYTES = 100 * 1024 * 1024
MAX_COMPRESSION_RATIO = 200
_DATE = re.compile(r"([0-9]{4})年([0-9]{1,2})月([0-9]{1,2})日 ([0-9]{2}):([0-9]{2})")


class BridgeArchiveError(ValueError):
    """The archive cannot be read completely and unambiguously."""


@dataclass(frozen=True, slots=True)
class ArchiveTranscript:
    group_name: str
    messages: tuple[Message, ...]
    source_sha256: str
    time_precision: str = "minute"
    group_source: str = "archive_filename"


def _checked_name(entry: zipfile.ZipInfo) -> PurePosixPath:
    name = entry.orig_filename
    if (not name or name.startswith("/") or "\\" in name or ":" in name
            or any(ord(char) < 32 or ord(char) == 127 for char in name)):
        raise BridgeArchiveError("ZIP 包含不安全的条目路径")
    parts = name.rstrip("/").split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise BridgeArchiveError("ZIP 包含不安全的条目路径")
    file_type = stat.S_IFMT(entry.external_attr >> 16)
    if file_type not in (0, stat.S_IFREG, stat.S_IFDIR):
        raise BridgeArchiveError("ZIP 包含符号链接或特殊文件")
    if entry.flag_bits & 1:
        raise BridgeArchiveError("不支持加密 ZIP 条目")
    if entry.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
        raise BridgeArchiveError("仅支持 store/deflate ZIP 条目")
    return PurePosixPath(*parts)


def _read_text(archive: zipfile.ZipFile) -> bytes:
    entries = archive.infolist()
    if len(entries) > MAX_ARCHIVE_ENTRIES:
        raise BridgeArchiveError("ZIP 条目数量超过限制")
    total_bytes = 0
    candidates: list[zipfile.ZipInfo] = []
    preferred: list[zipfile.ZipInfo] = []
    for entry in entries:
        name = _checked_name(entry)
        total_bytes += entry.file_size
        if total_bytes > MAX_TOTAL_BYTES:
            raise BridgeArchiveError("ZIP 解压总大小超过限制")
        if entry.file_size > MAX_COMPRESSION_RATIO * max(entry.compress_size, 1):
            raise BridgeArchiveError("ZIP 压缩比例超过限制")
        if entry.is_dir():
            continue
        if name.suffix.lower() == ".txt":
            candidates.append(entry)
            if name.name == "聊天记录.txt":
                preferred.append(entry)
    selected = preferred or candidates
    if len(selected) != 1:
        raise BridgeArchiveError("ZIP 必须包含唯一可确定的聊天 TXT（优先聊天记录.txt）")
    entry = selected[0]
    if entry.file_size > MAX_TEXT_BYTES:
        raise BridgeArchiveError("聊天 TXT 大小超过限制")
    with archive.open(entry) as stream:
        raw = stream.read(MAX_TEXT_BYTES + 1)
    if len(raw) > MAX_TEXT_BYTES or len(raw) != entry.file_size:
        raise BridgeArchiveError("聊天 TXT 长度超限或不完整")
    return raw


def _parse_records(raw: bytes, group: str, digest: str) -> tuple[Message, ...]:
    try:
        body = raw.decode("utf-8-sig").replace("\r\n", "\n")
    except UnicodeDecodeError as exc:
        raise BridgeArchiveError("聊天 TXT 必须是有效 UTF-8") from exc
    if "\r" in body or "\x00" in body:
        raise BridgeArchiveError("聊天 TXT 含不支持的控制字符")
    lines = body.split("\n")
    messages: list[Message] = []
    index = 0
    while index < len(lines):
        if index == len(lines) - 1 and lines[index] == "":
            break
        if not lines[index].startswith("·") or not lines[index][1:].strip():
            raise BridgeArchiveError(f"第 {index + 1} 行不是有效发送者头")
        sender = lines[index][1:]
        if index + 1 >= len(lines):
            raise BridgeArchiveError(f"第 {index + 1} 行记录缺少日期")
        match = _DATE.fullmatch(lines[index + 1])
        if match is None:
            raise BridgeArchiveError(f"第 {index + 2} 行日期格式无效")
        try:
            timestamp = datetime(*(int(part) for part in match.groups()))
        except ValueError as exc:
            raise BridgeArchiveError(f"第 {index + 2} 行日期值无效") from exc
        content_start = index + 2
        index = content_start
        while index < len(lines) and not lines[index].startswith("·"):
            index += 1
        # Remove one separator newline, preserving other body whitespace.
        content_lines = lines[content_start:index]
        if content_lines and content_lines[-1] == "":
            content_lines = content_lines[:-1]
        content = "\n".join(content_lines)
        if not content.strip():
            raise BridgeArchiveError(f"第 {content_start + 1} 行记录正文为空")
        messages.append(Message(
            group=group, time=timestamp, sender=sender, content=content,
            source_id=f"wechatbridge:{digest}:{len(messages) + 1}",
        ))
    if not messages:
        raise BridgeArchiveError("聊天 TXT 没有消息")
    return tuple(messages)


def read_bridge_archive(path: str | Path, group_name: str | None = None) -> ArchiveTranscript:
    """Read one ZIP transcript, raising ``BridgeArchiveError`` on any defect.

    ``source_sha256`` hashes the original TXT bytes. Source IDs are independent
    of the ZIP filename and include the ordinal to retain identical messages.
    Seconds are zero placeholders because this format only records minutes.
    Attachment content is not opened or inferred.
    """
    archive_path = Path(path)
    inferred = archive_path.stem.removesuffix("的聊天")
    group = inferred if group_name is None else group_name
    if not isinstance(group, str) or not group.strip() or any(
        ord(char) < 32 or ord(char) == 127 for char in group
    ):
        raise BridgeArchiveError("群聊名称为空或包含控制字符")
    try:
        with zipfile.ZipFile(archive_path) as archive:
            raw = _read_text(archive)
    except BridgeArchiveError:
        raise
    except (OSError, zipfile.BadZipFile, RuntimeError, NotImplementedError,
            EOFError, UnicodeError, zlib.error) as exc:
        raise BridgeArchiveError("ZIP 归档读取失败") from exc
    digest = hashlib.sha256(raw).hexdigest()
    return ArchiveTranscript(
        group_name=group,
        messages=_parse_records(raw, group, digest),
        source_sha256=digest,
        group_source="archive_filename" if group_name is None else "caller",
    )
