"""传输类 MCP Tools：上传、下载、获取下载链接。

安全边界：
- 上传源文件、下载落地路径都必须位于 ``transfer.download_dir``（本地授权目录）之内；
- 大文件全程流式处理，不整文件读入内存；
- 默认不覆盖已存在的目标。
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..adapters.cd2_adapter import CD2AdapterProtocol
from ..config import AppConfig
from ..core.exceptions import CD2OperationError
from ..utils.path_utils import basename_cd2_path, normalize_cd2_path, resolve_local_path
from .common import run_tool

if TYPE_CHECKING:  # pragma: no cover
    from fastmcp import FastMCP

_URL_NOTICE = (
    "该下载链接包含临时访问令牌，属于敏感信息，请勿分享或写入公开文档；"
    "有效期由 CloudDrive2 决定（expires_in 为秒，null 表示不过期）。"
)


# ---------------------------------------------------------------- 实现


def upload_file(
    adapter: CD2AdapterProtocol,
    config: AppConfig,
    local_path: str,
    cd2_dir: str,
    overwrite: bool | None = None,
) -> dict[str, Any]:
    """把本地文件分块上传到网盘目录。"""
    allowed_dir = config.transfer.download_dir
    source = resolve_local_path(local_path, allowed_dir, must_exist=True, must_be_file=True)
    destination_dir = normalize_cd2_path(cd2_dir)
    effective_overwrite = config.transfer.overwrite if overwrite is None else bool(overwrite)

    result = adapter.upload_file(source, destination_dir, overwrite=effective_overwrite)
    return {
        "local_path": result.local_path,
        "cd2_path": result.cd2_path,
        "size": result.bytes_text,
        "bytes_transferred": result.bytes_transferred,
        "duration_seconds": result.duration_seconds,
        "overwritten": result.overwritten,
        "note": (
            "上传通过 CloudDrive2 分块写入完成，可在 cd2_list_tasks 中查看后台任务进度。"
        ),
    }


def download_file(
    adapter: CD2AdapterProtocol,
    config: AppConfig,
    cd2_path: str,
    local_path: str | None = None,
    overwrite: bool | None = None,
) -> dict[str, Any]:
    """把网盘文件流式下载到本地授权目录。"""
    target = normalize_cd2_path(cd2_path)
    if target == "/":
        raise CD2OperationError("不能下载根目录。", detail="请指定具体的文件路径。")

    allowed_dir = config.transfer.download_dir
    if local_path:
        destination = resolve_local_path(local_path, allowed_dir)
    else:
        name = basename_cd2_path(target)
        destination = resolve_local_path(Path(allowed_dir) / name, allowed_dir)

    effective_overwrite = config.transfer.overwrite if overwrite is None else bool(overwrite)

    result = adapter.download_file(target, destination, overwrite=effective_overwrite)
    return {
        "cd2_path": result.cd2_path,
        "local_path": result.local_path,
        "size": result.bytes_text,
        "bytes_transferred": result.bytes_transferred,
        "duration_seconds": result.duration_seconds,
        "overwritten": result.overwritten,
        "note": "文件已完整落盘；若中途失败会清理 .part 临时文件，不会留下半成品。",
    }


def get_download_url(adapter: CD2AdapterProtocol, cd2_path: str) -> dict[str, Any]:
    """获取 CD2 签发的下载地址。"""
    target = normalize_cd2_path(cd2_path)
    if target == "/":
        raise CD2OperationError("根目录没有下载地址。", detail="请指定具体的文件路径。")
    download_target = adapter.get_download_url(target)
    return {
        "cd2_path": target,
        "url": download_target.url,
        "is_direct": download_target.is_direct,
        "expires_in": download_target.expires_in,
        "headers": download_target.headers,
        "notice": _URL_NOTICE,
    }


# ---------------------------------------------------------------- 注册


def register(mcp: "FastMCP", adapter: CD2AdapterProtocol, config: AppConfig) -> None:
    """注册传输类工具。"""
    allowed_dir = config.transfer.download_dir

    @mcp.tool(
        name="cd2_upload_file",
        description=(
            "把 Windows 本地文件上传到 CloudDrive2 的指定目录（1MiB 分块流式写入，支持大文件）。"
            f"出于安全考虑，local_path 必须位于授权目录 {allowed_dir} 之内（可用绝对路径或相对该目录的路径）。"
            "cd2_dir 为网盘目标目录，必须已存在。目标同名文件默认拒绝覆盖，除非 overwrite=true。"
        ),
    )
    def cd2_upload_file(
        local_path: str,
        cd2_dir: str,
        overwrite: bool | None = None,
    ) -> dict[str, Any]:
        return run_tool(
            "cd2_upload_file",
            f"{local_path} -> {cd2_dir}",
            lambda: upload_file(adapter, config, local_path, cd2_dir, overwrite),
        )

    @mcp.tool(
        name="cd2_download_file",
        description=(
            "把 CloudDrive2 上的文件下载到 Windows 本地（流式落盘，支持大文件）。"
            f"local_path 可省略（默认保存到 {allowed_dir}/原文件名），但必须位于该授权目录之内。"
            "本地同名文件默认拒绝覆盖，除非 overwrite=true。"
            "失败时会清理 .part 临时文件并给出明确原因（文件不存在/权限不足/网络中断）。"
        ),
    )
    def cd2_download_file(
        cd2_path: str,
        local_path: str | None = None,
        overwrite: bool | None = None,
    ) -> dict[str, Any]:
        return run_tool(
            "cd2_download_file",
            f"{cd2_path} -> {local_path or '(默认目录)'}",
            lambda: download_file(adapter, config, cd2_path, local_path, overwrite),
        )

    @mcp.tool(
        name="cd2_get_download_url",
        description=(
            "获取 CloudDrive2 为某个文件签发的 HTTP 下载链接（不下载文件本身）。"
            "适合需要把链接交给其它下载工具或做临时分享的场景。"
            "返回内容包含临时令牌，属于敏感信息。"
        ),
    )
    def cd2_get_download_url(cd2_path: str) -> dict[str, Any]:
        return run_tool(
            "cd2_get_download_url",
            cd2_path,
            lambda: get_download_url(adapter, cd2_path),
        )
