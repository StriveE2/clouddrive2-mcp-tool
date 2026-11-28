"""传输类工具测试：白名单边界、重名保护、下载落盘、链接获取。"""

from __future__ import annotations

from pathlib import Path

import pytest

from cd2_assistant.adapters import cd2_adapter as adapter_module
from cd2_assistant.adapters.cd2_adapter import CD2Adapter
from cd2_assistant.config import AppConfig
from cd2_assistant.core.exceptions import LocalFileError, PathSafetyError
from cd2_assistant.tools import transfer_tools

#: 与假 SDK 中 /115/电影/流浪地球.mkv 的大小保持一致（2048 字节）
PAYLOAD = b"d" * 2048


class FakeResponse:
    def __init__(self, status_code: int = 200, chunks: list[bytes] | None = None) -> None:
        self.status_code = status_code
        self._chunks = chunks or []
        self.headers: dict[str, str] = {}

    def __enter__(self) -> "FakeResponse":
        return self

    def __exit__(self, *_exc_info: object) -> None:
        return None

    def iter_content(self, chunk_size: int = 1024):
        for chunk in self._chunks:
            yield chunk


def test_upload_inside_allowed_dir(adapter: CD2Adapter, app_config: AppConfig) -> None:
    downloads = Path(app_config.transfer.download_dir)
    downloads.mkdir(parents=True, exist_ok=True)
    source = downloads / "上传测试.txt"
    source.write_bytes(b"hello cd2")

    payload = transfer_tools.upload_file(adapter, app_config, str(source), "/115/文档")

    assert payload["cd2_path"] == "/115/文档/上传测试.txt"
    assert payload["bytes_transferred"] == 9
    assert payload["overwritten"] is False


def test_upload_outside_allowed_dir(adapter: CD2Adapter, app_config: AppConfig, tmp_path: Path) -> None:
    outside = tmp_path / "outside.txt"
    outside.write_bytes(b"x")

    with pytest.raises(PathSafetyError):
        transfer_tools.upload_file(adapter, app_config, str(outside), "/115/文档")


def test_upload_missing_file(adapter: CD2Adapter, app_config: AppConfig) -> None:
    with pytest.raises(LocalFileError):
        transfer_tools.upload_file(adapter, app_config, "nope.txt", "/115/文档")


def test_download_uses_default_dir(
    adapter: CD2Adapter,
    app_config: AppConfig,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        adapter_module.requests, "get", lambda *a, **kw: FakeResponse(200, [PAYLOAD])
    )

    payload = transfer_tools.download_file(adapter, app_config, "/115/电影/流浪地球.mkv")

    expected = Path(app_config.transfer.download_dir) / "流浪地球.mkv"
    assert Path(payload["local_path"]) == expected.resolve()
    assert expected.read_bytes() == PAYLOAD


def test_download_explicit_path(
    adapter: CD2Adapter,
    app_config: AppConfig,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        adapter_module.requests, "get", lambda *a, **kw: FakeResponse(200, [PAYLOAD])
    )

    payload = transfer_tools.download_file(
        adapter, app_config, "/115/电影/流浪地球.mkv", "misc/movie.mkv"
    )

    expected = Path(app_config.transfer.download_dir) / "misc" / "movie.mkv"
    assert payload["local_path"] == str(expected.resolve())
    assert expected.read_bytes() == PAYLOAD


def test_download_outside_allowed_dir(
    adapter: CD2Adapter, app_config: AppConfig, tmp_path: Path
) -> None:
    with pytest.raises(PathSafetyError):
        transfer_tools.download_file(
            adapter, app_config, "/115/电影/流浪地球.mkv", str(tmp_path / "evil.mkv")
        )


def test_download_refuses_existing(
    adapter: CD2Adapter,
    app_config: AppConfig,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    downloads = Path(app_config.transfer.download_dir)
    downloads.mkdir(parents=True, exist_ok=True)
    existing = downloads / "流浪地球.mkv"
    existing.write_bytes(b"keep")
    monkeypatch.setattr(
        adapter_module.requests, "get", lambda *a, **kw: FakeResponse(200, [b"new"])
    )

    with pytest.raises(LocalFileError):
        transfer_tools.download_file(adapter, app_config, "/115/电影/流浪地球.mkv")

    assert existing.read_bytes() == b"keep"


def test_download_overwrite_param(
    adapter: CD2Adapter,
    app_config: AppConfig,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    downloads = Path(app_config.transfer.download_dir)
    downloads.mkdir(parents=True, exist_ok=True)
    existing = downloads / "流浪地球.mkv"
    existing.write_bytes(b"old")
    monkeypatch.setattr(
        adapter_module.requests, "get", lambda *a, **kw: FakeResponse(200, [PAYLOAD])
    )

    payload = transfer_tools.download_file(
        adapter, app_config, "/115/电影/流浪地球.mkv", overwrite=True
    )

    assert payload["overwritten"] is True
    assert existing.read_bytes() == PAYLOAD


def test_get_download_url_payload(adapter: CD2Adapter) -> None:
    payload = transfer_tools.get_download_url(adapter, "/115/文档/说明.txt")

    assert payload["url"].startswith("http://cdn.local/")
    assert payload["is_direct"] is True
    assert payload["expires_in"] == 600
    assert "临时" in payload["notice"]


def test_get_download_url_rejects_root(adapter: CD2Adapter) -> None:
    from cd2_assistant.core.exceptions import CD2OperationError

    with pytest.raises(CD2OperationError):
        transfer_tools.get_download_url(adapter, "/")
