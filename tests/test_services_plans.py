"""计划文件读写测试：状态还原、BOM、追加日志。"""

from __future__ import annotations

from pathlib import Path

from cd2_assistant.services.models import TaskStatus
from cd2_assistant.services.plans import (
    CsvAppender,
    read_table,
    status_from_csv,
    status_label,
    write_table,
)


def test_status_roundtrip() -> None:
    for member in TaskStatus:
        assert status_from_csv(member.value) is member
        assert status_from_csv(None, status_label(member)) is member


def test_status_unknown_defaults_to_planned() -> None:
    assert status_from_csv("不存在的状态", "也不存在") is TaskStatus.PLANNED


def test_write_and_read_table(tmp_path: Path) -> None:
    path = tmp_path / "t.csv"
    count = write_table(path, ("列A", "列B"), [["1", "2"], ["3", "4"]])

    assert count == 2
    rows = list(read_table(path))
    assert rows[1] == {"列A": "3", "列B": "4"}
    # utf-8-sig：文件带 BOM，但用 utf-8-sig 读取时应被剥掉
    assert path.read_text(encoding="utf-8-sig").startswith("列A")


def test_csv_appender_flushes_each_row(tmp_path: Path) -> None:
    path = tmp_path / "log.csv"
    with CsvAppender(path, ("状态", "值")) as log:
        log.append(["a", 1])
        assert "a" in path.read_text(encoding="utf-8-sig")
        log.append(["b", 2])

    rows = list(read_table(path))
    assert [row["状态"] for row in rows] == ["a", "b"]
