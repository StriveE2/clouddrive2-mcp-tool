"""CloudDrive2 适配层。

**本项目唯一允许调用 clouddrive2-client 业务方法的地方**（连接生命周期在
``core.client_manager``）。三件事：

1. 调用 SDK 并检查返回值（含 ``success=False`` 的业务失败）；
2. 把 protobuf message 转成只含必要字段的 Pydantic DTO；
3. 上传/下载的事务编排（分块写入、流式落盘、临时文件、进度日志）。

约束：不访问 ``client.stub``、不导入 SDK 的 proto 模块、不实现 SDK 已有能力。
"""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any, Callable, Iterator, Literal, Protocol, Sequence, runtime_checkable

import requests
from pydantic import BaseModel, Field

from ..core.client_manager import ClientManager
from ..core.exceptions import (
    CD2AssistantError,
    CD2FileNotFoundError,
    CD2OperationError,
    CD2PermissionError,
    LocalFileError,
    from_operation_result,
)
from ..utils.logger import get_logger
from ..utils.path_utils import (
    basename_cd2_path,
    ensure_deletable,
    format_size,
    format_timestamp,
    join_cd2_path,
    normalize_cd2_path,
    validate_entry_name,
)

# ---------------------------------------------------------------- 常量

DEFAULT_CHUNK_SIZE = 1024 * 1024
PROGRESS_LOG_STEP = 0.1  # 每 10% 记一次进度日志

TaskKind = Literal["all", "download", "upload", "copy"]

#: proto 中的枚举，静态映射为中文标签（不导入 proto 模块）
UPLOAD_STATUS_LABELS: dict[int, str] = {
    0: "等待预处理",
    1: "预处理中",
    2: "已取消",
    3: "传输中",
    4: "已暂停",
    5: "已完成",
    6: "已跳过",
    7: "排队中",
    8: "已忽略",
    9: "错误",
    10: "严重错误",
}
COPY_TASK_STATUS_LABELS: dict[int, str] = {
    0: "待处理",
    1: "扫描中",
    2: "扫描完成",
    3: "已完成",
    4: "失败",
}
OPERATOR_TYPE_LABELS: dict[int, str] = {
    0: "挂载写入",
    1: "复制任务",
    2: "备份任务",
    3: "远程上传",
}


# ---------------------------------------------------------------- DTO


class FileEntry(BaseModel):
    """文件/目录条目（只保留 AI 需要的字段）。"""

    name: str
    path: str
    entry_type: Literal["file", "directory", "other"]
    is_dir: bool
    size: int | None = None
    size_text: str = "-"
    modified: str = "-"
    created: str = "-"
    is_cloud_root: bool = False
    is_forbidden: bool = False
    can_delete_permanently: bool = False
    can_search: bool = False


class SpaceInfo(BaseModel):
    """存储空间信息。"""

    path: str
    total: int = 0
    used: int = 0
    free: int = 0
    total_text: str = "-"
    used_text: str = "-"
    free_text: str = "-"
    used_percent: float = 0.0


class TransferResult(BaseModel):
    """上传/下载结果。"""

    local_path: str
    cd2_path: str
    bytes_transferred: int
    bytes_text: str
    duration_seconds: float
    overwritten: bool = False


class DownloadTarget(BaseModel):
    """SDK 签发的下载地址信息。"""

    url: str
    is_direct: bool = False
    expires_in: int | None = None
    headers: dict[str, str] = Field(default_factory=dict)


# ---------------------------------------------------------------- 协议


@runtime_checkable
class CD2AdapterProtocol(Protocol):
    """工具层依赖的适配层契约（Pro 版可注入增强实现，仍复用同一 SDK 调用）。"""

    @property
    def address(self) -> str: ...

    def get_status(self) -> dict[str, Any]: ...

    def get_system_info(self) -> dict[str, Any]: ...

    def list_entries(self, path: str, max_entries: int = 200) -> tuple[list[FileEntry], bool]: ...

    def list_all_entries(self, path: str, *, force_refresh: bool = False) -> list[FileEntry]: ...

    def search(
        self, path: str, keyword: str, *, fuzzy: bool = False, max_entries: int = 200
    ) -> tuple[list[FileEntry], bool]: ...

    def get_entry(self, path: str) -> FileEntry | None: ...

    def get_entry_detail(self, path: str) -> dict[str, Any]: ...

    def create_folder(self, parent_path: str, folder_name: str) -> FileEntry: ...

    def delete(self, path: str, *, permanent: bool = False) -> None: ...

    def delete_many(self, paths: Sequence[str], *, permanent: bool = False) -> list[str]: ...

    def move(self, paths: Sequence[str], dest_path: str) -> list[str]: ...

    def copy(self, paths: Sequence[str], dest_path: str) -> list[str]: ...

    def get_space(self, path: str = "/") -> SpaceInfo: ...

    def list_tasks(self, kind: TaskKind = "all", limit: int = 50) -> dict[str, Any]: ...

    def upload_file(
        self, local_path: Path, cd2_dir: str, *, overwrite: bool = False
    ) -> TransferResult: ...

    def download_file(
        self, cd2_path: str, local_path: Path, *, overwrite: bool = False
    ) -> TransferResult: ...

    def get_download_url(self, cd2_path: str) -> DownloadTarget: ...


# ---------------------------------------------------------------- 实现


class CD2Adapter:
    """``CD2AdapterProtocol`` 的默认实现。"""

    def __init__(
        self,
        manager: ClientManager,
        *,
        chunk_size: int = DEFAULT_CHUNK_SIZE,
        max_list_entries: int = 200,
        http_timeout: float = 15.0,
    ) -> None:
        self._manager = manager
        self._chunk_size = max(64 * 1024, int(chunk_size))
        self._max_list_entries = max(1, int(max_list_entries))
        self._http_timeout = max(1.0, float(http_timeout))
        self._logger = get_logger("adapters.cd2")

    @property
    def address(self) -> str:
        """CloudDrive2 服务地址（用于状态展示与日志）。"""
        return self._manager.address

    # -------------------------------------------------------- 内部工具

    def _clamp(self, max_entries: int | None) -> int:
        if max_entries is None:
            return self._max_list_entries
        return max(1, min(int(max_entries), self._max_list_entries * 5, 1000))

    def _check(self, result: Any, *, action: str, path: str | None = None) -> None:
        """检查 ``FileOperationResult`` 类返回值，失败则抛内部异常。"""
        if result is None:
            return
        error = from_operation_result(result, action=action, path=path)
        if error is not None:
            raise error

    def _collect_stream(
        self,
        factory: Callable[[Any], Iterator[Any]],
        *,
        action: str,
        limit: int,
    ) -> tuple[list[Any], bool]:
        """消费 SDK 的流式生成器，最多取 ``limit + 1`` 条以判断是否截断。

        关键点：生成器的 RPC 在迭代时才真正执行，因此**必须在 ``manager.call``
        内部消费**，否则连接/认证异常不会被统一翻译。
        """

        def consume(client: Any) -> list[Any]:
            collected: list[Any] = []
            iterator = factory(client)
            try:
                for item in iterator:
                    collected.append(item)
                    if len(collected) > limit:
                        break
            finally:
                close = getattr(iterator, "close", None)
                if callable(close):
                    close()
            return collected

        raw_items = self._manager.call(consume, action=action)
        truncated = len(raw_items) > limit
        return raw_items[:limit], truncated

    def _to_entry(self, raw: Any, *, fallback_path: str | None = None) -> FileEntry:
        name = str(getattr(raw, "name", "") or "")
        full_path = str(getattr(raw, "fullPathName", "") or "")
        if not full_path and fallback_path:
            full_path = fallback_path
        if not name and full_path:
            name = basename_cd2_path(full_path)

        is_dir = bool(getattr(raw, "isDirectory", False))
        file_type = int(getattr(raw, "fileType", 0) or 0)
        if is_dir:
            entry_type: Literal["file", "directory", "other"] = "directory"
        elif file_type == 2:
            entry_type = "other"
        else:
            entry_type = "file"

        size_raw = int(getattr(raw, "size", 0) or 0)
        size = None if is_dir else size_raw

        return FileEntry(
            name=name,
            path=full_path,
            entry_type=entry_type,
            is_dir=is_dir,
            size=size,
            size_text="-" if size is None else format_size(size),
            modified=format_timestamp(getattr(raw, "writeTime", None)),
            created=format_timestamp(getattr(raw, "createTime", None)),
            is_cloud_root=bool(getattr(raw, "isCloudRoot", False)),
            is_forbidden=bool(getattr(raw, "isForbidden", False)),
            can_delete_permanently=bool(getattr(raw, "canDeletePermanently", False)),
            can_search=bool(getattr(raw, "canSearch", False)),
        )

    def _entry_exists(self, cd2_path: str) -> FileEntry | None:
        return self.get_entry(cd2_path)

    # -------------------------------------------------------- 系统

    def get_system_info(self) -> dict[str, Any]:
        info = self._manager.probe_system_info()
        message = str(getattr(info, "SystemMessage", "") or "")
        return {
            "login": bool(getattr(info, "IsLogin", False)),
            "user": str(getattr(info, "UserName", "") or ""),
            "system_ready": bool(getattr(info, "SystemReady", False)),
            "has_error": bool(getattr(info, "hasError", False)),
            "message": message,
        }

    def get_status(self) -> dict[str, Any]:
        system_info = self.get_system_info()
        capabilities: dict[str, Any] | None = None
        try:
            raw = self._manager.call(
                lambda client: client.get_service_capabilities(),
                action="获取 CloudDrive2 服务能力",
            )
            capabilities = _message_scalars(raw)
        except CD2AssistantError as exc:
            # 能力查询失败不影响"在线状态"结论，只做记录
            self._logger.debug("获取服务能力失败（忽略）：%s", exc)

        return {
            "connected": True,
            "address": self._manager.address,
            "authenticated": self._manager.is_authenticated,
            "system": system_info,
            "capabilities": capabilities,
        }

    # -------------------------------------------------------- 目录与搜索

    def list_entries(
        self, path: str, max_entries: int = 200
    ) -> tuple[list[FileEntry], bool]:
        target = normalize_cd2_path(path)
        limit = self._clamp(max_entries)
        raw_items, truncated = self._collect_stream(
            lambda client: client.get_sub_files(target),
            action=f"列出目录 {target}",
            limit=limit,
        )
        entries = [self._to_entry(item) for item in raw_items]
        self._logger.debug("list_entries path=%s count=%d truncated=%s", target, len(entries), truncated)
        return entries, truncated

    def list_all_entries(self, path: str, *, force_refresh: bool = False) -> list[FileEntry]:
        """列出目录的**全部**条目，不做上限截断。

        ``list_entries`` 受 ``max_list_entries`` 限制，用于 AI 交互足够；但批量
        维护脚本（如按月归档）必须拿到完整清单，截断会造成静默漏处理。

        :param force_refresh: 绕过 CloudDrive2 的目录列表缓存。批量移动后立刻
            复核必须传 ``True``，否则会读到移动前的旧条目（"幽灵文件"）。

        注意：``force_refresh`` 走 SDK 的强制刷新参数，云盘侧可能较慢。
        """
        target = normalize_cd2_path(path)

        def consume(client: Any) -> list[Any]:
            iterator = client.get_sub_files(target, force_refresh=force_refresh)
            try:
                return list(iterator)
            finally:
                close = getattr(iterator, "close", None)
                if callable(close):
                    close()

        raw_items = self._manager.call(consume, action=f"列出目录 {target}（全量）")
        entries = [self._to_entry(item) for item in raw_items]
        self._logger.debug(
            "list_all_entries path=%s count=%d force_refresh=%s",
            target,
            len(entries),
            force_refresh,
        )
        return entries

    def search(
        self, path: str, keyword: str, *, fuzzy: bool = False, max_entries: int = 200
    ) -> tuple[list[FileEntry], bool]:
        target = normalize_cd2_path(path)
        term = str(keyword or "").strip()
        if not term:
            raise CD2OperationError("搜索关键词不能为空。")
        limit = self._clamp(max_entries)
        raw_items, truncated = self._collect_stream(
            lambda client: client.get_search_results(
                target, term, fuzzy_match=bool(fuzzy), content_search=False
            ),
            action=f"搜索 {target} 中的 {term!r}",
            limit=limit,
        )
        entries = [self._to_entry(item) for item in raw_items]
        self._logger.debug(
            "search path=%s keyword=%s count=%d truncated=%s",
            target,
            term,
            len(entries),
            truncated,
        )
        return entries, truncated

    # -------------------------------------------------------- 单条目

    def get_entry(self, path: str) -> FileEntry | None:
        target = normalize_cd2_path(path)
        try:
            raw = self._manager.call(
                lambda client: client.find_file_by_path(target),
                action=f"查询 {target}",
            )
        except CD2FileNotFoundError:
            return None

        raw_name = str(getattr(raw, "name", "") or "")
        raw_path = str(getattr(raw, "fullPathName", "") or "")
        if not raw_name and not raw_path:
            # find_file_by_path 对不存在的路径可能返回空 message（而非报错）
            return None
        return self._to_entry(raw, fallback_path=target)

    def get_entry_detail(self, path: str) -> dict[str, Any]:
        target = normalize_cd2_path(path)
        entry = self.get_entry(target)
        if entry is None:
            raise CD2FileNotFoundError(
                f"文件或目录不存在：{target}",
                detail="请先用 cd2_list_files 确认路径是否正确。",
            )

        detail: dict[str, Any] | None = None
        try:
            raw = self._manager.call(
                lambda client: client.get_file_detail_properties(target),
                action=f"获取 {target} 的详细属性",
            )
            if raw is not None:
                detail = {
                    "total_files": int(getattr(raw, "totalFileCount", 0) or 0),
                    "total_folders": int(getattr(raw, "totalFolderCount", 0) or 0),
                    "total_size": int(getattr(raw, "totalSize", 0) or 0),
                    "total_size_text": format_size(int(getattr(raw, "totalSize", 0) or 0)),
                    "is_faved": bool(getattr(raw, "isFaved", False)),
                    "is_shared": bool(getattr(raw, "isShared", False)),
                    "original_path": str(getattr(raw, "originalPath", "") or ""),
                }
        except CD2AssistantError as exc:
            self._logger.debug("获取详细属性失败（忽略）：%s", exc)

        payload: dict[str, Any] = {"entry": entry.model_dump()}
        if detail is not None:
            payload["detail"] = detail
        return payload

    # -------------------------------------------------------- 写操作

    def create_folder(self, parent_path: str, folder_name: str) -> FileEntry:
        parent = normalize_cd2_path(parent_path)
        name = validate_entry_name(folder_name)
        target = join_cd2_path(parent, name)

        if self.get_entry(parent) is None:
            raise CD2FileNotFoundError(
                f"父目录不存在：{parent}",
                detail="本工具只创建单层目录，请先确认父目录存在。",
            )
        existing = self.get_entry(target)
        if existing is not None:
            raise CD2OperationError(
                f"目标已存在：{target}",
                detail="为避免歧义不会自动复用或覆盖，请换一个名称。",
            )

        result = self._manager.call(
            lambda client: client.create_folder(parent, name),
            action=f"在 {parent} 下创建文件夹 {name}",
        )
        self._check(getattr(result, "result", None), action="创建文件夹", path=target)

        created = getattr(result, "folderCreated", None)
        if created is not None and (getattr(created, "name", "") or getattr(created, "fullPathName", "")):
            return self._to_entry(created, fallback_path=target)

        entry = self.get_entry(target)
        if entry is None:
            raise CD2OperationError(
                f"创建文件夹失败：{target}",
                detail="CloudDrive2 返回成功但未找到新目录，请稍后重试或检查云盘状态。",
            )
        return entry

    def delete(self, path: str, *, permanent: bool = False) -> None:
        target = ensure_deletable(path)  # 防御性二次校验（工具层已校验一次）

        entry = self.get_entry(target)
        if entry is None:
            raise CD2FileNotFoundError(f"要删除的目标不存在：{target}")

        action = "永久删除" if permanent else "删除"
        if permanent:
            result = self._manager.call(
                lambda client: client.delete_file_permanently(target), action=f"{action} {target}"
            )
        else:
            result = self._manager.call(
                lambda client: client.delete_file(target), action=f"{action} {target}"
            )
        self._check(result, action=action, path=target)
        self._logger.info("已%s path=%s", action, target)

    def delete_many(self, paths: Sequence[str], *, permanent: bool = False) -> list[str]:
        """批量删除（默认进回收站），返回已提交的路径。

        与 :meth:`delete` 的区别：不做逐条 ``get_entry`` 预检，避免 N 次 RPC。
        调用方如需保证“确实删掉了”，应在批量删除后用并发探测复核
        （CloudDrive2 的删除是异步提交，返回成功不等于生效）。
        """
        targets = [ensure_deletable(p) for p in paths if str(p).strip()]
        if not targets:
            raise CD2OperationError("未指定要删除的路径。")

        action = "永久删除" if permanent else "删除"
        if permanent:
            result = self._manager.call(
                lambda client: client.delete_files_permanently(targets),
                action=f"{action} {len(targets)} 个条目",
            )
        else:
            result = self._manager.call(
                lambda client: client.delete_files(targets),
                action=f"{action} {len(targets)} 个条目",
            )
        self._check(result, action=action)
        self._logger.info("已批量%s count=%d", action, len(targets))
        return targets

    def move(self, paths: Sequence[str], dest_path: str) -> list[str]:
        sources = [normalize_cd2_path(p) for p in paths if str(p).strip()]
        if not sources:
            raise CD2OperationError("未指定要移动的源路径。")
        dest = normalize_cd2_path(dest_path)

        dest_entry = self.get_entry(dest)
        if dest_entry is None:
            raise CD2FileNotFoundError(f"目标目录不存在：{dest}")
        if not dest_entry.is_dir:
            raise CD2OperationError(f"目标不是目录：{dest}")

        for source in sources:
            self._assert_no_conflict(source, dest, action="移动")

        result = self._manager.call(
            lambda client: client.move_file(sources, dest),
            action=f"移动 {len(sources)} 个条目到 {dest}",
        )
        self._check(result, action="移动文件", path=dest)
        moved = [str(p) for p in (getattr(result, "resultFilePaths", []) or [])]
        self._logger.info("已移动 count=%d dest=%s", len(sources), dest)
        return moved or [join_cd2_path(dest, basename_cd2_path(s)) for s in sources]

    def copy(self, paths: Sequence[str], dest_path: str) -> list[str]:
        sources = [normalize_cd2_path(p) for p in paths if str(p).strip()]
        if not sources:
            raise CD2OperationError("未指定要复制的源路径。")
        dest = normalize_cd2_path(dest_path)

        dest_entry = self.get_entry(dest)
        if dest_entry is None:
            raise CD2FileNotFoundError(f"目标目录不存在：{dest}")
        if not dest_entry.is_dir:
            raise CD2OperationError(f"目标不是目录：{dest}")

        for source in sources:
            self._assert_no_conflict(source, dest, action="复制")

        result = self._manager.call(
            lambda client: client.copy_file(sources, dest),
            action=f"复制 {len(sources)} 个条目到 {dest}",
        )
        self._check(result, action="复制文件", path=dest)
        copied = [str(p) for p in (getattr(result, "resultFilePaths", []) or [])]
        self._logger.info("已复制 count=%d dest=%s", len(sources), dest)
        return copied or [join_cd2_path(dest, basename_cd2_path(s)) for s in sources]

    def _assert_no_conflict(self, source: str, dest_dir: str, *, action: str) -> None:
        """SDK 未透出 conflictPolicy，服务端默认可能覆盖，因此执行前必须预检。"""
        target = join_cd2_path(dest_dir, basename_cd2_path(source))
        if self.get_entry(target) is not None:
            raise CD2OperationError(
                f"{action}已取消：目标位置已存在同名项 {target}",
                detail=(
                    "clouddrive2-client 无法指定冲突策略，为避免静默覆盖，"
                    "请先改名或删除目标项后重试。"
                ),
            )

    # -------------------------------------------------------- 空间与任务

    def get_space(self, path: str = "/") -> SpaceInfo:
        target = normalize_cd2_path(path)
        raw = self._manager.call(
            lambda client: client.get_space_info(target),
            action=f"获取 {target} 的存储空间",
        )
        total = int(getattr(raw, "totalSpace", 0) or 0)
        used = int(getattr(raw, "usedSpace", 0) or 0)
        free = int(getattr(raw, "freeSpace", 0) or 0)
        percent = round(used / total * 100, 2) if total > 0 else 0.0
        return SpaceInfo(
            path=target,
            total=total,
            used=used,
            free=free,
            total_text=format_size(total),
            used_text=format_size(used),
            free_text=format_size(free),
            used_percent=percent,
        )

    def list_tasks(self, kind: TaskKind = "all", limit: int = 50) -> dict[str, Any]:
        count = max(1, min(int(limit), 200))
        counts_raw = self._manager.call(
            lambda client: client.get_all_tasks_count(), action="获取任务数量"
        )
        push_message = getattr(counts_raw, "pushMessage", None)
        payload: dict[str, Any] = {
            "counts": {
                "downloads": int(getattr(counts_raw, "downloadCount", 0) or 0),
                "uploads": int(getattr(counts_raw, "uploadCount", 0) or 0),
                "copy_tasks": int(getattr(counts_raw, "copyTaskCount", 0) or 0),
                "has_update": bool(getattr(counts_raw, "hasUpdate", False)),
                "cd2_version": str(getattr(push_message, "clouddriveVersion", "") or ""),
            },
            "downloads": [],
            "uploads": [],
            "copy_tasks": [],
        }

        if kind in ("all", "download"):
            download_raw = self._manager.call(
                lambda client: client.get_download_file_list(), action="获取下载任务列表"
            )
            files = list(getattr(download_raw, "downloadFiles", []) or [])
            payload["downloads"] = [
                {
                    "path": str(getattr(item, "filePath", "") or ""),
                    "size": int(getattr(item, "fileLength", 0) or 0),
                    "size_text": format_size(int(getattr(item, "fileLength", 0) or 0)),
                    "speed": _format_speed(getattr(item, "bytesPerSecond", 0.0)),
                    "threads": int(getattr(item, "downloadThreadCount", 0) or 0),
                    "detail": str(getattr(item, "detailDownloadInfo", "") or ""),
                    "last_error": str(getattr(item, "lastDownloadError", "") or ""),
                }
                for item in files[:count]
            ]
            payload["download_total"] = len(files)

        if kind in ("all", "upload"):
            upload_raw = self._manager.call(
                lambda client: client.get_upload_file_list(get_all=True),
                action="获取上传任务列表",
            )
            files = list(getattr(upload_raw, "uploadFiles", []) or [])
            payload["uploads"] = [_upload_item(item) for item in files[:count]]
            payload["upload_total"] = int(
                getattr(upload_raw, "totalCount", 0) or len(files)
            )
            if not payload["uploads"] and payload["upload_total"] > 0:
                # 实测 CD2 1.1.3：totalCount 有值但 uploadFiles 为空（明细由客户端维护）
                payload["upload_note"] = (
                    f"CloudDrive2 报告有 {payload['upload_total']} 个上传任务，"
                    "但当前版本未返回任务明细（列表为空）。"
                    "这通常是已完成/历史任务的计数，可到 CloudDrive2 客户端查看上传队列。"
                )

        if kind in ("all", "copy"):
            copy_raw = self._manager.call(
                lambda client: client.get_copy_tasks(), action="获取复制任务列表"
            )
            tasks = list(getattr(copy_raw, "copyTasks", []) or [])
            payload["copy_tasks"] = [_copy_task_item(item) for item in tasks[:count]]
            payload["copy_total"] = len(tasks)

        return payload

    # -------------------------------------------------------- 下载

    def get_download_url(self, cd2_path: str) -> DownloadTarget:
        target = normalize_cd2_path(cd2_path)
        raw = self._manager.call(
            lambda client: client.get_download_url(target),
            action=f"获取 {target} 的下载地址",
        )
        return self._build_download_target(raw, target)

    def _build_download_target(self, raw: Any, target: str) -> DownloadTarget:
        expires = getattr(raw, "expiresIn", None)
        headers = {
            str(key): str(value)
            for key, value in dict(getattr(raw, "additionalHeaders", {}) or {}).items()
        }
        user_agent = str(getattr(raw, "userAgent", "") or "")
        if user_agent:
            headers.setdefault("User-Agent", user_agent)

        direct = str(getattr(raw, "directUrl", "") or "")
        if direct:
            return DownloadTarget(
                url=direct,
                is_direct=True,
                expires_in=int(expires) if expires is not None else None,
                headers=headers,
            )

        url_path = str(getattr(raw, "downloadUrlPath", "") or "")
        if not url_path:
            raise CD2OperationError(
                f"CloudDrive2 未返回可用的下载地址：{target}",
                detail="该云盘可能不支持 HTTP 下载，请在 CloudDrive2 客户端中手动处理。",
            )

        base = self._manager.address
        url = (
            url_path.replace("{SCHEME}", "http")
            .replace("{HOST}", base)
            .replace("{PREVIEW}", "false")
        )
        if not url.lower().startswith("http"):
            url = f"http://{base}{url if url.startswith('/') else '/' + url}"
        return DownloadTarget(
            url=url,
            is_direct=False,
            expires_in=int(expires) if expires is not None else None,
            headers=headers,
        )

    def download_file(
        self, cd2_path: str, local_path: Path, *, overwrite: bool = False
    ) -> TransferResult:
        target = normalize_cd2_path(cd2_path)
        destination = Path(local_path)

        entry = self.get_entry(target)
        if entry is None:
            raise CD2FileNotFoundError(f"网盘文件不存在：{target}")
        if entry.is_dir:
            raise CD2OperationError(
                f"只能下载文件，不能下载目录：{target}",
                detail="如需整目录，请先逐个下载其中文件。",
            )
        if destination.exists() and not overwrite:
            raise LocalFileError(
                f"本地文件已存在：{destination}",
                detail="为避免误覆盖已拒绝。请改用其它文件名，或设置 overwrite=true。",
            )

        try:
            destination.parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise LocalFileError(
                f"无法创建本地目录：{destination.parent}",
                detail=f"{exc.__class__.__name__}: {exc}",
            ) from exc

        download_target = self.get_download_url(target)
        temp_path = destination.with_name(destination.name + ".part")
        expected = entry.size or 0
        written = 0
        started = time.perf_counter()
        next_mark = PROGRESS_LOG_STEP

        try:
            timeout = (self._http_timeout, max(60.0, self._http_timeout * 4))
            with requests.get(
                download_target.url,
                stream=True,
                timeout=timeout,
                headers=download_target.headers or None,
            ) as response:
                if response.status_code == 404:
                    raise CD2FileNotFoundError(f"下载失败：CloudDrive2 上已找不到 {target}")
                if response.status_code in (401, 403):
                    raise CD2PermissionError(
                        f"下载失败：下载地址被拒绝（HTTP {response.status_code}）",
                        detail="链接可能已过期或需要额外鉴权，可重试获取新链接。",
                    )
                if response.status_code != 200:
                    raise CD2OperationError(
                        f"下载失败：HTTP {response.status_code}",
                        detail=f"下载地址：{download_target.url}",
                    )

                with temp_path.open("wb") as handle:
                    for chunk in response.iter_content(chunk_size=self._chunk_size):
                        if not chunk:
                            continue
                        handle.write(chunk)
                        written += len(chunk)
                        if expected > 0:
                            ratio = written / expected
                            if ratio >= next_mark:
                                self._logger.info(
                                    "下载进度 %s %.0f%%（%s/%s）",
                                    target,
                                    min(ratio * 100, 100),
                                    format_size(written),
                                    format_size(expected),
                                )
                                next_mark += PROGRESS_LOG_STEP

            if expected > 0 and written != expected:
                raise CD2OperationError(
                    f"下载不完整：{target}",
                    detail=f"预期 {format_size(expected)}，实际 {format_size(written)}。",
                )
            os.replace(temp_path, destination)
        except requests.RequestException as exc:
            raise CD2OperationError(
                f"下载失败：网络请求异常（{target}）",
                detail=f"{exc.__class__.__name__}: {exc}",
            ) from exc
        finally:
            if temp_path.exists():
                try:
                    temp_path.unlink()
                except OSError:  # pragma: no cover - 清理失败不掩盖原始异常
                    pass

        duration = time.perf_counter() - started
        self._logger.info(
            "下载完成 %s -> %s (%s, %.2fs)",
            target,
            destination,
            format_size(written),
            duration,
        )
        return TransferResult(
            local_path=str(destination),
            cd2_path=target,
            bytes_transferred=written,
            bytes_text=format_size(written),
            duration_seconds=round(duration, 3),
            overwritten=bool(overwrite),
        )

    # -------------------------------------------------------- 上传

    def upload_file(
        self, local_path: Path, cd2_dir: str, *, overwrite: bool = False
    ) -> TransferResult:
        source = Path(local_path)
        if not source.exists():
            raise LocalFileError(f"本地文件不存在：{source}")
        if not source.is_file():
            raise LocalFileError(f"本地路径不是文件：{source}")

        parent = normalize_cd2_path(cd2_dir)
        name = validate_entry_name(source.name)
        target = join_cd2_path(parent, name)

        parent_entry = self.get_entry(parent)
        if parent_entry is None:
            raise CD2FileNotFoundError(
                f"网盘目标目录不存在：{parent}",
                detail="请先用 cd2_list_files 确认目标目录，或先创建。",
            )
        if not parent_entry.is_dir:
            raise CD2OperationError(f"上传目标不是目录：{parent}")

        if not overwrite and self.get_entry(target) is not None:
            raise CD2OperationError(
                f"目标已存在：{target}",
                detail="为避免误覆盖已拒绝。请改名，或设置 overwrite=true。",
            )

        try:
            total_size = source.stat().st_size
        except OSError as exc:
            raise LocalFileError(
                f"无法读取本地文件信息：{source}",
                detail=f"{exc.__class__.__name__}: {exc}",
            ) from exc

        handle = 0
        written = 0
        started = time.perf_counter()
        next_mark = PROGRESS_LOG_STEP

        try:
            handle = self._manager.call(
                lambda client: client.create_file(parent, name),
                action=f"在 {parent} 创建文件 {name}",
            )
            if not isinstance(handle, int) or handle <= 0:
                raise CD2OperationError(
                    f"创建上传文件失败：{target}",
                    detail=f"CloudDrive2 返回的句柄无效（{handle}）。",
                )

            try:
                stream = source.open("rb")
            except OSError as exc:
                raise LocalFileError(
                    f"无法打开本地文件：{source}",
                    detail=f"{exc.__class__.__name__}: {exc}",
                ) from exc

            with stream:
                offset = 0
                while True:
                    chunk = stream.read(self._chunk_size)
                    if not chunk:
                        break
                    current_offset = offset
                    written_count = self._manager.call(
                        lambda client, _off=current_offset, _data=chunk: client.write_to_file(
                            handle, _off, _data
                        ),
                        action=f"写入 {target} 数据块",
                    )
                    if not isinstance(written_count, int) or written_count <= 0:
                        raise CD2OperationError(
                            f"数据块写入失败：{target}",
                            detail=(
                                f"偏移 {current_offset} 处 CloudDrive2 返回 {written_count} 字节，"
                                "请检查云盘状态或改用其它云盘。"
                            ),
                        )
                    if written_count != len(chunk):
                        raise CD2OperationError(
                            f"数据块写入不完整：{target}",
                            detail=(
                                f"偏移 {current_offset} 处请求写入 {len(chunk)} 字节，"
                                f"实际 {written_count} 字节。"
                            ),
                        )
                    offset += written_count
                    written = offset
                    if total_size > 0 and written / total_size >= next_mark:
                        self._logger.info(
                            "上传进度 %s %.0f%%（%s/%s）",
                            target,
                            min(written / total_size * 100, 100),
                            format_size(written),
                            format_size(total_size),
                        )
                        next_mark += PROGRESS_LOG_STEP
        finally:
            if isinstance(handle, int) and handle > 0:
                try:
                    self._manager.call(
                        lambda client: client.close_file(handle), action="关闭上传文件"
                    )
                except CD2AssistantError as exc:  # 不掩盖原始异常
                    self._logger.warning("关闭上传文件句柄失败：%s", exc)

        duration = time.perf_counter() - started
        self._logger.info(
            "上传完成 %s -> %s (%s, %.2fs)",
            source,
            target,
            format_size(written),
            duration,
        )
        return TransferResult(
            local_path=str(source),
            cd2_path=target,
            bytes_transferred=written,
            bytes_text=format_size(written),
            duration_seconds=round(duration, 3),
            overwritten=bool(overwrite),
        )


# ---------------------------------------------------------------- 任务格式化


def _message_scalars(message: Any) -> dict[str, Any] | None:
    """把 protobuf message 的标量字段转成普通字典（用于服务能力等简单消息）。"""
    if message is None:
        return None
    descriptor = getattr(message, "DESCRIPTOR", None)
    fields = getattr(descriptor, "fields", None)
    if not fields:
        return None

    payload: dict[str, Any] = {}
    for field in fields:
        field_type = getattr(field, "type", None)
        if field_type in (
            getattr(field, "TYPE_MESSAGE", 11),
            getattr(field, "TYPE_GROUP", 10),
        ):
            continue
        try:
            value = getattr(message, field.name)
        except AttributeError:  # pragma: no cover - 防御性
            continue
        is_repeated = getattr(field, "is_repeated", None)
        if is_repeated is None:  # pragma: no cover - 兼容旧 protobuf
            is_repeated = getattr(field, "label", 1) == 3
        payload[field.name] = list(value) if is_repeated else value
    return payload or None


def _format_speed(bytes_per_second: Any) -> str:
    try:
        speed = float(bytes_per_second or 0)
    except (TypeError, ValueError):  # pragma: no cover - 防御性
        return "-"
    if speed <= 0:
        return "-"
    return f"{format_size(int(speed))}/s"


def _upload_item(item: Any) -> dict[str, Any]:
    status_enum = int(getattr(item, "statusEnum", 0) or 0)
    operator = int(getattr(item, "operatorType", 0) or 0)
    size = int(getattr(item, "size", 0) or 0)
    transferred = int(getattr(item, "transferedBytes", 0) or 0)
    percent = round(transferred / size * 100, 2) if size > 0 else 0.0
    return {
        "key": str(getattr(item, "key", "") or ""),
        "dest_path": str(getattr(item, "destPath", "") or ""),
        "size": size,
        "size_text": format_size(size),
        "transferred": transferred,
        "transferred_text": format_size(transferred),
        "percent": percent,
        "status": UPLOAD_STATUS_LABELS.get(status_enum)
        or str(getattr(item, "status", "") or "未知"),
        "operator": OPERATOR_TYPE_LABELS.get(operator, str(operator)),
        "error": str(getattr(item, "errorMessage", "") or ""),
    }


def _copy_task_item(item: Any) -> dict[str, Any]:
    status_enum = int(getattr(item, "status", 0) or 0)
    errors = [
        {
            "time": format_timestamp(getattr(err, "time", None)),
            "message": str(getattr(err, "message", "") or ""),
        }
        for err in (getattr(item, "errors", []) or [])
    ]
    return {
        "source_path": str(getattr(item, "sourcePath", "") or ""),
        "dest_path": str(getattr(item, "destPath", "") or ""),
        "status": COPY_TASK_STATUS_LABELS.get(status_enum, str(status_enum)),
        "paused": bool(getattr(item, "paused", False)),
        "total_files": int(getattr(item, "totalFiles", 0) or 0),
        "uploaded_files": int(getattr(item, "uploadedFiles", 0) or 0),
        "failed_files": int(getattr(item, "failedFiles", 0) or 0),
        "total_bytes_text": format_size(int(getattr(item, "totalBytes", 0) or 0)),
        "uploaded_bytes_text": format_size(int(getattr(item, "uploadedBytes", 0) or 0)),
        "errors": errors,
    }
