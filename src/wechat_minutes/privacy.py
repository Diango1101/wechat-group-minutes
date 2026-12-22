from __future__ import annotations

import csv
import os
from pathlib import Path
import re
import subprocess


def _current_user_sid() -> str:
    if os.name != "nt":
        return ""
    try:
        result = subprocess.run(
            ["whoami.exe", "/user", "/fo", "csv", "/nh"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="strict",
            shell=False,
            check=False,
            timeout=10,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
    except (OSError, subprocess.TimeoutExpired, UnicodeError):
        raise RuntimeError("无法确认当前 Windows 用户，已停止写入私有文件") from None
    if result.returncode != 0:
        raise RuntimeError("无法确认当前 Windows 用户，已停止写入私有文件")
    try:
        row = next(csv.reader(result.stdout.splitlines()))
        sid = row[1].strip()
    except (IndexError, StopIteration, csv.Error):
        raise RuntimeError("无法确认当前 Windows 用户，已停止写入私有文件") from None
    if not re.fullmatch(r"S-1-(?:\d+-)+\d+", sid):
        raise RuntimeError("无法确认当前 Windows 用户，已停止写入私有文件")
    return sid


def apply_private_acl(path: Path, *, directory: bool) -> None:
    if os.name != "nt":
        os.chmod(path, 0o700 if directory else 0o600)
        return
    sid = _current_user_sid()
    executable = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "icacls.exe"
    inheritance = "(OI)(CI)" if directory else ""
    try:
        result = subprocess.run(
            [
                str(executable), str(path), "/inheritance:r", "/grant:r",
                f"*{sid}:{inheritance}F", f"*S-1-5-18:{inheritance}F", "/Q",
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            shell=False,
            check=False,
            timeout=15,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise RuntimeError("无法设置私有文件权限") from None
    if result.returncode != 0:
        raise RuntimeError("无法设置私有文件权限")
