@echo off
setlocal enabledelayedexpansion
chcp 65001 >nul
cd /d "%~dp0.."

echo ============================================================
echo  CloudDrive2 MCP Tool - 安装脚本
echo ============================================================
echo.

where python >nul 2>nul
if errorlevel 1 (
    echo [错误] 未找到 python，请先安装 Python 3.11+ 并加入 PATH。
    echo        下载地址：https://www.python.org/downloads/windows/
    exit /b 1
)

python -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>nul
if errorlevel 1 (
    echo [错误] Python 版本过低，本项目要求 Python 3.11 及以上。
    python --version
    exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
    echo [1/5] 创建虚拟环境 .venv ...
    python -m venv .venv
    if errorlevel 1 (
        echo [错误] 创建虚拟环境失败。
        exit /b 1
    )
) else (
    echo [1/5] 已存在虚拟环境 .venv，跳过创建。
)

set "PY=.venv\Scripts\python.exe"

echo [2/5] 升级 pip ...
"%PY%" -m pip install --upgrade pip --quiet

echo [3/5] 安装核心依赖（clouddrive2-client / pydantic / PyYAML / requests / pytest）...
"%PY%" -m pip install -r requirements.txt --quiet
if errorlevel 1 (
    echo [错误] 核心依赖安装失败，请检查网络或代理设置。
    exit /b 1
)

echo [4/5] 安装 FastMCP ...
set "FASTMCP_OK="
if exist "fastmcp-main\fastmcp_slim\pyproject.toml" (
    echo       检测到工作区本地源码 fastmcp-main，优先使用本地版本。
    "%PY%" -m pip install ".\fastmcp-main\fastmcp_slim[server]" --quiet
    if errorlevel 1 (
        echo       [警告] 本地 FastMCP 源码安装失败，回退到 PyPI 版本。
    ) else (
        set "FASTMCP_OK=1"
    )
)
if not defined FASTMCP_OK (
    "%PY%" -m pip install "fastmcp>=4.2,<5" --quiet
    if errorlevel 1 (
        echo [错误] FastMCP 安装失败。
        exit /b 1
    )
)

echo [5/5] 安装本项目（可编辑模式）...
"%PY%" -m pip install -e . --no-deps --quiet
if errorlevel 1 (
    echo [错误] 本项目安装失败。
    exit /b 1
)

if not exist "config\config.yaml" (
    copy "config\config.example.yaml" "config\config.yaml" >nul
    echo.
    echo [提示] 已创建 config\config.yaml，请填写 clouddrive2.host / username / password。
    echo        密码建议改用环境变量：setx CD2_PASSWORD "你的密码"
) else (
    echo.
    echo [提示] config\config.yaml 已存在，未覆盖。
)

echo.
echo ============================================================
echo  安装完成。下一步：
echo    1. 编辑 config\config.yaml（或设置 CD2_PASSWORD 环境变量）
echo    2. 运行 scripts\start.bat 手动测试
echo    3. 把 docs\USAGE.md 中的 MCP 配置复制到 AI 客户端
echo ============================================================
endlocal
