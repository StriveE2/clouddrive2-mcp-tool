"""维护类服务的公共数据模型。

把状态收敛成 ``StrEnum``，避免散落的字符串字面量在不同脚本间漂移
（重构前曾出现 ``skip-no-date`` / ``no-date`` 不一致）。
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from ..utils.path_utils import join_cd2_path

__all__ = [
    "DuplicatePair",
    "MediaMove",
    "STATUS_LABELS",
    "TaskStatus",
]


class TaskStatus(StrEnum):
    """单个条目的处理状态。"""

    #: 计划内、等待执行
    PLANNED = "planned"
    #: 已提交移动（尚未校验）
    MOVED = "moved"
    #: 已在目标位置核实到文件
    VERIFIED = "verified"
    #: 目标目录已有同名文件，跳过以保护已有数据
    CONFLICT = "conflict"
    #: 文件名里没有可解析的日期
    NO_DATE = "no-date"
    #: 文件名只有 epoch 时间戳，需显式开启才处理
    PENDING_EPOCH = "pending-epoch"
    #: CloudDrive2 上传临时文件，一律不动
    TEMP = "temp"
    #: 同名但字节数不同，必须人工确认
    MISMATCH = "mismatch"
    #: 只存在于目录列表缓存，服务端已无该条目
    GHOST = "ghost"
    #: 超过 --limit 或用户筛选范围，本次不处理
    SKIPPED = "skipped"
    #: 操作失败（含校验失败与重试耗尽）
    FAILED = "failed"


#: 中文标签，供控制台与 CSV 共用，避免两处不一致
STATUS_LABELS: dict[TaskStatus, str] = {
    TaskStatus.PLANNED: "待执行",
    TaskStatus.MOVED: "已提交",
    TaskStatus.VERIFIED: "已完成",
    TaskStatus.CONFLICT: "重名跳过",
    TaskStatus.NO_DATE: "无日期",
    TaskStatus.PENDING_EPOCH: "待确认时间戳",
    TaskStatus.TEMP: "临时文件跳过",
    TaskStatus.MISMATCH: "大小不同",
    TaskStatus.GHOST: "索引残留",
    TaskStatus.SKIPPED: "未处理",
    TaskStatus.FAILED: "失败",
}


@dataclass(slots=True)
class MediaMove:
    """一个媒体文件的目标位置与处理状态。"""

    name: str
    src: str
    month: str = ""
    size: int | None = None
    basis: str = "no-date"
    status: TaskStatus = TaskStatus.PLANNED
    note: str = ""
    dest_dir: str = ""
    done_at: str = ""
    attempts: int = 0

    @property
    def dest(self) -> str:
        return join_cd2_path(self.dest_dir, self.name) if self.dest_dir else ""

    @property
    def actionable(self) -> bool:
        return self.status is TaskStatus.PLANNED


@dataclass(slots=True)
class DuplicatePair:
    """一组“根目录副本 → 月份目录正本”的重复文件。"""

    name: str
    month: str
    src: str
    dest: str
    size: int | None
    dest_size: int | None = None
    src_modified: str = "-"
    dest_modified: str = "-"
    status: TaskStatus = TaskStatus.PLANNED
    note: str = ""
    trash_path: str = ""
    done_at: str = ""
    attempts: int = 0

    @property
    def actionable(self) -> bool:
        return self.status is TaskStatus.PLANNED
