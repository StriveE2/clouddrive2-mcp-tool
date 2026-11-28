"""stdio 端到端冒烟：验证进程能启动、stdout 只输出 MCP 协议帧。

这是本项目最容易出事的约束（日志污染 stdout 会导致 MCP 客户端直接断开），
因此用真实子进程 + JSON-RPC 握手来验证，而不是只做单元测试。

注意：这里刻意**保持 stdin 打开**直到收到响应，与真实 MCP 客户端行为一致；
如果写完后立刻关闭 stdin，进程可能在任何等待队列中的请求处理完之前就退出。
"""

from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
from pathlib import Path

import pytest
import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[1]
RESPONSE_TIMEOUT = 60


def _write_config(tmp_path: Path) -> Path:
    config = {
        "clouddrive2": {"host": "127.0.0.1:19798", "username": "", "password": ""},
        "server": {"name": "CD2 Test Server", "transport": "stdio"},
        "transfer": {"download_dir": str(tmp_path / "downloads"), "overwrite": False},
        "logging": {"level": "DEBUG", "file": str(tmp_path / "logs" / "app.log")},
    }
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(config, allow_unicode=True), encoding="utf-8")
    return path


def _pump(stream, sink: "queue.Queue[str]") -> None:
    for line in iter(stream.readline, ""):
        sink.put(line)


def test_stdio_stdout_is_pure_jsonrpc(tmp_path: Path) -> None:
    config_path = _write_config(tmp_path)
    env = dict(os.environ)
    env["CD2_CONFIG"] = str(config_path)
    env["PYTHONIOENCODING"] = "utf-8"
    env.pop("CD2_PASSWORD", None)

    messages = [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "pytest", "version": "0.0.0"},
            },
        },
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
    ]

    process = subprocess.Popen(
        [sys.executable, "-m", "cd2_assistant.main", "--config", str(config_path)],
        cwd=str(PROJECT_ROOT),
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
    )

    stdout_queue: "queue.Queue[str]" = queue.Queue()
    stderr_lines: list[str] = []
    threading.Thread(target=_pump, args=(process.stdout, stdout_queue), daemon=True).start()
    threading.Thread(
        target=lambda: stderr_lines.extend(process.stderr.readlines()), daemon=True
    ).start()

    parsed: list[dict] = []
    try:
        assert process.stdin is not None
        for message in messages:
            process.stdin.write(json.dumps(message) + "\n")
            process.stdin.flush()

        deadline_reached = False
        while not any(item.get("id") == 2 for item in parsed):
            try:
                line = stdout_queue.get(timeout=RESPONSE_TIMEOUT)
            except queue.Empty:
                deadline_reached = True
                break
            if not line.strip():
                continue
            try:
                parsed.append(json.loads(line))
            except json.JSONDecodeError as exc:
                pytest.fail(
                    "stdout 出现非 JSON 内容（日志污染协议流）："
                    f"{line!r} ({exc})\nstderr={''.join(stderr_lines)!r}"
                )

        assert not deadline_reached, (
            f"等待 tools/list 响应超时；已收到 {parsed}\nstderr={''.join(stderr_lines)!r}"
        )
    finally:
        try:
            if process.stdin is not None:
                process.stdin.close()
        except OSError:  # pragma: no cover
            pass
        process.terminate()
        try:
            process.wait(timeout=15)
        except subprocess.TimeoutExpired:  # pragma: no cover
            process.kill()

    assert any(item.get("id") == 1 for item in parsed), f"未收到 initialize 响应：{parsed}"

    tool_response = next(item for item in parsed if item.get("id") == 2)
    tool_names = {tool["name"] for tool in tool_response["result"]["tools"]}
    assert len(tool_names) == 14, f"工具数量不符：{sorted(tool_names)}"
    assert "cd2_delete_file" in tool_names
    assert "cd2_upload_file" in tool_names

    # 日志应当落在文件里，而不是 stdout
    log_file = tmp_path / "logs" / "app.log"
    assert log_file.exists(), "未按配置创建日志文件"
    assert "MCP 服务已装配" in log_file.read_text(encoding="utf-8")
