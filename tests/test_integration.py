"""真实 CloudDrive2 环境的集成测试（默认跳过）。

开启方式（只读操作，不会删除任何文件）::

    set CD2_RUN_INTEGRATION=1
    set CD2_CONFIG=config\\config.yaml
    .venv\\Scripts\\python -m pytest -m integration -v

约定：
- 默认 ``-m "not integration"``，CI / 本地单测不会触碰真实网盘；
- 本文件**只做只读校验**（状态、列目录、空间、任务），不含任何写/删操作；
- 需要写操作验证时，请在 `docs/FAQ.md` 的手动验证清单中按步骤执行。
"""

from __future__ import annotations

import os

import pytest

from cd2_assistant.adapters.cd2_adapter import CD2Adapter
from cd2_assistant.config import load_config
from cd2_assistant.core.client_manager import ClientManager

pytestmark = pytest.mark.integration

_RUN_FLAG = os.environ.get("CD2_RUN_INTEGRATION") == "1"


@pytest.fixture(scope="module")
def real_adapter() -> CD2Adapter:
    if not _RUN_FLAG:
        pytest.skip("未开启集成测试：设置 CD2_RUN_INTEGRATION=1 与 CD2_CONFIG 后重试")

    config_path = os.environ.get("CD2_CONFIG", "config/config.yaml")
    config = load_config(config_path)
    manager = ClientManager(config.clouddrive2)
    adapter = CD2Adapter(
        manager,
        chunk_size=config.transfer.chunk_size,
        max_list_entries=config.transfer.max_list_entries,
        http_timeout=config.clouddrive2.timeout_seconds,
    )
    yield adapter
    manager.close()


def test_status_is_connected(real_adapter: CD2Adapter) -> None:
    payload = real_adapter.get_status()
    assert payload["connected"] is True
    assert payload["address"]


def test_list_root(real_adapter: CD2Adapter) -> None:
    entries, _truncated = real_adapter.list_entries("/", max_entries=50)
    assert isinstance(entries, list)


def test_space_info(real_adapter: CD2Adapter) -> None:
    space = real_adapter.get_space("/")
    assert space.total >= 0
    assert space.used >= 0


def test_task_list(real_adapter: CD2Adapter) -> None:
    payload = real_adapter.list_tasks("all", 10)
    assert "counts" in payload
