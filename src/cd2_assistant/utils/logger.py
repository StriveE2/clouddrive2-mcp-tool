"""日志初始化。

**stdio 模式的铁律**：stdout 专供 MCP 协议通信，任何日志都必须写到 stderr 或文件。
本模块的 ``setup_logging`` 会主动移除指向 stdout 的 handler，从源头杜绝污染。
"""

from __future__ import annotations

import logging
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Final

from ..config import LoggingConfig

LOGGER_NAME: Final = "cd2_assistant"
_LOG_FORMAT: Final = "%(asctime)s %(levelname)-8s %(name)s | %(message)s"
_DATE_FORMAT: Final = "%Y-%m-%d %H:%M:%S"
_MASKED: Final = "***"


def get_logger(name: str | None = None) -> logging.Logger:
    """获取项目命名空间下的 logger。"""
    if not name:
        return logging.getLogger(LOGGER_NAME)
    if name == LOGGER_NAME or name.startswith(f"{LOGGER_NAME}."):
        return logging.getLogger(name)
    return logging.getLogger(f"{LOGGER_NAME}.{name}")


def mask_secret(value: str | None) -> str:
    """把敏感值打码。空值返回空串，避免日志里出现 "None"。"""
    if not value:
        return ""
    return _MASKED


def remove_stdout_handlers(logger: logging.Logger | None = None) -> None:
    """移除（root 或指定）logger 上任何指向 stdout 的 handler。"""
    targets = [logging.getLogger()]
    if logger is not None:
        targets.append(logger)

    for target in targets:
        for handler in list(target.handlers):
            stream = getattr(handler, "stream", None)
            if stream is sys.stdout:
                target.removeHandler(handler)
                try:
                    handler.close()
                except Exception:  # pragma: no cover - 关闭失败无副作用
                    pass


def _build_stderr_handler(level: int) -> logging.Handler:
    handler = logging.StreamHandler(stream=sys.stderr)
    handler.setLevel(level)
    handler.setFormatter(logging.Formatter(_LOG_FORMAT, datefmt=_DATE_FORMAT))
    return handler


def _build_file_handler(config: LoggingConfig, level: int) -> logging.Handler | None:
    path = Path(config.file).expanduser()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(
            filename=path,
            maxBytes=config.max_bytes,
            backupCount=config.backup_count,
            encoding="utf-8",
        )
    except OSError:
        return None
    handler.setLevel(level)
    handler.setFormatter(logging.Formatter(_LOG_FORMAT, datefmt=_DATE_FORMAT))
    return handler


def setup_logging(config: LoggingConfig) -> logging.Logger:
    """按配置初始化日志，返回项目根 logger。

    - 幂等：重复调用会先关闭旧 handler；
    - 日志文件不可写时不阻塞启动，只降级为 stderr；
    - 结束后调用 ``remove_stdout_handlers`` 保证 stdout 干净。
    """
    level = logging.getLevelName(config.level)
    if not isinstance(level, int):  # pragma: no cover - 配置层已校验
        level = logging.INFO

    logger = logging.getLogger(LOGGER_NAME)
    logger.setLevel(level)
    logger.propagate = False

    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        try:
            handler.close()
        except Exception:  # pragma: no cover
            pass

    logger.addHandler(_build_stderr_handler(level))

    file_handler = _build_file_handler(config, level)
    if file_handler is not None:
        logger.addHandler(file_handler)
    else:
        logger.warning(
            "无法写入日志文件 %s，已降级为仅输出到 stderr（不影响 MCP 服务运行）",
            config.file,
        )

    remove_stdout_handlers(logger)
    return logger


def shutdown_logging() -> None:
    """关闭并移除所有 handler（进程退出前调用）。"""
    logger = logging.getLogger(LOGGER_NAME)
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        try:
            handler.flush()
            handler.close()
        except Exception:  # pragma: no cover
            pass
