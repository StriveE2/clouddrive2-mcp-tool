"""适配层测试：DTO 转换、业务失败翻译、冲突防护、上传下载流程。"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from cd2_assistant.adapters import cd2_adapter as adapter_module
from cd2_assistant.adapters.cd2_adapter import CD2Adapter
from cd2_assistant.core.exceptions import (
    CD2FileNotFoundError,
    CD2OperationError,
    LocalFileError,
    PathSafetyError,
)


# ---------------------------------------------------------------- 目录与搜索


def test_list_entries_converts_protobuf(adapter: CD2Adapter) -> None:
    entries, truncated = adapter.list_entries("/115", max_entries=10)

    assert truncated is False
    by_name = {entry.name: entry for entry in entries}
    assert set(by_name) == {"电影", "文档"}

    movie_dir = by_name["电影"]
    assert movie_dir.is_dir is True
    assert movie_dir.entry_type == "directory"
    assert movie_dir.path == "/115/电影"
    assert movie_dir.size is None
    assert movie_dir.size_text == "-"
    assert movie_dir.is_cloud_root is False


def test_list_entries_truncates(adapter: CD2Adapter) -> None:
    entries, truncated = adapter.list_entries("/115", max_entries=1)

    assert truncated is True
    assert len(entries) == 1


def test_list_entries_missing_dir(adapter: CD2Adapter) -> None:
    with pytest.raises(CD2FileNotFoundError):
        adapter.list_entries("/不存在的目录")


def test_delete_many_removes_multiple(adapter: CD2Adapter, fake_client: Any) -> None:
    removed = adapter.delete_many(["/115/文档/说明.txt", "/115/电影/流浪地球.mkv"])

    assert len(removed) == 2
    assert "/115/文档/说明.txt" not in fake_client.files
    assert "/115/电影/流浪地球.mkv" not in fake_client.files
    assert any(call.startswith("delete_files:") for call in fake_client.calls)


def test_delete_many_rejects_root_level_path(adapter: CD2Adapter) -> None:
    with pytest.raises(PathSafetyError):
        adapter.delete_many(["/115/文档/说明.txt", "/115"])


def test_delete_many_requires_paths(adapter: CD2Adapter) -> None:
    with pytest.raises(CD2OperationError):
        adapter.delete_many([])


def test_list_all_entries_ignores_limit(adapter: CD2Adapter, fake_client: Any) -> None:
    for index in range(60):
        fake_client.files[f"/115/clip{index:02d}.mp4"] = SimpleNamespace(
            path=f"/115/clip{index:02d}.mp4", is_dir=False, size=index
        )

    limited, truncated = adapter.list_entries("/115", max_entries=1000)
    assert truncated is True
    assert len(limited) == 50  # max_list_entries=10 -> 上限 50

    everything = adapter.list_all_entries("/115")
    assert len(everything) == 62
    assert {entry.name for entry in everything} >= {"电影", "文档", "clip00.mp4"}


def test_search_finds_by_name(adapter: CD2Adapter) -> None:
    entries, truncated = adapter.search("/115", "电影", max_entries=10)

    assert truncated is False
    assert [entry.name for entry in entries] == ["电影"]


def test_search_empty_keyword_rejected(adapter: CD2Adapter) -> None:
    with pytest.raises(CD2OperationError):
        adapter.search("/115", "   ")


def test_get_entry_found_and_missing(adapter: CD2Adapter) -> None:
    entry = adapter.get_entry("/115/文档/说明.txt")
    assert entry is not None
    assert entry.name == "说明.txt"
    assert entry.size == 128
    assert entry.size_text == "128 B"

    assert adapter.get_entry("/115/没有这个") is None


def test_get_entry_detail_includes_stats(adapter: CD2Adapter) -> None:
    payload = adapter.get_entry_detail("/115/文档")

    assert payload["entry"]["is_dir"] is True
    assert payload["detail"]["total_files"] == 1
    assert payload["detail"]["total_size"] == 128


def test_get_entry_detail_missing(adapter: CD2Adapter) -> None:
    with pytest.raises(CD2FileNotFoundError):
        adapter.get_entry_detail("/115/没有这个")


# ---------------------------------------------------------------- 写操作


def test_create_folder_success(adapter: CD2Adapter, fake_client) -> None:
    entry = adapter.create_folder("/115/文档", "工作资料")

    assert entry.name == "工作资料"
    assert entry.path == "/115/文档/工作资料"
    assert "/115/文档/工作资料" in fake_client.files


def test_create_folder_rejects_duplicate(adapter: CD2Adapter) -> None:
    with pytest.raises(CD2OperationError) as excinfo:
        adapter.create_folder("/115/文档", "说明.txt")
    assert "已存在" in excinfo.value.message


def test_create_folder_requires_existing_parent(adapter: CD2Adapter) -> None:
    with pytest.raises(CD2FileNotFoundError):
        adapter.create_folder("/115/不存在", "子目录")


def test_create_folder_rejects_bad_name(adapter: CD2Adapter) -> None:
    with pytest.raises(PathSafetyError):
        adapter.create_folder("/115/文档", "a/b")


def test_delete_blocks_root(adapter: CD2Adapter) -> None:
    with pytest.raises(PathSafetyError):
        adapter.delete("/")


def test_delete_blocks_mount_root(adapter: CD2Adapter) -> None:
    with pytest.raises(PathSafetyError):
        adapter.delete("/115")


def test_delete_missing(adapter: CD2Adapter) -> None:
    with pytest.raises(CD2FileNotFoundError):
        adapter.delete("/115/文档/没有.txt")


def test_delete_success(adapter: CD2Adapter, fake_client) -> None:
    adapter.delete("/115/文档/说明.txt")

    assert "/115/文档/说明.txt" not in fake_client.files


def test_permanent_delete_uses_permanent_api(adapter: CD2Adapter, fake_client) -> None:
    adapter.delete("/115/文档/说明.txt", permanent=True)

    assert "delete_file_permanently:/115/文档/说明.txt" in fake_client.calls
    assert "/115/文档/说明.txt" not in fake_client.files


def test_move_success(adapter: CD2Adapter, fake_client) -> None:
    moved = adapter.move(["/115/文档/说明.txt"], "/115/电影")

    assert moved == ["/115/电影/说明.txt"]
    assert "/115/电影/说明.txt" in fake_client.files


def test_move_conflict_rejected(adapter: CD2Adapter, fake_client) -> None:
    node_cls = type(fake_client.files["/115/文档/说明.txt"])
    fake_client.files["/115/电影/说明.txt"] = node_cls("/115/电影/说明.txt", False, 128)

    with pytest.raises(CD2OperationError) as excinfo:
        adapter.move(["/115/文档/说明.txt"], "/115/电影")
    assert "同名项" in excinfo.value.message


def test_move_missing_dest(adapter: CD2Adapter) -> None:
    with pytest.raises(CD2FileNotFoundError):
        adapter.move(["/115/文档/说明.txt"], "/115/不存在")


def test_move_to_file_rejected(adapter: CD2Adapter) -> None:
    with pytest.raises(CD2OperationError):
        adapter.move(["/115/文档/说明.txt"], "/115/文档/说明.txt")


def test_copy_success(adapter: CD2Adapter, fake_client) -> None:
    copied = adapter.copy(["/115/文档/说明.txt"], "/115/电影")

    assert copied == ["/115/电影/说明.txt"]
    assert "/115/文档/说明.txt" in fake_client.files
    assert "/115/电影/说明.txt" in fake_client.files


def test_copy_conflict_rejected(adapter: CD2Adapter, fake_client) -> None:
    fake_client.files["/115/电影/说明.txt"] = type(fake_client.files["/115/文档/说明.txt"])(
        "/115/电影/说明.txt", False, 128
    )

    with pytest.raises(CD2OperationError):
        adapter.copy(["/115/文档/说明.txt"], "/115/电影")


def test_move_empty_sources(adapter: CD2Adapter) -> None:
    with pytest.raises(CD2OperationError):
        adapter.move([], "/115")


# ---------------------------------------------------------------- 空间与任务


def test_get_space(adapter: CD2Adapter) -> None:
    space = adapter.get_space("/")

    assert space.total == 10_000
    assert space.used == 2_500
    assert space.free == 7_500
    assert space.used_percent == 25.0
    assert space.total_text == "9.77 KB"


def test_list_tasks_all(adapter: CD2Adapter) -> None:
    payload = adapter.list_tasks("all", 10)

    assert payload["counts"]["downloads"] == 1
    assert payload["counts"]["uploads"] == 1
    assert payload["counts"]["cd2_version"] == "0.9.0"
    assert payload["downloads"][0]["speed"].endswith("/s")
    assert payload["uploads"][0]["status"] == "传输中"
    assert payload["uploads"][0]["percent"] == 50.0
    assert payload["copy_tasks"][0]["status"] == "扫描中"


def test_list_tasks_filtered(adapter: CD2Adapter) -> None:
    payload = adapter.list_tasks("upload", 10)

    assert payload["downloads"] == []
    assert payload["copy_tasks"] == []
    assert len(payload["uploads"]) == 1


def test_list_tasks_notes_when_details_missing(
    adapter: CD2Adapter, fake_client
) -> None:
    # 复现 CD2 1.1.3 的真实行为：有总数但没有明细
    fake_client.upload_list_without_details = True

    payload = adapter.list_tasks("upload", 10)

    assert payload["uploads"] == []
    assert payload["upload_total"] == 2537
    assert "未返回任务明细" in payload["upload_note"]


def test_adapter_exposes_address(adapter: CD2Adapter) -> None:
    assert adapter.address == "127.0.0.1:19798"


def test_get_status(adapter: CD2Adapter) -> None:
    payload = adapter.get_status()

    assert payload["connected"] is True
    assert payload["address"] == "127.0.0.1:19798"
    assert payload["system"]["user"] == "tester"
    assert payload["authenticated"] is True


# ---------------------------------------------------------------- 下载链接


def test_get_download_url_prefers_direct(adapter: CD2Adapter) -> None:
    target = adapter.get_download_url("/115/文档/说明.txt")

    assert target.is_direct is True
    assert target.url == "http://cdn.local/115/文档/说明.txt"
    assert target.expires_in == 600
    assert target.headers["User-Agent"] == "CD2-UA"
    assert target.headers["X-Cloud"] == "115"


def test_get_download_url_builds_from_template(adapter: CD2Adapter, fake_client) -> None:
    fake_client.use_direct_url = False

    target = adapter.get_download_url("/115/文档/说明.txt")

    assert target.is_direct is False
    assert target.url.startswith("http://127.0.0.1:19798/static/http/127.0.0.1:19798/false")


def test_get_download_url_missing_file(adapter: CD2Adapter) -> None:
    with pytest.raises(CD2FileNotFoundError):
        adapter.get_download_url("/115/没有.txt")


# ---------------------------------------------------------------- 上传


def test_upload_chunks_file(adapter: CD2Adapter, fake_client, tmp_path: Path) -> None:
    source = tmp_path / "big.bin"
    payload = b"x" * (64 * 1024 * 2 + 100)
    source.write_bytes(payload)

    result = adapter.upload_file(source, "/115/文档")

    assert result.bytes_transferred == len(payload)
    assert result.cd2_path == "/115/文档/big.bin"
    assert len(fake_client.upload_chunks) == 3  # 64K + 64K + 100
    assert fake_client.closed_handles == [1001]
    assert fake_client.files["/115/文档/big.bin"].size == len(payload)


def test_upload_refuses_existing_target(adapter: CD2Adapter, tmp_path: Path) -> None:
    source = tmp_path / "说明.txt"
    source.write_text("hello", encoding="utf-8")

    with pytest.raises(CD2OperationError) as excinfo:
        adapter.upload_file(source, "/115/文档")
    assert "已存在" in excinfo.value.message


def test_upload_overwrite_allowed(adapter: CD2Adapter, fake_client, tmp_path: Path) -> None:
    source = tmp_path / "说明.txt"
    source.write_text("hello", encoding="utf-8")

    result = adapter.upload_file(source, "/115/文档", overwrite=True)

    assert result.overwritten is True
    assert fake_client.files["/115/文档/说明.txt"].size == 5


def test_upload_short_write_raises_and_closes(adapter: CD2Adapter, fake_client, tmp_path: Path) -> None:
    fake_client.short_write = True
    source = tmp_path / "data.bin"
    source.write_bytes(b"y" * 1024)

    with pytest.raises(CD2OperationError) as excinfo:
        adapter.upload_file(source, "/115/文档")

    assert "不完整" in excinfo.value.message
    assert fake_client.closed_handles == [1001]


def test_upload_missing_dir(adapter: CD2Adapter, tmp_path: Path) -> None:
    source = tmp_path / "data.bin"
    source.write_bytes(b"y")

    with pytest.raises(CD2FileNotFoundError):
        adapter.upload_file(source, "/115/不存在")


def test_upload_missing_local_file(adapter: CD2Adapter, tmp_path: Path) -> None:
    with pytest.raises(LocalFileError):
        adapter.upload_file(tmp_path / "nope.bin", "/115/文档")


# ---------------------------------------------------------------- 下载


class FakeResponse:
    """最小可用的 ``requests.Response`` 替身（支持 with 与 iter_content）。"""

    def __init__(self, status_code: int = 200, chunks: list[bytes] | None = None) -> None:
        self.status_code = status_code
        self._chunks = chunks or []
        self.headers = {"Content-Length": str(sum(len(chunk) for chunk in self._chunks))}

    def __enter__(self) -> "FakeResponse":
        return self

    def __exit__(self, *_exc_info: Any) -> None:
        return None

    def iter_content(self, chunk_size: int = 1024) -> Any:
        for chunk in self._chunks:
            yield chunk


def test_download_streams_to_disk(
    adapter: CD2Adapter, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    chunks = [b"a" * 1024, b"b" * 1024]
    monkeypatch.setattr(adapter_module.requests, "get", lambda *a, **kw: FakeResponse(200, chunks))

    target = tmp_path / "movie.mkv"
    result = adapter.download_file("/115/电影/流浪地球.mkv", target)

    assert result.bytes_transferred == 2048
    assert target.read_bytes() == b"a" * 1024 + b"b" * 1024
    assert not (tmp_path / "movie.mkv.part").exists()


def test_download_404_mapped(
    adapter: CD2Adapter, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(adapter_module.requests, "get", lambda *a, **kw: FakeResponse(404))

    with pytest.raises(CD2FileNotFoundError):
        adapter.download_file("/115/电影/流浪地球.mkv", tmp_path / "x.mkv")


def test_download_refuses_existing_file(
    adapter: CD2Adapter, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    existing = tmp_path / "exists.mkv"
    existing.write_bytes(b"keep")
    monkeypatch.setattr(adapter_module.requests, "get", lambda *a, **kw: FakeResponse(200, [b"x"]))

    with pytest.raises(LocalFileError):
        adapter.download_file("/115/电影/流浪地球.mkv", existing)

    assert existing.read_bytes() == b"keep"


def test_download_directory_rejected(adapter: CD2Adapter, tmp_path: Path) -> None:
    with pytest.raises(CD2OperationError):
        adapter.download_file("/115/电影", tmp_path / "dir.mkv")


def test_download_incomplete_cleans_part_file(
    adapter: CD2Adapter, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    response = FakeResponse(200, [b"a" * 100])
    response.headers = {"Content-Length": "999"}
    monkeypatch.setattr(adapter_module.requests, "get", lambda *a, **kw: response)

    target = tmp_path / "partial.mkv"
    with pytest.raises(CD2OperationError) as excinfo:
        adapter.download_file("/115/电影/流浪地球.mkv", target)

    assert "不完整" in excinfo.value.message
    assert not target.exists()
    assert not (tmp_path / "partial.mkv.part").exists()


def test_download_missing_remote_file(adapter: CD2Adapter, tmp_path: Path) -> None:
    with pytest.raises(CD2FileNotFoundError):
        adapter.download_file("/115/没有.mkv", tmp_path / "x.mkv")
