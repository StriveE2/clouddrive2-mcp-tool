"""路径规范化与安全守卫。

两类路径必须严格区分：

* **CD2 路径**：以 ``/`` 开头的云盘虚拟路径（``/115/电影``），只能交给 SDK；
* **本地路径**：Windows 文件系统路径，必须限制在配置的下载目录白名单内。

所有进入 SDK 或本地文件系统的路径都必须先经过本模块处理。
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Final

from ..core.exceptions import LocalFileError, PathSafetyError

ROOT_PATH: Final = "/"

#: Windows 文件名非法字符（云盘名若含这些字符，落到本地会失败，提前拦截）
_FORBIDDEN_NAME_CHARS: Final = set('/\\:*?"<>|')
_MAX_NAME_LENGTH: Final = 255
_SIZE_UNITS: Final = ("B", "KB", "MB", "GB", "TB", "PB")


# ---------------------------------------------------------------- CD2 路径


def normalize_cd2_path(path: str | None) -> str:
    """规范化 CloudDrive2 路径。

    - 反斜杠统一为 ``/``
    - 折叠重复斜杠、丢弃 ``.`` 段
    - 拒绝 ``..`` 段（防穿越）
    - 补齐前导 ``/``、去掉结尾 ``/``（根目录除外）

    :raises PathSafetyError: 空路径、包含 ``..``、包含 NUL 字符
    """
    if path is None:
        raise PathSafetyError("路径不能为空。")
    text = str(path).strip()
    if not text:
        raise PathSafetyError("路径不能为空。")
    if "\x00" in text:
        raise PathSafetyError("路径包含非法字符（NUL）。", detail=repr(text))

    text = text.replace("\\", "/")
    segments: list[str] = []
    for segment in text.split("/"):
        if segment in ("", "."):
            continue
        if segment == "..":
            raise PathSafetyError(
                "路径不允许包含 '..'（已阻止路径穿越）。",
                detail=f"原始路径：{path!r}",
            )
        segments.append(segment)
    return ROOT_PATH + "/".join(segments)


def is_root_path(path: str | None) -> bool:
    try:
        return normalize_cd2_path(path) == ROOT_PATH
    except PathSafetyError:
        return False


def path_depth(path: str | None) -> int:
    """路径层级深度。``/`` 为 0，``/115`` 为 1。"""
    normalized = normalize_cd2_path(path)
    if normalized == ROOT_PATH:
        return 0
    return len(normalized.strip(ROOT_PATH).split("/"))


def join_cd2_path(parent: str, *names: str) -> str:
    """拼接 CD2 路径，自动处理斜杠。"""
    base = normalize_cd2_path(parent)
    parts = [base.lstrip(ROOT_PATH)] if base != ROOT_PATH else []
    for name in names:
        text = str(name).strip().replace("\\", "/").strip("/")
        if text:
            parts.append(text)
    joined = "/".join(parts)
    return ROOT_PATH + joined if joined else ROOT_PATH


def parent_cd2_path(path: str) -> str:
    normalized = normalize_cd2_path(path)
    if normalized == ROOT_PATH:
        return ROOT_PATH
    head, _, _ = normalized.rpartition("/")
    return head or ROOT_PATH


def basename_cd2_path(path: str) -> str:
    normalized = normalize_cd2_path(path)
    if normalized == ROOT_PATH:
        return ROOT_PATH
    _, _, tail = normalized.rpartition("/")
    return tail


def validate_entry_name(name: str | None) -> str:
    """校验新建文件/文件夹名称（单段，不含分隔符）。"""
    if name is None:
        raise PathSafetyError("名称不能为空。")
    text = str(name).strip()
    if not text:
        raise PathSafetyError("名称不能为空。")
    if text in (".", ".."):
        raise PathSafetyError("名称不能是 '.' 或 '..'。")
    if "/" in text or "\\" in text:
        raise PathSafetyError(
            "名称不能包含路径分隔符，请分别指定父目录与名称。",
            detail=f"名称：{text!r}",
        )
    illegal = sorted({char for char in text if char in _FORBIDDEN_NAME_CHARS})
    if illegal:
        raise PathSafetyError(
            f"名称包含 Windows 不支持或易混淆的字符：{' '.join(illegal)}",
            detail=f"名称：{text!r}",
        )
    if len(text) > _MAX_NAME_LENGTH:
        raise PathSafetyError(f"名称过长（超过 {_MAX_NAME_LENGTH} 字符）。")
    if text.endswith(".") or text.endswith(" "):
        raise PathSafetyError("名称不能以空格或英文句点结尾（Windows 限制）。")
    return text


def ensure_deletable(path: str | None) -> str:
    """删除前的安全校验，返回规范化路径。

    拦截规则：
    1. 禁止删除根目录 ``/``；
    2. 禁止删除层级为 1 的路径（CD2 中通常是云盘挂载根，如 ``/115``）。

    :raises PathSafetyError: 命中拦截规则
    """
    normalized = normalize_cd2_path(path)
    if normalized == ROOT_PATH:
        raise PathSafetyError(
            "禁止删除根目录 '/'。",
            detail="该操作会清空整个 CloudDrive2，已强制拦截。",
        )
    depth = path_depth(normalized)
    if depth <= 1:
        raise PathSafetyError(
            f"禁止删除云盘挂载根目录：{normalized}",
            detail=(
                "层级为 1 的路径通常是整个云盘挂载点。"
                "如确实需要清理，请在 CloudDrive2 客户端中手动操作。"
            ),
        )
    return normalized


# ---------------------------------------------------------------- 本地路径


def resolve_local_path(
    raw: str | Path,
    allowed_dir: str | Path,
    *,
    must_exist: bool = False,
    must_be_file: bool = False,
    must_be_dir: bool = False,
) -> Path:
    """把用户提供的本地路径解析并限制在授权目录内。

    相对路径按 ``allowed_dir`` 解析；解析后必须仍位于 ``allowed_dir`` 之内，
    否则抛 :class:`PathSafetyError`（防止 AI 构造任意路径读写本地磁盘）。
    """
    root = Path(allowed_dir).expanduser().resolve()
    text = str(raw).strip()
    if not text:
        raise PathSafetyError("本地路径不能为空。")
    if "\x00" in text:
        raise PathSafetyError("本地路径包含非法字符（NUL）。")

    candidate = Path(text).expanduser()
    if not candidate.is_absolute():
        candidate = root / candidate
    resolved = candidate.resolve()

    if resolved != root and not resolved.is_relative_to(root):
        raise PathSafetyError(
            "目标路径超出授权的下载目录。",
            detail=f"授权目录：{root}；请求路径：{resolved}",
        )

    if must_exist and not resolved.exists():
        raise LocalFileError(f"本地路径不存在：{resolved}")
    if must_be_file and resolved.exists() and not resolved.is_file():
        raise LocalFileError(f"本地路径不是文件：{resolved}")
    if must_be_dir and resolved.exists() and not resolved.is_dir():
        raise LocalFileError(f"本地路径不是目录：{resolved}")
    return resolved


# ---------------------------------------------------------------- 展示格式


def format_size(size: int | None) -> str:
    """把字节数转成人类可读字符串。"""
    if size is None:
        return "-"
    try:
        value = float(size)
    except (TypeError, ValueError):  # pragma: no cover - 防御性
        return str(size)
    if value < 0:
        return f"{int(value)} B"

    index = 0
    while value >= 1024 and index < len(_SIZE_UNITS) - 1:
        value /= 1024
        index += 1
    if index == 0:
        return f"{int(value)} B"
    return f"{value:.2f} {_SIZE_UNITS[index]}"


def format_timestamp(value: Any, *, fallback: str = "-") -> str:
    """把 protobuf Timestamp / datetime 转成本地时区的可读字符串。"""
    if value is None:
        return fallback

    moment: datetime | None = None
    to_datetime = getattr(value, "ToDatetime", None)
    if callable(to_datetime):
        try:
            moment = to_datetime(tzinfo=timezone.utc)
        except TypeError:  # pragma: no cover - 兼容旧实现
            moment = to_datetime()
    elif isinstance(value, datetime):
        moment = value

    if moment is None:
        return str(value) if value else fallback
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    if moment.year < 1980:  # protobuf 未设置时间时为 epoch
        return fallback
    return moment.astimezone().strftime("%Y-%m-%d %H:%M:%S")
