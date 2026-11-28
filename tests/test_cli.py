"""CLI 测试：子命令默认值（dry-run 安全）与兼容脚本转发。"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from cd2_assistant.cli import build_parser

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_archive_defaults_are_dry_run() -> None:
    args = build_parser().parse_args(["archive"])

    assert args.apply is False
    assert args.yes is False
    assert args.plan_file is None
    assert args.batch_size == 40
    assert args.max_retries == 2
    assert args.include_epoch is False
    assert args.root == "/"


def test_cleanup_defaults_are_dry_run() -> None:
    args = build_parser().parse_args(["cleanup"])

    assert args.apply is False
    assert args.permanent is False
    assert args.trash_dir == "/_dup_trash"
    assert args.purge_trash is False
    assert args.batch_size == 20


def test_duplicate_is_read_only_command() -> None:
    args = build_parser().parse_args(["duplicate", "--month", "2026-03,2026-04"])

    assert not hasattr(args, "apply")
    assert args.month == ["2026-03,2026-04"]


def test_plan_file_option_is_available() -> None:
    archive_args = build_parser().parse_args(["archive", "--plan-file", "reports/a.csv", "--apply", "--yes"])
    cleanup_args = build_parser().parse_args(["cleanup", "--plan-file", "reports/b.csv", "--apply", "--yes"])

    assert archive_args.plan_file == "reports/a.csv"
    assert cleanup_args.plan_file == "reports/b.csv"


def test_subcommand_is_required() -> None:
    with pytest.raises(SystemExit):
        build_parser().parse_args([])


def test_verify_workers_default() -> None:
    assert build_parser().parse_args(["verify"]).verify_workers == 8
    assert build_parser().parse_args(["archive", "--verify-workers", "16"]).verify_workers == 16


def test_service_restart_parser() -> None:
    args = build_parser().parse_args(["service", "restart", "--yes", "--timeout", "30"])

    assert args.action == "restart"
    assert args.yes is True
    assert args.timeout == 30


def _load_script(name: str) -> ModuleType:
    path = REPO_ROOT / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(
    ("script", "command"),
    [
        ("archive_root_media", "archive"),
        ("compare_duplicate_media", "duplicate"),
        ("cleanup_duplicates", "cleanup"),
    ],
)
def test_legacy_script_forwards_to_cli(script: str, command: str) -> None:
    module = _load_script(script)
    captured: dict[str, Any] = {}

    def fake_cli(argv: list[str]) -> int:
        captured["argv"] = argv
        return 0

    module._cli_main = fake_cli  # type: ignore[attr-defined]

    assert module.main(["--limit", "5"]) == 0
    assert captured["argv"] == [command, "--limit", "5"]
