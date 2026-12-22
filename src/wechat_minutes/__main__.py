from __future__ import annotations

import argparse
from pathlib import Path
import sys

from .app import load_settings, run


def main() -> int:
    parser = argparse.ArgumentParser(description="从本地聊天导出文件生成群聊纪要")
    parser.add_argument("--config", type=Path, default=Path("config.toml"))
    parser.add_argument("--once", action="store_true", help="处理当前目录中的文件后退出")
    args = parser.parse_args()
    try:
        settings = load_settings(args.config)
        run(settings, args.once)
    except (OSError, ValueError) as exc:
        print(f"配置或运行错误：{exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

