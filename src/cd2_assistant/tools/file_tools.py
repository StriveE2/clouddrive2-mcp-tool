"""文件类 MCP Tools：列目录、搜索、文件信息、移动、复制。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Sequence

from ..adapters.cd2_adapter import CD2AdapterProtocol
from ..config import AppConfig
from ..core.exceptions import CD2AssistantError, CD2OperationError
from ..utils.path_utils import normalize_cd2_path
from .common import entries_payload, run_tool

if TYPE_CHECKING:  # pragma: no cover
    from fastmcp import FastMCP


# ---------------------------------------------------------------- 实现


def list_files(
    adapter: CD2AdapterProtocol,
    path: str = "/",
    max_entries: int = 200,
) -> dict[str, Any]:
    """列出目录内容。"""
    target = normalize_cd2_path(path)
    entries, truncated = adapter.list_entries(target, max_entries)
    payload = entries_payload(entries, truncated=truncated)
    payload["path"] = target
    if not entries:
        payload["note"] = "该目录为空，或当前账号无权查看其内容。"
    return payload


def search_files(
    adapter: CD2AdapterProtocol,
    keyword: str,
    path: str = "/",
    fuzzy: bool = False,
    max_entries: int = 200,
) -> dict[str, Any]:
    """按文件名关键词搜索。"""
    term = str(keyword or "").strip()
    if not term:
        raise CD2OperationError("搜索关键词不能为空。", detail="请提供文件名的一部分，例如“电影”。")
    target = normalize_cd2_path(path)
    entries, truncated = adapter.search(target, term, fuzzy=fuzzy, max_entries=max_entries)
    payload = entries_payload(
        entries,
        truncated=truncated,
        limit_hint=(
            "搜索结果较多，仅返回前若干条。请使用更精确的关键词，"
            "或提高 max_entries（上限受配置限制）。"
        ),
    )
    payload["path"] = target
    payload["keyword"] = term
    payload["fuzzy"] = bool(fuzzy)
    if not entries:
        payload["note"] = _empty_search_note(adapter, target, term)
    return payload


def _empty_search_note(adapter: CD2AdapterProtocol, target: str, term: str) -> str:
    """搜索无结果时的提示；若该路径被标记为不可搜索则补充原因。

    单独查询一次起始目录的能力标记：只有当 CloudDrive2 明确给出
    ``canSearch=false`` 时才追加解释，避免把"关键词没命中"误判为"不支持搜索"。
    """
    base = (
        f"在 {target} 下没有找到名称包含“{term}”的文件。"
        "可尝试更换关键词、换用上层目录，或开启 fuzzy=true。"
    )
    try:
        entry = adapter.get_entry(target)
    except CD2AssistantError:
        return base
    if entry is None or not entry.is_dir or entry.can_search:
        return base
    return (
        f"{base} 另外，CloudDrive2 将该目录标记为不可搜索（canSearch=false，"
        "常见于部分网盘挂载点或未完成索引的云盘），"
        "可先用 cd2_list_files 逐层浏览确认目标文件是否确实不存在。"
    )


def get_file_info(adapter: CD2AdapterProtocol, path: str) -> dict[str, Any]:
    """获取文件或目录的详细信息。"""
    target = normalize_cd2_path(path)
    payload = adapter.get_entry_detail(target)
    payload["path"] = target
    entry = payload.get("entry") or {}
    if entry.get("is_dir") and "detail" in payload:
        payload["note"] = (
            "该条目是目录，detail 中的统计信息由 CloudDrive2 计算，"
            "部分云盘可能不返回或不及时更新。"
        )
    return payload


def move_files(
    adapter: CD2AdapterProtocol,
    source_paths: Sequence[str],
    dest_dir: str,
) -> dict[str, Any]:
    """移动文件/目录到目标目录。"""
    sources = [normalize_cd2_path(item) for item in source_paths if str(item).strip()]
    if not sources:
        raise CD2OperationError("未指定要移动的源路径。", detail="source_paths 至少需要一个路径。")
    destination = normalize_cd2_path(dest_dir)
    moved = adapter.move(sources, destination)
    return {
        "source_paths": sources,
        "dest_dir": destination,
        "count": len(sources),
        "result_paths": moved,
        "note": "移动是云盘内操作，不会修改本地文件。",
    }


def copy_files(
    adapter: CD2AdapterProtocol,
    source_paths: Sequence[str],
    dest_dir: str,
) -> dict[str, Any]:
    """复制文件/目录到目标目录。"""
    sources = [normalize_cd2_path(item) for item in source_paths if str(item).strip()]
    if not sources:
        raise CD2OperationError("未指定要复制的源路径。", detail="source_paths 至少需要一个路径。")
    destination = normalize_cd2_path(dest_dir)
    copied = adapter.copy(sources, destination)
    return {
        "source_paths": sources,
        "dest_dir": destination,
        "count": len(sources),
        "result_paths": copied,
        "note": "复制会在云盘内占用额外空间，大目录可能产生后台复制任务。",
    }


# ---------------------------------------------------------------- 注册


def register(mcp: "FastMCP", adapter: CD2AdapterProtocol, config: AppConfig) -> None:
    """注册文件类工具。"""
    default_limit = config.transfer.max_list_entries

    @mcp.tool(
        name="cd2_list_files",
        description=(
            "列出 CloudDrive2 指定目录下的文件与文件夹（目录优先、按名称排序）。"
            "返回每项的名称、完整路径、类型、大小与修改时间；结果超过上限会被截断并标记 truncated。"
            "参数 path 为云盘路径，必须以 / 开头，例如 / 或 /115/电影。"
        ),
    )
    def cd2_list_files(path: str = "/", max_entries: int | None = None) -> dict[str, Any]:
        limit = default_limit if max_entries is None else int(max_entries)
        return run_tool(
            "cd2_list_files",
            f"{path} (limit={limit})",
            lambda: list_files(adapter, path, limit),
        )

    @mcp.tool(
        name="cd2_search_files",
        description=(
            "在 CloudDrive2 指定路径下按文件名关键词搜索文件或目录。"
            "参数 keyword 为文件名片段（例如“电影”），path 为搜索起始目录，"
            "fuzzy=true 可启用 CloudDrive2 的模糊匹配。"
            "搜索是只读操作；结果过多时会被截断。"
        ),
    )
    def cd2_search_files(
        keyword: str,
        path: str = "/",
        fuzzy: bool = False,
        max_entries: int | None = None,
    ) -> dict[str, Any]:
        limit = default_limit if max_entries is None else int(max_entries)
        return run_tool(
            "cd2_search_files",
            f"{path} keyword={keyword!r}",
            lambda: search_files(adapter, keyword, path, fuzzy, limit),
        )

    @mcp.tool(
        name="cd2_get_file_info",
        description=(
            "获取 CloudDrive2 上某个文件或目录的详细信息，包括类型、大小、修改时间，"
            "以及目录的文件数量/总大小统计（若云端支持）。只读操作。"
        ),
    )
    def cd2_get_file_info(path: str) -> dict[str, Any]:
        return run_tool("cd2_get_file_info", path, lambda: get_file_info(adapter, path))

    @mcp.tool(
        name="cd2_move_file",
        description=(
            "把 CloudDrive2 上的一个或多个文件/目录移动到目标目录（云盘内移动，不改动本地文件）。"
            "source_paths 为源路径数组，dest_dir 为目标目录。"
            "若目标目录已存在同名项，本工具会拒绝执行以避免静默覆盖。"
        ),
    )
    def cd2_move_file(source_paths: list[str], dest_dir: str) -> dict[str, Any]:
        return run_tool(
            "cd2_move_file",
            f"{source_paths} -> {dest_dir}",
            lambda: move_files(adapter, source_paths, dest_dir),
        )

    @mcp.tool(
        name="cd2_copy_file",
        description=(
            "把 CloudDrive2 上的一个或多个文件/目录复制到目标目录（云盘内复制，会额外占用空间）。"
            "source_paths 为源路径数组，dest_dir 为目标目录。"
            "若目标目录已存在同名项，本工具会拒绝执行以避免静默覆盖。"
        ),
    )
    def cd2_copy_file(source_paths: list[str], dest_dir: str) -> dict[str, Any]:
        return run_tool(
            "cd2_copy_file",
            f"{source_paths} -> {dest_dir}",
            lambda: copy_files(adapter, source_paths, dest_dir),
        )
