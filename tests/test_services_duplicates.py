"""重复副本服务测试：比对分类、清理校验、删除重试、隔离区兜底、计划回读。"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from cd2_assistant.services import duplicates
from cd2_assistant.services.models import TaskStatus


def _node(path: str, *, is_dir: bool = False, size: int = 0) -> SimpleNamespace:
    return SimpleNamespace(path=path, is_dir=is_dir, size=size)


def _seed(fake_client: Any) -> None:
    fake_client.files.update(
        {
            "/IMG20200102030405.jpg": _node("/IMG20200102030405.jpg", size=100),
            "/VID20191231235959.mp4": _node("/VID20191231235959.mp4", size=300),
            "/2020-01": _node("/2020-01", is_dir=True),
            "/2020-01/IMG20200102030405.jpg": _node("/2020-01/IMG20200102030405.jpg", size=100),
            "/2019-12": _node("/2019-12", is_dir=True),
            "/2019-12/VID20191231235959.mp4": _node("/2019-12/VID20191231235959.mp4", size=300),
        }
    )


def test_scan_classifies_duplicate_and_mismatch(adapter: Any, fake_client: Any) -> None:
    _seed(fake_client)
    fake_client.files["/2019-12/VID20191231235959.mp4"] = _node(
        "/2019-12/VID20191231235959.mp4", size=199
    )

    plan = duplicates.scan_plan(adapter, "/")

    assert [item.name for item in plan.pairs] == ["IMG20200102030405.jpg"]
    assert [item.name for item in plan.mismatched] == ["VID20191231235959.mp4"]
    assert plan.mismatched[0].size == 300
    assert plan.mismatched[0].dest_size == 199
    assert plan.stats["duplicate"] == 1
    assert plan.stats["mismatch"] == 1


def test_scan_filters_by_month(adapter: Any, fake_client: Any) -> None:
    _seed(fake_client)

    plan = duplicates.scan_plan(adapter, "/", months=["2019-12"])

    assert [item.name for item in plan.pairs] == ["VID20191231235959.mp4"]


def test_cleanup_keeps_canonical_copy(adapter: Any, fake_client: Any, tmp_path: Path) -> None:
    _seed(fake_client)
    plan = duplicates.scan_plan(adapter, "/")

    with duplicates.write_done_log(tmp_path / "done.csv") as log:
        report = duplicates.execute_cleanup(
            adapter, plan.pending, trash_root="/_dup_trash", batch_size=1, retry_delay=0, log=log
        )

    assert report.verified == 2
    assert report.failed == 0
    assert "/IMG20200102030405.jpg" not in fake_client.files
    assert "/2020-01/IMG20200102030405.jpg" in fake_client.files
    assert fake_client.files["/2019-12/VID20191231235959.mp4"].size == 300
    leftover = [
        key
        for key, node in fake_client.files.items()
        if key.startswith("/_dup_trash/") and not node.is_dir
    ]
    assert leftover == []

    content = (tmp_path / "done.csv").read_text(encoding="utf-8-sig")
    assert "verified" in content


def test_cleanup_retries_silent_delete_failure(
    adapter: Any, fake_client: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """批量删除返回成功但文件还在时，校验失败 → 自动重试 → 最终删除。"""
    _seed(fake_client)
    plan = duplicates.scan_plan(adapter, "/")
    real_delete_many = adapter.delete_many
    calls = {"count": 0}

    def flaky_delete_many(paths: list[str], permanent: bool = False) -> list[str]:
        if calls["count"] == 0:
            calls["count"] += 1
            return list(paths)  # 静默失败：报告成功但什么都没删
        return real_delete_many(paths, permanent=permanent)

    monkeypatch.setattr(adapter, "delete_many", flaky_delete_many)

    report = duplicates.execute_cleanup(
        adapter, plan.pending, batch_size=10, max_retries=1, retry_delay=0
    )

    assert report.verified == 2
    assert report.failed == 0
    assert all(not item.trash_path or item.trash_path not in fake_client.files for item in plan.pairs)


def test_purge_trash_only_touches_quarantine(adapter: Any, fake_client: Any) -> None:
    _seed(fake_client)
    fake_client.files.update(
        {
            "/_dup_trash": _node("/_dup_trash", is_dir=True),
            "/_dup_trash/2020-01": _node("/_dup_trash/2020-01", is_dir=True),
            "/_dup_trash/2020-01/left.jpg": _node("/_dup_trash/2020-01/left.jpg", size=10),
        }
    )

    outcome = duplicates.purge_trash(adapter, "/_dup_trash")

    assert outcome["deleted"] == 1
    assert "/_dup_trash/2020-01/left.jpg" not in fake_client.files
    assert "/2020-01/IMG20200102030405.jpg" in fake_client.files


def test_plan_roundtrip_only_planned_is_actionable(
    adapter: Any, fake_client: Any, tmp_path: Path
) -> None:
    _seed(fake_client)
    fake_client.files["/2019-12/VID20191231235959.mp4"] = _node(
        "/2019-12/VID20191231235959.mp4", size=199
    )
    plan = duplicates.scan_plan(adapter, "/")
    path = tmp_path / "dup.csv"
    duplicates.write_plan(path, plan)

    loaded = duplicates.read_plan(path)
    actionable = [item for item in loaded if item.actionable]

    assert [item.name for item in actionable] == ["IMG20200102030405.jpg"]
    assert any(item.status is TaskStatus.MISMATCH for item in loaded)
