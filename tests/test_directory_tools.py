"""目录类工具测试：创建文件夹、删除预览与二次确认、根目录保护。"""

from __future__ import annotations

import pytest

from cd2_assistant.adapters.cd2_adapter import CD2Adapter
from cd2_assistant.core.exceptions import (
    CD2FileNotFoundError,
    CD2OperationError,
    PathSafetyError,
)
from cd2_assistant.tools import directory_tools


def test_create_folder(adapter: CD2Adapter, fake_client) -> None:
    payload = directory_tools.create_folder(adapter, "/115/文档", "工作资料")

    assert payload["folder"]["name"] == "工作资料"
    assert payload["parent_path"] == "/115/文档"
    assert "/115/文档/工作资料" in fake_client.files


def test_create_folder_requires_parent(adapter: CD2Adapter) -> None:
    with pytest.raises(CD2FileNotFoundError):
        directory_tools.create_folder(adapter, "/115/不存在", "x")


def test_delete_preview_does_not_delete(adapter: CD2Adapter, fake_client) -> None:
    payload = directory_tools.delete_entry(adapter, "/115/文档/说明.txt")

    assert payload["preview"] is True
    assert payload["confirmed"] is False
    assert "不可逆" in payload["risk"]
    assert "confirm=true" in payload["next_step"]
    assert "/115/文档/说明.txt" in fake_client.files  # 没有被删除


def test_delete_confirm_executes(adapter: CD2Adapter, fake_client) -> None:
    payload = directory_tools.delete_entry(adapter, "/115/文档/说明.txt", confirm=True)

    assert payload["confirmed"] is True
    assert payload["deleted"] == "/115/文档/说明.txt"
    assert "/115/文档/说明.txt" not in fake_client.files


def test_delete_permanent_requires_cloud_support(adapter: CD2Adapter, fake_client) -> None:
    fake_client.can_delete_permanently = False

    with pytest.raises(CD2OperationError) as excinfo:
        directory_tools.delete_entry(adapter, "/115/文档/说明.txt", confirm=True, permanent=True)
    assert "永久删除" in excinfo.value.message


def test_delete_permanent_allowed(adapter: CD2Adapter, fake_client) -> None:
    payload = directory_tools.delete_entry(
        adapter, "/115/文档/说明.txt", confirm=True, permanent=True
    )

    assert payload["permanent"] is True
    assert "delete_file_permanently:/115/文档/说明.txt" in fake_client.calls


@pytest.mark.parametrize("path", ["/", "/115"])
def test_delete_guard_blocks_dangerous_paths(adapter: CD2Adapter, path: str) -> None:
    with pytest.raises(PathSafetyError):
        directory_tools.delete_entry(adapter, path, confirm=True)


def test_delete_missing_target(adapter: CD2Adapter) -> None:
    with pytest.raises(CD2FileNotFoundError):
        directory_tools.delete_entry(adapter, "/115/没有.txt", confirm=True)


def test_delete_preview_reports_type(adapter: CD2Adapter) -> None:
    payload = directory_tools.delete_entry(adapter, "/115/电影")

    assert payload["target"]["type"] == "目录"
