# Windows 安装指南（INSTALL）

适用于 Windows 10 / 11，无需 Docker、无需数据库、无需公网 IP。

## 1. 前置条件

| 项 | 要求 |
|---|---|
| 操作系统 | Windows 10 / 11（x64） |
| Python | **3.11 及以上**（实测 3.14.4） |
| CloudDrive2 | 本机已安装并运行，且已开启 gRPC 接口（默认 `127.0.0.1:19798`） |
| 网络 | 仅需访问本机 CD2 与云盘（安装依赖时需要访问 PyPI） |

确认 CloudDrive2 的接口地址：打开 CloudDrive2 客户端 → 设置 → 检查 API / 服务端口，
默认监听 `127.0.0.1:19798`。若修改过端口，请同步修改 `config/config.yaml` 的 `clouddrive2.host`。

## 2. 一键安装（推荐）

在资源管理器中双击 `scripts\install.bat`，或在 PowerShell 中执行：

```powershell
cd "D:\path\to\clouddrive2-mcp-tool"
.\scripts\install.bat
```

脚本会依次完成：

1. 检查 Python 版本（>= 3.11）；
2. 创建 `.venv` 虚拟环境；
3. 安装核心依赖（`requirements.txt`）；
4. 安装 FastMCP：**优先使用工作区本地源码 `fastmcp-main`**，失败则回退 PyPI；
5. 以可编辑模式安装本项目；
6. 若不存在 `config\config.yaml`，从示例复制一份。

## 3. 手动安装

```powershell
cd "D:\path\to\clouddrive2-mcp-tool"

python -m venv .venv
.\.venv\Scripts\activate

pip install --upgrade pip
pip install -r requirements.txt

# 二选一安装 FastMCP：
# A. 使用工作区本地源码（本项目开发时采用）
pip install ".\fastmcp-main\fastmcp_slim[server]"
# B. 使用 PyPI 发行版
pip install "fastmcp>=4.2,<5"

pip install -e . --no-deps
copy config\config.example.yaml config\config.yaml
```

### 为什么 FastMCP 单独装

- 工作区里的 `fastmcp-main` 目录**没有 `.git`**，`hatch-vcs` 动态版本会回落到 `0.0.0`；
- 本地源码安装后，包名是 `fastmcp-slim 0.0.0`（`from fastmcp import FastMCP` 正常可用），
  但无法满足 `fastmcp>=4.2` 的元数据约束；
- 因此 `pip install -e .` 必须加 `--no-deps`，避免 pip 又装一份 PyPI 版本。

两种方式功能等价，二选一即可。若你想跟上游保持同步，用 PyPI 版本更省心。

## 4. 验证安装

```powershell
# 1) SDK 与 FastMCP 能否导入
.\.venv\Scripts\python.exe -c "import clouddrive2_client, fastmcp; print(clouddrive2_client.__version__)"

# 2) 单元测试（不应访问真实网盘）
.\.venv\Scripts\python.exe -m pytest -q

# 3) 列出已注册的 MCP 工具（应为 14 个）
.\.venv\Scripts\python.exe -c "import asyncio; from cd2_assistant.config import AppConfig; from cd2_assistant.server import build_adapter, create_server; c=AppConfig(); a,m=build_adapter(c); s=create_server(c,a); print(len(asyncio.run(s.list_tools())))"
```

## 5. 配置

编辑 `config\config.yaml`（**不要提交到 Git**，`.gitignore` 已忽略）：

```yaml
clouddrive2:
  host: "127.0.0.1:19798"

transfer:
  download_dir: "D:/CD2-Downloads"
```

账号密码**不要写进 YAML**，用下面任一方式注入（优先级：进程环境变量 > `.env` > YAML）：

```powershell
# 方式 A：系统环境变量（需重开终端）
setx CD2_USERNAME "你的账号"
setx CD2_PASSWORD "你的密码"
```

```ini
# 方式 B：项目根目录或 config\ 下的 .env 文件（推荐，已被 .gitignore 忽略）
CD2_USERNAME=你的账号
CD2_PASSWORD=你的密码
```

```json
// 方式 C：MCP 客户端的 env 块
"env": { "CD2_USERNAME": "你的账号", "CD2_PASSWORD": "你的密码" }
```

> 认证用的是 **CloudDrive2 账号（cloudfs 账号）**，不是 WebDAV 账号，也不是网盘账号。
> 若想用 API 令牌（可限定权限、可吊销），设置 `CD2_API_TOKEN` 即可——这属于实验特性，
> 细节见 [CONFIGURATION.md](./CONFIGURATION.md#认证到底用什么账号重要)。

详见 [CONFIGURATION.md](./CONFIGURATION.md)。

## 6. 启动

```powershell
.\scripts\start.bat
```

正常情况下终端不会打印任何内容（stdout 专供 MCP 协议），日志写入 `logs\app.log`。
按 `Ctrl+C` 退出。

> 手动调试时若想看到日志，可把 `config.yaml` 的 `logging.level` 设为 `DEBUG`，
> 日志会同时输出到 **stderr**（终端可见）。

> **注意**：AI 客户端的 MCP 配置请**直接指向 `.venv\Scripts\python.exe`**（见 [USAGE.md](./USAGE.md)），
> `start.bat` 只用于手动验证与排障。批处理会原样透传 stdio，但多一层进程包装会让
> 客户端退出时的信号传递变复杂。

## 7. 接入 AI 客户端

见 [USAGE.md](./USAGE.md) 第 1 节，把 JSON 配置粘到客户端的 MCP 配置文件里即可。

## 8. protobuf 版本问题

`clouddrive2-client 0.3.0` 的 `clouddrive_pb2.py` 由 protoc **6.31.1** 生成，导入时会校验运行时版本。
本机实测 `protobuf 7.36.2` 可以通过；若其它环境报 `VersionError` / `ValidateProtobufRuntimeVersion` 失败：

```powershell
pip install "protobuf>=6.31.1,<7"
```

## 9. 卸载

```powershell
# 删除虚拟环境与运行产物即可，不会残留系统组件
Remove-Item -Recurse -Force .venv
Remove-Item -Recurse -Force logs
# 如需彻底清理配置（含密码）
Remove-Item config\config.yaml
```
