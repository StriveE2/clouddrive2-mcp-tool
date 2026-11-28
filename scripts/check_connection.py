"""连通性自检：一条命令验证「配置 → 认证 → 列目录 → 空间 → 任务」。

用法::

    .venv\\Scripts\\python.exe scripts\\check_connection.py
    .venv\\Scripts\\python.exe scripts\\check_connection.py --path /115

只做**只读**操作，不会创建、修改或删除任何文件；适合装完环境后第一次验证，
以及排查"客户端连不上 / 工具报错"时使用。
"""

from __future__ import annotations

import argparse
import sys

from cd2_assistant.config import load_config
from cd2_assistant.core.exceptions import CD2AssistantError
from cd2_assistant.server import build_adapter
from cd2_assistant.utils.logger import setup_logging, shutdown_logging

MAX_PREVIEW = 10


def _print_entries(entries, truncated: bool) -> None:
    if not entries:
        print("    （空目录，或当前账号无权查看）")
        return
    for entry in entries[:MAX_PREVIEW]:
        kind = "目录" if entry.is_dir else "文件"
        size = "-" if entry.is_dir else entry.size_text
        print(f"    - [{kind}] {entry.name}  {size}  {entry.modified}")
    if len(entries) > MAX_PREVIEW:
        print(f"    ... 另有 {len(entries) - MAX_PREVIEW} 项未显示")
    if truncated:
        print("    （结果已按上限截断）")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="CloudDrive2 MCP Tool 连通性自检")
    parser.add_argument("--config", "-c", default=None, help="配置文件路径（默认 config/config.yaml）")
    parser.add_argument("--path", "-p", default="/", help="用于试列目录的云盘路径（默认 /）")
    args = parser.parse_args(argv)

    try:
        config = load_config(args.config)
    except CD2AssistantError as exc:
        print(f"[配置错误] {exc.message}", file=sys.stderr)
        if exc.detail:
            print(exc.detail, file=sys.stderr)
        return 2

    setup_logging(config.logging)
    print("=" * 60)
    print("CloudDrive2 MCP Tool 连通性自检")
    print("=" * 60)
    print(f"配置文件 : {config.config_path}")
    print(f".env     : {config.dotenv_path or '（未使用）'}")
    print(f"CD2 地址 : {config.clouddrive2.host}")
    print(f"认证方式 : {config.clouddrive2.auth_mode}")
    print(f"下载目录 : {config.transfer.download_dir}")
    print("-" * 60)

    adapter, manager = build_adapter(config)
    failures = 0

    try:
        # 1. 连接状态
        try:
            status = adapter.get_status()
            system = status.get("system", {})
            print("[1/4] 连接与认证")
            print(f"    已连接     : {status.get('connected')}")
            print(f"    已认证     : {status.get('authenticated')}")
            print(f"    CD2 就绪   : {system.get('system_ready')}")
            print(f"    已登录云盘 : {system.get('login')}（用户：{system.get('user') or '-'}）")
            if status.get("capabilities"):
                print(f"    服务能力   : {status['capabilities']}")
        except CD2AssistantError as exc:
            failures += 1
            print("[1/4] 连接与认证 —— 失败")
            print(f"    {exc.message}")
            if exc.detail:
                print(f"    详情：{exc.detail}")

        # 2. 列目录
        try:
            entries, truncated = adapter.list_entries(args.path, max_entries=20)
            print(f"[2/4] 列目录 {args.path}（共 {len(entries)} 项）")
            _print_entries(entries, truncated)
        except CD2AssistantError as exc:
            failures += 1
            print(f"[2/4] 列目录 {args.path} —— 失败")
            print(f"    {exc.message}")

        # 3. 存储空间
        try:
            space = adapter.get_space("/")
            print("[3/4] 存储空间 /")
            print(
                f"    总容量 {space.total_text} / 已用 {space.used_text}"
                f" / 可用 {space.free_text}（{space.used_percent}%）"
            )
        except CD2AssistantError as exc:
            failures += 1
            print("[3/4] 存储空间 —— 失败")
            print(f"    {exc.message}")

        # 4. 任务
        try:
            tasks = adapter.list_tasks("all", 5)
            counts = tasks.get("counts", {})
            print("[4/4] 任务")
            print(
                f"    下载 {counts.get('downloads', 0)} · 上传 {counts.get('uploads', 0)}"
                f" · 复制 {counts.get('copy_tasks', 0)}（CD2 版本 {counts.get('cd2_version') or '-'}）"
            )
        except CD2AssistantError as exc:
            failures += 1
            print("[4/4] 任务 —— 失败")
            print(f"    {exc.message}")
    finally:
        manager.close()
        shutdown_logging()

    print("-" * 60)
    if failures:
        print(f"结果：{failures} 项失败，请按上面的提示排查（详见 docs/FAQ.md）")
        return 1
    print("结果：全部通过 ✅  可以把 MCP 配置加到 AI 客户端了")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
