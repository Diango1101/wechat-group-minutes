from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta
import json
from pathlib import Path
import re
import time
import tomllib

from .ingest import ImportFormatError, read_messages
from .models import Message
from .store import MessageStore, period_start
from .summarizer import CodexSummarizer, OllamaSummarizer, format_paged_minutes, plain_text, validate_endpoint


SUPPORTED = {".jsonl", ".ndjson", ".json", ".csv", ".txt", ".zip"}


@dataclass(frozen=True, slots=True)
class Settings:
    input_dir: Path
    output_dir: Path
    database: Path
    groups: tuple[str, ...]
    dimensions: tuple[str, ...]
    period_hours: int
    poll_seconds: int
    stable_seconds: int
    llm_url: str
    llm_model: str
    llm_timeout: int
    allow_remote: bool
    bridge_group_by_filename: tuple[tuple[str, str], ...] = ()
    llm_provider: str = "ollama"
    codex_executable: str = "codex"
    group_sender_names: tuple[tuple[str, tuple[tuple[str, str], ...]], ...] = ()
    group_member_context: tuple[tuple[str, tuple[tuple[str, str], ...]], ...] = ()


def _path(base: Path, value: str) -> Path:
    target = Path(value).expanduser()
    return target if target.is_absolute() else (base / target).resolve()


def load_settings(config_path: Path) -> Settings:
    config_path = config_path.resolve()
    with config_path.open("rb") as stream:
        raw = tomllib.load(stream)
    base = config_path.parent
    paths = raw.get("paths", {})
    monitor = raw.get("monitor", {})
    llm = raw.get("llm", {})
    groups = tuple(dict.fromkeys(str(value).strip() for value in monitor.get("groups", []) if str(value).strip()))
    dimensions = tuple(str(value).strip() for value in monitor.get("dimensions", []) if str(value).strip())
    sender_name_config = monitor.get("sender_names", {})
    if not isinstance(sender_name_config, dict):
        raise ValueError("monitor.sender_names 必须是原始昵称到显示昵称的映射表")
    if sender_name_config:
        raise ValueError("昵称映射必须按群配置，请将 monitor.sender_names 移到 monitor.group_sender_names.<群名>")
    group_sender_name_config = monitor.get("group_sender_names", {})
    if not isinstance(group_sender_name_config, dict):
        raise ValueError("monitor.group_sender_names 必须是群名到昵称映射表的映射")
    group_sender_names: dict[str, tuple[tuple[str, str], ...]] = {}
    for group_name, group_mapping in group_sender_name_config.items():
        if not isinstance(group_name, str) or not group_name.strip() or not isinstance(group_mapping, dict):
            raise ValueError("monitor.group_sender_names 中的群名和映射表必须有效")
        group_key = group_name.strip().casefold()
        if group_key in group_sender_names:
            raise ValueError("monitor.group_sender_names 不能包含忽略大小写后重复的群名")
        normalized_mapping: dict[str, str] = {}
        for raw_name, display_name in group_mapping.items():
            if (not isinstance(raw_name, str) or not raw_name.strip()
                    or not isinstance(display_name, str) or not display_name.strip()):
                raise ValueError("群聊昵称和统一称呼必须是非空字符串")
            key = raw_name.strip().casefold()
            value = display_name.strip()
            if key in normalized_mapping and normalized_mapping[key] != value:
                raise ValueError("同一群内忽略大小写后的昵称不能指向不同的人")
            normalized_mapping[key] = value
        group_sender_names[group_key] = tuple(normalized_mapping.items())
    group_member_context_config = monitor.get("group_member_context", {})
    if not isinstance(group_member_context_config, dict):
        raise ValueError("monitor.group_member_context 必须是群名到成员背景的映射")
    group_member_context: dict[str, tuple[tuple[str, str], ...]] = {}
    for group_name, members in group_member_context_config.items():
        if not isinstance(group_name, str) or not group_name.strip() or not isinstance(members, dict):
            raise ValueError("monitor.group_member_context 中的群名和成员映射必须有效")
        group_key = group_name.strip().casefold()
        if group_key in group_member_context:
            raise ValueError("monitor.group_member_context 不能包含忽略大小写后重复的群名")
        normalized_members: dict[str, str] = {}
        for display_name, context in members.items():
            if (not isinstance(display_name, str) or not display_name.strip()
                    or not isinstance(context, str) or not context.strip()):
                raise ValueError("成员统一称呼和背景说明必须是非空字符串")
            key = display_name.strip().casefold()
            value = context.strip()
            if key in normalized_members and normalized_members[key] != value:
                raise ValueError("同一群内成员背景不能互相冲突")
            normalized_members[key] = value
        group_member_context[group_key] = tuple(normalized_members.items())
    if not groups or any("把这里改成" in value for value in groups):
        raise ValueError("请在 config.toml 的 monitor.groups 中填写准确的群聊名称")
    if not dimensions:
        raise ValueError("请在 monitor.dimensions 中至少配置一个纪要维度")
    period_hours = int(monitor.get("period_hours", 24))
    poll_seconds = int(monitor.get("poll_seconds", 5))
    stable_seconds = int(monitor.get("stable_seconds", 3))
    timeout = int(llm.get("timeout_seconds", 180))
    if period_hours <= 0 or poll_seconds <= 0 or stable_seconds < 0 or timeout <= 0:
        raise ValueError("period_hours、poll_seconds、timeout_seconds 必须为正数，stable_seconds 不能小于 0")
    url = str(llm.get("url", "http://127.0.0.1:11434/api/chat"))
    allow_remote = bool(llm.get("allow_remote", False))
    provider = str(llm.get("provider", "ollama")).strip().casefold()
    if provider not in {"ollama", "codex"}:
        raise ValueError("llm.provider 必须为 ollama 或 codex")
    if provider == "codex":
        if not allow_remote:
            raise ValueError("Codex CLI 会使用现有服务配置发送聊天内容，请显式设置 llm.allow_remote = true")
    else:
        validate_endpoint(url, allow_remote)
    # ZIP filenames are display hints, so monitored imports require a user's
    # explicit filename-to-allowlisted-group mapping rather than guessing.
    bridge_groups = raw.get("bridge", {}).get("group_by_filename", {})
    if not isinstance(bridge_groups, dict):
        raise ValueError("bridge.group_by_filename 必须是文件名到群名的映射表")
    allowed = {group.casefold(): group for group in groups}
    mapped: dict[str, str] = {}
    for filename, group in bridge_groups.items():
        if (not filename or "/" in filename or "\\" in filename
                or Path(filename).suffix.casefold() != ".zip"):
            raise ValueError("bridge.group_by_filename 的键必须是 ZIP 文件名，不含目录")
        if not isinstance(group, str) or group.casefold() not in allowed:
            raise ValueError("bridge.group_by_filename 的群名必须已列入 monitor.groups")
        key = filename.casefold()
        if key in mapped:
            raise ValueError("bridge.group_by_filename 不能包含忽略大小写后重复的文件名")
        mapped[key] = allowed[group.casefold()]
    return Settings(
        input_dir=_path(base, str(paths.get("input_dir", "inbox"))),
        output_dir=_path(base, str(paths.get("output_dir", "minutes"))),
        database=_path(base, str(paths.get("database", "data/messages.sqlite3"))),
        groups=groups,
        dimensions=dimensions,
        period_hours=period_hours,
        poll_seconds=poll_seconds,
        stable_seconds=stable_seconds,
        llm_url=url,
        llm_model=str(llm.get("model", "gpt-6.1-sol" if provider == "codex" else "qwen2.5:7b")),
        llm_timeout=timeout,
        allow_remote=allow_remote,
        bridge_group_by_filename=tuple(mapped.items()),
        llm_provider=provider,
        codex_executable=str(llm.get("codex_executable", "codex")),
        group_sender_names=tuple(group_sender_names.items()),
        group_member_context=tuple(group_member_context.items()),
    )


def _safe_name(value: str) -> str:
    safe = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", value).strip(" .")
    return (safe or "group")[:80]


def _display_sender(
    sender: str,
    group: str | None = None,
    group_sender_names: tuple[tuple[str, tuple[tuple[str, str], ...]], ...] = (),
) -> str:
    normalized = sender.strip().casefold()
    names = dict(dict(group_sender_names).get(group.strip().casefold(), ())) if group else {}
    return names.get(normalized, sender)


def _member_context_for_group(
    group: str,
    group_member_context: tuple[tuple[str, tuple[tuple[str, str], ...]], ...],
    group_sender_names: tuple[tuple[str, tuple[tuple[str, str], ...]], ...] = (),
) -> tuple[str, ...]:
    members = dict(group_member_context).get(group.strip().casefold(), ())
    context = tuple(f"{name}：{details}" for name, details in members)
    aliases = dict(dict(group_sender_names).get(group.strip().casefold(), ()))
    if aliases:
        context += (
            "昵称词典（别称→统一称呼；仅在上下文明确指向该人时使用，不对原文做全文替换）："
            + json.dumps(aliases, ensure_ascii=False),
        )
    return context


def _write_minutes(settings: Settings, summarizer: OllamaSummarizer | CodexSummarizer, store: MessageStore, key: tuple[str, datetime]) -> None:
    group, start = key
    messages = store.messages_for_period(group, start, settings.period_hours)
    if not messages:
        return
    end = start + timedelta(hours=settings.period_hours)
    display_messages = [
        replace(message, sender=_display_sender(
            message.sender, group, settings.group_sender_names,
        ))
        for message in messages
    ]
    content = plain_text(summarizer.summarize(
        group, start, settings.period_hours, settings.dimensions, display_messages,
        group_context=_member_context_for_group(
            group, settings.group_member_context, settings.group_sender_names,
        ),
    ))
    settings.output_dir.mkdir(parents=True, exist_ok=True)
    filename = f"{_safe_name(group)}_{start:%Y%m%d_%H%M}.txt"
    target = settings.output_dir / filename
    updated = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S %z")
    header = (
        f"群聊回顾｜{group}｜{start:%Y-%m-%d %H:%M}—{end:%Y-%m-%d %H:%M}"
    )
    preface = (
        f"消息数：{len(messages)}\n"
        f"更新时间：{updated}"
    )
    document = format_paged_minutes(
        header,
        content,
        preface=preface,
        award_period=(start, end),
    )
    temporary = target.with_suffix(target.suffix + ".tmp")
    temporary.write_text(document, encoding="utf-8")
    temporary.replace(target)
    print(f"纪要已更新：{target.name}（{len(messages)} 条消息）")


def _process_file(path: Path, settings: Settings, store: MessageStore, summarizer: OllamaSummarizer | CodexSummarizer) -> str:
    stat = path.stat()
    zip_group = None
    if path.suffix.casefold() == ".zip":
        mappings = {name.casefold(): group for name, group in settings.bridge_group_by_filename}
        zip_group = mappings.get(path.name.casefold())
        if zip_group is None or zip_group.casefold() not in {name.casefold() for name in settings.groups}:
            print(f"跳过 {path.name}：请先在 bridge.group_by_filename 中映射到白名单群名")
            return "invalid"
    try:
        messages = list(read_messages(path, zip_group_name=zip_group))
    except (OSError, UnicodeError, ImportFormatError) as exc:
        print(f"跳过 {path.name}：{exc}")
        return "invalid"
    if not messages and stat.st_size:
        print(f"跳过 {path.name}：未识别到消息，请检查导出格式")
        return "invalid"
    allowed = {name.casefold(): name for name in settings.groups}
    changed = store.add_messages(messages, allowed, settings.period_hours)
    if changed:
        print(f"已导入 {path.name}：更新 {len(changed)} 个群聊时间窗口")
    affected = {
        (allowed[message.group.casefold()], period_start(message.time, settings.period_hours))
        for message in messages
        if message.group.casefold() in allowed
    }
    summaries_ok = True
    for key in sorted(affected, key=lambda item: (item[0].casefold(), item[1])):
        try:
            _write_minutes(settings, summarizer, store, key)
        except RuntimeError as exc:
            print(f"生成纪要失败：{exc}")
            summaries_ok = False
    if summaries_ok:
        store.mark_file(path, stat.st_size, stat.st_mtime_ns)
        return "done"
    return "retry"


def _files(input_dir: Path) -> list[Path]:
    return sorted(
        (path for path in input_dir.iterdir() if path.is_file() and path.suffix.casefold() in SUPPORTED),
        key=lambda path: path.name.casefold(),
    )


def run(settings: Settings, once: bool) -> None:
    settings.input_dir.mkdir(parents=True, exist_ok=True)
    settings.output_dir.mkdir(parents=True, exist_ok=True)
    if settings.llm_provider == "codex":
        if not settings.allow_remote:
            raise ValueError("使用 Codex CLI 必须显式设置 llm.allow_remote = true")
        summarizer = CodexSummarizer(settings.llm_model, settings.llm_timeout, settings.codex_executable)
    elif settings.llm_provider == "ollama":
        summarizer = OllamaSummarizer(settings.llm_url, settings.llm_model, settings.llm_timeout)
    else:
        raise ValueError("llm.provider 必须为 ollama 或 codex")
    store = MessageStore(settings.database)
    pending: dict[Path, tuple[tuple[int, int], float]] = {}
    invalid: dict[Path, tuple[int, int]] = {}
    print(f"监听目录：{settings.input_dir}")
    print(f"群聊白名单：{', '.join(settings.groups)}")
    try:
        if once:
            for path in _files(settings.input_dir):
                _process_file(path, settings, store, summarizer)
            return
        while True:
            now = time.monotonic()
            paths = _files(settings.input_dir)
            present = set(paths)
            pending = {path: state for path, state in pending.items() if path in present}
            invalid = {path: signature for path, signature in invalid.items() if path in present}
            for path in paths:
                try:
                    stat = path.stat()
                except OSError:
                    continue
                signature = (stat.st_size, stat.st_mtime_ns)
                if store.file_is_current(path, *signature):
                    pending.pop(path, None)
                    invalid.pop(path, None)
                    continue
                if invalid.get(path) == signature:
                    pending.pop(path, None)
                    continue
                previous = pending.get(path)
                if previous is None or previous[0] != signature:
                    pending[path] = (signature, now)
                    continue
                if now - previous[1] >= settings.stable_seconds:
                    result = _process_file(path, settings, store, summarizer)
                    if result == "invalid":
                        invalid[path] = signature
                    else:
                        invalid.pop(path, None)
                    pending.pop(path, None)
            time.sleep(settings.poll_seconds)
    except KeyboardInterrupt:
        print("已停止监听。")
    finally:
        store.close()

