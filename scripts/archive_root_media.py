"""兼容入口：等价于 ``python -m cd2_assistant.cli archive ...``。

实现已迁移到 ``cd2_assistant.services.archive``（计划/执行/校验/重试）与
``cd2_assistant.cli``（参数与控制台呈现）。保留本脚本仅为兼容既有命令行习惯。
"""

from __future__ import annotations

import sys
from pathlib import Path

_SRC_DIR = Path(__file__).resolve().parents[1] / "src"
if _SRC_DIR.is_dir() and str(_SRC_DIR) not in sys.path:  # 免安装直接运行
    sys.path.insert(0, str(_SRC_DIR))

from cd2_assistant.cli import main as _cli_main  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    forwarded = list(argv) if argv is not None else sys.argv[1:]
    return _cli_main(["archive", *forwarded])


if __name__ == "__main__":
    raise SystemExit(main())
