from __future__ import annotations

import csv
import json
from pathlib import Path
import re
from collections.abc import Iterator, Mapping

from .bridge_archive import BridgeArchiveError, read_bridge_archive
from .models import Message, parse_datetime


class ImportFormatError(ValueError):
    pass


ALIASES = {
    "group": ("group", "group_name", "chat", "chat_name", "conversation"),
    "time": ("time", "timestamp", "created_at", "create_time", "datetime", "date"),
    "sender": ("sender", "from", "nickname", "author", "user"),
    "content": ("content", "text", "message", "body"),
    "id": ("id", "message_id", "msg_id", "msgid"),
}

LINE_RE = re.compile(
    r"^\[?(?P<time>\d{4}(?:[-/.年])\d{1,2}(?:[-/.月])\d{1,2}日?\s+"
    r"\d{1,2}:\d{2}(?::\d{2})?)\]?\s*(?:\||\t|\s+)"
    r"(?P<sender>[^:：\t|]{1,80})\s*[:：]\s*(?P<content>.*)$"
)


def _field(row: Mapping[str, object], name: str) -> object | None:
    folded = {str(key).strip().casefold(): value for key, value in row.items()}
    for alias in ALIASES[name]:
        value = folded.get(alias)
        if value is not None and str(value).strip():
            return value
    return None


def _message(
    row: Mapping[str, object], fallback_group: str, location: str, source_id: str
) -> Message | None:
    group = _field(row, "group") or fallback_group
    raw_time = _field(row, "time")
    sender = _field(row, "sender") or "未知"
    content = _field(row, "content")
    if raw_time is None or content is None:
        return None
    try:
        timestamp = parse_datetime(raw_time)
    except (TypeError, ValueError) as exc:
        raise ImportFormatError(f"{location}: invalid time value") from exc
    text = str(content).strip()
    if not text:
        return None
    exported_id = _field(row, "id")
    return Message(
        str(group).strip(),
        timestamp,
        str(sender).strip(),
        text,
        str(exported_id).strip() if exported_id is not None else source_id,
    )


def _records_from_json(path: Path) -> Iterator[tuple[int, Mapping[str, object]]]:
    if path.suffix.casefold() in {".jsonl", ".ndjson"}:
        with path.open("r", encoding="utf-8-sig") as stream:
            for line_number, line in enumerate(stream, 1):
                if not line.strip():
                    continue
                try:
                    value = json.loads(line)
                except json.JSONDecodeError as exc:
                    raise ImportFormatError(f"{path.name}:{line_number}: JSON 格式无效") from exc
                if not isinstance(value, dict):
                    raise ImportFormatError(f"{path.name}:{line_number}: expected a JSON object")
                yield line_number, value
        return

    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"))
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ImportFormatError(f"{path.name}: JSON 文件格式无效") from exc
    if isinstance(value, dict) and isinstance(value.get("messages"), list):
        value = value["messages"]
    if isinstance(value, dict):
        value = [value]
    if not isinstance(value, list):
        raise ImportFormatError(f"{path.name}: expected a JSON object or array")
    for index, row in enumerate(value, 1):
        if not isinstance(row, dict):
            raise ImportFormatError(f"{path.name}:{index}: expected a JSON object")
        yield index, row


def _read_json(path: Path) -> Iterator[Message]:
    for line_number, row in _records_from_json(path):
        message = _message(
            row,
            path.stem,
            f"{path.name}:{line_number}",
            f"{path.resolve()}:{line_number}",
        )
        if message:
            yield message


def _read_csv(path: Path) -> Iterator[Message]:
    with path.open("r", encoding="utf-8-sig", newline="") as stream:
        for line_number, row in enumerate(csv.DictReader(stream), 2):
            message = _message(
                row,
                path.stem,
                f"{path.name}:{line_number}",
                f"{path.resolve()}:{line_number}",
            )
            if message:
                yield message


def _read_txt(path: Path) -> Iterator[Message]:
    pending: dict[str, str] | None = None

    def flush() -> Message | None:
        if pending is None:
            return None
        return _message(
            pending,
            path.stem,
            f"{path.name}:text",
            pending["_source_id"],
        )

    with path.open("r", encoding="utf-8-sig") as stream:
        for line_number, line in enumerate(stream, 1):
            stripped = line.rstrip("\r\n")
            match = LINE_RE.match(stripped)
            if match:
                previous = flush()
                if previous:
                    yield previous
                pending = {
                    "time": match.group("time"),
                    "sender": match.group("sender").strip(),
                    "content": match.group("content"),
                    "_source_id": f"{path.resolve()}:{line_number}",
                }
            elif pending is not None and stripped:
                pending["content"] += "\n" + stripped
    previous = flush()
    if previous:
        yield previous


def read_messages(path: Path, *, zip_group_name: str | None = None) -> Iterator[Message]:
    suffix = path.suffix.casefold()
    if suffix in {".jsonl", ".ndjson", ".json"}:
        yield from _read_json(path)
    elif suffix == ".csv":
        yield from _read_csv(path)
    elif suffix == ".txt":
        yield from _read_txt(path)
    elif suffix == ".zip":
        try:
            transcript = read_bridge_archive(path, group_name=zip_group_name)
        except BridgeArchiveError as exc:
            raise ImportFormatError(f"{path.name}: {exc}") from exc
        yield from transcript.messages
    else:
        raise ImportFormatError(f"不支持的文件类型：{path.suffix}")

