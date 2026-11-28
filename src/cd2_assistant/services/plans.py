"""计划文件的读写（CSV，utf-8-sig 便于 Excel 直接打开）。

存在的意义：把“生成计划”和“执行计划”解耦——用户确认过的那份 CSV 才是
执行依据，执行前不再重新扫描（消除 TOCTOU：确认的清单 ≠ 实际执行的清单）。
"""

from __future__ import annotations

import csv
from pathlib import Path
from typing import Any, Iterable, Iterator, Sequence

from .models import STATUS_LABELS, TaskStatus

__all__ = [
    "CsvAppender",
    "read_table",
    "status_from_csv",
    "status_label",
    "write_table",
]


def status_label(status: TaskStatus) -> str:
    return STATUS_LABELS.get(status, str(status))


def status_from_csv(raw: str | None, fallback: str | None = None) -> TaskStatus:
    """把 CSV 里的状态还原成枚举（优先机读列，其次中文标签）。"""
    text = str(raw or "").strip()
    if text:
        for member in TaskStatus:
            if member.value == text:
                return member
    label = str(fallback or "").strip()
    for member, value in STATUS_LABELS.items():
        if value == label:
            return member
    return TaskStatus.PLANNED


def write_table(path: Path, fields: Sequence[str], rows: Iterable[Sequence[Any]]) -> int:
    """写出 CSV，返回数据行数。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(fields)
        for row in rows:
            writer.writerow(row)
            count += 1
    return count


def read_table(path: Path) -> Iterator[dict[str, str]]:
    """读取 CSV（跳过 BOM），逐行产出 ``{列名: 值}``。"""
    with Path(path).open("r", encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            yield {str(key).strip(): (value or "").strip() for key, value in row.items()}


class CsvAppender:
    """逐条追加落盘，进程中断也能保留已完成记录（兼作回滚清单）。"""

    def __init__(self, path: Path, fields: Sequence[str]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self._handle = path.open("w", encoding="utf-8-sig", newline="")
        self._writer = csv.writer(self._handle)
        self._writer.writerow(fields)
        self._handle.flush()

    def append(self, row: Sequence[Any]) -> None:
        self._writer.writerow(row)
        self._handle.flush()

    def close(self) -> None:
        if not self._handle.closed:
            self._handle.close()

    def __enter__(self) -> "CsvAppender":
        return self

    def __exit__(self, *_exc_info: object) -> None:
        self.close()
