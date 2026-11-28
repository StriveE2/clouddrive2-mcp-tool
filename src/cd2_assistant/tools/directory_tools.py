"""目录类 MCP Tools：创建文件夹、删除（含预览与二次确认）。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from ..adapters.cd2_adapter import CD2AdapterProtocol
from ..config import AppConfig
from ..core.exceptions import CD2FileNotFoundError, CD2OperationError
from ..utils.path_utils import ensure_deletable, normalize_cd2_path
from .common import entry_summary, run_tool

if TYPE_CHECKING:  # pragma: no cover
    from fastmcp import FastMCP

_RISK_NOTICE = (
    "删除操作具有不可逆风险：CloudDrive2 会尝试放入云盘回收站，"
    "但回收站是否可用、保留多久取决于具体云盘；永久删除无法恢复。"
)


# ---------------------------------------------------------------- 实现


def create_folder(
    adapter: CD2AdapterProtocol,
    parent_path: str,
    folder_name: str,
) -> dict[str, Any]:
    """在指定父目录下创建单层文件夹。"""
    parent = normalize_cd2_path(parent_path)
    entry = adapter.create_folder(parent, folder_name)
    return {
        "parent_path": parent,
        "folder": entry.model_dump(),
        "note": "本工具只创建单层目录，不会自动创建多级父目录。",
    }


def delete_entry(
    adapter: CD2AdapterProtocol,
    path: str,
    *,
    confirm: bool = False,
    permanent: bool = False,
) -> dict[str, Any]:
    """删除文件或目录。

    ``confirm=False``（默认）时只做预览与风险提示，不执行任何写操作，
    这是防止 AI 误删的最后一道闸门。
    """
    target = ensure_deletable(path)

    entry = adapter.get_entry(target)
    if entry is None:
        raise CD2FileNotFoundError(
            f"要删除的目标不存在：{target}",
            detail="请先用 cd2_list_files 或 cd2_get_file_info 确认路径。",
        )

    if permanent and not entry.can_delete_permanently:
        raise CD2OperationError(
            f"当前云盘不支持永久删除：{target}",
            detail="CloudDrive2 仅对部分云盘（如阿里云盘）开放永久删除，请去掉 permanent 参数。",
        )

    if not confirm:
        return {
            "confirmed": False,
            "preview": True,
            "will_delete": target,
            "permanent": bool(permanent),
            "target": entry_summary(entry),
            "risk": _RISK_NOTICE,
            "next_step": (
                "请先向用户确认，再以相同参数并传 confirm=true 重新调用本工具以真正执行删除。"
            ),
        }

    adapter.delete(target, permanent=permanent)
    return {
        "confirmed": True,
        "deleted": target,
        "permanent": bool(permanent),
        "target": entry_summary(entry),
        "note": _RISK_NOTICE,
    }


# ---------------------------------------------------------------- 注册


def register(mcp: "FastMCP", adapter: CD2AdapterProtocol, config: AppConfig) -> None:
    """注册目录类工具。"""
    _ = config  # 保持与其他注册函数一致的签名

    @mcp.tool(
        name="cd2_create_folder",
        description=(
            "在 CloudDrive2 的指定父目录下创建单层文件夹。"
            "parent_path 为父目录（必须已存在），folder_name 为新目录名（不能包含 / 或 \\ 等字符）。"
            "若同名目录已存在会直接报错，不会复用或覆盖。"
        ),
    )
    def cd2_create_folder(parent_path: str, folder_name: str) -> dict[str, Any]:
        return run_tool(
            "cd2_create_folder",
            f"{parent_path}/{folder_name}",
            lambda: create_folder(adapter, parent_path, folder_name),
        )

    @mcp.tool(
        name="cd2_delete_file",
        description=(
            "删除 CloudDrive2 上的文件或目录。**高风险、不可逆**。"
            "默认 confirm=false，只会返回预览信息和风险提示，不会真正删除；"
            "必须先向用户确认，再以 confirm=true 调用才会执行。"
            "禁止删除根目录 / 与云盘挂载根（如 /115），层级为 1 的路径会被强制拦截。"
            "permanent=true 表示永久删除（不经过回收站），仅部分云盘支持。"
        ),
    )
    def cd2_delete_file(
        path: str,
        confirm: bool = False,
        permanent: bool = False,
    ) -> dict[str, Any]:
        return run_tool(
            "cd2_delete_file",
            f"{path} confirm={confirm} permanent={permanent}",
            lambda: delete_entry(adapter, path, confirm=confirm, permanent=permanent),
        )
