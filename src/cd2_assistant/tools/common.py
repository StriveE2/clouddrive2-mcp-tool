"""工具层公共设施：统一日志、错误包装、结果整形。

所有 MCP Tool 都通过 :func:`run_tool` 执行，保证：

- 成功/失败都有统一的 ``ok`` 字段与结构化错误；
- 每次调用都记录 ``tool / target / elapsed / status``，且**绝不写入敏感信息**；
- 任何异常都不会以堆栈形式抛给 AI 客户端。
"""

from __future__ import annotations

import time
from typing import Any, Callable, Sequence

from ..adapters.cd2_adapter import FileEntry
from ..core.exceptions import CD2AssistantError, to_error_payload
from ..utils.logger import get_logger

logger = get_logger("tools")


def run_tool(
    tool_name: str,
    target: str,
    func: Callable[[], dict[str, Any]],
) -> dict[str, Any]:
    """执行工具实现并统一处理日志与异常。

    :param tool_name: MCP Tool 名称（英文 snake_case）
    :param target: 操作目标的简短描述（路径 / 关键词），仅用于日志
    :param func: 无参可调用对象，返回结果字典
    """
    started = time.perf_counter()
    try:
        payload = func()
    except CD2AssistantError as exc:
        elapsed_ms = (time.perf_counter() - started) * 1000
        logger.warning(
            "tool=%s target=%s elapsed=%.0fms status=error type=%s message=%s",
            tool_name,
            target or "-",
            elapsed_ms,
            exc.code,
            exc.message,
        )
        return {"ok": False, "tool": tool_name, "error": exc.to_dict()}
    except Exception as exc:  # 兜底：不向客户端抛栈
        elapsed_ms = (time.perf_counter() - started) * 1000
        logger.exception(
            "tool=%s target=%s elapsed=%.0fms status=exception", tool_name, target or "-", elapsed_ms
        )
        return {
            "ok": False,
            "tool": tool_name,
            "error": to_error_payload(exc, action=tool_name),
        }

    elapsed_ms = (time.perf_counter() - started) * 1000
    payload.setdefault("ok", True)
    payload.setdefault("tool", tool_name)
    logger.info(
        "tool=%s target=%s elapsed=%.0fms status=ok",
        tool_name,
        target or "-",
        elapsed_ms,
    )
    return payload


def sort_entries(entries: Sequence[FileEntry]) -> list[FileEntry]:
    """目录优先、再按名称排序，便于大模型阅读。"""
    return sorted(entries, key=lambda item: (not item.is_dir, item.name.casefold()))


def entries_payload(
    entries: Sequence[FileEntry],
    *,
    truncated: bool,
    limit_hint: str | None = None,
) -> dict[str, Any]:
    """把条目列表整形成 MCP 返回结构。"""
    ordered = sort_entries(entries)
    payload: dict[str, Any] = {
        "count": len(ordered),
        "truncated": truncated,
        "entries": [entry.model_dump() for entry in ordered],
    }
    if truncated:
        payload["note"] = limit_hint or (
            "结果已按数量上限截断，仅返回前若干条；可提高 max_entries 或缩小搜索范围。"
        )
    return payload


def entry_summary(entry: FileEntry) -> dict[str, Any]:
    """单条目摘要（用于操作结果回显）。"""
    return {
        "name": entry.name,
        "path": entry.path,
        "type": "目录" if entry.is_dir else "文件",
        "size": entry.size_text,
        "modified": entry.modified,
    }
