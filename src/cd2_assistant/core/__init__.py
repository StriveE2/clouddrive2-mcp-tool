"""核心层：客户端生命周期、异常体系。"""

from __future__ import annotations

from .exceptions import (
    CD2AssistantError,
    CD2AuthenticationError,
    CD2ConnectionError,
    CD2FileNotFoundError,
    CD2OperationError,
    CD2PermissionError,
    ConfigurationError,
    LocalFileError,
    PathSafetyError,
    from_operation_result,
    from_rpc_error,
)

__all__ = [
    "CD2AssistantError",
    "CD2AuthenticationError",
    "CD2ConnectionError",
    "CD2FileNotFoundError",
    "CD2OperationError",
    "CD2PermissionError",
    "ConfigurationError",
    "LocalFileError",
    "PathSafetyError",
    "from_operation_result",
    "from_rpc_error",
]
