"""配置加载：YAML 文件 + .env + 环境变量覆盖 + Pydantic 校验。

优先级（后者覆盖前者）：代码默认值 < YAML 文件 < `.env` 文件 < 进程环境变量。

安全约定：
- 密码 / API 令牌使用 ``SecretStr`` 承载，``repr`` / ``model_dump`` 自动打码；
- 需要明文时只能通过 ``password_plain`` / ``api_token_plain`` 显式取值；
- ``summary()`` 供日志使用，永远不含明文凭据。
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Final, Literal, Mapping

import yaml
from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError, field_validator

from .core.exceptions import ConfigurationError

DEFAULT_HOST: Final = "127.0.0.1:19798"
DEFAULT_PORT: Final = 19798
DEFAULT_CHUNK_SIZE: Final = 1024 * 1024
MAX_CHUNK_SIZE: Final = 8 * 1024 * 1024
MIN_CHUNK_SIZE: Final = 64 * 1024
MAX_LIST_ENTRIES_LIMIT: Final = 1000
DEFAULT_CONFIG_RELATIVE_PATH: Final = Path("config") / "config.yaml"
DEFAULT_DOTENV_NAME: Final = ".env"

#: 环境变量 -> 配置项路径（只做白名单映射，避免任意环境变量注入）
_ENV_MAP: Final[dict[str, tuple[str, str]]] = {
    "CD2_HOST": ("clouddrive2", "host"),
    "CD2_USERNAME": ("clouddrive2", "username"),
    "CD2_PASSWORD": ("clouddrive2", "password"),
    "CD2_API_TOKEN": ("clouddrive2", "api_token"),
    "CD2_TIMEOUT_SECONDS": ("clouddrive2", "timeout_seconds"),
    "CD2_SERVER_NAME": ("server", "name"),
    "CD2_DOWNLOAD_DIR": ("transfer", "download_dir"),
    "CD2_OVERWRITE": ("transfer", "overwrite"),
    "CD2_CHUNK_SIZE": ("transfer", "chunk_size"),
    "CD2_MAX_LIST_ENTRIES": ("transfer", "max_list_entries"),
    "CD2_LOG_LEVEL": ("logging", "level"),
    "CD2_LOG_FILE": ("logging", "file"),
}

_TRUE_VALUES: Final = {"1", "true", "yes", "on", "y"}
_FALSE_VALUES: Final = {"0", "false", "no", "off", "n"}


# ---------------------------------------------------------------- 配置模型


class CloudDrive2Config(BaseModel):
    """CloudDrive2 连接与认证配置。"""

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    host: str = DEFAULT_HOST
    username: str = ""
    password: SecretStr = SecretStr("")
    api_token: SecretStr = SecretStr("")
    timeout_seconds: float = Field(default=15.0, gt=0, le=300)

    @field_validator("host", mode="before")
    @classmethod
    def _normalize_host(cls, value: Any) -> str:
        if value is None:
            return DEFAULT_HOST
        text = str(value).strip()
        if not text:
            return DEFAULT_HOST
        lowered = text.lower()
        for scheme in ("http://", "https://", "grpc://"):
            if lowered.startswith(scheme):
                text = text[len(scheme) :]
        text = text.rstrip("/").strip()
        if not text:
            return DEFAULT_HOST
        host_part, sep, port_part = text.rpartition(":")
        if not sep or not port_part.isdigit() or not host_part:
            # 只给了主机名/IP 时补默认端口，避免用户漏写端口导致连接失败
            return f"{text}:{DEFAULT_PORT}"
        port = int(port_part)
        if not (0 < port < 65536):
            raise ValueError(f"clouddrive2.host 端口不合法：{port}（应在 1-65535 之间）")
        return f"{host_part}:{port}"

    @property
    def address(self) -> str:
        """clouddrive2-client 需要的 ``host:port`` 地址。"""
        return self.host

    @property
    def password_plain(self) -> str:
        """取明文密码。仅在建立连接时使用，禁止写入日志。"""
        return self.password.get_secret_value()

    @property
    def api_token_plain(self) -> str:
        """取明文 API 令牌。仅在建立连接时使用，禁止写入日志。"""
        return self.api_token.get_secret_value()

    @property
    def has_credentials(self) -> bool:
        return bool(self.username.strip())

    @property
    def auth_mode(self) -> Literal["token", "password", "none"]:
        """认证方式。

        - ``token``：使用 CloudDrive2 的 API 令牌（实验特性，见 docs/CONFIGURATION.md）
        - ``password``：使用 CloudDrive2 账号用户名 + 密码换取 JWT
        - ``none``：未配置任何凭据（CD2 关闭了登录校验时可用）
        """
        if self.api_token_plain.strip():
            return "token"
        if self.has_credentials:
            return "password"
        return "none"


class ServerConfig(BaseModel):
    """MCP 服务配置。"""

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    name: str = "CloudDrive2 MCP Tool"
    transport: Literal["stdio"] = "stdio"


class TransferConfig(BaseModel):
    """上传下载与列表规模配置。"""

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    download_dir: Path = Path("D:/CD2-Downloads")
    overwrite: bool = False
    chunk_size: int = Field(default=DEFAULT_CHUNK_SIZE, ge=MIN_CHUNK_SIZE, le=MAX_CHUNK_SIZE)
    max_list_entries: int = Field(default=200, ge=1, le=MAX_LIST_ENTRIES_LIMIT)


class LoggingConfig(BaseModel):
    """日志配置。日志只写 stderr 与文件，绝不写 stdout。"""

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
    file: Path = Path("logs") / "app.log"
    max_bytes: int = Field(default=5 * 1024 * 1024, ge=0)
    backup_count: int = Field(default=3, ge=0)

    @field_validator("level", mode="before")
    @classmethod
    def _upper_level(cls, value: Any) -> str:
        if value is None:
            return "INFO"
        return str(value).strip().upper()


class AppConfig(BaseModel):
    """应用总配置。"""

    model_config = ConfigDict(extra="ignore")

    clouddrive2: CloudDrive2Config = Field(default_factory=CloudDrive2Config)
    server: ServerConfig = Field(default_factory=ServerConfig)
    transfer: TransferConfig = Field(default_factory=TransferConfig)
    logging: LoggingConfig = Field(default_factory=LoggingConfig)

    #: 实际加载的配置文件路径，便于错误提示与日志
    config_path: Path | None = None
    #: 实际加载的 .env 文件路径（未加载则为 None）
    dotenv_path: Path | None = None

    def summary(self) -> dict[str, Any]:
        """可供日志安全输出的配置摘要（不含明文密码 / 令牌）。"""
        return {
            "config_path": str(self.config_path) if self.config_path else None,
            "dotenv_path": str(self.dotenv_path) if self.dotenv_path else None,
            "cd2_host": self.clouddrive2.host,
            "auth_mode": self.clouddrive2.auth_mode,
            "cd2_username": self.clouddrive2.username or None,
            "cd2_password": "***" if self.clouddrive2.password_plain else "",
            "cd2_api_token": "***" if self.clouddrive2.api_token_plain else "",
            "transport": self.server.transport,
            "download_dir": str(self.transfer.download_dir),
            "overwrite": self.transfer.overwrite,
            "chunk_size": self.transfer.chunk_size,
            "max_list_entries": self.transfer.max_list_entries,
            "log_level": self.logging.level,
            "log_file": str(self.logging.file),
        }


# ---------------------------------------------------------------- 内部工具


def _coerce_scalar(raw: str) -> Any:
    """把环境变量字符串转成合适的标量类型。"""
    text = raw.strip()
    lowered = text.lower()
    if lowered in _TRUE_VALUES:
        return True
    if lowered in _FALSE_VALUES:
        return False
    try:
        return int(text)
    except ValueError:
        pass
    try:
        return float(text)
    except ValueError:
        return text


def _apply_env_overrides(
    data: dict[str, Any], environ: Mapping[str, str]
) -> dict[str, Any]:
    """把白名单环境变量合并进配置字典（覆盖 YAML 值）。"""
    merged = {key: (dict(value) if isinstance(value, dict) else value) for key, value in data.items()}
    for env_name, (section, field) in _ENV_MAP.items():
        if env_name not in environ:
            continue
        value = environ[env_name]
        if value is None or not str(value).strip():
            continue
        section_data = merged.get(section)
        if not isinstance(section_data, dict):
            section_data = {}
        section_data[field] = _coerce_scalar(str(value))
        merged[section] = section_data
    return merged


def _resolve_config_path(
    config_path: str | Path | None, environ: Mapping[str, str]
) -> Path:
    explicit = config_path if config_path is not None else environ.get("CD2_CONFIG")
    path = Path(explicit).expanduser() if explicit else DEFAULT_CONFIG_RELATIVE_PATH
    return path


def _parse_dotenv(path: Path) -> dict[str, str]:
    """极简 ``.env`` 解析：``KEY=VALUE``，支持注释、空行、成对引号与 ``export`` 前缀。

    刻意不引入 python-dotenv 依赖：本项目的需求只有"读几个键值对"，
    自己实现 20 行比多一个运行时依赖更可控。
    """
    values: dict[str, str] = {}
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError):
        return values

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        key, separator, value = line.partition("=")
        if not separator:
            continue
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        if key:
            values[key] = value
    return values


def _discover_dotenv_path(environ: Mapping[str, str], config_path: Path) -> Path | None:
    """定位 ``.env``：``CD2_DOTENV`` > 配置文件同目录 > 当前工作目录。"""
    candidate = environ.get("CD2_DOTENV")
    if candidate:
        return Path(candidate).expanduser()

    for base in (config_path.parent, Path.cwd()):
        path = base / DEFAULT_DOTENV_NAME
        if path.is_file():
            return path
    return None


def _read_yaml(path: Path) -> dict[str, Any]:
    if not path.exists():
        example = path.parent / "config.example.yaml"
        raise ConfigurationError(
            f"未找到配置文件：{path}",
            detail=(
                "请先复制示例配置并填写：\n"
                f"    copy \"{example}\" \"{path}\"\n"
                "至少需要填写 clouddrive2.host / username / password；"
                "密码推荐改用环境变量 CD2_PASSWORD。"
            ),
        )
    if not path.is_file():
        raise ConfigurationError(f"配置路径不是文件：{path}")

    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigurationError(
            f"配置读取失败：{path}", detail=f"{exc.__class__.__name__}: {exc}"
        ) from exc

    try:
        loaded = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ConfigurationError(
            f"配置文件 YAML 语法错误：{path}", detail=str(exc)
        ) from exc

    if loaded is None:
        return {}
    if not isinstance(loaded, dict):
        raise ConfigurationError(
            f"配置文件顶层必须是键值映射：{path}",
            detail=f"实际类型：{type(loaded).__name__}",
        )
    return loaded


def _ensure_download_dir(download_dir: Path) -> Path:
    """下载目录是安全白名单根，必须在启动时就存在。"""
    target = download_dir.expanduser()
    if target.exists() and not target.is_dir():
        raise ConfigurationError(f"transfer.download_dir 不是目录：{target}")
    try:
        target.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ConfigurationError(
            f"无法创建下载目录：{target}",
            detail=f"{exc.__class__.__name__}: {exc}",
        ) from exc
    return target.resolve()


def _format_validation_error(exc: ValidationError) -> str:
    lines: list[str] = []
    for error in exc.errors():
        location = ".".join(str(part) for part in error.get("loc", ()))
        lines.append(f"  - {location or '<root>'}: {error.get('msg', '非法取值')}")
    return "\n".join(lines)


# ---------------------------------------------------------------- 对外入口


def load_config(
    config_path: str | Path | None = None,
    *,
    env: Mapping[str, str] | None = None,
    dotenv_path: str | Path | None = None,
) -> AppConfig:
    """加载并校验配置。

    优先级：进程环境变量 > ``.env`` 文件 > YAML 文件 > 代码默认值。

    :param config_path: 显式配置路径；缺省依次尝试 ``CD2_CONFIG`` 与 ``config/config.yaml``
    :param env: 环境变量映射（测试用），缺省读 ``os.environ``
    :param dotenv_path: 显式 ``.env`` 路径；缺省依次尝试 ``CD2_DOTENV``、
        配置文件同目录的 ``.env``、当前工作目录的 ``.env``
    :raises ConfigurationError: 文件缺失、YAML 语法错误、字段校验失败、下载目录不可用

    说明：显式传入 ``env``（程序化调用 / 测试）时**不会**自动发现 ``.env``，
    除非同时给出 ``dotenv_path``——避免调用方被开发者本地的 ``.env`` 干扰。
    """
    environ: Mapping[str, str] = os.environ if env is None else env
    resolved_path = _resolve_config_path(config_path, environ)

    if dotenv_path is not None:
        dotenv_file: Path | None = Path(dotenv_path).expanduser()
    elif env is None:
        dotenv_file = _discover_dotenv_path(environ, resolved_path)
    else:
        dotenv_file = None

    dotenv_values = _parse_dotenv(dotenv_file) if dotenv_file is not None else {}

    # 进程环境变量优先于 .env：显式设置的 CD2_PASSWORD 不会被文件里的旧值覆盖
    effective_env: dict[str, str] = {**dotenv_values}
    effective_env.update({key: value for key, value in environ.items() if value is not None})

    raw_data = _read_yaml(resolved_path)
    merged = _apply_env_overrides(raw_data, effective_env)

    try:
        config = AppConfig.model_validate(merged)
    except ValidationError as exc:
        raise ConfigurationError(
            f"配置校验失败：{resolved_path}",
            detail=_format_validation_error(exc),
        ) from exc

    config = config.model_copy(
        update={
            "config_path": resolved_path,
            "dotenv_path": dotenv_file if dotenv_values else None,
        }
    )

    resolved_download_dir = _ensure_download_dir(config.transfer.download_dir)
    config = config.model_copy(
        update={"transfer": config.transfer.model_copy(update={"download_dir": resolved_download_dir})}
    )
    return config
