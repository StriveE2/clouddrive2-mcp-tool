"""归档服务测试：分类、冲突、幽灵剔除、执行校验、重试、计划回读。"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from cd2_assistant.adapters.cd2_adapter import FileEntry
from cd2_assistant.core.exceptions import CD2OperationError
from cd2_assistant.services import archive
from cd2_assistant.services.models import TaskStatus
from cd2_assistant.utils.path_utils import basename_cd2_path


def _node(path: str, *, is_dir: bool = False, size: int = 0) -> SimpleNamespace:
    return SimpleNamespace(path=path, is_dir=is_dir, size=size)


def _entry(
    name: str,
    *,
    is_dir: bool = False,
    size: int = 0,
    modified: str = "-",
    created: str = "-",
) -> FileEntry:
    return FileEntry(
        name=name,
        path=f"/{name}",
        entry_type="directory" if is_dir else "file",
        is_dir=is_dir,
        size=size,
        modified=modified,
        created=created,
    )


def _seed_root(fake_client: Any) -> None:
    fake_client.files.update(
        {
            "/IMG20200102030405.jpg": _node("/IMG20200102030405.jpg", size=100),
            "/VID20191231235959.mp4": _node("/VID20191231235959.mp4", size=200),
            "/1700000000000.png": _node("/1700000000000.png", size=300),
            "/notes.jpg": _node("/notes.jpg", size=50),
            "/.IMG20200102030406.jpg.z0123456789abcdef0123456789abcdef": _node(
                "/.IMG20200102030406.jpg.z0123456789abcdef0123456789abcdef", size=10
            ),
            "/archive.zip": _node("/archive.zip", size=20),
        }
    )


def test_classify_entries_covers_all_statuses() -> None:
    entries = [
        _entry("2020-01", is_dir=True),
        _entry("IMG20200102030405.jpg", size=100),
        _entry("1700000000000.png", size=300),
        _entry("notes.jpg", size=50),
        _entry(".IMG20200102030406.jpg.z0123456789abcdef0123456789abcdef", size=10),
        _entry("archive.zip", size=20),
    ]

    moves, stats = archive.classify_entries(entries, "/")
    status = {item.name: item.status for item in moves}

    assert status["IMG20200102030405.jpg"] is TaskStatus.PLANNED
    assert status["1700000000000.png"] is TaskStatus.PENDING_EPOCH
    assert status["notes.jpg"] is TaskStatus.NO_DATE
    assert status[".IMG20200102030406.jpg.z0123456789abcdef0123456789abcdef"] is TaskStatus.TEMP
    assert "archive.zip" not in status  # 非媒体不进入计划
    assert stats["planned"] == 1
    assert stats["not-media"] == 1


def test_scan_plan_marks_conflicts(adapter: Any, fake_client: Any) -> None:
    _seed_root(fake_client)
    fake_client.files["/2020-01"] = _node("/2020-01", is_dir=True)
    fake_client.files["/2020-01/IMG20200102030405.jpg"] = _node(
        "/2020-01/IMG20200102030405.jpg", size=100
    )

    plan = archive.scan_plan(adapter, "/")
    conflict = next(item for item in plan.moves if item.name == "IMG20200102030405.jpg")

    assert conflict.status is TaskStatus.CONFLICT
    assert plan.stats["planned"] == 1  # 只剩 mp4
    assert plan.stats["conflict"] == 1


def test_scan_plan_drops_ghost_entries(adapter: Any, fake_client: Any) -> None:
    """目录列表里有、服务端按路径查不到的条目必须剔出计划。"""
    _seed_root(fake_client)
    original = fake_client.get_sub_files

    def with_ghost(path: str, force_refresh: bool = False):
        yield from original(path, force_refresh=force_refresh)
        if path == "/":
            yield SimpleNamespace(
                name="GHOST20250101120000.jpg",
                fullPathName="/GHOST20250101120000.jpg",
                size=1,
                fileType=1,
                isDirectory=False,
                isCloudRoot=False,
                isForbidden=False,
                canDeletePermanently=False,
                canSearch=False,
                createTime=None,
                writeTime=None,
            )

    fake_client.get_sub_files = with_ghost

    plan = archive.scan_plan(adapter, "/")

    assert plan.stats["ghost"] == 1
    assert all(item.name != "GHOST20250101120000.jpg" for item in plan.pending)


def test_execute_plan_verifies_targets(adapter: Any, fake_client: Any, tmp_path: Path) -> None:
    _seed_root(fake_client)
    plan = archive.scan_plan(adapter, "/")

    with archive.write_done_log(tmp_path / "done.csv") as log:
        report = archive.execute_plan(adapter, plan, batch_size=1, retry_delay=0, log=log)

    assert report.verified == 2
    assert report.failed == 0
    assert "/2020-01/IMG20200102030405.jpg" in fake_client.files
    assert "/2019-12/VID20191231235959.mp4" in fake_client.files
    assert "/IMG20200102030405.jpg" not in fake_client.files
    # 无法解析日期 / 临时文件保持原位
    assert "/1700000000000.png" in fake_client.files
    assert "/notes.jpg" in fake_client.files
    assert "/.IMG20200102030406.jpg.z0123456789abcdef0123456789abcdef" in fake_client.files

    content = (tmp_path / "done.csv").read_text(encoding="utf-8-sig")
    assert "verified" in content
    assert "/2020-01/IMG20200102030405.jpg" in content


def test_execute_plan_retries_silent_failure(
    adapter: Any, fake_client: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """move 返回成功但没落地时，校验失败 → 自动重试 → 最终成功。"""
    _seed_root(fake_client)
    plan = archive.scan_plan(adapter, "/")
    real_move = adapter.move
    calls = {"count": 0}

    def flaky_move(source_paths: list[str], dest_dir: str) -> list[str]:
        calls["count"] += 1
        if calls["count"] == 1:
            return [f"{dest_dir}/{basename_cd2_path(path)}" for path in source_paths]
        return real_move(source_paths, dest_dir)

    monkeypatch.setattr(adapter, "move", flaky_move)

    report = archive.execute_plan(adapter, plan, batch_size=10, max_retries=1, retry_delay=0)

    assert report.verified == 2
    assert report.failed == 0
    # 首个批次静默失败后被重试：恰好一项 attempts=1，且最终校验通过
    retried = [item for item in plan.moves if item.attempts == 1]
    assert len(retried) == 1
    assert retried[0].status is TaskStatus.VERIFIED


def test_plan_roundtrip_and_execute_from_file(
    adapter: Any, fake_client: Any, tmp_path: Path
) -> None:
    _seed_root(fake_client)
    plan = archive.scan_plan(adapter, "/")
    plan_path = tmp_path / "plan.csv"
    archive.write_plan(plan_path, plan)

    loaded = archive.read_plan(plan_path)
    assert {item.name for item in loaded.pending} == {
        "IMG20200102030405.jpg",
        "VID20191231235959.mp4",
    }

    report = archive.execute_plan(adapter, loaded, batch_size=2, retry_delay=0)
    assert report.verified == 2
    # 计划回读后 root 从目标目录反推
    assert loaded.root == "/"


def test_verify_items_supports_concurrency(adapter: Any, fake_client: Any) -> None:
    _seed_root(fake_client)
    plan = archive.scan_plan(adapter, "/")
    archive.execute_plan(adapter, plan, batch_size=2, verify=False, retry_delay=0)

    movable = [item for item in plan.moves if item.month]
    for item in movable:
        item.status = TaskStatus.MOVED
        item.note = ""

    archive.verify_items(adapter, movable, workers=4)

    assert all(item.status is TaskStatus.VERIFIED for item in movable)


def test_limit_marks_rest_as_skipped(adapter: Any, fake_client: Any) -> None:
    _seed_root(fake_client)
    plan = archive.scan_plan(adapter, "/")

    plan.limit(1)

    assert len(plan.pending) == 1
    assert any(item.status is TaskStatus.SKIPPED for item in plan.moves)


# ---------------------------------------------------------------- 修改时间兜底


def test_fallback_mtime_claims_files_without_name_date() -> None:
    """文件名没有日期时，按修改时间归月；dest_dir 指向来源目录内部的月份目录。"""
    entries = [
        _entry("51996874053436615991742625180576.jpg", size=1024, modified="2024-05-31 09:14:20")
    ]

    moves, stats = archive.classify_entries(entries, "/Camera", fallback_mtime=True)
    move = moves[0]

    assert move.status is TaskStatus.PLANNED
    assert move.month == "2024-05"
    assert move.basis == "mtime"
    assert move.dest_dir == "/Camera/2024-05"
    assert move.note == "文件名无日期，按修改时间归月"
    assert stats["planned"] == 1
    assert stats["no-date"] == 0


def test_fallback_mtime_is_off_by_default() -> None:
    entries = [
        _entry("51996874053436615991742625180576.jpg", size=1024, modified="2024-05-31 09:14:20")
    ]

    moves, stats = archive.classify_entries(entries, "/Camera")
    move = moves[0]

    assert move.status is TaskStatus.NO_DATE
    assert move.month == ""
    assert stats["planned"] == 0
    assert stats["no-date"] == 1


def test_fallback_mtime_keeps_unparsable_modified_as_no_date() -> None:
    entries = [_entry("51996874053436615991742625180576.jpg", modified="-")]

    moves, _stats = archive.classify_entries(entries, "/Camera", fallback_mtime=True)

    assert moves[0].status is TaskStatus.NO_DATE


def test_fallback_mtime_never_overrides_pending_epoch() -> None:
    """有 13 位 timestamp 但没开 --include-epoch 时，保持"待确认"，不按 mtime 猜。"""
    entries = [_entry("1700000000000.png", modified="2024-05-31 09:14:20")]

    moves, _stats = archive.classify_entries(entries, "/Camera", fallback_mtime=True)
    assert moves[0].status is TaskStatus.PENDING_EPOCH

    moves, _stats = archive.classify_entries(
        entries, "/Camera", include_epoch=True, fallback_mtime=True
    )
    assert moves[0].status is TaskStatus.PLANNED
    assert moves[0].basis == "epoch"  # 文件名里的 epoch 优先，不被 mtime 覆盖
    assert moves[0].month == "2023-11"


def test_scan_plan_passes_fallback_mtime(adapter: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    entry = _entry(
        "51996874053436615991742625180576.jpg", size=1024, modified="2024-05-31 09:14:20"
    )

    def fake_list(path: str, force_refresh: bool = False) -> list[FileEntry]:
        return [entry] if path == "/Camera" else []

    monkeypatch.setattr(adapter, "list_all_entries", fake_list)

    plan = archive.scan_plan(adapter, "/Camera", fallback_mtime=True, verify_sources=False)
    assert plan.stats["planned"] == 1
    assert plan.pending[0].month == "2024-05"

    strict = archive.scan_plan(adapter, "/Camera", verify_sources=False)
    assert strict.stats["no-date"] == 1


def test_wait_until_quiet_returns_true_after_stable_window(adapter: Any) -> None:
    state = {"now": 0.0, "calls": 0}

    def fake_list(path: str, force_refresh: bool = False) -> list[FileEntry]:
        state["calls"] += 1
        # 前两次采样两个文件，之后同步又写进来一个
        if state["calls"] > 2:
            return [_entry("a.jpg"), _entry("b.jpg"), _entry("c.jpg")]
        return [_entry("a.jpg"), _entry("b.jpg")]

    adapter.list_all_entries = fake_list  # type: ignore[method-assign]

    ready = archive.wait_until_quiet(
        adapter,
        "/",
        seconds=10,
        interval=5,
        clock=lambda: state["now"],
        sleep=lambda step: state.__setitem__("now", state["now"] + step),
    )

    assert ready is True
    assert state["calls"] >= 5


def test_wait_until_quiet_times_out_when_directory_keeps_changing(adapter: Any) -> None:
    state = {"now": 0.0, "calls": 0}

    def fake_list(path: str, force_refresh: bool = False) -> list[FileEntry]:
        state["calls"] += 1
        return [_entry(f"f{state['calls']}.jpg")]

    adapter.list_all_entries = fake_list  # type: ignore[method-assign]

    ready = archive.wait_until_quiet(
        adapter,
        "/",
        seconds=10,
        interval=5,
        timeout=20,
        clock=lambda: state["now"],
        sleep=lambda step: state.__setitem__("now", state["now"] + step),
    )

    assert ready is False


def test_ensure_month_dirs_reports_failed_months(
    adapter: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CreateFolder 整段失败时，把失败的月份交回调用方而不是抛错。"""

    def boom(_parent: str, _name: str) -> Any:
        raise CD2OperationError("在 /Camera 下创建文件夹失败：CloudDrive2 返回错误。")

    monkeypatch.setattr(adapter, "create_folder", boom)
    monkeypatch.setattr(archive.time, "sleep", lambda _s: None)

    created, failed = archive.ensure_month_dirs(
        adapter, "/Camera", ["2024-01", "2024-02"], attempts=2
    )

    assert created == []
    assert set(failed) == {"2024-01", "2024-02"}


def test_ensure_month_dirs_skips_existing_dirs(adapter: Any, fake_client: Any) -> None:
    fake_client.files["/Camera"] = _node("/Camera", is_dir=True)
    fake_client.files["/Camera/2024-01"] = _node("/Camera/2024-01", is_dir=True)

    created, failed = archive.ensure_month_dirs(adapter, "/Camera", ["2024-01"])

    assert created == []
    assert failed == {}


def test_execute_plan_moves_other_months_when_one_dir_fails(
    adapter: Any, fake_client: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """2019-12 建不出来时，2020-01 的文件仍要照常移动，失败项单独记账。"""
    _seed_root(fake_client)
    plan = archive.scan_plan(adapter, "/")
    real_create = adapter.create_folder

    def flaky_create(parent: str, name: str) -> Any:
        if name == "2019-12":
            raise CD2OperationError("在 / 下创建文件夹 2019-12失败：CloudDrive2 返回错误。")
        return real_create(parent, name)

    monkeypatch.setattr(adapter, "create_folder", flaky_create)
    monkeypatch.setattr(archive.time, "sleep", lambda _s: None)

    report = archive.execute_plan(adapter, plan, batch_size=10, retry_delay=0)

    assert report.verified == 1
    assert report.failed == 1
    assert report.failures[0].month == "2019-12"
    assert "创建失败" in report.failures[0].note
    # 成功的一个已归位，失败的一个仍在原地
    assert "/2020-01/IMG20200102030405.jpg" in fake_client.files
    assert "/VID20191231235959.mp4" in fake_client.files
    assert "/2019-12/VID20191231235959.mp4" not in fake_client.files


def test_wait_until_quiet_disabled_when_seconds_is_zero(adapter: Any) -> None:
    def boom(path: str, force_refresh: bool = False) -> list[FileEntry]:
        raise AssertionError("关闭闸门时不应读取目录")

    adapter.list_all_entries = boom  # type: ignore[method-assign]

    assert archive.wait_until_quiet(adapter, "/", seconds=0) is True
