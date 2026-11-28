"""CloudDrive2 客户端生命周期管理。

职责（且仅限这些）：
- 懒创建 / 复用单条 gRPC 通道；
- 认证（加锁、幂等）与 UNAUTHENTICATED 时的**单次**重认证重试；
- 统一把 ``grpc.RpcError`` 翻译为项目内部异常；
- 进程退出时关闭通道。

不在这里做任何业务字段转换，那是适配层的事。
"""

from __future__ import annotations

import threading
from typing import Any, Callable, TypeVar

import grpc
from clouddrive2_client import CloudDriveClient

from ..config import CloudDrive2Config
from ..utils.logger import get_logger
from .exceptions import (
    CD2AssistantError,
    CD2AuthenticationError,
    CD2ConnectionError,
    CD2OperationError,
    from_rpc_error,
)

T = TypeVar("T")

ClientFactory = Callable[[str], CloudDriveClient]


class ClientManager:
    """管理一个 CloudDrive2 客户端实例（单 CD2 实例模型，Pro 可多实例各持一个）。"""

    def __init__(
        self,
        config: CloudDrive2Config,
        *,
        client_factory: ClientFactory | None = None,
    ) -> None:
        self._config = config
        self._client_factory: ClientFactory = client_factory or CloudDriveClient
        self._client: CloudDriveClient | None = None
        self._lock = threading.RLock()
        self._authenticated = False
        self._closed = False
        self._logger = get_logger("core.client_manager")

    # ------------------------------------------------------------ 只读属性

    @property
    def address(self) -> str:
        return self._config.address

    @property
    def is_authenticated(self) -> bool:
        return self._authenticated

    @property
    def is_closed(self) -> bool:
        return self._closed

    # ------------------------------------------------------------ 连接管理

    def _ensure_client(self) -> CloudDriveClient:
        with self._lock:
            if self._closed:
                raise CD2OperationError("CloudDrive2 客户端已关闭，请重启 MCP 服务。")
            if self._client is None:
                try:
                    self._client = self._client_factory(self._config.address)
                except Exception as exc:  # 地址非法等构造期错误
                    raise CD2ConnectionError(
                        f"无法创建 CloudDrive2 连接：{self._config.address}",
                        detail=f"{exc.__class__.__name__}: {exc}",
                    ) from exc
                self._logger.info("已创建 CloudDrive2 连接 address=%s", self._config.address)
            return self._client

    def authenticate(self, *, force: bool = False) -> None:
        """认证（幂等）。

        三种模式（见 ``CloudDrive2Config.auth_mode``）：

        1. ``token``：把 CloudDrive2 API 令牌直接注入 SDK 的 Bearer 凭据；
        2. ``password``：调用 ``CloudDriveClient.authenticate`` 换取 JWT；
        3. ``none``：CD2 关闭了登录校验，直接跳过。
        """
        with self._lock:
            if self._authenticated and not force:
                return
            client = self._ensure_client()

            if self._config.auth_mode == "token":
                # clouddrive2-client 没有暴露"用 API 令牌认证"的方法，但 jwt_token 是
                # 公开属性，SDK 自己的 _create_authorized_metadata() 会把它当成
                # Authorization: Bearer 发送。这里只复用它既有的 Bearer 机制，
                # 不直接构造 gRPC 请求、不访问 stub。
                client.jwt_token = self._config.api_token_plain
                self._authenticated = True
                self._logger.info("CloudDrive2 认证方式：API 令牌（实验特性）")
                return

            if self._config.auth_mode == "none":
                # CloudDrive2 允许关闭登录校验；此时不调用 GetToken
                self._authenticated = True
                self._logger.info("未配置 CloudDrive2 凭据，跳过认证")
                return

            username = self._config.username
            try:
                ok = client.authenticate(username, self._config.password_plain)
            except grpc.RpcError as exc:
                raise from_rpc_error(exc, action="CloudDrive2 认证") from exc

            if not ok:
                raise CD2AuthenticationError(
                    "CloudDrive2 认证失败：用户名或密码错误。",
                    detail=(
                        "请检查 clouddrive2.username / clouddrive2.password，"
                        "或环境变量 CD2_PASSWORD；也可先用官方客户端确认账号是否可用。"
                    ),
                )
            self._authenticated = True
            self._logger.info("CloudDrive2 认证成功 user=%s", username)

    def call(
        self,
        func: Callable[[CloudDriveClient], T],
        *,
        action: str,
        authenticate: bool = True,
    ) -> T:
        """执行一次 SDK 调用，统一处理连接、认证、异常翻译与单次重认证重试。

        :param func: 接收 SDK 客户端并返回结果的可调用对象
        :param action: 动作描述，用于中文错误提示
        :param authenticate: 是否需要登录态（``get_system_info`` 等公开接口传 False）
        """
        client = self._ensure_client()
        if authenticate:
            self.authenticate()

        try:
            return func(client)
        except grpc.RpcError as exc:
            if authenticate and _status_code(exc) is grpc.StatusCode.UNAUTHENTICATED:
                self._logger.warning("登录态失效，尝试重新认证后重试一次 action=%s", action)
                self.authenticate(force=True)
                try:
                    return func(client)
                except grpc.RpcError as retry_exc:
                    raise from_rpc_error(retry_exc, action=action) from retry_exc
            raise from_rpc_error(exc, action=action) from exc

    # ------------------------------------------------------------ 可用性探测

    def probe_system_info(self) -> Any:
        """调用免认证的 ``GetSystemInfo``，用于区分"服务没起"与"认证失败"。"""
        return self.call(
            lambda client: client.get_system_info(),
            action="获取 CloudDrive2 系统信息",
            authenticate=False,
        )

    def is_connected(self) -> bool:
        try:
            self.probe_system_info()
        except CD2AssistantError:
            return False
        return True

    # ------------------------------------------------------------ 关闭

    def close(self) -> None:
        """关闭通道，幂等。"""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._authenticated = False
            client, self._client = self._client, None
        if client is None:
            return
        try:
            client.close()
            self._logger.info("已关闭 CloudDrive2 连接")
        except Exception as exc:  # pragma: no cover - 关闭失败不影响退出
            self._logger.warning("关闭 CloudDrive2 连接时出现异常：%s", exc)

    # ------------------------------------------------------------ 上下文管理

    def __enter__(self) -> "ClientManager":
        return self

    def __exit__(self, *_exc_info: object) -> None:
        self.close()


def _status_code(exc: BaseException) -> grpc.StatusCode | None:
    code_attr = getattr(exc, "code", None)
    if code_attr is None:
        return None
    try:
        return code_attr() if callable(code_attr) else code_attr
    except Exception:  # pragma: no cover - 防御性
        return None
