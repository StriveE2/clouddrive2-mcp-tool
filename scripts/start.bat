@echo off
REM ============================================================
REM  CloudDrive2 MCP Tool 启动脚本
REM
REM  重要：stdio 模式下 stdout 专供 MCP 协议使用。
REM        本脚本不会向 stdout 输出任何内容，错误信息一律写入 stderr。
REM ============================================================
setlocal
chcp 65001 >nul 2>nul
cd /d "%~dp0.."

set "HERE=%~dp0.."
set "PY=%HERE%\.venv\Scripts\python.exe"

if not exist "%PY%" (
    echo [cd2-mcp-tool] 未找到虚拟环境 "%PY%"，请先运行 scripts\install.bat 1>&2
    exit /b 1
)

if not exist "%HERE%\config\config.yaml" (
    echo [cd2-mcp-tool] 未找到配置文件 config\config.yaml，请复制 config\config.example.yaml 后填写 1>&2
    exit /b 1
)

"%PY%" -m cd2_assistant.main --config "%HERE%\config\config.yaml"
exit /b %errorlevel%
