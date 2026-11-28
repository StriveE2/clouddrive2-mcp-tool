"""文件类工具测试：列表整形、搜索、信息、移动/复制的参数校验与冲突拦截。"""

from __future__ import annotations

import pytest

from cd2_assistant.adapters.cd2_adapter import CD2Adapter
from cd2_assistant.core.exceptions import (
    CD2FileNotFoundError,
    CD2OperationError,
    PathSafetyError,
)
from cd2_assistant.tools import file_tools


def test_list_files_sorted_dirs_first(adapter: CD2Adapter) -> None:
    payload = file_tools.list_files(adapter, "/115", max_entries=10)

    assert payload["count"] == 2
    assert payload["truncated"] is False
    assert [item["name"] for item in payload["entries"]] == ["文档", "电影"]
    assert payload["path"] == "/115"


def test_list_files_marks_truncation(adapter: CD2Adapter) -> None:
    payload = file_tools.list_files(adapter, "/115", max_entries=1)

    assert payload["truncated"] is True
    assert "note" in payload


def test_list_files_empty_dir(adapter: CD2Adapter, fake_client) -> None:
    fake_client.files["/115/空目录"] = type(fake_client.files["/115"])("/115/空目录", True)

    payload = file_tools.list_files(adapter, "/115/空目录", max_entries=10)

    assert payload["count"] == 0
    assert "为空" in payload["note"]


def test_list_files_normalizes_path(adapter: CD2Adapter) -> None:
    payload = file_tools.list_files(adapter, "115/电影/", max_entries=10)
    assert payload["path"] == "/115/电影"


def test_search_files_success(adapter: CD2Adapter) -> None:
    payload = file_tools.search_files(adapter, "说明", path="/115", max_entries=10)

    assert payload["count"] == 1
    assert payload["keyword"] == "说明"
    assert payload["entries"][0]["name"] == "说明.txt"


def test_search_files_empty_keyword(adapter: CD2Adapter) -> None:
    with pytest.raises(CD2OperationError):
        file_tools.search_files(adapter, "  ")


def test_search_files_no_result(adapter: CD2Adapter) -> None:
    payload = file_tools.search_files(adapter, "不存在的东西", path="/115")

    assert payload["count"] == 0
    assert "没有找到" in payload["note"]


def test_search_files_note_when_not_searchable(adapter: CD2Adapter, fake_client) -> None:
    fake_client.can_search = False

    payload = file_tools.search_files(adapter, "不存在的东西", path="/115")

    assert payload["count"] == 0
    assert "不可搜索" in payload["note"]


def test_entry_exposes_search_capability(adapter: CD2Adapter, fake_client) -> None:
    entry = adapter.get_entry("/115")
    assert entry is not None
    assert entry.can_search is True

    fake_client.can_search = False
    entries, _ = adapter.list_entries("/115")
    assert all(item.can_search is False for item in entries)
    assert all("can_search" in item.model_dump() for item in entries)


def test_get_file_info_missing(adapter: CD2Adapter) -> None:
    with pytest.raises(CD2FileNotFoundError):
        file_tools.get_file_info(adapter, "/115/没有.txt")


def test_get_file_info_file(adapter: CD2Adapter) -> None:
    payload = file_tools.get_file_info(adapter, "/115/文档/说明.txt")

    assert payload["entry"]["name"] == "说明.txt"
    assert payload["entry"]["size"] == 128


def test_move_files_requires_sources(adapter: CD2Adapter) -> None:
    with pytest.raises(CD2OperationError):
        file_tools.move_files(adapter, ["  "], "/115/电影")


def test_move_files_success(adapter: CD2Adapter) -> None:
    payload = file_tools.move_files(adapter, ["/115/文档/说明.txt"], "/115/电影")

    assert payload["count"] == 1
    assert payload["result_paths"] == ["/115/电影/说明.txt"]
    assert payload["dest_dir"] == "/115/电影"


def test_move_files_conflict(adapter: CD2Adapter, fake_client) -> None:
    node_cls = type(fake_client.files["/115/文档/说明.txt"])
    fake_client.files["/115/电影/说明.txt"] = node_cls("/115/电影/说明.txt", False, 128)

    with pytest.raises(CD2OperationError):
        file_tools.move_files(adapter, ["/115/文档/说明.txt"], "/115/电影")


def test_copy_files_success(adapter: CD2Adapter) -> None:
    payload = file_tools.copy_files(adapter, ["/115/文档/说明.txt"], "/115/电影")

    assert payload["count"] == 1
    assert payload["result_paths"] == ["/115/电影/说明.txt"]


def test_move_files_rejects_traversal(adapter: CD2Adapter) -> None:
    with pytest.raises(PathSafetyError):
        file_tools.move_files(adapter, ["/115/../x"], "/115")


def test_registered_status_tool_runs(adapter: CD2Adapter) -> None:
    """回归：注册闭包里用到了 adapter.address，缺失会导致工具运行期 AttributeError。"""
    import asyncio

    from cd2_assistant.config import AppConfig
    from cd2_assistant.server import create_server

    server = create_server(AppConfig(), adapter)

    result = asyncio.run(server.call_tool("cd2_get_status", {}))

    assert result is not None


def test_registered_tool_names() -> None:
    from cd2_assistant.server import create_server
    from cd2_assistant.config import AppConfig

    config = AppConfig()
    adapter = _DummyAdapter()
    server = create_server(config, adapter)
    import asyncio

    names = {tool.name for tool in asyncio.run(server.list_tools())}
    assert {"cd2_list_files", "cd2_search_files", "cd2_get_file_info"} <= names
    assert {"cd2_move_file", "cd2_copy_file", "cd2_delete_file"} <= names
    assert {"cd2_upload_file", "cd2_download_file", "cd2_get_download_url"} <= names
    assert {"cd2_get_status", "cd2_get_space_info", "cd2_list_tasks"} <= names


class _DummyAdapter:
    """仅用于注册测试，实现全部协议方法但不做真实调用。"""

    address = "127.0.0.1:19798"

    def get_status(self):  # pragma: no cover
        return {}

    def get_system_info(self):  # pragma: no cover
        return {}

    def list_entries(self, path, max_entries=200):  # pragma: no cover
        return [], False

    def search(self, path, keyword, *, fuzzy=False, max_entries=200):  # pragma: no cover
        return [], False

    def get_entry(self, path):  # pragma: no cover
        return None

    def get_entry_detail(self, path):  # pragma: no cover
        return {}

    def create_folder(self, parent_path, folder_name):  # pragma: no cover
        raise NotImplementedError

    def delete(self, path, *, permanent=False):  # pragma: no cover
        raise NotImplementedError

    def move(self, paths, dest_path):  # pragma: no cover
        return []

    def copy(self, paths, dest_path):  # pragma: no cover
        return []

    def get_space(self, path="/"):  # pragma: no cover
        raise NotImplementedError

    def list_tasks(self, kind="all", limit=50):  # pragma: no cover
        return {}

    def upload_file(self, local_path, cd2_dir, *, overwrite=False):  # pragma: no cover
        raise NotImplementedError

    def download_file(self, cd2_path, local_path, *, overwrite=False):  # pragma: no cover
        raise NotImplementedError

    def get_download_url(self, cd2_path):  # pragma: no cover
        raise NotImplementedError
