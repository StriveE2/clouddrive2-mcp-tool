"""重启后的目录视图一致性复检（只读）。

CloudDrive2 的删除/移动是异步提交的，目录列表可能继续返回"服务端已无该条目"
的缓存残留（幽灵条目）。这类残留无法靠 ``force_refresh`` 或重试消除，唯一解法
是重启服务清空目录索引缓存（见 ``core.service_control``）。

因此 ``service restart`` 在等到服务就绪后自动调用本模块：把"列表里有什么"与
"按路径直查是否存在"逐条比对，让"重启是否真的清干净了"变成可验证的结论，
而不是靠肉眼看一眼目录列表。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

from ..adapters.cd2_adapter import CD2Adapter
from ..utils.logger import get_logger
from .probes import DEFAULT_VERIFY_WORKERS, exists_many

__all__ = ["ConsistencyReport", "Progress", "check_view"]

LOGGER = get_logger("services.consistency")

Progress = Callable[[str], None]


@dataclass(slots=True)
class ConsistencyReport:
    """一次目录视图复检的结果。"""

    root: str
    entries: int = 0
    directories: int = 0
    files: int = 0
    #: 列表里有、按路径直查查不到 —— 索引缓存残留
    ghosts: list[str] = field(default_factory=list)
    #: 探测本身出错，无法下结论（不算不一致，但也不代表干净）
    unverified: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        """目录视图与真实状态完全一致，且没有任何探测失败。"""
        return not self.ghosts and not self.unverified


def check_view(
    adapter: CD2Adapter,
    root: str = "/",
    *,
    workers: int = DEFAULT_VERIFY_WORKERS,
    progress: Progress | None = None,
) -> ConsistencyReport:
    """比对 ``root`` 的目录列表与逐条按路径直查的结果。

    判定口径：
    - 列表返回的每个条目再按路径直查一次，查得到即一致；
    - 查不到 → 记入 ``ghosts``（索引残留，重启应该清掉它）；
    - 探测抛错 → 记入 ``unverified``，既不算一致也不算残留。

    :param adapter: 已认证的适配器
    :param root: 要复检的云盘目录
    :param workers: 逐条探测的并发度（每条约 1 次 RPC）
    :param progress: 进度回调（CLI 用于打印）
    """
    entries = adapter.list_all_entries(root, force_refresh=True)
    report = ConsistencyReport(
        root=root,
        entries=len(entries),
        directories=sum(1 for item in entries if item.is_dir),
        files=sum(1 for item in entries if not item.is_dir),
    )

    if not entries:
        _emit(progress, "目录为空，无需复检。")
        return report

    _emit(progress, f"正在复检 {len(entries)} 个条目的真实状态（并发 {workers}）…")
    flags = exists_many(adapter, [item.path for item in entries], workers=workers)
    for entry, exists in zip(entries, flags):
        if exists is True:
            continue
        if exists is None:
            report.unverified.append(entry.path)
            continue
        report.ghosts.append(entry.path)

    LOGGER.info(
        "目录视图复检完成 root=%s entries=%d ghost=%d unverified=%d",
        root,
        report.entries,
        len(report.ghosts),
        len(report.unverified),
    )
    return report


def _emit(progress: Progress | None, message: str) -> None:
    if progress is not None:
        progress(message)
