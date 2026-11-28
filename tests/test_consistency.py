"""回归用例：重启服务后自动复检「目录视图」与「真实状态」是否一致。

背景：CloudDrive2 的删除/移动是异步提交的，目录列表可能继续返回服务端已经
没有的缓存残留（幽灵条目）。唯一解法是重启服务清空索引缓存，因此
``service restart`` 在就绪后自动跑一次一致性复检——本文件锁住这条行为：

1. 列表里有、按路径直查查得到 → 判一致；
2. 列表里有、按路径直查查不到 → 判索引残留，退出码非 0；
3. 探测本身出错 → 判「未确认」，不冒充干净；
4. 复检必须发生在重启且服务就绪之后，而不是之前。
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, Iterator

import grpc
import pytest

from cd2_assistant import cli
from cd2_assistant.adapters.cd2_adapter import CD2Adapter
from cd2_assistant.config import CloudDrive2Config
from cd2_assistant.core.client_manager import ClientManager
from cd2_assistant.services.consistency import check_view


class _UnavailableRpcError(grpc.RpcError):
    """模拟探测期间服务端不可用。"""

    def code(self) -> grpc.StatusCode:
        return grpc.StatusCode.UNAVAILABLE

    def details(self) -> str:
        return "probe unavailable"

    def __str__(self) -> str:
        return "<UNAVAILABLE: probe unavailable>"


def _ghost_message(path: str) -> SimpleNamespace:
    """构造一条"只在列表里存在"的条目（服务端按路径查不到）。"""
    return SimpleNamespace(
        name=path.rstrip("/").rpartition("/")[2],
        fullPathName=path,
        isDirectory=True,
        fileType=0,
        size=0,
    )


# ------------------------------------------------------------------ 服务层


def test_check_view_is_consistent_when_every_entry_resolves(adapter: CD2Adapter) -> None:
    report = check_view(adapter, "/", workers=1)

    assert report.entries == 1  # 假数据里根目录只有 /115
    assert report.directories == 1
    assert report.files == 0
    assert report.ghosts == []
    assert report.unverified == []
    assert report.ok is True


def test_check_view_flags_entry_that_path_lookup_cannot_find(
    adapter: CD2Adapter, fake_client: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = fake_client.get_sub_files

    def listing(path: str, force_refresh: bool = False) -> Iterator[SimpleNamespace]:
        yield from original(path, force_refresh)
        if path == "/":
            yield _ghost_message("/幽灵目录")

    monkeypatch.setattr(fake_client, "get_sub_files", listing)

    report = check_view(adapter, "/", workers=1)

    assert report.entries == 2
    assert report.ghosts == ["/幽灵目录"]
    assert report.unverified == []
    assert report.ok is False


def test_check_view_does_not_claim_clean_when_probe_fails(
    adapter: CD2Adapter, fake_client: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(_path: str) -> Any:
        raise _UnavailableRpcError()

    monkeypatch.setattr(fake_client, "find_file_by_path", broken)

    report = check_view(adapter, "/", workers=1)

    assert report.ghosts == []
    assert report.unverified == ["/115"]
    assert report.ok is False


# ------------------------------------------------------------------ CLI 回归


@pytest.fixture()
def restart_session(
    monkeypatch: pytest.MonkeyPatch, cd2_config: CloudDrive2Config, fake_client: Any
) -> None:
    """让 CLI 用内存替身跑 ``service restart``（真重启 RPC + 真就绪轮询）。"""

    def build(_config: Any) -> tuple[CD2Adapter, ClientManager]:
        manager = ClientManager(cd2_config, client_factory=lambda _address: fake_client)
        adapter = CD2Adapter(
            manager, chunk_size=64 * 1024, max_list_entries=10, http_timeout=2
        )
        return adapter, manager

    monkeypatch.setattr(cli, "load_config", lambda _path: SimpleNamespace(logging=None))
    monkeypatch.setattr(cli, "setup_logging", lambda _cfg: None)
    monkeypatch.setattr(cli, "shutdown_logging", lambda: None)
    monkeypatch.setattr(cli, "build_adapter", build)


def test_service_restart_rechecks_view_after_service_is_ready(
    restart_session: None, fake_client: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    exit_code = cli.main(["service", "restart", "--yes", "--timeout", "5"])
    out = capsys.readouterr().out

    assert exit_code == 0
    assert fake_client.restarted == 1
    assert "开始复检目录视图" in out
    assert "索引残留 0" in out
    assert "结论：目录视图与真实状态一致" in out

    # 复检发生在重启之后：先有 restart_service，再有逐条按路径直查
    calls: list[str] = fake_client.calls
    first_probe = next(i for i, call in enumerate(calls) if call.startswith("find_file_by_path:/115"))
    assert calls.index("restart_service") < first_probe


def test_service_restart_exits_nonzero_when_ghost_survives(
    restart_session: None,
    fake_client: Any,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    original = fake_client.get_sub_files

    def listing(path: str, force_refresh: bool = False) -> Iterator[SimpleNamespace]:
        yield from original(path, force_refresh)
        if path == "/":
            yield _ghost_message("/幽灵目录")

    monkeypatch.setattr(fake_client, "get_sub_files", listing)

    exit_code = cli.main(["service", "restart", "--yes", "--timeout", "5"])
    out = capsys.readouterr().out

    assert exit_code == 1
    assert "残留：/幽灵目录" in out
    assert "结论：目录视图与真实状态不一致" in out
