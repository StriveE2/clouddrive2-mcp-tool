"""CloudDrive2 维护 CLI。

    python -m cd2_assistant.cli archive            # 归档计划（dry-run）
    python -m cd2_assistant.cli archive --apply --yes
    python -m cd2_assistant.cli archive --plan-file reports/archive_plan_xxx.csv --apply --yes
    python -m cd2_assistant.cli duplicate          # 重复文件比对清单
    python -m cd2_assistant.cli cleanup            # 清理计划（dry-run）
    python -m cd2_assistant.cli cleanup --apply --yes
    python -m cd2_assistant.cli cleanup --purge-trash --yes
    python -m cd2_assistant.cli verify             # 只读复核
    python -m cd2_assistant.cli service restart --yes  # 重启清缓存，并就绪后自动复检目录视图

分层：本模块只做“参数解析 + 控制台呈现”，业务逻辑在
``cd2_assistant.services.{archive,consistency,duplicates}``。
"""

from __future__ import annotations

import argparse
import sys
import unicodedata
from collections import Counter
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Iterator, Sequence

from .adapters.cd2_adapter import CD2Adapter
from .config import load_config
from .core import service_control
from .core.exceptions import CD2AssistantError
from .server import build_adapter
from .services import archive, consistency, duplicates
from .services.models import DuplicatePair, MediaMove, TaskStatus
from .services.plans import status_label
from .services.probes import DEFAULT_VERIFY_WORKERS
from .utils.logger import setup_logging, shutdown_logging
from .utils.path_utils import format_size

__all__ = ["build_parser", "main"]

#: 仓库根目录（src/cd2_assistant/cli.py → parents[2]）
REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_REPORTS_DIR = REPO_ROOT / "reports"
NAME_WIDTH = 44
PREVIEW_ROWS = 12


# ---------------------------------------------------------------- 入口


def main(argv: Sequence[str] | None = None) -> int:
    _ensure_stdout_encoding()
    args = build_parser().parse_args(argv)
    try:
        return int(args.handler(args))
    except CD2AssistantError as exc:
        print(f"[失败] {exc.message}", file=sys.stderr)
        if exc.detail:
            print(exc.detail, file=sys.stderr)
        return 1
    except KeyboardInterrupt:  # pragma: no cover - 交互中断
        print("\n已中断。", file=sys.stderr)
        return 130


@contextmanager
def _session(args: argparse.Namespace) -> Iterator[tuple[CD2Adapter, Path]]:
    """装配配置、日志、适配器，并保证退出时释放连接。"""
    config = load_config(args.config)
    setup_logging(config.logging)
    adapter, manager = build_adapter(config)
    reports_dir = Path(args.reports_dir) if args.reports_dir else DEFAULT_REPORTS_DIR
    try:
        yield adapter, reports_dir
    finally:
        manager.close()
        shutdown_logging()


# ---------------------------------------------------------------- archive


def _cmd_archive(args: argparse.Namespace) -> int:
    stamp = _stamp()
    with _session(args) as (adapter, reports_dir):
        plan = archive.read_plan(Path(args.plan_file)) if args.plan_file else None
        target = plan.root if plan is not None else args.root
        if plan is not None:
            print(f"按计划文件执行：{args.plan_file}（待执行 {len(plan.pending)}）")

        # 相册同步会在后台持续写入，边同步边搬文件会出现"刚移走的又被同步回来"。
        if args.require_idle > 0 and not archive.wait_until_quiet(
            adapter, target, seconds=args.require_idle, progress=_print_progress
        ):
            print(f"{target} 仍在同步中，已中止，未做任何修改。")
            return 1

        if plan is None:
            plan = archive.scan_plan(
                adapter,
                args.root,
                include_epoch=args.include_epoch,
                fallback_mtime=args.fallback_mtime,
                verify_sources=not args.no_verify,
                verify_workers=args.verify_workers,
                progress=_print_progress,
            )
            plan.limit(args.limit)
            _print_archive_summary(plan)
            _print_archive_table(plan.moves)
            plan_path = reports_dir / f"archive_plan_{stamp}.csv"
            written = archive.write_plan(plan_path, plan)
            print(f"计划清单：{plan_path}（{written} 行）")

        pending = plan.pending
        if not args.apply:
            print(f"未执行（dry-run）。确认无误后加 --apply，共 {len(pending)} 个。")
            return 0
        if not pending:
            print("没有需要移动的文件，结束。")
            return 0
        if not args.yes and not _confirm(f"确认移动 {len(pending)} 个文件？"):
            print("已取消，未做任何修改。")
            return 0

        done_path = reports_dir / f"archive_done_{stamp}.csv"
        with archive.write_done_log(done_path) as log:
            report = archive.execute_plan(
                adapter,
                plan,
                batch_size=args.batch_size,
                batch_delay=args.batch_delay,
                verify=not args.no_verify,
                verify_workers=args.verify_workers,
                max_retries=args.max_retries,
                retry_delay=args.retry_delay,
                log=log,
                progress=_print_progress,
            )

        print("-" * 78)
        print(f"移动结果：已核实 {report.verified} · 失败 {report.failed}")
        for item in report.failures[:20]:
            print(f"  失败：{item.name}（{item.note}）")
        if len(report.failures) > 20:
            print(f"  … 其余 {len(report.failures) - 20} 个失败项见执行记录")
        print(f"执行记录：{done_path}")
        remaining = archive.summarize(
            adapter,
            args.root,
            include_epoch=args.include_epoch,
            fallback_mtime=args.fallback_mtime,
        )
        print(
            f"复核：{plan.root} 仍有可归档 {remaining['planned']} 个"
            f" · 无日期 {remaining['no-date']} · 临时文件 {remaining['temp']}"
        )
        print("-" * 78)
        return 0 if report.failed == 0 else 1


# ---------------------------------------------------------------- duplicate


def _cmd_duplicate(args: argparse.Namespace) -> int:
    stamp = _stamp()
    with _session(args) as (adapter, reports_dir):
        plan = duplicates.scan_plan(
            adapter,
            args.root,
            months=_parse_months(args.month),
            include_epoch=args.include_epoch,
            verify=not args.no_verify,
            verify_workers=args.verify_workers,
            progress=_print_progress,
        )
        _print_duplicate_summary(plan)
        path = reports_dir / f"duplicate_plan_{stamp}.csv"
        written = duplicates.write_plan(path, plan)
        print(f"比对清单：{path}（{written} 行）")
        if plan.ghosts:
            print(f"另有索引残留 {len(plan.ghosts)} 条未计入清单（服务端已无该条目）")
        return 0


# ---------------------------------------------------------------- cleanup


def _cmd_cleanup(args: argparse.Namespace) -> int:
    stamp = _stamp()
    with _session(args) as (adapter, reports_dir):
        if args.purge_trash:
            if not args.yes and not _confirm(f"确认清理隔离区 {args.trash_dir}？"):
                print("已取消。")
                return 0
            log_path = reports_dir / f"cleanup_done_{stamp}.csv"
            with duplicates.write_done_log(log_path) as log:
                outcome = duplicates.purge_trash(
                    adapter,
                    args.trash_dir,
                    permanent=args.permanent,
                    verify=not args.no_verify,
                    workers=args.verify_workers,
                    log=log,
                    progress=_print_progress,
                )
            print(f"隔离区清理：删除 {outcome['deleted']}，失败 {outcome['failed']}")
            print(f"执行记录：{log_path}")
            return 0 if outcome["failed"] == 0 else 1

        if args.plan_file:
            pairs = duplicates.read_plan(Path(args.plan_file))
            pending = [item for item in pairs if item.actionable]
            print(f"按计划文件执行：{args.plan_file}（待清理 {len(pending)}）")
        else:
            plan = duplicates.scan_plan(
                adapter,
                args.root,
                months=_parse_months(args.month),
                include_epoch=args.include_epoch,
                verify=not args.no_verify,
                verify_workers=args.verify_workers,
                progress=_print_progress,
            )
            plan.limit(args.limit)
            _print_duplicate_summary(plan)
            path = reports_dir / f"cleanup_plan_{stamp}.csv"
            written = duplicates.write_plan(path, plan)
            print(f"清理清单：{path}（{written} 行）")
            pending = plan.pending

        if not args.apply:
            print(f"未执行（dry-run）。确认后加 --apply，共 {len(pending)} 个。")
            return 0
        if not pending:
            print("没有需要清理的文件，结束。")
            return 0
        if not args.yes and not _confirm(f"确认删除 {len(pending)} 个根目录副本？"):
            print("已取消，未做任何修改。")
            return 0

        done_path = reports_dir / f"cleanup_done_{stamp}.csv"
        with duplicates.write_done_log(done_path) as log:
            report = duplicates.execute_cleanup(
                adapter,
                pending,
                trash_root=args.trash_dir,
                permanent=args.permanent,
                batch_size=args.batch_size,
                max_retries=args.max_retries,
                retry_delay=args.retry_delay,
                verify=not args.no_verify,
                verify_workers=args.verify_workers,
                log=log,
                progress=_print_progress,
            )

        print("-" * 78)
        print(f"删除结果：已核实 {report.verified} · 失败 {report.failed}")
        for item in report.failures:
            print(f"  失败：{item.name}（{item.note}）")

        # 删除是异步提交，可能残留：立即兜底清一次隔离区
        with duplicates.write_done_log(done_path.with_name(done_path.stem + "_trash.csv")) as log:
            leftover = duplicates.purge_trash(
                adapter,
                args.trash_dir,
                permanent=args.permanent,
                verify=not args.no_verify,
                workers=args.verify_workers,
                log=log,
                progress=_print_progress,
            )
        if leftover["deleted"] or leftover["failed"]:
            print(f"隔离区兜底：清理残留 {leftover['deleted']}，失败 {leftover['failed']}")
        print(f"执行记录：{done_path}")
        print("-" * 78)
        return 0 if report.failed == 0 and leftover["failed"] == 0 else 1


# ---------------------------------------------------------------- verify


def _cmd_verify(args: argparse.Namespace) -> int:
    with _session(args) as (adapter, _reports_dir):
        summary = archive.summarize(
            adapter,
            args.root,
            include_epoch=args.include_epoch,
            fallback_mtime=args.fallback_mtime,
        )
        print("归档状态：")
        print(
            f"  条目 {summary['entries']}（目录 {summary['directories']}，文件 {summary['files']}）"
            f" · 可归档 {summary['planned']}"
            f" · 无日期 {summary['no-date']}"
            f" · 待确认时间戳 {summary['pending-epoch']}"
            f" · 临时文件 {summary['temp']}"
        )

        plan = duplicates.scan_plan(
            adapter,
            args.root,
            include_epoch=args.include_epoch,
            verify=not args.no_verify,
            verify_workers=args.verify_workers,
            progress=_print_progress,
        )
        print("重复状态：")
        print(
            f"  可清理副本 {len(plan.pairs)}"
            f"（共 {format_size(sum(int(item.size or 0) for item in plan.pairs))}）"
            f" · 大小不同 {len(plan.mismatched)}"
            f" · 索引残留 {len(plan.ghosts)}"
        )
        healthy = summary["planned"] == 0 and not plan.pairs and not plan.ghosts
        print("结论：" + ("状态干净，无需处理" if healthy else "仍有待处理项，见上方统计"))
        return 0


# ---------------------------------------------------------------- service


def _cmd_service(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    setup_logging(config.logging)
    adapter, manager = build_adapter(config)
    del adapter
    try:
        print("重启会中断 CloudDrive2 进行中的传输，并清空目录索引缓存（幽灵条目的唯一解法）。")
        if not args.yes and not _confirm("确认重启 CloudDrive2 服务？"):
            print("已取消。")
            return 0
        service_control.restart_service(manager)
        manager.close()

        checker, waiter = build_adapter(config)
        try:
            ready = service_control.wait_until_ready(waiter, timeout=args.timeout)
            if not ready:
                print("服务重启后仍未就绪，请到 CloudDrive2 客户端确认")
                return 1
            print("服务已恢复就绪，开始复检目录视图与真实状态…")
            report = consistency.check_view(
                checker,
                args.root,
                workers=args.verify_workers,
                progress=_print_progress,
            )
        finally:
            waiter.close()
        return _report_consistency(report)
    finally:
        manager.close()
        shutdown_logging()


def _report_consistency(report: consistency.ConsistencyReport) -> int:
    """打印目录视图复检结论，返回退出码（不一致即非 0）。"""
    print(
        f"目录视图：{report.root} 条目 {report.entries}"
        f"（目录 {report.directories}，文件 {report.files}）"
        f" · 索引残留 {len(report.ghosts)} · 未确认 {len(report.unverified)}"
    )
    for path in report.ghosts:
        print(f"  残留：{path}")
    for path in report.unverified:
        print(f"  未确认：{path}")
    if report.ok:
        print("结论：目录视图与真实状态一致，重启已清空索引缓存")
        return 0
    print("结论：目录视图与真实状态不一致，建议再次重启或到 CloudDrive2 客户端确认")
    return 1


# ---------------------------------------------------------------- 控制台呈现


def _print_archive_summary(plan: archive.ArchivePlan) -> None:
    stats = plan.stats
    entries = stats.get("entries") or stats["directories"] + stats["files"]
    print("-" * 78)
    print(f"扫描目录：{plan.root}")
    print(
        f"条目 {entries}（目录 {stats['directories']}，文件 {stats['files']}）"
        f" · 媒体 {stats['media']} · 非媒体 {stats['not-media']}"
    )
    print(
        f"计划移动 {stats['planned']} · 重名跳过 {stats['conflict']}"
        f" · 无日期 {stats['no-date']} · 待确认时间戳 {stats['pending-epoch']}"
        f" · 临时文件 {stats['temp']} · 索引残留 {stats['ghost']}"
    )
    print("-" * 78)


def _print_archive_table(moves: Sequence[MediaMove]) -> None:
    actionable = [item for item in moves if item.status in (TaskStatus.PLANNED, TaskStatus.CONFLICT)]
    if not actionable:
        print("没有可归档的媒体文件。")
        return
    grouped: dict[str, list[MediaMove]] = {}
    for item in actionable:
        grouped.setdefault(item.month, []).append(item)
    for month in sorted(grouped):
        items = grouped[month]
        size = sum(int(item.size or 0) for item in items)
        movable = sum(1 for item in items if item.status is TaskStatus.PLANNED)
        # 目标目录以计划里记录的 dest_dir 为准（--root 可能不是 /）
        dest_dir = items[0].dest_dir or f"/{month}"
        print(
            f"{month} → {dest_dir}（可移动 {movable}，重名 {len(items) - movable}，"
            f"共 {format_size(size)}）"
        )
        for item in sorted(items, key=lambda row: row.name)[:PREVIEW_ROWS]:
            print(f"  {_pad(item.name, NAME_WIDTH)}{_pad(format_size(item.size), 10)}{status_label(item.status)}")
        if len(items) > PREVIEW_ROWS:
            print(f"  … 其余 {len(items) - PREVIEW_ROWS} 个见 CSV")
    print()

    skipped = [item for item in moves if item.status in (TaskStatus.NO_DATE, TaskStatus.PENDING_EPOCH)]
    if skipped:
        print(f"无法确定月份、保持原位的文件 {len(skipped)} 个：")
        for item in sorted(skipped, key=lambda row: row.name)[:PREVIEW_ROWS]:
            print(f"  {_pad(item.name, NAME_WIDTH)}{status_label(item.status)}（{item.note}）")
        if len(skipped) > PREVIEW_ROWS:
            print(f"  … 其余 {len(skipped) - PREVIEW_ROWS} 个见 CSV")
        print()

    temps = [item for item in moves if item.status is TaskStatus.TEMP]
    if temps:
        size = sum(int(item.size or 0) for item in temps)
        print(f"CloudDrive2 临时文件 {len(temps)} 个（{format_size(size)}）跳过不动")


def _print_duplicate_summary(plan: duplicates.DuplicatePlan) -> None:
    total = sum(int(item.size or 0) for item in plan.pairs)
    print("-" * 78)
    print(
        f"同名同大小副本 {len(plan.pairs)} 个（{format_size(total)}）"
        f" · 大小不同 {len(plan.mismatched)}"
        f" · 索引残留 {len(plan.ghosts)}"
        f" · 无同名 {plan.stats['no-counterpart']}"
    )
    print("-" * 78)
    by_month: dict[str, list[DuplicatePair]] = {}
    for item in plan.pairs:
        by_month.setdefault(item.month, []).append(item)
    for month in sorted(by_month):
        items = by_month[month]
        print(f"{month}：{len(items)} 个，{format_size(sum(int(i.size or 0) for i in items))}")
    if plan.pairs:
        print()
        print(f"预览（前 {PREVIEW_ROWS} 个，保留的都是月份目录正本）：")
        for item in plan.pairs[:PREVIEW_ROWS]:
            print(f"  {_pad(item.name, NAME_WIDTH)}{item.month}  {_pad(format_size(item.size), 10)}{item.src}")
        if len(plan.pairs) > PREVIEW_ROWS:
            print(f"  … 其余 {len(plan.pairs) - PREVIEW_ROWS} 个见 CSV")
    if plan.mismatched:
        print()
        print(f"同名但大小不同 {len(plan.mismatched)} 个，需人工确认：")
        for item in plan.mismatched[:PREVIEW_ROWS]:
            print(
                f"  {_pad(item.name, NAME_WIDTH)}{item.month}  "
                f"根目录 {_pad(format_size(item.size), 10)}正本 {format_size(item.dest_size)}"
            )


def _print_progress(message: str) -> None:
    print(message)


def _pad(text: str, width: int) -> str:
    content = _truncate(text, width)
    return content + " " * max(0, width - _display_width(content))


def _display_width(text: str) -> int:
    return sum(2 if unicodedata.east_asian_width(char) in "WF" else 1 for char in text)


def _truncate(text: str, width: int) -> str:
    if _display_width(text) <= width:
        return text
    kept = ""
    for char in text:
        if _display_width(kept + char) > width - 1:
            return kept + "…"
        kept += char
    return kept


def _confirm(prompt: str) -> bool:
    try:
        answer = input(f"{prompt} 输入 yes 继续：").strip().lower()
    except (EOFError, KeyboardInterrupt):
        print()
        return False
    return answer in ("yes", "y")


def _stamp() -> str:
    return datetime.now().strftime("%Y%m%d_%H%M%S")


def _parse_months(raw: Sequence[str] | None) -> list[str]:
    if not raw:
        return []
    months: list[str] = []
    for item in raw:
        for part in str(item).replace("，", ",").split(","):
            text = part.strip()
            if text:
                months.append(text)
    return months


def _ensure_stdout_encoding() -> None:
    reconfigure = getattr(sys.stdout, "reconfigure", None)
    if callable(reconfigure):
        try:
            reconfigure(errors="replace")
        except (OSError, ValueError):  # pragma: no cover - 极端终端
            pass


# ---------------------------------------------------------------- 参数


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--config", "-c", default=None, help="配置文件路径（默认 config/config.yaml）")
    common.add_argument("--root", default="/", help="处理的云盘目录（默认 /）")
    common.add_argument(
        "--include-epoch",
        action="store_true",
        help="把文件名里的 13 位 epoch 毫秒时间戳也当作拍摄时间",
    )
    common.add_argument(
        "--no-verify",
        action="store_true",
        help="跳过逐条落地校验（更快，但可能漏判未生效的操作）",
    )
    common.add_argument(
        "--verify-workers",
        type=int,
        default=DEFAULT_VERIFY_WORKERS,
        help=f"校验/核实的并发度（默认 {DEFAULT_VERIFY_WORKERS}）",
    )
    common.add_argument("--reports-dir", default=None, help="报告输出目录（默认 reports/）")

    parser = argparse.ArgumentParser(
        prog="cd2-mcp-tool",
        description="CloudDrive2 维护工具：按月归档、重复比对、清理",
    )
    sub = parser.add_subparsers(
        dest="command", required=True, metavar="{archive,duplicate,cleanup,verify,service}"
    )

    p_archive = sub.add_parser("archive", parents=[common], help="按文件名月份归档照片/视频")
    p_archive.add_argument("--apply", action="store_true", help="真正执行移动")
    p_archive.add_argument("--yes", action="store_true", help="跳过交互确认")
    p_archive.add_argument("--plan-file", default=None, help="按已确认的计划 CSV 执行（推荐）")
    p_archive.add_argument("--limit", type=int, default=0, help="只处理前 N 个（0 表示不限）")
    p_archive.add_argument("--batch-size", type=int, default=40, help="每批移动数量（默认 40）")
    p_archive.add_argument("--batch-delay", type=float, default=0.0, help="批间隔秒数（默认 0）")
    p_archive.add_argument("--max-retries", type=int, default=2, help="校验失败后的重试次数")
    p_archive.add_argument("--retry-delay", type=float, default=3.0, help="重试间隔秒数")
    p_archive.add_argument(
        "--fallback-mtime",
        action="store_true",
        help="文件名解析不出日期时，用文件修改时间归月（默认关闭）",
    )
    p_archive.add_argument(
        "--require-idle",
        type=float,
        default=0.0,
        help="开始前等待目录连续 N 秒不再变化，避免边同步边搬文件（默认 0=不等待）",
    )
    p_archive.set_defaults(handler=_cmd_archive)

    p_dup = sub.add_parser("duplicate", parents=[common], help="生成重复文件比对清单（只读）")
    p_dup.add_argument("--month", action="append", default=None, help="只统计指定月份，可逗号分隔")
    p_dup.set_defaults(handler=_cmd_duplicate)

    p_cleanup = sub.add_parser("cleanup", parents=[common], help="清理根目录重复副本")
    p_cleanup.add_argument("--month", action="append", default=None, help="只清理指定月份，可逗号分隔")
    p_cleanup.add_argument("--limit", type=int, default=0, help="只处理前 N 个（0 表示不限）")
    p_cleanup.add_argument("--apply", action="store_true", help="真正执行删除")
    p_cleanup.add_argument("--yes", action="store_true", help="跳过交互确认")
    p_cleanup.add_argument("--plan-file", default=None, help="按已确认的清单 CSV 执行（推荐）")
    p_cleanup.add_argument("--permanent", action="store_true", help="永久删除（默认进回收站）")
    p_cleanup.add_argument("--trash-dir", default="/_dup_trash", help="隔离目录（默认 /_dup_trash）")
    p_cleanup.add_argument("--purge-trash", action="store_true", help="只清理隔离区残留")
    p_cleanup.add_argument("--batch-size", type=int, default=20, help="每批处理数量（默认 20）")
    p_cleanup.add_argument("--max-retries", type=int, default=2, help="失败重试次数")
    p_cleanup.add_argument("--retry-delay", type=float, default=2.0, help="重试间隔秒数")
    p_cleanup.set_defaults(handler=_cmd_cleanup)

    p_verify = sub.add_parser("verify", parents=[common], help="只读复核归档与重复状态")
    p_verify.add_argument(
        "--fallback-mtime",
        action="store_true",
        help="复核口径与 archive --fallback-mtime 保持一致",
    )
    p_verify.set_defaults(handler=_cmd_verify)

    p_service = sub.add_parser("service", parents=[common], help="服务级操作（重启以清空索引缓存）")
    p_service.add_argument("action", choices=["restart"], help="restart：重启服务并等待就绪")
    p_service.add_argument("--yes", action="store_true", help="跳过交互确认")
    p_service.add_argument("--timeout", type=float, default=60.0, help="等待服务就绪的超时秒数")
    p_service.set_defaults(handler=_cmd_service)

    return parser


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
