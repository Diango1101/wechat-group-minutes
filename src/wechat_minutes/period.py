from __future__ import annotations

import argparse
from datetime import datetime
import json
import math
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import tomllib
from typing import Any, Callable
import unicodedata

from .app import Settings, _display_sender, _member_context_for_group, load_settings
from .models import Message
from .privacy import apply_private_acl
from .summarizer import (
    CodexSummarizer,
    _normalize_award_sections,
    format_paged_minutes,
    parse_quote_entries,
    parse_star_header,
    plain_text,
)


class PeriodRunError(RuntimeError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def _resolve_path(base: Path, value: object) -> Path:
    path = Path(str(value)).expanduser()
    return path if path.is_absolute() else (base / path).resolve()


def _period_config(config_path: Path) -> tuple[Settings, Path, Path, Path]:
    config_path = config_path.resolve(strict=True)
    with config_path.open("rb") as stream:
        raw = tomllib.load(stream)
    settings = load_settings(config_path)
    native = raw.get("native", {})
    if not isinstance(native, dict):
        raise ValueError("native 必须是表")
    source_python = _resolve_path(config_path.parent, native.get("python", ""))
    source_root = _resolve_path(config_path.parent, native.get("source_root", ""))
    data_root = _resolve_path(config_path.parent, native.get("data_root", ""))
    if settings.llm_provider != "codex" or settings.llm_model != "gpt-6.1-sol":
        raise ValueError("按需直连采集要求配置 Codex CLI 和 gpt-6.1-sol")
    if not source_python.is_file():
        raise ValueError("native.python 指向的 Python 不存在")
    if not (source_root / "chatlog_keeper" / "cli.py").is_file():
        raise ValueError("native.source_root 中没有可运行的 chatlog_keeper 源码")
    if not data_root.is_dir():
        raise ValueError("native.data_root 不存在")
    return settings, source_python, source_root, data_root


def _run_source(
    python: Path,
    source_root: Path,
    arguments: list[str],
    *,
    stdin: str | None = None,
    timeout: int = 300,
) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            [str(python), "-m", "chatlog_keeper.cli", *arguments],
            input=stdin,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="strict",
            cwd=source_root,
            env={**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONPATH": str(source_root)},
            shell=False,
            timeout=timeout,
            check=False,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
    except (OSError, subprocess.TimeoutExpired, UnicodeError):
        raise PeriodRunError("source_process_failed") from None


def _json_payload(stdout: str) -> dict[str, Any]:
    try:
        value = json.loads(stdout)
    except (TypeError, ValueError, json.JSONDecodeError):
        raise PeriodRunError("source_response_invalid") from None
    if not isinstance(value, dict):
        raise PeriodRunError("source_response_invalid")
    return value


def _group_label_parts(label: object) -> tuple[str, ...]:
    if not isinstance(label, str):
        return ()
    values = []
    for part in label.split(" · "):
        value = part.partition("：")[2] if "：" in part else part
        value = value.strip()
        if value:
            values.append(value)
    return tuple(dict.fromkeys(values))


def _normalized_group_name(value: str) -> str:
    normalized = unicodedata.normalize("NFKC", value).casefold()
    return "".join(char for char in normalized if char.isalnum())


def _find_target(
    python: Path,
    source_root: Path,
    data_root: Path,
    group: str,
) -> tuple[str, str, str]:
    exact_matches: list[tuple[str, str, str]] = []
    normalized_matches: list[tuple[str, str, str]] = []
    normalized_query = _normalized_group_name(group)
    try:
        accounts = sorted(path for path in data_root.iterdir() if path.is_dir())
    except OSError:
        raise PeriodRunError("directory_failed") from None
    for account_dir in accounts:
        result = _run_source(
            python, source_root,
            [
                "directory", "--source", "wechat", "--data-root", str(data_root),
                "--account", account_dir.name,
            ],
            timeout=180,
        )
        if result.returncode != 0:
            continue
        payload = _json_payload(result.stdout)
        if payload.get("available") is not True:
            continue
        for item in payload.get("conversations", []):
            if (not isinstance(item, dict)
                    or item.get("account_id") != account_dir.name
                    or item.get("conversation_type") != "group"):
                continue
            labels = _group_label_parts(item.get("label"))
            exact = [label for label in labels if label == group]
            if exact:
                actual_name = exact[0]
                exact_matches.append((
                    item.get("account_id", ""),
                    item.get("conversation_id", ""),
                    actual_name,
                ))
                continue
            if normalized_query:
                equivalent = [
                    label for label in labels
                    if _normalized_group_name(label) == normalized_query
                ]
                if equivalent:
                    normalized_matches.extend(
                        (item.get("account_id", ""),
                         item.get("conversation_id", ""), label)
                        for label in equivalent
                    )
    matches = exact_matches or normalized_matches
    if len(matches) != 1:
        raise PeriodRunError("target_group_not_unique")
    account_id, conversation_id, actual_group = matches[0]
    if not isinstance(account_id, str) or not account_id:
        raise PeriodRunError("target_account_invalid")
    if not isinstance(conversation_id, str) or not conversation_id.endswith("@chatroom"):
        raise PeriodRunError("target_group_id_invalid")
    return account_id, conversation_id, actual_group


def _read_stream(
    python: Path,
    source_root: Path,
    data_root: Path,
    group: str,
    account_id: str,
    conversation_id: str,
    start: datetime,
    end: datetime,
) -> tuple[list[dict[str, Any]], int]:
    start_ts = start.timestamp()
    end_ts = end.timestamp()
    request = {
        "protocol": "message-stream-v1",
        "version": 1,
        "source": "wechat",
        "since_ts": math.nextafter(start_ts, -math.inf),
        "until_ts": math.nextafter(end_ts, -math.inf),
        "page_size": 200,
        "scopes": [{
            "account_id": account_id,
            "conversation_id": conversation_id,
            "conversation_type": "group",
        }],
    }
    result = _run_source(
        python, source_root,
        ["message-stream-v1", "--selection-stdin", "--data-root", str(data_root)],
        stdin=json.dumps(request, ensure_ascii=False, separators=(",", ":")),
    )
    try:
        frames = [json.loads(line) for line in result.stdout.splitlines() if line.strip()]
    except (TypeError, ValueError, json.JSONDecodeError):
        raise PeriodRunError("stream_response_invalid") from None
    if result.returncode != 0:
        error = next((frame.get("code") for frame in frames if isinstance(frame, dict) and frame.get("frame") == "error"), None)
        raise PeriodRunError(error if isinstance(error, str) else "stream_failed")
    if not frames or any(
        not isinstance(frame, dict)
        or frame.get("protocol") != "message-stream-v1"
        or frame.get("version") != 1
        for frame in frames
    ):
        raise PeriodRunError("stream_response_invalid")
    if any(frame.get("frame") == "error" for frame in frames):
        raise PeriodRunError("stream_error_frame")
    if any(frame.get("frame") not in {"ready", "scope_begin", "record", "checkpoint", "scope_end", "complete"} for frame in frames):
        raise PeriodRunError("stream_frame_invalid")
    if frames[0].get("frame") != "ready" or sum(frame.get("frame") == "ready" for frame in frames) != 1:
        raise PeriodRunError("stream_ready_invalid")

    begins = [index for index, frame in enumerate(frames) if frame.get("frame") == "scope_begin"]
    ends = [index for index, frame in enumerate(frames) if frame.get("frame") == "scope_end"]
    completes = [index for index, frame in enumerate(frames) if frame.get("frame") == "complete"]
    if len(begins) != 1 or len(ends) != 1 or len(completes) != 1:
        raise PeriodRunError("stream_not_complete")
    if not begins[0] < ends[0] < completes[0] or completes[0] != len(frames) - 1:
        raise PeriodRunError("stream_not_complete")
    for index, frame in enumerate(frames):
        if frame.get("frame") in {"scope_begin", "record", "checkpoint", "scope_end"} and frame.get("scope_index") != 0:
            raise PeriodRunError("stream_scope_mismatch")
        if frame.get("frame") in {"record", "checkpoint"} and not begins[0] < index < ends[0]:
            raise PeriodRunError("stream_frame_order_invalid")

    records = [frame.get("record") for frame in frames if frame.get("frame") == "record"]
    checkpoints = [frame for frame in frames if frame.get("frame") == "checkpoint"]
    for record in records:
        if not isinstance(record, dict):
            raise PeriodRunError("stream_record_invalid")
        if (
            record.get("account_id") != account_id
            or record.get("conversation_id") != conversation_id
            or record.get("conversation_type") != "group"
            or record.get("decode_status") == "unreadable"
        ):
            raise PeriodRunError("stream_record_scope_mismatch")
        timestamp = record.get("ts")
        if (
            isinstance(timestamp, bool)
            or not isinstance(timestamp, (int, float))
            or not math.isfinite(float(timestamp))
        ):
            raise PeriodRunError("stream_timestamp_invalid")
        if not start_ts <= float(timestamp) < end_ts:
            raise PeriodRunError("stream_timestamp_out_of_window")
        if not isinstance(record.get("content", ""), str):
            raise PeriodRunError("stream_record_invalid")

    complete = frames[completes[0]]
    scope_end = frames[ends[0]]
    total = complete.get("record_count")
    pages = complete.get("page_count")
    if (
        isinstance(total, bool) or not isinstance(total, int)
        or isinstance(pages, bool) or not isinstance(pages, int)
        or total != len(records)
        or total != scope_end.get("record_count")
        or pages != scope_end.get("page_count")
        or pages != len(checkpoints)
    ):
        raise PeriodRunError("stream_count_mismatch")
    return records, pages


def _messages(records: list[dict[str, Any]], group: str, settings: Settings) -> list[Message]:
    messages: list[Message] = []
    for record in records:
        raw_sender = record.get("sender_nickname") or record.get("sender_wxid") or "未知发言人"
        sender = _display_sender(
            str(raw_sender), group, settings.group_sender_names,
        )
        content = str(record.get("content") or "").strip()
        if not content:
            content = "（非文字消息，具体内容未读取）"
        messages.append(Message(
            group=group,
            time=datetime.fromtimestamp(float(record["ts"])).astimezone().replace(tzinfo=None),
            sender=sender,
            content=content,
            source_id=str(record.get("server_id") or record.get("source_offset") or "") or None,
        ))
    messages.sort(key=lambda message: (message.time, message.sender))
    return messages


def _safe_name(value: str) -> str:
    safe = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", value).strip(" .")
    return (safe or "group")[:80]


def _coverage_note(records: list[dict[str, Any]], page_count: int) -> str:
    type_names = {
        3: "图片",
        34: "语音",
        43: "视频",
        47: "表情",
        49: "应用类消息",
    }
    counts: dict[int, int] = {}
    for record in records:
        message_type = record.get("msg_type")
        if isinstance(message_type, int) and not isinstance(message_type, bool):
            counts[message_type] = counts.get(message_type, 0) + 1
    media_counts = [
        f"{type_names[message_type]}{counts[message_type]}条"
        for message_type in type_names
        if counts.get(message_type)
    ]
    note = (
        f"说明：本批指定时间段的消息流已完整读取，共{len(records)}条、{page_count}页，"
        "0条记录无法解码。"
    )
    if media_counts:
        note += "另含" + "、".join(media_counts) + "；图片、语音、视频和表情附件本体未做视觉或音频识别。"
    return note


def _write_private(path: Path, content: str) -> None:
    temporary = path.with_name(f".{path.name}.{secrets.token_hex(8)}.tmp")
    try:
        with temporary.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(content.rstrip())
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        apply_private_acl(temporary, directory=False)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _localize(value: datetime) -> datetime:
    local_zone = datetime.now().astimezone().tzinfo
    return value.replace(tzinfo=local_zone) if value.tzinfo is None else value.astimezone(local_zone)


def _validate_awards(summary: str, messages: list[Message]) -> None:
    paragraphs = [
        part.strip()
        for part in _normalize_award_sections(summary).split("\n\n")
        if part.strip()
    ]
    quote_label = "今日群聊金句"
    star_label = "今日群聊之星"
    if "AI串讲" in paragraphs:
        raise PeriodRunError("summary_contains_ai_recap")
    quote_positions = [
        index for index, part in enumerate(paragraphs)
        if part.rstrip("：:").strip() == quote_label
    ]
    star_positions = [
        index for index, part in enumerate(paragraphs)
        if part.rstrip("：:").strip() == star_label
    ]
    if len(quote_positions) != 1 or len(star_positions) != 1:
        raise PeriodRunError("summary_awards_missing")
    quote_index, star_index = quote_positions[0], star_positions[0]
    if quote_index >= star_index or star_index >= len(paragraphs) - 1:
        raise PeriodRunError("summary_awards_order_invalid")
    quote_block = "\n".join(paragraphs[quote_index + 1:star_index])
    star_block = "\n".join(paragraphs[star_index + 1:])
    entries = parse_quote_entries(quote_block)
    star_header = parse_star_header(star_block)
    if entries is None or star_header is None:
        raise PeriodRunError("summary_awards_invalid")
    senders = {message.sender for message in messages}
    for raw_sender, stripped_sender, quote in entries:
        matched_senders = [
            candidate for candidate in dict.fromkeys((raw_sender, stripped_sender))
            if candidate in senders
        ]
        if not matched_senders or not any(
            message.sender in matched_senders and quote in message.content
            for message in messages
        ):
            raise PeriodRunError("summary_award_quote_not_in_source")
    first_line, star_sender, _ = star_header
    if star_sender not in senders:
        matched_known = any(
            first_line.startswith(known)
            and first_line[len(known):].lstrip().startswith(("｜", "|", "：", ":"))
            and bool(first_line[len(known):].lstrip()[1:].strip())
            for known in senders
        )
        if not matched_known:
            raise PeriodRunError("summary_star_not_in_source")


def run_period(
    config_path: Path,
    group: str,
    start: datetime,
    end: datetime,
    progress: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    def report(message: str) -> None:
        if progress is not None:
            progress(message)

    report("正在读取项目配置并定位目标群")
    settings, python, source_root, data_root = _period_config(config_path)
    group = group.strip()
    if not group:
        raise ValueError("--group 不能为空")
    start = _localize(start)
    end = _localize(end)
    if end <= start:
        raise ValueError("--end 必须晚于 --start")

    account_id, conversation_id, actual_group = _find_target(
        python, source_root, data_root, group,
    )
    report("目标群已确认，正在读取指定时间段的消息")
    records, page_count = _read_stream(
        python, source_root, data_root, actual_group,
        account_id, conversation_id, start, end,
    )
    messages = _messages(records, actual_group, settings)
    report(f"消息读取完成：{len(messages)} 条，源读取 {page_count} 批")

    output_dir = settings.output_dir / "daily"
    output_dir.mkdir(parents=True, exist_ok=True)
    apply_private_acl(output_dir, directory=True)

    if messages:
        summarizer = CodexSummarizer(
            settings.llm_model,
            settings.llm_timeout,
            settings.codex_executable,
            private_temp=True,
            progress=progress,
        )
        summary = plain_text(summarizer.summarize(
            group, start.replace(tzinfo=None), (end - start).total_seconds() / 3600,
            settings.dimensions, messages,
            group_context=_member_context_for_group(
                actual_group, settings.group_member_context, settings.group_sender_names,
            ),
        ))
        if not summary:
            raise PeriodRunError("summary_empty")
        report("摘要生成完成，正在校验评选内容")
        _validate_awards(summary, messages)
    else:
        summary = (
            "群聊简讯\n\n本时间段没有可读取的消息，无法提取金句或评选群聊之星。"
        )

    filename = (
        f"{_safe_name(group)}_{start:%Y%m%d_%H%M}-"
        f"{end:%Y%m%d_%H%M}.txt"
    )
    target = output_dir / filename
    title = (
        f"群聊回顾｜{group}｜{start:%m-%d %H:%M:%S}—"
        f"{end:%m-%d %H:%M:%S}"
    )
    document = format_paged_minutes(
        title,
        summary,
        _coverage_note(records, page_count),
        award_period=(start, end),
    )
    report("校验通过，正在写入纪要文件")
    _write_private(target, document)
    return {
        "status": "generated",
        "group": group,
        "start": start.isoformat(sep=" ", timespec="seconds"),
        "end": end.isoformat(sep=" ", timespec="seconds"),
        "message_count": len(messages),
        "source_pages": page_count,
        "output": str(target),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="按指定群聊和半开时间范围生成纯文字纪要")
    parser.add_argument("--config", type=Path, default=Path("config.toml"))
    parser.add_argument("--group", required=True, help="微信中的群聊名；允许省略 emoji 和标点")
    parser.add_argument("--start", required=True, help="起始时间，YYYY-MM-DD HH:MM[:SS]")
    parser.add_argument("--end", required=True, help="结束时间，YYYY-MM-DD HH:MM[:SS]")
    args = parser.parse_args()
    def report_progress(message: str) -> None:
        print(f"[进度] {message}", file=sys.stderr, flush=True)

    try:
        start = datetime.fromisoformat(args.start)
        end = datetime.fromisoformat(args.end)
        result = run_period(args.config, args.group, start, end, progress=report_progress)
    except PeriodRunError as exc:
        print(json.dumps({"status": "failed", "reason": exc.code}, ensure_ascii=False))
        return 1
    except (OSError, RuntimeError, ValueError):
        print(json.dumps({"status": "failed", "reason": "configuration_or_output_error"}, ensure_ascii=False))
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
