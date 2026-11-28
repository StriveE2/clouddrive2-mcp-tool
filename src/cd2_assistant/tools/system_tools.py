"""系统类 MCP Tools：连接状态、系统信息、存储空间、任务查询。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Literal

from ..adapters.cd2_adapter import CD2AdapterProtocol, TaskKind
from ..config import AppConfig
from ..utils.path_utils import normalize_cd2_path
from .common import run_tool

if TYPE_CHECKING:  # pragma: no cover
    from fastmcp import FastMCP


# ---------------------------------------------------------------- 实现


def get_status(adapter: CD2AdapterProtocol) -> dict[str, Any]:
    """连接状态 + 系统信息 + 服务能力。"""
    payload = adapter.get_status()
    system = payload.get("system") or {}
    if not system.get("system_ready", False):
        payload["note"] = (
            "CloudDrive2 在线但系统未就绪，可能正在登录云盘或初始化缓存；"
            "此时部分文件操作可能失败。"
        )
    elif not system.get("login", False):
        payload["note"] = (
            "CloudDrive2 在线但未登录云盘账号（CloudDrive2 自身的云盘登录状态），"
            "可先在官方客户端完成登录。"
        )
    return payload


def get_system_info(adapter: CD2AdapterProtocol) -> dict[str, Any]:
    """仅返回 CloudDrive2 系统信息（免认证接口）。"""
    return {"system": adapter.get_system_info()}


def get_space_info(adapter: CD2AdapterProtocol, path: str = "/") -> dict[str, Any]:
    """存储空间。"""
    target = normalize_cd2_path(path)
    space = adapter.get_space(target)
    payload = space.model_dump()
    if space.total <= 0:
        payload["note"] = (
            "CloudDrive2 返回的总容量为 0，通常是该路径未挂载云盘，或云盘未就绪。"
        )
    return payload


def list_tasks(
    adapter: CD2AdapterProtocol,
    kind: TaskKind = "all",
    limit: int = 50,
) -> dict[str, Any]:
    """上传/下载/复制任务。"""
    payload = adapter.list_tasks(kind, limit)
    counts = payload.get("counts") or {}
    if kind == "all" and not any(
        counts.get(key, 0) for key in ("downloads", "uploads", "copy_tasks")
    ):
        payload["note"] = "当前没有正在进行的下载、上传或复制任务。"
    return payload


# ---------------------------------------------------------------- 注册


def register(mcp: "FastMCP", adapter: CD2AdapterProtocol, config: AppConfig) -> None:
    """注册系统类工具。"""
    _ = config

    @mcp.tool(
        name="cd2_get_status",
        description=(
            "查看 CloudDrive2 连接状态：是否可连通、是否已认证、CloudDrive2 自身是否就绪/已登录，"
            "以及服务能力（是否支持重启/更新等）。排查“连不上”“没反应”时优先调用本工具。"
        ),
    )
    def cd2_get_status() -> dict[str, Any]:
        return run_tool("cd2_get_status", adapter.address, lambda: get_status(adapter))

    @mcp.tool(
        name="cd2_get_system_info",
        description="获取 CloudDrive2 进程的基础系统信息（登录状态、用户名、就绪状态、错误消息）。只读。",
    )
    def cd2_get_system_info() -> dict[str, Any]:
        return run_tool("cd2_get_system_info", adapter.address, lambda: get_system_info(adapter))

    @mcp.tool(
        name="cd2_get_space_info",
        description=(
            "查询 CloudDrive2 指定路径的存储空间：总容量、已用、可用与使用百分比。"
            "path 通常是根目录 / 或某个云盘挂载点（如 /115）。只读。"
        ),
    )
    def cd2_get_space_info(path: str = "/") -> dict[str, Any]:
        return run_tool("cd2_get_space_info", path, lambda: get_space_info(adapter, path))

    @mcp.tool(
        name="cd2_list_tasks",
        description=(
            "查询 CloudDrive2 的上传/下载/复制任务：数量汇总 + 明细（目标路径、大小、进度、速度、错误）。"
            "kind 可选 all/download/upload/copy，limit 控制每类返回条数（最大 200）。只读，不会取消或暂停任务。"
        ),
    )
    def cd2_list_tasks(
        kind: Literal["all", "download", "upload", "copy"] = "all",
        limit: int = 50,
    ) -> dict[str, Any]:
        return run_tool(
            "cd2_list_tasks",
            f"kind={kind} limit={limit}",
            lambda: list_tasks(adapter, kind, limit),
        )
