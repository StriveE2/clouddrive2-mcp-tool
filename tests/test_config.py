"""配置加载测试：YAML、环境变量覆盖、校验失败、敏感信息不泄露。"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from cd2_assistant.config import AppConfig, load_config
from cd2_assistant.core.exceptions import ConfigurationError

BASE_YAML = {
    "clouddrive2": {
        "host": "127.0.0.1:19798",
        "username": "admin",
        "password": "plain-password",
    },
    "server": {"name": "CD2 Test", "transport": "stdio"},
    "transfer": {"download_dir": "", "overwrite": False},
    "logging": {"level": "info", "file": "logs/test.log"},
}


def write_config(tmp_path: Path, data: dict | None = None) -> Path:
    payload = data if data is not None else dict(BASE_YAML)
    if "transfer" in payload and isinstance(payload["transfer"], dict):
        payload["transfer"] = dict(payload["transfer"])
        if not payload["transfer"].get("download_dir"):
            payload["transfer"]["download_dir"] = str(tmp_path / "downloads")
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(payload, allow_unicode=True), encoding="utf-8")
    return path


def test_load_from_yaml(tmp_path: Path) -> None:
    path = write_config(tmp_path)
    config = load_config(path, env={})

    assert config.clouddrive2.host == "127.0.0.1:19798"
    assert config.clouddrive2.username == "admin"
    assert config.clouddrive2.password_plain == "plain-password"
    assert config.logging.level == "INFO"  # 小写自动转大写
    assert config.transfer.download_dir.is_dir()  # 下载目录自动创建
    assert config.config_path == path


def test_env_overrides_take_priority(tmp_path: Path) -> None:
    path = write_config(tmp_path)
    config = load_config(
        path,
        env={
            "CD2_HOST": "192.168.1.10:29798",
            "CD2_USERNAME": "envuser",
            "CD2_PASSWORD": "env-password",
            "CD2_DOWNLOAD_DIR": str(tmp_path / "env-downloads"),
            "CD2_LOG_LEVEL": "debug",
            "CD2_MAX_LIST_ENTRIES": "50",
            "CD2_OVERWRITE": "true",
        },
    )

    assert config.clouddrive2.host == "192.168.1.10:29798"
    assert config.clouddrive2.username == "envuser"
    assert config.clouddrive2.password_plain == "env-password"
    assert config.transfer.download_dir == (tmp_path / "env-downloads").resolve()
    assert config.logging.level == "DEBUG"
    assert config.transfer.max_list_entries == 50
    assert config.transfer.overwrite is True


def test_missing_config_raises_with_guidance(tmp_path: Path) -> None:
    missing = tmp_path / "nope.yaml"
    with pytest.raises(ConfigurationError) as excinfo:
        load_config(missing, env={})

    error = excinfo.value
    assert "未找到配置文件" in error.message
    assert "config.example.yaml" in (error.detail or "")


def test_invalid_yaml_raises(tmp_path: Path) -> None:
    path = tmp_path / "config.yaml"
    path.write_text("clouddrive2: [unclosed", encoding="utf-8")

    with pytest.raises(ConfigurationError) as excinfo:
        load_config(path, env={})
    assert "YAML" in excinfo.value.message


def test_top_level_must_be_mapping(tmp_path: Path) -> None:
    path = tmp_path / "config.yaml"
    path.write_text("- just\n- a list\n", encoding="utf-8")

    with pytest.raises(ConfigurationError) as excinfo:
        load_config(path, env={})
    assert "键值映射" in excinfo.value.message


def test_invalid_port_rejected(tmp_path: Path) -> None:
    data = dict(BASE_YAML)
    data["clouddrive2"] = dict(BASE_YAML["clouddrive2"])
    data["clouddrive2"]["host"] = "127.0.0.1:99999"
    path = write_config(tmp_path, data)

    with pytest.raises(ConfigurationError) as excinfo:
        load_config(path, env={})
    assert "clouddrive2.host" in (excinfo.value.detail or "")


def test_transport_locked_to_stdio(tmp_path: Path) -> None:
    data = dict(BASE_YAML)
    data["server"] = {"name": "x", "transport": "http"}
    path = write_config(tmp_path, data)

    with pytest.raises(ConfigurationError):
        load_config(path, env={})


def test_chunk_size_bounds(tmp_path: Path) -> None:
    data = dict(BASE_YAML)
    data["transfer"] = {"download_dir": str(tmp_path / "dl"), "chunk_size": 1024}
    path = write_config(tmp_path, data)

    with pytest.raises(ConfigurationError) as excinfo:
        load_config(path, env={})
    assert "chunk_size" in (excinfo.value.detail or "")


def test_host_normalization() -> None:
    from cd2_assistant.config import CloudDrive2Config

    assert CloudDrive2Config(host="http://127.0.0.1:19798/").host == "127.0.0.1:19798"
    assert CloudDrive2Config(host="localhost").host == "localhost:19798"
    assert CloudDrive2Config(host="  10.0.0.2:8080  ").host == "10.0.0.2:8080"


def test_secret_not_leaked_in_summary_or_repr(tmp_path: Path) -> None:
    path = write_config(tmp_path)
    config = load_config(path, env={})

    summary_text = str(config.summary())
    assert "plain-password" not in summary_text
    assert "***" in summary_text

    assert "plain-password" not in repr(config)
    assert "plain-password" not in str(config)


def test_download_dir_rejects_file(tmp_path: Path) -> None:
    target = tmp_path / "not-a-dir"
    target.write_text("x", encoding="utf-8")
    data = dict(BASE_YAML)
    data["transfer"] = {"download_dir": str(target)}
    path = write_config(tmp_path, data)

    with pytest.raises(ConfigurationError) as excinfo:
        load_config(path, env={})
    assert "不是目录" in excinfo.value.message


def test_app_config_defaults_are_usable() -> None:
    config = AppConfig()
    assert config.server.transport == "stdio"
    assert config.transfer.chunk_size == 1024 * 1024
    assert config.transfer.max_list_entries == 200
    assert config.clouddrive2.password_plain == ""


def test_config_path_from_env(tmp_path: Path) -> None:
    path = write_config(tmp_path)
    config = load_config(None, env={"CD2_CONFIG": str(path)})
    assert config.config_path == path


# ---------------------------------------------------------------- 认证方式


def test_auth_mode_detection() -> None:
    from cd2_assistant.config import CloudDrive2Config

    assert CloudDrive2Config().auth_mode == "none"
    assert CloudDrive2Config(username="u", password="p").auth_mode == "password"
    assert CloudDrive2Config(api_token="t").auth_mode == "token"
    # API 令牌优先于账号密码
    assert CloudDrive2Config(username="u", password="p", api_token="t").auth_mode == "token"


def test_api_token_from_env(tmp_path: Path) -> None:
    path = write_config(tmp_path)

    config = load_config(path, env={"CD2_API_TOKEN": "tok-123"})

    assert config.clouddrive2.auth_mode == "token"
    assert config.clouddrive2.api_token_plain == "tok-123"
    assert "tok-123" not in str(config.summary())
    assert "***" in str(config.summary()["cd2_api_token"])


# ---------------------------------------------------------------- .env 文件

_CD2_ENV_KEYS = (
    "CD2_CONFIG",
    "CD2_HOST",
    "CD2_USERNAME",
    "CD2_PASSWORD",
    "CD2_API_TOKEN",
    "CD2_DOWNLOAD_DIR",
    "CD2_LOG_LEVEL",
    "CD2_MAX_LIST_ENTRIES",
    "CD2_OVERWRITE",
    "CD2_DOTENV",
)


def _clear_cd2_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in _CD2_ENV_KEYS:
        monkeypatch.delenv(key, raising=False)


def test_dotenv_loaded_next_to_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = write_config(tmp_path)
    (tmp_path / ".env").write_text(
        "# 这是注释\n"
        "\n"
        "CD2_USERNAME=dotenv-user\n"
        "CD2_PASSWORD='dotenv-pass'\n"
        "export CD2_LOG_LEVEL=warning\n",
        encoding="utf-8",
    )
    _clear_cd2_env(monkeypatch)

    config = load_config(path)  # env=None 时才会自动发现 .env

    assert config.clouddrive2.username == "dotenv-user"
    assert config.clouddrive2.password_plain == "dotenv-pass"
    assert config.logging.level == "WARNING"
    assert config.dotenv_path == tmp_path / ".env"


def test_process_env_overrides_dotenv(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = write_config(tmp_path)
    (tmp_path / ".env").write_text("CD2_PASSWORD=dotenv-pass\n", encoding="utf-8")
    _clear_cd2_env(monkeypatch)
    monkeypatch.setenv("CD2_PASSWORD", "env-pass")

    config = load_config(path)

    assert config.clouddrive2.password_plain == "env-pass"


def test_dotenv_skipped_when_env_mapping_given(tmp_path: Path) -> None:
    path = write_config(tmp_path)
    (tmp_path / ".env").write_text("CD2_PASSWORD=dotenv-pass\n", encoding="utf-8")

    config = load_config(path, env={})

    assert config.clouddrive2.password_plain == "plain-password"  # 仍来自 YAML
    assert config.dotenv_path is None


def test_explicit_dotenv_path(tmp_path: Path) -> None:
    path = write_config(tmp_path)
    dotenv = tmp_path / "secrets.env"
    dotenv.write_text("CD2_USERNAME=explicit-user\nCD2_API_TOKEN=tok-explicit\n", encoding="utf-8")

    config = load_config(path, env={}, dotenv_path=dotenv)

    assert config.clouddrive2.username == "explicit-user"
    assert config.clouddrive2.auth_mode == "token"
    assert config.dotenv_path == dotenv
