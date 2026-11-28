"""FastMCP 服务装配与 stdio 启动。

本模块只做"接线"：创建适配层、注册工具、以 stdio 运行，不含业务逻辑。
"""

from __future__ import annotations

from fastmcp import FastMCP

from .adapters.cd2_adapter import CD2Adapter, CD2AdapterProtocol
from .config import AppConfig
from .core.client_manager import ClientManager
from .tools import directory_tools, file_tools, system_tools, transfer_tools
from .utils.logger import get_logger

logger = get_logger("server")

_INSTRUCTIONS = (
    "你是 CloudDrive2 网盘助手。所有文件操作都在用户本地的 CloudDrive2 上执行。\n"
    "使用建议：\n"
    "1. 不确定路径时先用 cd2_list_files 或 cd2_get_file_info 确认；\n"
    "2. 删除前必须先拿到用户的明确确认，再传 confirm=true；\n"
    "3. 上传本地文件必须位于授权目录内，下载文件只能落到授权目录；\n"
    "4. 移动/复制/上传遇到同名项会拒绝执行，不要反复重试，应向用户询问是否改名；\n"
    "5. 工具返回 ok=false 时，把 error.message 原样告知用户并给出下一步建议。"
)


def build_adapter(config: AppConfig) -> tuple[CD2Adapter, ClientManager]:
    """按配置构建适配层与客户端管理器。"""
    manager = ClientManager(config.clouddrive2)
    adapter = CD2Adapter(
        manager,
        chunk_size=config.transfer.chunk_size,
        max_list_entries=config.transfer.max_list_entries,
        http_timeout=config.clouddrive2.timeout_seconds,
    )
    return adapter, manager


def create_server(
    config: AppConfig,
    adapter: CD2AdapterProtocol,
    *,
    manager: ClientManager | None = None,
) -> FastMCP:
    """创建并装配 FastMCP 实例。

    :param config: 应用配置
    :param adapter: 适配层实现（测试可注入替身）
    :param manager: 客户端管理器，仅用于在注册工具时做一次性连通性探测（可空）
    """
    mcp = FastMCP(name=config.server.name, instructions=_INSTRUCTIONS)

    file_tools.register(mcp, adapter, config)
    directory_tools.register(mcp, adapter, config)
    transfer_tools.register(mcp, adapter, config)
    system_tools.register(mcp, adapter, config)

    logger.info(
        "MCP 服务已装配 name=%s groups=file,directory,transfer,system transport=%s",
        config.server.name,
        config.server.transport,
    )
    _ = manager
    return mcp


def run_stdio(
    config: AppConfig,
    adapter: CD2AdapterProtocol,
    *,
    manager: ClientManager | None = None,
) -> None:
    """以 stdio 传输启动服务（stdout 专供 MCP 协议）。"""
    mcp = create_server(config, adapter, manager=manager)
    try:
        mcp.run(transport="stdio", show_banner=False)
    finally:
        if manager is not None:
            manager.close()
        logger.info("MCP 服务已退出")
