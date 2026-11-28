"""客户端管理器测试：认证、单次重认证重试、异常翻译、关闭幂等。"""

from __future__ import annotations

import grpc
import pytest

from cd2_assistant.config import CloudDrive2Config
from cd2_assistant.core.client_manager import ClientManager
from cd2_assistant.core.exceptions import (
    CD2AuthenticationError,
    CD2ConnectionError,
    CD2OperationError,
)


@pytest.fixture()
def no_credentials() -> CloudDrive2Config:
    return CloudDrive2Config(host="127.0.0.1:19798", username="", password="")


def test_skip_authentication_without_credentials(
    no_credentials: CloudDrive2Config, fake_client
) -> None:
    manager = ClientManager(no_credentials, client_factory=lambda address: fake_client)

    manager.authenticate()

    assert fake_client.auth_calls == 0
    assert manager.is_authenticated is True


def test_authenticates_only_once(manager: ClientManager, fake_client) -> None:
    manager.call(lambda client: client.get_system_info(), action="测试")
    manager.call(lambda client: client.get_system_info(), action="测试")

    assert fake_client.auth_calls == 1


def test_auth_failure_raises(manager: ClientManager, fake_client) -> None:
    fake_client.auth_result = False

    with pytest.raises(CD2AuthenticationError) as excinfo:
        manager.authenticate()

    assert "用户名或密码" in excinfo.value.message
    assert manager.is_authenticated is False


def test_reauth_and_retry_once_on_unauthenticated(manager: ClientManager, fake_client) -> None:
    fake_client.expire_next_call = True

    info = manager.call(lambda client: client.get_system_info(), action="测试")

    assert info.UserName == "tester"
    assert fake_client.auth_calls == 2  # 首次认证 + 重认证


def test_unauthenticated_retry_gives_up_after_one_attempt(
    manager: ClientManager, fake_client
) -> None:
    fake_client.expire_always = True

    with pytest.raises(CD2AuthenticationError):
        manager.call(lambda client: client.get_system_info(), action="测试")

    assert fake_client.auth_calls == 2


def test_connection_error_mapped(manager: ClientManager, fake_client) -> None:
    fake_client.fail_code = grpc.StatusCode.UNAVAILABLE

    with pytest.raises(CD2ConnectionError) as excinfo:
        manager.call(lambda client: client.get_system_info(), action="测试")

    assert "无法连接" in excinfo.value.message
    assert "127.0.0.1:19798" in excinfo.value.message


def test_permission_error_mapped(manager: ClientManager, fake_client) -> None:
    from cd2_assistant.core.exceptions import CD2PermissionError

    fake_client.fail_code = grpc.StatusCode.PERMISSION_DENIED

    with pytest.raises(CD2PermissionError):
        manager.call(lambda client: client.get_system_info(), action="测试")


def test_unimplemented_error_mapped(manager: ClientManager, fake_client) -> None:
    fake_client.fail_code = grpc.StatusCode.UNIMPLEMENTED

    with pytest.raises(CD2OperationError) as excinfo:
        manager.call(lambda client: client.get_system_info(), action="搜索 /115")

    assert "不支持该操作" in excinfo.value.message
    assert "UNIMPLEMENTED" in (excinfo.value.detail or "")


def test_close_is_idempotent(manager: ClientManager, fake_client) -> None:
    manager.call(lambda client: client.get_system_info(), action="测试")  # 建立连接
    manager.close()
    manager.close()

    assert fake_client.closed is True

    with pytest.raises(CD2OperationError):
        manager.call(lambda client: client.get_system_info(), action="测试")


def test_is_connected(manager: ClientManager, fake_client) -> None:
    assert manager.is_connected() is True

    fake_client.fail_code = grpc.StatusCode.UNAVAILABLE
    assert manager.is_connected() is False


def test_client_factory_failure_mapped() -> None:
    config = CloudDrive2Config(host="127.0.0.1:19798", username="", password="")

    def broken_factory(address: str):
        raise ValueError("bad address")

    manager = ClientManager(config, client_factory=broken_factory)

    with pytest.raises(CD2ConnectionError) as excinfo:
        manager.authenticate()
    assert "无法创建" in excinfo.value.message


def test_probe_does_not_require_auth(manager: ClientManager, fake_client) -> None:
    fake_client.auth_result = False  # 认证会失败

    info = manager.probe_system_info()  # 但仍然可以拿到系统信息

    assert info.SystemReady is True
    assert fake_client.auth_calls == 0


def test_api_token_mode_sets_bearer(fake_client) -> None:
    config = CloudDrive2Config(host="127.0.0.1:19798", api_token="tok-abc")
    manager = ClientManager(config, client_factory=lambda address: fake_client)

    manager.authenticate()

    assert manager.is_authenticated is True
    assert fake_client.jwt_token == "tok-abc"
    assert fake_client.auth_calls == 0  # 令牌模式不走用户名密码认证


def test_api_token_mode_reauth_keeps_token(fake_client) -> None:
    config = CloudDrive2Config(host="127.0.0.1:19798", api_token="tok-abc")
    manager = ClientManager(config, client_factory=lambda address: fake_client)

    fake_client.expire_next_call = True
    info = manager.call(lambda client: client.get_system_info(), action="测试")

    assert info.UserName == "tester"
    assert fake_client.jwt_token == "tok-abc"
