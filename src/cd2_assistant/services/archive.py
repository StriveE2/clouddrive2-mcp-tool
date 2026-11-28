"""按月归档服务：生成计划 → 按计划执行 → 逐条校验 → 自动重试。

设计要点（针对真实 CloudDrive2 的行为）：

* 目录列表存在缓存，会返回已移动文件的旧条目（“幽灵”），因此扫描阶段对
  每个计划项都要用 ``find_file_by_path`` 复核源文件是否真的存在；
* ``MoveFile`` 返回成功不代表落地，执行后必须逐个确认目标位置能查到文件，
  查不到则重试，重试仍失败才判定失败；
* 执行只认计划（CSV），不再重新扫描，避免“确认的清单 ≠ 执行的清单”。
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
from ..utils.media_naming import (
    is_media_file,
    is_temp_upload_file,
    month_from_timestamp,
    parse_shot_month,
)
from ..utils.path_utils import (
    basename_cd2_path,
    format_size,
    join_cd2_path,
    normalize_cd2_path,
    parent_cd2_path,
)
from .models import MediaMove, TaskStatus
from .plans import CsvAppender, read_table, status_from_csv, status_label, write_table
from .probes import DEFAULT_VERIFY_WORKERS, exists_many

__all__ = [
    "ARCHIVE_DONE_FIELDS",
    "ARCHIVE_PLAN_FIELDS",
    "ArchivePlan",
    "BASIS_LABELS",
    "ExecutionReport",
    "classify_entries",
    "execute_plan",
    "read_plan",
    "scan_plan",
    "summarize",
    "verify_items",
    "wait_until_quiet",
    "write_done_log",
    "write_plan",
]

LOGGER = get_logger("services.archive")

#: 日期依据的中文标签
BASIS_LABELS: dict[str, str] = {
    "paren-main": "括号前主名",
    "dash": "短横线日期",
    "underscore": "下划线日期",
    "digit14": "14 位时间戳",
    "digit8": "8 位日期",
    "epoch": "13 位 epoch 毫秒",
    "mtime": "文件修改时间",
    "temp": "-",
    "no-date": "-",
}

ARCHIVE_PLAN_FIELDS: tuple[str, ...] = (
    "状态",
    "status",
    "月份",
    "文件名",
    "大小",
    "字节数",
    "日期依据",
    "源路径",
    "目标目录",
    "备注",
    "尝试次数",
    "完成时间",
)

ARCHIVE_DONE_FIELDS: tuple[str, ...] = (
    "完成时间",
    "状态",
    "status",
    "月份",
    "文件名",
    "大小",
    "字节数",
    "源路径",
    "目标路径",
    "备注",
    "尝试次数",
)

Progress = Callable[[str], None]


@dataclass(slots=True)
class ArchivePlan:
    """一次扫描得到的归档计划。"""

    root: str
    moves: list[MediaMove] = field(default_factory=list)
    stats: Counter[str] = field(default_factory=Counter)
    existing_months: set[str] = field(default_factory=set)

    def rows(self, *statuses: TaskStatus) -> list[MediaMove]:
        wanted = set(statuses)
        return [item for item in self.moves if item.status in wanted]

    @property
    def pending(self) -> list[MediaMove]:
        return [item for item in self.moves if item.actionable]

    def limit(self, count: int) -> None:
        """只保留前 ``count`` 个待执行项，其余标记为未处理。"""
        if count <= 0:
            return
        pending = sorted(self.pending, key=lambda item: (item.month, item.name))
        for item in pending[count:]:
            item.status = TaskStatus.SKIPPED
            item.note = f"超出 --limit {count}，本次未处理"


@dataclass(slots=True)
class ExecutionReport:
    """执行结果汇总。"""

    verified: int = 0
    submitted: int = 0
    failed: int = 0
    skipped: int = 0
    created_dirs: list[str] = field(default_factory=list)
    failures: list[MediaMove] = field(default_factory=list)


# ---------------------------------------------------------------- 扫描 / 计划


def scan_plan(
    adapter: CD2Adapter,
    root: str = "/",
    *,
    include_epoch: bool = False,
    fallback_mtime: bool = False,
    verify_sources: bool = True,
    verify_workers: int = DEFAULT_VERIFY_WORKERS,
    progress: Progress | None = None,
) -> ArchivePlan:
    """枚举源目录并生成归档计划（只读）。"""
    target = normalize_cd2_path(root)
    _emit(progress, f"正在扫描 {target} …")
    entries = adapter.list_all_entries(target, force_refresh=True)

    moves, stats = classify_entries(
        entries, target, include_epoch=include_epoch, fallback_mtime=fallback_mtime
    )
    existing = snapshot_month_dirs(adapter, target, {item.month for item in moves if item.month})

    for item in moves:
        if not item.actionable:
            continue
        if item.name in existing.get(item.month, set()):
            item.status = TaskStatus.CONFLICT
            item.note = "目标目录已存在同名文件，已跳过"
            stats["planned"] -= 1
            stats["conflict"] += 1

    if verify_sources and any(item.actionable for item in moves):
        _verify_sources(adapter, moves, stats, progress, workers=verify_workers)

    plan = ArchivePlan(root=target, moves=moves, stats=stats, existing_months=set(existing))
    LOGGER.info(
        "归档计划完成 root=%s planned=%d conflict=%d ghost=%d",
        target,
        stats["planned"],
        stats["conflict"],
        stats["ghost"],
    )
    return plan


def classify_entries(
    entries: Iterable[FileEntry],
    root: str,
    *,
    include_epoch: bool = False,
    fallback_mtime: bool = False,
) -> tuple[list[MediaMove], Counter[str]]:
    """把目录条目转换成带状态的计划项（纯计算，不发 RPC）。

    :param include_epoch: 是否把文件名里的 13 位 epoch 毫秒当作拍摄时间
    :param fallback_mtime: 文件名里确实没有日期时，是否退回用条目的修改时间
        归月（``basis="mtime"``）。默认关闭：云盘上的修改时间常是上传时间，
        只有调用方明确知道"这批文件的修改时间可信"时才应打开。
    """
    moves: list[MediaMove] = []
    stats: Counter[str] = Counter()

    for entry in entries:
        if entry.is_dir:
            stats["directories"] += 1
            continue
        stats["files"] += 1

        name = entry.name or basename_cd2_path(entry.path)
        if is_temp_upload_file(name):
            stats["temp"] += 1
            moves.append(
                MediaMove(
                    name=name,
                    src=entry.path,
                    size=entry.size,
                    basis="temp",
                    status=TaskStatus.TEMP,
                    note="CloudDrive2 临时上传文件",
                )
            )
            continue

        if not is_media_file(name):
            stats["not-media"] += 1
            continue

        stats["media"] += 1
        month, basis = parse_shot_month(name, include_epoch=include_epoch)
        note = ""
        # 兜底只处理"文件名确实没有日期"，不动 PENDING_EPOCH：后者是"有 epoch 但没开开关"，
        # 若静默按修改时间归月，会把日期判错且用户无从察觉。
        if month is None and fallback_mtime and basis != "epoch":
            fallback_month = month_from_timestamp(entry.modified)
            if fallback_month is not None:
                month, basis = fallback_month, "mtime"
                note = "文件名无日期，按修改时间归月"
        if month is None:
            pending_epoch = basis == "epoch"
            status = TaskStatus.PENDING_EPOCH if pending_epoch else TaskStatus.NO_DATE
            note = (
                "文件名只有 13 位时间戳，如确认可加 --include-epoch"
                if pending_epoch
                else "文件名里没有可解析的日期，保持原位"
            )
            stats[status.value] += 1
            moves.append(
                MediaMove(
                    name=name,
                    src=entry.path,
                    size=entry.size,
                    basis=basis,
                    status=status,
                    note=note,
                )
            )
            continue

        stats["planned"] += 1
        moves.append(
            MediaMove(
                name=name,
                src=entry.path,
                month=month,
                size=entry.size,
                basis=basis,
                note=note,
                dest_dir=join_cd2_path(root, month),
            )
        )

    return moves, stats


def summarize(
    adapter: CD2Adapter,
    root: str = "/",
    *,
    include_epoch: bool = False,
    fallback_mtime: bool = False,
) -> Counter[str]:
    """快速统计源目录现状（只列表，不逐条核实，用于执行后复核）。"""
    target = normalize_cd2_path(root)
    entries = adapter.list_all_entries(target, force_refresh=True)
    _moves, stats = classify_entries(
        entries, target, include_epoch=include_epoch, fallback_mtime=fallback_mtime
    )
    stats["entries"] = len(entries)
    return stats


def snapshot_month_dirs(
    adapter: CD2Adapter, root: str, months: Iterable[str]
) -> dict[str, set[str]]:
    """快照目标月份目录的现有文件名（每个目录 1 次 RPC，强制刷新）。"""
    snapshot: dict[str, set[str]] = {}
    for month in sorted({month for month in months if month}):
        dest = join_cd2_path(root, month)
        try:
            entries = adapter.list_all_entries(dest, force_refresh=True)
        except CD2FileNotFoundError:
            snapshot[month] = set()
            continue
        snapshot[month] = {entry.name for entry in entries}
    return snapshot


def _verify_sources(
    adapter: CD2Adapter,
    moves: Sequence[MediaMove],
    stats: Counter[str],
    progress: Progress | None,
    *,
    workers: int = DEFAULT_VERIFY_WORKERS,
) -> None:
    """剔除只在目录列表缓存里存在的“幽灵”源文件（并发探测）。"""
    candidates = [item for item in moves if item.actionable]
    _emit(progress, f"正在核实 {len(candidates)} 个源文件是否存在（并发 {workers}）…")
    flags = exists_many(adapter, [item.src for item in candidates], workers=workers)
    for item, exists in zip(candidates, flags):
        if exists is True:
            continue
        if exists is None:
            stats["unverified"] += 1  # 探测出错：保留在计划里，交给执行阶段重试
            continue
        item.status = TaskStatus.GHOST
        item.note = "目录列表缓存残留，服务端已无该条目"
        stats["planned"] -= 1
        stats["ghost"] += 1


def wait_until_quiet(
    adapter: CD2Adapter,
    root: str = "/",
    *,
    seconds: float = 60.0,
    interval: float = 5.0,
    timeout: float | None = None,
    progress: Progress | None = None,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> bool:
    """等 ``root`` 的目录列表连续 ``seconds`` 秒不再变化。

    手机相册同步会在后台持续写入，边同步边搬文件会出现"刚移走的又被同步回来"
    的混乱。判据取**条目名集合**（不含修改时间/大小）连续不变：名字集合才是
    "有没有新文件进来"的信号，比时间戳稳定得多。

    :param seconds: 需要连续稳定的秒数，``<= 0`` 直接返回 True（关闭闸门）
    :param interval: 采样间隔（``<= 0`` 按 0.5 秒处理）
    :param timeout: 总等待上限，默认 ``3 * seconds``；超时返回 False
    :param clock/sleep: 便于测试注入的时间源
    """
    if seconds <= 0:
        return True
    target = normalize_cd2_path(root)
    limit = timeout if timeout is not None else seconds * 3
    step = interval if interval > 0 else 0.5
    started = clock()
    previous: frozenset[str] | None = None
    stable_since = started

    while True:
        try:
            names = frozenset(
                entry.name for entry in adapter.list_all_entries(target, force_refresh=True)
            )
        except CD2AssistantError as exc:
            LOGGER.warning("静默检测读取目录失败 root=%s：%s", target, exc)
            _emit(progress, f"静默检测读取目录失败：{exc.message}")
            return False

        now = clock()
        if names != previous:
            previous = names
            stable_since = now
            _emit(progress, f"目录仍在变化（{len(names)} 项），继续等待静默 {seconds:.0f}s …")
        elif now - stable_since >= seconds:
            _emit(progress, f"目录已静默 {seconds:.0f}s（{len(names)} 项），可以开始整理。")
            return True

        if now - started > limit:
            LOGGER.warning("等待目录静默超时 root=%s timeout=%.0fs", target, limit)
            _emit(progress, f"等待目录静默超时（{limit:.0f}s），请等同步结束后重试。")
            return False
        sleep(step)


# ---------------------------------------------------------------- 执行


def execute_plan(
    adapter: CD2Adapter,
    plan: ArchivePlan,
    *,
    batch_size: int = 40,
    batch_delay: float = 0.0,
    verify: bool = True,
    verify_workers: int = DEFAULT_VERIFY_WORKERS,
    max_retries: int = 2,
    retry_delay: float = 3.0,
    log: CsvAppender | None = None,
    progress: Progress | None = None,
) -> ExecutionReport:
    """按计划执行移动，必要时逐条校验并重试。"""
    report = ExecutionReport()
    all_items = plan.pending
    if not all_items:
        return report

    months = sorted({item.month for item in all_items})
    report.created_dirs, failed_months = ensure_month_dirs(
        adapter, plan.root, months, progress=progress
    )

    # 目标月份目录建不出来的，先标记失败并跳过，不拖累其它月份
    items = all_items
    if failed_months:
        blocked = [item for item in all_items if item.month in failed_months]
        for item in blocked:
            item.status = TaskStatus.FAILED
            item.note = f"目标月份目录 /{item.month} 创建失败，未移动（可稍后重跑）"
        items = [item for item in all_items if item.month not in failed_months]
        _emit(
            progress,
            f"  跳过 {len(blocked)} 个文件：{len(failed_months)} 个月份目录创建失败"
            f"（{'、'.join(sorted(failed_months))}）",
        )

    grouped: dict[str, list[MediaMove]] = {}
    for item in items:
        grouped.setdefault(item.dest_dir, []).append(item)

    total = len(items)
    done = 0
    size = max(1, batch_size)
    chunks: list[tuple[str, list[MediaMove]]] = []
    for dest_dir in sorted(grouped):
        bucket = grouped[dest_dir]
        for start in range(0, len(bucket), size):
            chunks.append((dest_dir, bucket[start : start + size]))

    for index, (dest_dir, chunk) in enumerate(chunks):
        if index and batch_delay > 0:
            time.sleep(batch_delay)
        _move_chunk(adapter, chunk, dest_dir)
        done += len(chunk)
        _emit(progress, f"  移动进度 {done}/{total}")

    if verify:
        _emit(progress, f"正在校验 {total} 个目标位置 …")
        verify_items(adapter, items, workers=verify_workers)
        if max_retries > 0:
            _retry_failed(
                adapter,
                items,
                attempts=max_retries,
                delay=retry_delay,
                log=log,
                progress=progress,
            )
    else:
        for item in items:
            if item.status is TaskStatus.MOVED:
                item.status = TaskStatus.VERIFIED
                item.note = "未开启校验，按 API 返回视为成功"

    for item in all_items:
        if item.status is TaskStatus.VERIFIED:
            report.verified += 1
            item.done_at = item.done_at or datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            _record(log, item)
        elif item.status is TaskStatus.FAILED:
            report.failed += 1
            report.failures.append(item)
            _record(log, item)
        else:
            report.submitted += 1

    return report


def ensure_month_dirs(
    adapter: CD2Adapter,
    root: str,
    months: Iterable[str],
    *,
    progress: Progress | None = None,
    attempts: int = 2,
) -> tuple[list[str], dict[str, str]]:
    """创建缺失的月份目录。

    云盘侧的 ``CreateFolder`` 会整段时间失败（实测：后台同步满载时返回
    ``INTERNAL``，且与目录名无关）。这时若直接抛错，整批 700+ 文件一个都动不了；
    更合理的做法是把"建不出来的月份"交回调用方，其余月份照常执行，失败的等
    同步结束后重跑即可。

    :param attempts: 单个目录的尝试次数（默认 2，用来吃掉偶发抖动）
    :return: ``(实际新建的目录名, {月份: 失败原因})``
    """
    created: list[str] = []
    failed: dict[str, str] = {}
    for month in sorted({month for month in months if month}):
        dest = join_cd2_path(root, month)
        if adapter.get_entry(dest) is not None:
            continue
        last_error = ""
        for attempt in range(1, max(1, attempts) + 1):
            try:
                adapter.create_folder(root, month)
            except CD2AssistantError as exc:
                last_error = exc.message
                LOGGER.warning(
                    "创建月份目录失败 %s（第 %d/%d 次）：%s", dest, attempt, attempts, exc.message
                )
                if attempt < attempts:
                    time.sleep(1.5)
                continue
            created.append(month)
            _emit(progress, f"  已创建目录 {dest}")
            LOGGER.info("已创建月份目录 %s", dest)
            last_error = ""
            break
        if last_error:
            failed[month] = last_error
            _emit(progress, f"  无法创建目录 {dest}：{last_error}")
    return created, failed


def _move_chunk(adapter: CD2Adapter, chunk: Sequence[MediaMove], dest_dir: str) -> None:
    """批量移动一批；整批失败时降级为逐文件，保证失败可定位。"""
    sources = [item.src for item in chunk]
    try:
        adapter.move(sources, dest_dir)
    except CD2AssistantError as exc:
        if len(chunk) == 1:
            _mark_move_failed(chunk[0], exc)
            return
        LOGGER.warning("批量移动失败，改为逐文件重试 %s：%s", dest_dir, exc)
        for item in chunk:
            _move_single(adapter, item)
        return

    for item in chunk:
        item.status = TaskStatus.MOVED
        item.done_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    LOGGER.info("批量移动提交 count=%d dest=%s", len(chunk), dest_dir)


def _move_single(adapter: CD2Adapter, item: MediaMove) -> None:
    try:
        adapter.move([item.src], item.dest_dir)
    except CD2AssistantError as exc:
        _mark_move_failed(item, exc)
        return
    item.status = TaskStatus.MOVED
    item.done_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _mark_move_failed(item: MediaMove, exc: CD2AssistantError) -> None:
    item.status = TaskStatus.FAILED
    detail = f"；{exc.detail}" if getattr(exc, "detail", "") else ""
    item.note = f"{exc.message}{detail}"
    LOGGER.error("移动失败 src=%s：%s", item.src, item.note)


def verify_items(
    adapter: CD2Adapter, items: Sequence[MediaMove], *, workers: int = DEFAULT_VERIFY_WORKERS
) -> None:
    """确认目标位置确实存在该文件；查不到就判失败并交给重试。

    ``workers > 1`` 时并发探测（每文件 1 次 RPC，串行在千级文件时太慢）。
    """
    targets = [item for item in items if item.status in (TaskStatus.MOVED, TaskStatus.FAILED)]
    if not targets:
        return
    results = exists_many(adapter, [item.dest for item in targets], workers=workers)
    for item, exists in zip(targets, results):
        if exists:
            item.status = TaskStatus.VERIFIED
            item.note = item.note or "已在目标目录核实"
            continue
        item.status = TaskStatus.FAILED
        item.note = (
            "移动返回成功，但目标目录未找到该文件"
            if exists is False
            else "校验探测失败（网络或服务异常），交由重试处理"
        )


def _retry_failed(
    adapter: CD2Adapter,
    items: Sequence[MediaMove],
    *,
    attempts: int,
    delay: float,
    log: CsvAppender | None,
    progress: Progress | None,
) -> None:
    """对校验失败的条目做有限次重试（含“上次其实已落地”的补偿判断）。"""
    pending = [item for item in items if item.status is TaskStatus.FAILED]
    for attempt in range(1, attempts + 1):
        if not pending:
            return
        if delay > 0:
            time.sleep(delay)
        _emit(progress, f"  第 {attempt}/{attempts} 次重试，待处理 {len(pending)} 个")
        still_failed: list[MediaMove] = []
        for item in pending:
            item.attempts = attempt
            if adapter.get_entry(item.dest) is not None:
                item.status = TaskStatus.VERIFIED
                item.note = f"第 {attempt} 次重试前发现已落地"
                continue
            if adapter.get_entry(item.src) is None:
                item.note = "源文件已不存在且目标未找到，需人工确认"
                still_failed.append(item)
                continue
            _move_single(adapter, item)
            if item.status is TaskStatus.MOVED and adapter.get_entry(item.dest) is not None:
                item.status = TaskStatus.VERIFIED
                item.note = f"第 {attempt} 次重试成功"
                item.done_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                _record(log, item)
            else:
                item.status = TaskStatus.FAILED
                still_failed.append(item)
        pending = still_failed


def _record(log: CsvAppender | None, item: MediaMove) -> None:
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
            item.size if item.size is not None else "",
            item.src,
            item.dest,
            item.note,
            item.attempts,
        ]
    )


def _emit(progress: Progress | None, message: str) -> None:
    if progress is not None:
        progress(message)


# ---------------------------------------------------------------- 计划文件


def write_plan(path: Path, plan: ArchivePlan) -> int:
    """把计划写成 CSV（含机读状态列，可原样回读执行）。"""
    rows = [
        [
            status_label(item.status),
            item.status.value,
            item.month,
            item.name,
            format_size(item.size),
            item.size if item.size is not None else "",
            BASIS_LABELS.get(item.basis, item.basis),
            item.src,
            item.dest_dir,
            item.note,
            item.attempts,
            item.done_at,
        ]
        for item in plan.moves
    ]
    return write_table(Path(path), ARCHIVE_PLAN_FIELDS, rows)


def read_plan(path: Path) -> ArchivePlan:
    """从 CSV 还原计划；只有状态为 planned 的行会被执行。"""
    root = "/"
    root_fixed = False
    moves: list[MediaMove] = []
    stats: Counter[str] = Counter()
    for row in _read_plan_rows(Path(path)):
        dest_dir = row.get("目标目录", "")
        if dest_dir and not root_fixed:
            root = parent_cd2_path(dest_dir)
            root_fixed = True
        status = status_from_csv(row.get("status"), row.get("状态"))
        month = row.get("月份", "")
        item = MediaMove(
            name=row.get("文件名", ""),
            src=row.get("源路径", ""),
            month=month,
            size=_to_int(row.get("字节数")),
            basis="plan",
            status=status,
            note=row.get("备注", ""),
            dest_dir=dest_dir or (join_cd2_path(root, month) if month else ""),
            attempts=_to_int(row.get("尝试次数")) or 0,
        )
        moves.append(item)
        if item.actionable:
            stats["planned"] += 1
    return ArchivePlan(root=root, moves=moves, stats=stats)


def _read_plan_rows(path: Path) -> list[dict[str, str]]:
    return list(read_table(path))


def _to_int(text: str | None) -> int | None:
    raw = str(text or "").strip()
    if not raw:
        return None
    try:
        return int(float(raw))
    except ValueError:
        return None


def write_done_log(path: Path) -> CsvAppender:
    """创建执行记录文件（逐条 flush，可中断恢复）。"""
    return CsvAppender(Path(path), ARCHIVE_DONE_FIELDS)
