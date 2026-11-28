"""项目统一异常体系。

设计目标：
1. 屏蔽底层差异 —— clouddrive2-client 没有自定义异常类，只抛 ``grpc.RpcError``，
   另有大量 ``FileOperationResult(success=False)`` 的业务失败。二者都在此统一翻译。
2. 面向用户 —— 每条错误包含"发生了什么 / 可能原因 / 下一步怎么做"，
   不把堆栈、内部绝对路径、凭据泄露给 AI 客户端。
3. 可机读 —— ``code`` 与 ``to_dict()`` 供 MCP 客户端做结构化处理。
"""

from __future__ import annotations

from typing import Any, Final

import grpc

# ---------------------------------------------------------------- 提示语常量

_CONNECTION_HINT: Final = (
    "请确认 CloudDrive2 客户端已启动，且 clouddrive2.host 配置正确（默认 127.0.0.1:19798）"
)
_AUTH_HINT: Final = (
    "请检查 clouddrive2.username / clouddrive2.password 是否正确"
    "（推荐使用环境变量 CD2_PASSWORD）"
)


class CD2AssistantError(Exception):
    """所有项目异常的基类。"""

    code: str = "CD2_ERROR"

    def __init__(self, message: str, *, detail: str | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.detail = detail

    def to_dict(self) -> dict[str, Any]:
        """转换为适合放进 MCP 响应的结构化错误。"""
        payload: dict[str, Any] = {"type": self.code, "message": self.message}
        if self.detail:
            payload["detail"] = self.detail
        return payload

    def __str__(self) -> str:  # pragma: no cover - 直接返回 message
        return self.message


class ConfigurationError(CD2AssistantError):
    """配置缺失、字段非法、路径不可用。"""

    code = "CONFIG_ERROR"


class CD2ConnectionError(CD2AssistantError):
    """无法连接 CloudDrive2 服务。"""

    code = "CD2_CONNECTION_ERROR"


class CD2AuthenticationError(CD2AssistantError):
    """认证失败或登录态失效。"""

    code = "CD2_AUTH_ERROR"


class CD2FileNotFoundError(CD2AssistantError):
    """文件或目录不存在（含父目录不存在）。"""

    code = "CD2_FILE_NOT_FOUND"


class CD2PermissionError(CD2AssistantError):
    """权限不足，或云盘被锁定。"""

    code = "CD2_PERMISSION_DENIED"


class CD2OperationError(CD2AssistantError):
    """其他 CloudDrive2 业务失败。"""

    code = "CD2_OPERATION_ERROR"


class LocalFileError(CD2AssistantError):
    """本地文件系统问题：不存在、无权限、磁盘已满、写入不完整。"""

    code = "LOCAL_FILE_ERROR"


class PathSafetyError(CD2AssistantError):
    """路径安全校验未通过：穿越、根目录保护、越界访问。"""

    code = "PATH_SAFETY_ERROR"


# ---------------------------------------------------------------- RPC 映射

#: grpc.StatusCode -> 内部异常类型
_STATUS_CODE_MAP: dict[grpc.StatusCode, type[CD2AssistantError]] = {
    grpc.StatusCode.UNAVAILABLE: CD2ConnectionError,
    grpc.StatusCode.DEADLINE_EXCEEDED: CD2ConnectionError,
    grpc.StatusCode.UNKNOWN: CD2ConnectionError,
    grpc.StatusCode.UNAUTHENTICATED: CD2AuthenticationError,
    grpc.StatusCode.PERMISSION_DENIED: CD2PermissionError,
    grpc.StatusCode.NOT_FOUND: CD2FileNotFoundError,
    grpc.StatusCode.INVALID_ARGUMENT: CD2OperationError,
    grpc.StatusCode.ALREADY_EXISTS: CD2OperationError,
    grpc.StatusCode.FAILED_PRECONDITION: CD2OperationError,
    grpc.StatusCode.RESOURCE_EXHAUSTED: CD2OperationError,
    grpc.StatusCode.INTERNAL: CD2OperationError,
    grpc.StatusCode.ABORTED: CD2OperationError,
    grpc.StatusCode.OUT_OF_RANGE: CD2OperationError,
    grpc.StatusCode.UNIMPLEMENTED: CD2OperationError,
}

_NOT_FOUND_KEYWORDS: Final = (
    "not found",
    "does not exist",
    "no such file",
    "cannot find",
    "不存在",
    "找不到",
)
_PERMISSION_KEYWORDS: Final = (
    "permission",
    "denied",
    "forbidden",
    "unauthorized",
    "not allowed",
    "权限",
    "拒绝",
    "无权限",
)
_AUTH_KEYWORDS: Final = (
    "login",
    "token",
    "unauthorized",
    "登录",
    "认证",
)


def _rpc_code(exc: BaseException) -> grpc.StatusCode | None:
    """尽量从 RpcError（含测试替身）中取 StatusCode。"""
    code_attr = getattr(exc, "code", None)
    if code_attr is None:
        return None
    try:
        return code_attr() if callable(code_attr) else code_attr
    except Exception:  # pragma: no cover - 防御性
        return None


def _rpc_details(exc: BaseException) -> str:
    details_attr = getattr(exc, "details", None)
    if callable(details_attr):
        try:
            text = details_attr()
            if text:
                return str(text)
        except Exception:  # pragma: no cover - 防御性
            pass
    return str(exc) or exc.__class__.__name__


def from_rpc_error(exc: BaseException, *, action: str = "操作") -> CD2AssistantError:
    """把 ``grpc.RpcError`` 翻译为内部异常。

    :param exc: 原始 ``grpc.RpcError``
    :param action: 正在执行的动作描述，用于拼装中文提示
    """
    status = _rpc_code(exc)
    detail = _rpc_details(exc)
    exc_type = _STATUS_CODE_MAP.get(status or grpc.StatusCode.UNKNOWN, CD2OperationError)

    if status is grpc.StatusCode.UNIMPLEMENTED:
        message = (
            f"{action}失败：当前 CloudDrive2 服务或其挂载的云盘不支持该操作（服务端未实现）。"
        )
    elif exc_type is CD2ConnectionError:
        message = f"{action}失败：无法连接 CloudDrive2 服务。{_CONNECTION_HINT}"
    elif exc_type is CD2AuthenticationError:
        message = f"{action}失败：CloudDrive2 认证未通过。{_AUTH_HINT}"
    elif exc_type is CD2PermissionError:
        message = f"{action}失败：权限不足，CloudDrive2 拒绝了该操作。"
    elif exc_type is CD2FileNotFoundError:
        message = f"{action}失败：目标文件或目录不存在。"
    else:
        message = f"{action}失败：CloudDrive2 返回错误。"

    if status is not None:
        detail = f"[{status.name}] {detail}"
    return exc_type(message, detail=detail)


def from_operation_result(
    result: Any,
    *,
    action: str = "操作",
    path: str | None = None,
) -> CD2OperationError | None:
    """检查 SDK 业务返回值（``success`` / ``errorMessage``）。

    clouddrive2-client 很多方法用 ``FileOperationResult(success=False, errorMessage=...)``
    表达失败而不抛异常，必须显式检查。

    :return: 失败时返回对应的内部异常；成功时返回 ``None``
    """
    if result is None:
        return CD2OperationError(f"{action}失败：CloudDrive2 未返回任何结果。")

    success = getattr(result, "success", None)
    if success is None or bool(success):
        return None

    raw_message = getattr(result, "errorMessage", "") or ""
    message_text = str(raw_message).strip()
    lowered = message_text.lower()
    target = f"（目标：{path}）" if path else ""

    if any(k in lowered for k in _NOT_FOUND_KEYWORDS):
        return CD2FileNotFoundError(
            f"{action}失败：目标不存在{target}。",
            detail=message_text or None,
        )
    if any(k in lowered for k in _PERMISSION_KEYWORDS):
        return CD2PermissionError(
            f"{action}失败：权限不足{target}。",
            detail=message_text or None,
        )
    if any(k in lowered for k in _AUTH_KEYWORDS):
        return CD2AuthenticationError(
            f"{action}失败：CloudDrive2 登录态失效。{_AUTH_HINT}",
            detail=message_text or None,
        )
    return CD2OperationError(
        f"{action}失败：CloudDrive2 返回失败状态{target}。",
        detail=message_text or None,
    )


def to_error_payload(exc: BaseException, *, action: str = "操作") -> dict[str, Any]:
    """把任意异常转为 MCP 可返回的结构化错误字典。"""
    if isinstance(exc, CD2AssistantError):
        return exc.to_dict()
    if isinstance(exc, grpc.RpcError):
        return from_rpc_error(exc, action=action).to_dict()
    return {
        "type": "INTERNAL_ERROR",
        "message": f"{action}失败：发生未预期的内部错误。",
        "detail": f"{exc.__class__.__name__}: {exc}",
    }
