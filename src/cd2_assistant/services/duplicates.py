"""重复副本比对与清理服务。

清理采用“隔离区两步走”：根目录条目（层级 1）被 ``ensure_deletable`` 保护，
不能直接删除，因此先移到 ``/_dup_trash/<月份>/``，再从隔离区删除。

每个动作都做落地校验（``find_file_by_path``），因为 CloudDrive2 的移动/删除
是异步提交的：接口返回成功不代表生效，今天实测出现过 16 个“删除成功但仍在”
的残留。
"""

from __future__ import annotations

import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable, Iterable, Sequence

from ..adapters.cd2_adapter import CD2Adapter, FileEntry
from ..core.exceptions import CD2AssistantError, CD2FileNotFoundError
from ..utils.logger import get_logger
from ..utils.media_naming import is_media_file, is_temp_upload_file, parse_shot_month
from ..utils.path_utils import (
    basename_cd2_path,
    format_size,
    join_cd2_path,
    normalize_cd2_path,
    parent_cd2_path,
)
from .models import DuplicatePair, TaskStatus
from .plans import CsvAppender, read_table, status_from_csv, status_label, write_table
from .probes import DEFAULT_VERIFY_WORKERS, exists_many

__all__ = [
    "CLEANUP_DONE_FIELDS",
    "DUPLICATE_PLAN_FIELDS",
    "CleanupReport",
    "DuplicatePlan",
    "execute_cleanup",
    "purge_trash",
    "read_plan",
    "scan_plan",
    "write_plan",
]

LOGGER = get_logger("services.duplicates")

Progress = Callable[[str], None]

DUPLICATE_PLAN_FIELDS: tuple[str, ...] = (
    "状态",
    "status",
    "月份",
    "文件名",
    "大小",
    "字节数",
    "目标大小",
    "目标字节数",
    "源修改时间",
    "目标修改时间",
    "源路径",
    "保留副本",
    "备注",
    "尝试次数",
)

CLEANUP_DONE_FIELDS: tuple[str, ...] = (
    "完成时间",
    "状态",
    "status",
    "月份",
    "文件名",
    "大小",
    "源路径",
    "保留副本",
    "隔离路径",
    "备注",
    "尝试次数",
)


@dataclass(slots=True)
class DuplicatePlan:
    """一次重复比对的结果。"""

    root: str
    pairs: list[DuplicatePair] = field(default_factory=list)
    mismatched: list[DuplicatePair] = field(default_factory=list)
    ghosts: list[str] = field(default_factory=list)
    stats: Counter[str] = field(default_factory=Counter)

    @property
    def pending(self) -> list[DuplicatePair]:
        return [item for item in self.pairs if item.actionable]

    def limit(self, count: int) -> None:
        if count <= 0:
            return
        for item in self.pending[count:]:
            item.status = TaskStatus.SKIPPED
            item.note = f"超出 --limit {count}，本次未处理"


@dataclass(slots=True)
class CleanupReport:
    verified: int = 0
    failed: int = 0
    skipped: int = 0
    failures: list[DuplicatePair] = field(default_factory=list)


# ---------------------------------------------------------------- 比对


def scan_plan(
    adapter: CD2Adapter,
    root: str = "/",
    *,
    months: Iterable[str] | None = None,
    include_epoch: bool = False,
    verify: bool = True,
    verify_workers: int = DEFAULT_VERIFY_WORKERS,
    progress: Progress | None = None,
) -> DuplicatePlan:
    """找出根目录与月份目录同名同大小的副本；大小不同的单独归类。"""
    target = normalize_cd2_path(root)
    wanted = {month for month in (months or []) if month}

    _emit(progress, f"正在扫描 {target} …")
    entries = adapter.list_all_entries(target, force_refresh=True)

    stats: Counter[str] = Counter()
    candidates: list[tuple[FileEntry, str]] = []
    for entry in entries:
        if entry.is_dir:
            stats["directories"] += 1
            continue
        stats["files"] += 1
        name = entry.name or basename_cd2_path(entry.path)
        if is_temp_upload_file(name) or not is_media_file(name):
            continue
        month, _basis = parse_shot_month(name, include_epoch=include_epoch)
        if month is None:
            stats["no-month"] += 1
            continue
        if wanted and month not in wanted:
            continue
        candidates.append((entry, month))

    _emit(progress, f"候选 {len(candidates)} 个，正在按月份目录核实 …")
    snapshots = _snapshot(adapter, target, {month for _entry, month in candidates})

    triples: list[tuple[FileEntry, str, FileEntry]] = []
    for entry, month in candidates:
        name = entry.name or basename_cd2_path(entry.path)
        counterpart = snapshots.get(month, {}).get(name)
        if counterpart is None:
            stats["no-counterpart"] += 1
            continue
        triples.append((entry, month, counterpart))

    plan = DuplicatePlan(root=target, stats=stats)
    if verify and triples:
        _emit(progress, f"正在核实 {len(triples)} 组文件的真实性（并发 {verify_workers}）…")
        source_flags = exists_many(
            adapter, [entry.path for entry, _m, _c in triples], workers=verify_workers
        )
        dest_flags = exists_many(
            adapter, [counterpart.path for _e, _m, counterpart in triples], workers=verify_workers
        )
    else:
        source_flags = [True] * len(triples)
        dest_flags = [True] * len(triples)

    for (entry, month, counterpart), source_ok, dest_ok in zip(triples, source_flags, dest_flags):
        name = entry.name or basename_cd2_path(entry.path)
        if source_ok is False:
            plan.ghosts.append(entry.path)
            stats["ghost"] += 1
            continue
        if dest_ok is False:
            plan.ghosts.append(counterpart.path)
            stats["ghost"] += 1
            continue
        if source_ok is None or dest_ok is None:
            stats["unverified"] += 1
            continue

        pair = DuplicatePair(
            name=name,
            month=month,
            src=entry.path,
            dest=counterpart.path,
            size=entry.size,
            dest_size=counterpart.size,
            src_modified=entry.modified,
            dest_modified=counterpart.modified,
        )
        if entry.size != counterpart.size:
            pair.status = TaskStatus.MISMATCH
            pair.note = "同名但字节数不同，需人工确认保留哪份"
            plan.mismatched.append(pair)
            stats["mismatch"] += 1
            continue

        plan.pairs.append(pair)
        stats["duplicate"] += 1

    LOGGER.info(
        "重复比对完成 root=%s duplicate=%d mismatch=%d ghost=%d",
        target,
        stats["duplicate"],
        stats["mismatch"],
        stats["ghost"],
    )
    return plan


def _snapshot(
    adapter: CD2Adapter, root: str, months: Iterable[str]
) -> dict[str, dict[str, FileEntry]]:
    snapshot: dict[str, dict[str, FileEntry]] = {}
    for month in sorted({month for month in months if month}):
        dest = join_cd2_path(root, month)
        try:
            entries = adapter.list_all_entries(dest, force_refresh=True)
        except CD2FileNotFoundError:
            snapshot[month] = {}
            continue
        snapshot[month] = {entry.name: entry for entry in entries if not entry.is_dir}
    return snapshot


# ---------------------------------------------------------------- 清理


def execute_cleanup(
    adapter: CD2Adapter,
    pairs: Sequence[DuplicatePair],
    *,
    trash_root: str = "/_dup_trash",
    permanent: bool = False,
    batch_size: int = 20,
    max_retries: int = 2,
    retry_delay: float = 2.0,
    verify: bool = True,
    verify_workers: int = DEFAULT_VERIFY_WORKERS,
    log: CsvAppender | None = None,
    progress: Progress | None = None,
) -> CleanupReport:
    """把重复副本移入隔离区后删除，并逐条校验落地。"""
    report = CleanupReport()
    items = [item for item in pairs if item.actionable]
    if not items:
        return report

    _ensure_dir(adapter, trash_root)
    grouped: dict[str, list[DuplicatePair]] = {}
    for item in items:
        grouped.setdefault(item.month, []).append(item)

    size = max(1, batch_size)
    for month in sorted(grouped):
        bucket = join_cd2_path(trash_root, month)
        _ensure_dir(adapter, bucket)
        bucket_items = grouped[month]
        _emit(progress, f"  清理 {month}：{len(bucket_items)} 个 → {bucket}")
        for start in range(0, len(bucket_items), size):
            chunk = bucket_items[start : start + size]
            _move_chunk(adapter, chunk, bucket)
            if verify:
                _verify_in_trash(adapter, chunk, workers=verify_workers)
            _delete_chunk(
                adapter,
                chunk,
                permanent=permanent,
                verify=verify,
                workers=verify_workers,
                log=log,
            )
        month_done = sum(1 for item in bucket_items if item.status is TaskStatus.VERIFIED)
        month_failed = sum(1 for item in bucket_items if item.status is TaskStatus.FAILED)
        _emit(progress, f"    完成 {month}：删除 {month_done}，失败 {month_failed}")

    if verify and max_retries > 0:
        _retry_failed(
            adapter,
            items,
            trash_root=trash_root,
            permanent=permanent,
            attempts=max_retries,
            delay=retry_delay,
            log=log,
            progress=progress,
        )

    for item in items:
        if item.status is TaskStatus.VERIFIED:
            report.verified += 1
            _record(log, item)
        elif item.status is TaskStatus.FAILED:
            report.failed += 1
            report.failures.append(item)
            _record(log, item)
        else:
            report.skipped += 1
    return report


def purge_trash(
    adapter: CD2Adapter,
    trash_root: str = "/_dup_trash",
    *,
    permanent: bool = False,
    verify: bool = True,
    workers: int = DEFAULT_VERIFY_WORKERS,
    purge_batch: int = 20,
    log: CsvAppender | None = None,
    progress: Progress | None = None,
) -> Counter[str]:
    """清理隔离区里的残留文件（只动隔离区，不碰根目录与月份目录）。"""
    outcome: Counter[str] = Counter()
    try:
        buckets = adapter.list_all_entries(trash_root, force_refresh=True)
    except CD2FileNotFoundError:
        return outcome

    for bucket in buckets:
        if not bucket.is_dir:
            continue
        files = [
            entry
            for entry in adapter.list_all_entries(bucket.path, force_refresh=True)
            if not entry.is_dir
        ]
        for start in range(0, len(files), max(1, purge_batch)):
            chunk = files[start : start + max(1, purge_batch)]
            deleted, failed = _purge_chunk(
                adapter,
                chunk,
                permanent=permanent,
                verify=verify,
                workers=workers,
                log=log,
                progress=progress,
            )
            outcome["deleted"] += deleted
            outcome["failed"] += failed
    return outcome


def _purge_chunk(
    adapter: CD2Adapter,
    chunk: Sequence[FileEntry],
    *,
    permanent: bool,
    verify: bool,
    workers: int,
    log: CsvAppender | None,
    progress: Progress | None,
) -> tuple[int, int]:
    """批量删除一批隔离区文件，删除后并发复核，残留再补删一次。"""
    paths = [entry.path for entry in chunk]
    try:
        adapter.delete_many(paths, permanent=permanent)
    except CD2AssistantError as exc:
        LOGGER.warning("批量删除隔离区失败，改为逐条：%s", exc)
        failed = 0
        for entry in chunk:
            try:
                adapter.delete(entry.path, permanent=permanent)
            except CD2AssistantError as single:
                failed += 1
                _emit(progress, f"  失败：{entry.path}（{single.message}）")
        return len(chunk) - failed, failed

    if not verify:
        return len(chunk), 0

    remaining = [
        path for path, exists in zip(paths, exists_many(adapter, paths, workers=workers)) if exists is not False
    ]
    if remaining:
        _emit(progress, f"  有 {len(remaining)} 个删除未生效，补删一次")
        try:
            adapter.delete_many(remaining, permanent=permanent)
        except CD2AssistantError as exc:
            LOGGER.warning("补删失败：%s", exc)
        still = [
            path
            for path, exists in zip(remaining, exists_many(adapter, remaining, workers=workers))
            if exists is not False
        ]
        for path in still:
            _emit(progress, f"  删除未生效：{path}")
        failed = len(still)
    else:
        failed = 0

    deleted = len(chunk) - failed
    if log is not None and deleted:
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        for entry in chunk[:deleted]:
            log.append(
                [
                    stamp,
                    status_label(TaskStatus.VERIFIED),
                    TaskStatus.VERIFIED.value,
                    "",
                    entry.name,
                    format_size(entry.size),
                    entry.path,
                    "",
                    entry.path,
                    "隔离区残留清理",
                    0,
                ]
            )
    return deleted, failed


def _move_chunk(adapter: CD2Adapter, chunk: Sequence[DuplicatePair], bucket: str) -> None:
    sources = [item.src for item in chunk]
    try:
        adapter.move(sources, bucket)
    except CD2AssistantError as exc:
        if len(chunk) == 1:
            _mark_failed(chunk[0], exc)
            return
        LOGGER.warning("批量移入隔离区失败，改为逐文件重试 %s：%s", bucket, exc)
        for item in chunk:
            try:
                adapter.move([item.src], bucket)
            except CD2AssistantError as single_exc:
                _mark_failed(item, single_exc)
                continue
            item.trash_path = join_cd2_path(bucket, item.name)
            item.status = TaskStatus.MOVED
        return

    for item in chunk:
        item.trash_path = join_cd2_path(bucket, item.name)
        item.status = TaskStatus.MOVED


def _verify_in_trash(
    adapter: CD2Adapter, chunk: Sequence[DuplicatePair], *, workers: int = DEFAULT_VERIFY_WORKERS
) -> None:
    targets = [item for item in chunk if item.status is TaskStatus.MOVED]
    if not targets:
        return
    results = exists_many(adapter, [item.trash_path for item in targets], workers=workers)
    for item, exists in zip(targets, results):
        if exists:
            continue
        item.status = TaskStatus.FAILED
        item.note = "未能移入隔离区（移动未落地）" if exists is False else "隔离区探测失败，交由重试处理"


def _delete_chunk(
    adapter: CD2Adapter,
    chunk: Sequence[DuplicatePair],
    *,
    permanent: bool,
    verify: bool,
    log: CsvAppender | None,
    workers: int = DEFAULT_VERIFY_WORKERS,
) -> None:
    """批量删除一批隔离区文件；失败降级单条，删除后并发复核。"""
    targets = [item for item in chunk if item.status is TaskStatus.MOVED]
    if not targets:
        return

    paths = [item.trash_path for item in targets]
    try:
        adapter.delete_many(paths, permanent=permanent)
    except CD2AssistantError as exc:
        LOGGER.warning("批量删除失败，改为逐条重试：%s", exc)
        for item in targets:
            try:
                adapter.delete(item.trash_path, permanent=permanent)
            except CD2AssistantError as single_exc:
                _mark_failed(item, single_exc)

    submitted = [item for item in targets if item.status is TaskStatus.MOVED]
    if not submitted:
        return
    if not verify:
        for item in submitted:
            _mark_deleted(item, permanent)
        return

    results = exists_many(adapter, [item.trash_path for item in submitted], workers=workers)
    for item, exists in zip(submitted, results):
        if exists:
            item.status = TaskStatus.FAILED
            item.note = "删除接口返回成功，但隔离区仍可查到该文件" if exists is True else "删除复核探测失败，交由重试处理"
            continue
        _mark_deleted(item, permanent)


def _mark_deleted(item: DuplicatePair, permanent: bool) -> None:
    item.status = TaskStatus.VERIFIED
    item.done_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    item.note = "已永久删除" if permanent else "已移入云盘回收站"


def _retry_failed(
    adapter: CD2Adapter,
    items: Sequence[DuplicatePair],
    *,
    trash_root: str,
    permanent: bool,
    attempts: int,
    delay: float,
    log: CsvAppender | None,
    progress: Progress | None,
) -> None:
    pending = [item for item in items if item.status is TaskStatus.FAILED]
    for attempt in range(1, attempts + 1):
        if not pending:
            return
        if delay > 0:
            time.sleep(delay)
        _emit(progress, f"  第 {attempt}/{attempts} 次重试，待处理 {len(pending)} 个")
        still_failed: list[DuplicatePair] = []
        for item in pending:
            item.attempts = attempt
            item.status = TaskStatus.PLANNED
            item.note = ""
            if adapter.get_entry(item.src) is not None:
                bucket = join_cd2_path(trash_root, item.month)
                _ensure_dir(adapter, bucket)
                _move_chunk(adapter, [item], bucket)
            if item.status is TaskStatus.MOVED or item.trash_path:
                item.status = TaskStatus.MOVED
                item.trash_path = item.trash_path or join_cd2_path(
                    join_cd2_path(trash_root, item.month), item.name
                )
                _delete_chunk(
                    adapter, [item], permanent=permanent, verify=True, log=None
                )
            if item.status is TaskStatus.VERIFIED:
                item.note = f"第 {attempt} 次重试成功"
                item.done_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                _record(log, item)
            elif item.status is not TaskStatus.FAILED:
                item.status = TaskStatus.FAILED
                item.note = "重试后仍未删除"
                still_failed.append(item)
            else:
                still_failed.append(item)
        pending = still_failed


def _mark_failed(item: DuplicatePair, exc: CD2AssistantError) -> None:
    item.status = TaskStatus.FAILED
    detail = f"；{exc.detail}" if getattr(exc, "detail", "") else ""
    item.note = f"{exc.message}{detail}"
    LOGGER.error("清理失败 src=%s：%s", item.src, item.note)


def _ensure_dir(adapter: CD2Adapter, path: str) -> str:
    target = normalize_cd2_path(path)
    if target == "/" or adapter.get_entry(target) is not None:
        return target
    parent = parent_cd2_path(target)
    if parent != "/":
        _ensure_dir(adapter, parent)
    adapter.create_folder(parent, basename_cd2_path(target))
    LOGGER.info("已创建目录 %s", target)
    return target


def _record(log: CsvAppender | None, item: DuplicatePair) -> None:
    if log is None:
        return
    log.append(
        [
            item.done_at,
            status_label(item.status),
            item.status.value,
            item.month,
            item.name,
            format_size(item.size),
            item.src,
            item.dest,
            item.trash_path,
            item.note,
            item.attempts,
        ]
    )


def _emit(progress: Progress | None, message: str) -> None:
    if progress is not None:
        progress(message)


# ---------------------------------------------------------------- 计划文件


def write_plan(path: Path, plan: DuplicatePlan) -> int:
    rows = [
        [
            status_label(item.status),
            item.status.value,
            item.month,
            item.name,
            format_size(item.size),
            item.size if item.size is not None else "",
            format_size(item.dest_size),
            item.dest_size if item.dest_size is not None else "",
            item.src_modified,
            item.dest_modified,
            item.src,
            item.dest,
            item.note,
            item.attempts,
        ]
        for item in [*plan.pairs, *plan.mismatched]
    ]
    return write_table(Path(path), DUPLICATE_PLAN_FIELDS, rows)


def read_plan(path: Path) -> list[DuplicatePair]:
    """从 CSV 还原待清理条目；只有状态为 planned 的行会被执行。"""
    pairs: list[DuplicatePair] = []
    for row in read_table(Path(path)):
        status = status_from_csv(row.get("status"), row.get("状态"))
        pairs.append(
            DuplicatePair(
                name=row.get("文件名", ""),
                month=row.get("月份", ""),
                src=row.get("源路径", ""),
                dest=row.get("保留副本", ""),
                size=_to_int(row.get("字节数")),
                dest_size=_to_int(row.get("目标字节数")),
                src_modified=row.get("源修改时间", "-"),
                dest_modified=row.get("目标修改时间", "-"),
                status=status,
                note=row.get("备注", ""),
                attempts=_to_int(row.get("尝试次数")) or 0,
            )
        )
    return pairs


def _to_int(text: str | None) -> int | None:
    raw = str(text or "").strip()
    if not raw:
        return None
    try:
        return int(float(raw))
    except ValueError:
        return None


def write_done_log(path: Path) -> CsvAppender:
    return CsvAppender(Path(path), CLEANUP_DONE_FIELDS)
