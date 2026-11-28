"""进程入口。

约定：
- 启动失败（配置错误）时，中文提示只写 **stderr**，并以非 0 退出码结束；
- 正常运行期间 stdout 完全留给 MCP 协议；
- CloudDrive2 未启动不阻塞 MCP 服务启动 —— 让用户能在对话里看到明确的连接错误。
"""

from __future__ import annotations

import argparse
import atexit
import sys

from . import __version__
from .config import load_config
from .core.exceptions import ConfigurationError
from .server import build_adapter, run_stdio
from .utils.logger import get_logger, setup_logging, shutdown_logging

EXIT_OK = 0
EXIT_CONFIG_ERROR = 2
EXIT_RUNTIME_ERROR = 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="cd2-mcp-tool",
        description="CloudDrive2 MCP Tool —— 通过 MCP 用自然语言管理本地 CloudDrive2 网盘",
    )
    parser.add_argument(
        "--config",
        "-c",
        default=None,
        help="配置文件路径（默认 config/config.yaml，也可用环境变量 CD2_CONFIG 指定）",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"CloudDrive2 MCP Tool {__version__}",
    )
    return parser


def _report_config_error(exc: ConfigurationError) -> None:
    """配置错误只写 stderr，避免污染 stdout。"""
    print(f"[配置错误] {exc.message}", file=sys.stderr)
    if exc.detail:
        print(exc.detail, file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    try:
        config = load_config(args.config)
    except ConfigurationError as exc:
        _report_config_error(exc)
        return EXIT_CONFIG_ERROR

    setup_logging(config.logging)
    logger = get_logger("main")
    logger.info("CloudDrive2 MCP Tool %s 启动", __version__)
    logger.debug("配置摘要：%s", config.summary())

    adapter, manager = build_adapter(config)
    atexit.register(manager.close)

    try:
        run_stdio(config, adapter, manager=manager)
    except KeyboardInterrupt:  # pragma: no cover - 交互式中断
        logger.info("收到中断信号，正在退出")
    except Exception as exc:  # pragma: no cover - 兜底
        logger.exception("MCP 服务异常退出")
        print(f"[启动失败] {exc.__class__.__name__}: {exc}", file=sys.stderr)
        return EXIT_RUNTIME_ERROR
    finally:
        manager.close()
        shutdown_logging()
    return EXIT_OK


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
