"""CloudDrive2 服务级操作（SDK 未封装的 RPC）。

``clouddrive2-client`` 没有暴露重启接口，但 proto 里有
``clouddrive.CloudDriveFileSrv/RestartService``（``google.protobuf.Empty``）。
本项目其余代码**禁止**直接访问 ``client.stub`` 或导入 proto（见
``adapters.cd2_adapter`` 模块约束），因此把这唯一一处“逃生舱”集中在此，
便于审计与日后删除（SDK 一旦提供公开方法即可替换）。

重启服务的实际用途：清空 CloudDrive2 的目录索引缓存。我们遇到过的
“列表里有、按路径查不到”的幽灵条目只能靠重启或云端同步自愈，
``force_refresh`` 参数对这类残留无效。
"""

from __future__ import annotations

import time
from typing import Any, Callable

from google.protobuf import empty_pb2

from ..utils.logger import get_logger
from .client_manager import ClientManager

__all__ = ["restart_service", "wait_until_ready"]

LOGGER = get_logger("core.service_control")


def restart_service(manager: ClientManager) -> None:
    """请求 CloudDrive2 重启自身服务（调用方应随后等待就绪）。"""

    def _call(client: Any) -> Any:
        # SDK 未暴露公开等价方法；其内部方法名若变更会在运行期立刻暴露
        metadata = client._create_authorized_metadata()
        return client.stub.RestartService(empty_pb2.Empty(), metadata=metadata)

    manager.call(_call, action="重启 CloudDrive2 服务")
    LOGGER.warning("已请求重启 CloudDrive2 服务")


def wait_until_ready(
    manager: ClientManager,
    *,
    timeout: float = 60.0,
    interval: float = 2.0,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> bool:
    """轮询等待服务恢复可用，返回是否在超时前就绪。"""
    deadline = clock() + max(1.0, timeout)
    while clock() < deadline:
        if manager.is_connected():
            LOGGER.info("CloudDrive2 服务已恢复")
            return True
        sleep(interval)
    LOGGER.error("等待 CloudDrive2 服务恢复超时 timeout=%.0fs", timeout)
    return False
