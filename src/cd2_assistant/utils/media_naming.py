"""媒体文件识别与拍摄月份解析。

**纯函数模块，无任何 IO**：只依赖文件名，便于单元测试与在脚本/工具间复用。

三条业务规则（与用户确认过的归档约定一致）：

1. 只有扩展名命中白名单的文件才算"照片/视频"，其它类型原样不动；
2. 月份默认**只从文件名解析**，不看 ``modified``（云盘上的修改时间普遍是上传时间）；
   文件名确实没有日期时，调用方可显式用 :func:`month_from_timestamp` 拿修改时间兜底；
3. 以 ``.`` 开头或 ``.z<32位十六进制哈希>`` 结尾的是 CloudDrive2 上传临时文件，
   必须跳过（移动会破坏正在进行的上传，或留下带哈希后缀的垃圾文件）。
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import AbstractSet, Final

__all__ = [
    "MEDIA_EXTENSIONS",
    "PHOTO_EXTENSIONS",
    "VIDEO_EXTENSIONS",
    "is_media_file",
    "is_temp_upload_file",
    "media_extension",
    "month_from_timestamp",
    "parse_shot_month",
]

#: 照片扩展名（含 RAW 格式）
PHOTO_EXTENSIONS: Final[frozenset[str]] = frozenset(
    {
        "jpg",
        "jpeg",
        "jpe",
        "png",
        "gif",
        "webp",
        "bmp",
        "tif",
        "tiff",
        "heic",
        "heif",
        "avif",
        "dng",
        "raw",
        "cr2",
        "cr3",
        "nef",
        "arw",
        "raf",
        "rw2",
        "orf",
        "srw",
        "pef",
    }
)

#: 视频扩展名
VIDEO_EXTENSIONS: Final[frozenset[str]] = frozenset(
    {
        "mp4",
        "mov",
        "m4v",
        "avi",
        "mkv",
        "wmv",
        "flv",
        "f4v",
        "3gp",
        "3g2",
        "mpg",
        "mpeg",
        "mts",
        "m2ts",
        "ts",
        "webm",
        "rmvb",
        "rm",
        "vob",
        "asf",
    }
)

#: 归档处理的扩展名白名单
MEDIA_EXTENSIONS: Final[frozenset[str]] = PHOTO_EXTENSIONS | VIDEO_EXTENSIONS

#: 合理年份下界（低于它的多半是版本号/编号误命中）
MIN_YEAR: Final = 1990
#: 合理年份上界偏移（允许跨年拍摄的少量未来时间）
MAX_YEAR_OFFSET: Final = 1

#: CloudDrive2 临时文件后缀：``.z`` + 32 位十六进制
_TEMP_SUFFIX_RE: Final = re.compile(r"\.z[0-9a-f]{32}$", re.IGNORECASE)
#: ``TG-2021-03-04-112233445.mp4``
_DASH_DATE_RE: Final = re.compile(r"(?<!\d)(\d{4})-(\d{2})-(\d{2})(?!\d)")
#: ``IMG20200102_030405.jpg``
_UNDERSCORE_DATE_RE: Final = re.compile(r"(?<!\d)(\d{4})_(\d{2})_(\d{2})(?!\d)")
#: ``IMG20200102030405.jpg`` / ``VID20191231235959.mp4``
_DIGIT14_DATE_RE: Final = re.compile(r"(?<!\d)(\d{4})(\d{2})(\d{2})\d{6}(?!\d)")
#: ``20200102.jpg`` 这类只有日期的紧凑写法
_DIGIT8_DATE_RE: Final = re.compile(r"(?<!\d)(\d{4})(\d{2})(\d{2})(?!\d)")
#: 13 位 epoch 毫秒，如 ``1700000000000.png``
_EPOCH_MS_RE: Final = re.compile(r"(?<!\d)(\d{13})(?!\d)")
#: 云盘条目时间戳，如 ``2024-05-31 09:14:20`` / ``2024-05-31T09:14:20``
_TIMESTAMP_RE: Final = re.compile(r"^(\d{4})-(\d{1,2})-(\d{1,2})(?:[ T]|$)")


# ---------------------------------------------------------------- 临时文件


def is_temp_upload_file(name: str) -> bool:
    """判断是否为 CloudDrive2 上传过程产生的临时文件。

    命中任一条件即为临时文件（大小写不敏感）：

    * 以 ``.`` 开头（隐藏文件）；
    * 以 ``.z<32位十六进制>`` 结尾（CD2 分片写入的中间产物）。
    """
    text = str(name or "").strip()
    if not text:
        return False
    if text.startswith("."):
        return True
    return bool(_TEMP_SUFFIX_RE.search(text))


# ---------------------------------------------------------------- 扩展名


def media_extension(name: str) -> str | None:
    """取小写扩展名（不含点）。无扩展名或名称非法时返回 ``None``。"""
    text = str(name or "").strip()
    head, sep, tail = text.rpartition(".")
    if not sep or not head or not tail:
        return None
    extension = tail.lower()
    return extension or None


def is_media_file(name: str, extensions: AbstractSet[str] = MEDIA_EXTENSIONS) -> bool:
    """扩展名是否命中媒体白名单。"""
    extension = media_extension(name)
    return extension is not None and extension in extensions


# ---------------------------------------------------------------- 月份解析


def parse_shot_month(name: str, *, include_epoch: bool = False) -> tuple[str | None, str]:
    """从文件名解析拍摄月份。

    :param name: 文件名（不需要是完整路径）
    :param include_epoch: 是否把 13 位 epoch 毫秒时间戳当作拍摄时间
    :return: ``(月目录名 | None, 依据)``。依据取值：

        * ``paren-main``：``IMG20200102030405(20210304050607).jpg`` 取括号前主名
        * ``dash``：``TG-2021-03-07-...``
        * ``underscore``：``IMG20200102_030405.jpg``
        * ``digit14``：``IMG20200102030405.jpg``
        * ``digit8``：``20200102.jpg``
        * ``epoch``：13 位时间戳；返回 ``None`` 表示"有时间戳但未开启 include_epoch"
        * ``no-date``：完全没有可解析的日期

    日期必须真实存在且年份落在 ``MIN_YEAR..当前年+1``，避免把编号误判成日期。
    """
    text = str(name or "").strip()
    if not text:
        return None, "no-date"

    stem = _strip_extension(text)

    # 副本命名（如 "(20260526001326)"）里的时间是复制时间，取主名的日期更准确
    if "(" in stem:
        main = stem.partition("(")[0]
        parsed = _match_calendar_date(main)
        if parsed is not None:
            return parsed[0], "paren-main"

    parsed = _match_calendar_date(stem)
    if parsed is not None:
        return parsed

    epoch = _EPOCH_MS_RE.search(stem)
    if epoch is not None:
        month = _month_from_epoch_ms(int(epoch.group(1)))
        if month is not None and include_epoch:
            return month, "epoch"
        return None, "epoch"

    return None, "no-date"


def month_from_timestamp(value: str) -> str | None:
    """把云盘条目的时间字符串解析成月份目录名 ``YYYY-MM``。

    只用于"文件名里确实没有日期"时的兜底（由调用方显式开启），常见输入是
    ``FileEntry.modified``，形如 ``"2024-05-31 09:14:20"``（本地时区）或
    ``"2024-05-31T09:14:20"``。允许只给日期部分。

    :return: 合法时返回 ``"YYYY-MM"``；``"-"``、空串、格式不符、年份越界、
        月份/日期非法一律返回 ``None``（调用方应保持"无日期"语义，不要瞎猜）。
    """
    text = str(value or "").strip()
    if not text or text == "-":
        return None
    match = _TIMESTAMP_RE.match(text)
    if match is None:
        return None
    year, month = _normalize_year_month(match.group(1), match.group(2), match.group(3))
    if month is None:
        return None
    return f"{year:04d}-{month:02d}"


def _strip_extension(name: str) -> str:
    """去掉扩展名；不像扩展名的尾巴（过长/含符号）保留原样。"""
    head, sep, tail = name.rpartition(".")
    if not sep or not head:
        return name
    if not tail or len(tail) > 8 or not tail.isalnum():
        return name
    return head


def _match_calendar_date(text: str) -> tuple[str, str] | None:
    """按可靠性从高到低尝试各种日历日期写法。"""
    for regex, basis in (
        (_DASH_DATE_RE, "dash"),
        (_UNDERSCORE_DATE_RE, "underscore"),
        (_DIGIT14_DATE_RE, "digit14"),
        (_DIGIT8_DATE_RE, "digit8"),
    ):
        match = regex.search(text)
        if match is None:
            continue
        year, month = _normalize_year_month(match.group(1), match.group(2), match.group(3))
        if month is not None:
            return f"{year:04d}-{month:02d}", basis
    return None


def _normalize_year_month(year_text: str, month_text: str, day_text: str) -> tuple[int, int | None]:
    """校验年月日，返回 ``(year, month)``；非法时月份为 ``None``。"""
    year = int(year_text)
    month = int(month_text)
    day = int(day_text)
    if not (MIN_YEAR <= year <= datetime.now().year + MAX_YEAR_OFFSET):
        return year, None
    if not 1 <= month <= 12:
        return year, None
    try:
        datetime(year, month, day)
    except ValueError:
        return year, None
    return year, month


def _month_from_epoch_ms(value: int) -> str | None:
    """13 位 epoch 毫秒转月份（按 UTC 判定，避免受本机时区影响）。"""
    try:
        moment = datetime.fromtimestamp(value / 1000, tz=timezone.utc)
    except (OverflowError, OSError, ValueError):  # pragma: no cover - 极端值
        return None
    if not (MIN_YEAR <= moment.year <= datetime.now().year + MAX_YEAR_OFFSET):
        return None
    return f"{moment.year:04d}-{moment.month:02d}"
