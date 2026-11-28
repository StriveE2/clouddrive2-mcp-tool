"""媒体命名解析测试：临时文件、扩展名白名单、各种日期写法。"""

from __future__ import annotations

import pytest

from cd2_assistant.utils.media_naming import (
    MEDIA_EXTENSIONS,
    is_media_file,
    is_temp_upload_file,
    media_extension,
    month_from_timestamp,
    parse_shot_month,
)


class TestTempUploadFile:
    @pytest.mark.parametrize(
        "name",
        [
            ".IMG20200102030406.jpg.z0123456789abcdef0123456789abcdef",
            ".TG-2021-03-04-112233445.mp4.z0123456789abcdef0123456789abcdef",
            "IMG20200102030405.jpg.z0123456789abcdef0123456789abcdef",
            "IMG20200102030405.JPG.Z0123456789ABCDEF0123456789ABCDEF",
            ".env",
            ".hidden.txt",
        ],
    )
    def test_detects_temp_files(self, name: str) -> None:
        assert is_temp_upload_file(name) is True

    @pytest.mark.parametrize(
        "name",
        [
            "IMG20200102030405.jpg",
            "IMG20200102030405(20210304050607).jpg",
            "2020-01",
            "",
            "   ",
            "report.zfiles",
        ],
    )
    def test_keeps_normal_names(self, name: str) -> None:
        assert is_temp_upload_file(name) is False


class TestMediaExtension:
    @pytest.mark.parametrize(
        ("name", "expected"),
        [
            ("a.JPG", "jpg"),
            ("IMG20200102040506.HEIC", "heic"),
            ("clip.mp4", "mp4"),
            ("无扩展名", None),
            ("trailing.", None),
            (".jpg", None),
            ("", None),
        ],
    )
    def test_media_extension(self, name: str, expected: str | None) -> None:
        assert media_extension(name) == expected

    @pytest.mark.parametrize(
        "name",
        [
            "IMG20200102030405.jpg",
            "IMG20200102040506.heic",
            "VID20191231235959.mp4",
            "1700000000000.png",
            "raw.cr3",
            "clip.MOV",
        ],
    )
    def test_media_whitelist_accepts(self, name: str) -> None:
        assert is_media_file(name) is True

    @pytest.mark.parametrize(
        "name",
        [
            "backup.zip",
            "说明.txt",
            "setup.exe",
            "IMG20200102030405.jpg.z0123456789abcdef0123456789abcdef",
            "无扩展名",
        ],
    )
    def test_media_whitelist_rejects(self, name: str) -> None:
        assert is_media_file(name) is False

    def test_custom_extension_set(self) -> None:
        assert is_media_file("a.jpg", extensions=frozenset({"jpg"})) is True
        assert is_media_file("a.mp4", extensions=frozenset({"jpg"})) is False
        assert "mp4" in MEDIA_EXTENSIONS


class TestParseShotMonth:
    @pytest.mark.parametrize(
        ("name", "expected_month", "expected_basis"),
        [
            ("IMG20200102030405.jpg", "2020-01", "digit14"),
            ("VID20191231235959.mp4", "2019-12", "digit14"),
            ("TG-2021-03-04-112233445.mp4", "2021-03", "dash"),
            ("IMG_2020_01_02_030405.jpg", "2020-01", "underscore"),
            # 日期部分是紧凑 8 位（手机厂商常见写法），依据记为 digit8
            ("IMG20200102_030405.jpg", "2020-01", "digit8"),
            ("VID20200103_040506.HEIC", "2020-01", "digit8"),
            ("20200102.jpg", "2020-01", "digit8"),
        ],
    )
    def test_calendar_patterns(self, name: str, expected_month: str, expected_basis: str) -> None:
        assert parse_shot_month(name) == (expected_month, expected_basis)

    def test_paren_copy_uses_main_name(self) -> None:
        # 括号内是复制时间（2021-03-04），主名才是拍摄时间
        assert parse_shot_month("IMG20200102030405(20210304050607).jpg") == (
            "2020-01",
            "paren-main",
        )

    def test_paren_without_main_date_falls_back(self) -> None:
        assert parse_shot_month("Screenshot(1).jpg") == (None, "no-date")

    def test_epoch_requires_flag(self) -> None:
        assert parse_shot_month("1700000000000.png") == (None, "epoch")
        # 1700000000000 ms = 2023-11-14T22:13:20Z
        assert parse_shot_month("1700000000000.png", include_epoch=True) == ("2023-11", "epoch")

    @pytest.mark.parametrize(
        "name",
        [
            "photo.jpg",
            "IMG.jpg",
            "",
            "   ",
            "IMG20251340999999.jpg",  # 13 月 / 40 日
            "IMG20250230120000.jpg",  # 2 月 30 日
            "IMG19890101120000.jpg",  # 年份早于下界
            "00000000000000.jpg",
        ],
    )
    def test_unparsable_names(self, name: str) -> None:
        assert parse_shot_month(name) == (None, "no-date")


class TestMonthFromTimestamp:
    """修改时间兜底：只有显式开启才会用到，所以边界要卡死。"""

    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            ("2024-05-31 09:14:20", "2024-05"),
            ("2024-05-31T09:14:20", "2024-05"),
            ("2024-05-31", "2024-05"),
            ("  2024-12-01 00:00:00  ", "2024-12"),
            ("1990-01-01 00:00:00", "1990-01"),
        ],
    )
    def test_valid_timestamps(self, value: str, expected: str) -> None:
        assert month_from_timestamp(value) == expected

    @pytest.mark.parametrize(
        "value",
        [
            "",
            "   ",
            "-",
            "unknown",
            "2024/05/31 09:14:20",
            "20240531",
            "2024-13-01 00:00:00",  # 13 月
            "2024-05-32 00:00:00",  # 5 月 32 日
            "2024-02-30 00:00:00",  # 2 月 30 日
            "1989-12-31 00:00:00",  # 早于年份下界
            "2099-01-01 00:00:00",  # 晚于年份上界
        ],
    )
    def test_invalid_returns_none(self, value: str) -> None:
        assert month_from_timestamp(value) is None
