"""并发探测路径是否存在（只读）。

逐条校验是正确性的必要成本（CloudDrive2 的移动/删除都是异步提交），
但串行调用 1000 个文件要几分钟，因此这里用线程池并发探测：
gRPC channel 本身线程安全，``ClientManager.call`` 只在认证检查时短暂持锁。
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from typing import Iterable, Sequence

from ..adapters.cd2_adapter import CD2Adapter
from ..core.exceptions import CD2AssistantError

__all__ = ["DEFAULT_VERIFY_WORKERS", "exists_many"]

#: 默认并发度：云盘侧对并发有明显限流，8 是稳妥值
DEFAULT_VERIFY_WORKERS = 8


def exists_many(
    adapter: CD2Adapter, paths: Iterable[str], *, workers: int = DEFAULT_VERIFY_WORKERS
) -> list[bool | None]:
    """批量判断路径是否存在。

    :return: 与输入同序的列表；``True`` 存在、``False`` 不存在、
        ``None`` 表示探测过程出错（调用方应视为“未确认”，交由重试处理）
    """
    items: Sequence[str] = [str(path) for path in paths]
    if not items:
        return []
    if workers <= 1 or len(items) == 1:
        return [_probe(adapter, path) for path in items]

    with ThreadPoolExecutor(
        max_workers=min(workers, len(items)), thread_name_prefix="cd2-probe"
    ) as pool:
        return list(pool.map(lambda path: _probe(adapter, path), items))


def _probe(adapter: CD2Adapter, path: str) -> bool | None:
    try:
        return adapter.get_entry(path) is not None
    except CD2AssistantError:
        return None
