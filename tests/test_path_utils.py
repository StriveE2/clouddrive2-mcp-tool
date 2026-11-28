"""路径安全测试：规范化、防穿越、根目录保护、本地白名单。"""

from __future__ import annotations

from pathlib import Path

import pytest

from cd2_assistant.core.exceptions import LocalFileError, PathSafetyError
from cd2_assistant.utils.path_utils import (
    ROOT_PATH,
    basename_cd2_path,
    ensure_deletable,
    format_size,
    format_timestamp,
    is_root_path,
    join_cd2_path,
    normalize_cd2_path,
    parent_cd2_path,
    path_depth,
    resolve_local_path,
    validate_entry_name,
)


class TestNormalizeCd2Path:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("/", "/"),
            ("115/电影", "/115/电影"),
            ("/115/电影/", "/115/电影"),
            ("//115//电影//", "/115/电影"),
            ("\\115\\电影", "/115/电影"),
            ("/115/./电影", "/115/电影"),
        ],
    )
    def test_normalize(self, raw: str, expected: str) -> None:
        assert normalize_cd2_path(raw) == expected

    @pytest.mark.parametrize("raw", ["/115/../etc", "/..", "../115"])
    def test_rejects_traversal(self, raw: str) -> None:
        with pytest.raises(PathSafetyError):
            normalize_cd2_path(raw)

    def test_rejects_empty_and_nul(self) -> None:
        with pytest.raises(PathSafetyError):
            normalize_cd2_path("")
        with pytest.raises(PathSafetyError):
            normalize_cd2_path("   ")
        with pytest.raises(PathSafetyError):
            normalize_cd2_path(None)
        with pytest.raises(PathSafetyError):
            normalize_cd2_path("/115/\x00x")


class TestPathHelpers:
    def test_depth(self) -> None:
        assert path_depth("/") == 0
        assert path_depth("/115") == 1
        assert path_depth("/115/电影") == 2

    def test_join_and_parent(self) -> None:
        assert join_cd2_path("/", "115") == "/115"
        assert join_cd2_path("/115", "电影") == "/115/电影"
        assert join_cd2_path("/115/", "/电影/") == "/115/电影"
        assert join_cd2_path("/", "") == "/"
        assert parent_cd2_path("/115/电影") == "/115"
        assert parent_cd2_path("/115") == "/"
        assert parent_cd2_path("/") == "/"
        assert basename_cd2_path("/115/电影") == "电影"
        assert basename_cd2_path("/") == "/"

    def test_is_root(self) -> None:
        assert is_root_path("/") is True
        assert is_root_path("/115") is False
        assert is_root_path("/../x") is False


class TestDeleteGuard:
    def test_blocks_root(self) -> None:
        with pytest.raises(PathSafetyError) as excinfo:
            ensure_deletable("/")
        assert "根目录" in excinfo.value.message

    @pytest.mark.parametrize("path", ["/115", "/115/", "115"])
    def test_blocks_mount_root(self, path: str) -> None:
        with pytest.raises(PathSafetyError) as excinfo:
            ensure_deletable(path)
        assert "挂载根" in excinfo.value.message

    def test_allows_nested(self) -> None:
        assert ensure_deletable("/115/电影") == "/115/电影"
        assert ensure_deletable("115/电影/") == "/115/电影"


class TestEntryName:
    @pytest.mark.parametrize("name", ["工作资料", "movie.mkv", "a b"])
    def test_accepts(self, name: str) -> None:
        assert validate_entry_name(name) == name

    @pytest.mark.parametrize("name", ["", "  ", ".", "..", "a/b", "a\\b", "a:b", "a*b"])
    def test_rejects(self, name: str) -> None:
        with pytest.raises(PathSafetyError):
            validate_entry_name(name)

    def test_rejects_trailing_dot(self) -> None:
        with pytest.raises(PathSafetyError):
            validate_entry_name("abc.")

    def test_trims_surrounding_spaces(self) -> None:
        assert validate_entry_name("  工作资料  ") == "工作资料"


class TestLocalPath:
    def test_relative_path_resolved_in_root(self, tmp_path: Path) -> None:
        resolved = resolve_local_path("sub/file.txt", tmp_path)
        assert resolved == (tmp_path / "sub/file.txt").resolve()

    def test_absolute_inside_root(self, tmp_path: Path) -> None:
        target = tmp_path / "file.txt"
        assert resolve_local_path(str(target), tmp_path) == target.resolve()

    @pytest.mark.parametrize("raw", ["../outside.txt", "C:/Windows/system32/x.txt"])
    def test_blocks_outside_root(self, tmp_path: Path, raw: str) -> None:
        with pytest.raises(PathSafetyError) as excinfo:
            resolve_local_path(raw, tmp_path)
        assert "授权" in excinfo.value.message

    def test_must_exist(self, tmp_path: Path) -> None:
        with pytest.raises(LocalFileError):
            resolve_local_path("missing.txt", tmp_path, must_exist=True)

    def test_must_be_file(self, tmp_path: Path) -> None:
        directory = tmp_path / "dir"
        directory.mkdir()
        with pytest.raises(LocalFileError):
            resolve_local_path("dir", tmp_path, must_be_file=True)


class TestFormatting:
    @pytest.mark.parametrize(
        ("size", "expected"),
        [
            (0, "0 B"),
            (512, "512 B"),
            (1024, "1.00 KB"),
            (1536, "1.50 KB"),
            (1024 * 1024, "1.00 MB"),
            (None, "-"),
        ],
    )
    def test_format_size(self, size: int | None, expected: str) -> None:
        assert format_size(size) == expected

    def test_format_timestamp_none(self) -> None:
        assert format_timestamp(None) == "-"

    def test_format_timestamp_datetime(self) -> None:
        from datetime import datetime, timezone

        moment = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
        assert format_timestamp(moment).startswith("2026-01-0")

    def test_format_timestamp_epoch_fallback(self) -> None:
        from datetime import datetime, timezone

        assert format_timestamp(datetime(1970, 1, 1, tzinfo=timezone.utc)) == "-"


def test_root_constant() -> None:
    assert ROOT_PATH == "/"
