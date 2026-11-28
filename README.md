# CloudDrive2 MCP Tool

> 用自然语言管理你的 CloudDrive2 上挂载的网盘 —— 一个面向 Windows 本地用户的 MCP 服务。

在 CodeBuddy、Cursor 等支持 MCP 的 AI 客户端里，你可以直接说：

- 帮我看看网盘根目录有哪些文件
- 搜索文件名包含"电影"的文件
- 把 `/115/文档/报告.pdf` 移动到 `/115/工作资料`
- 把 `/115/电影/流浪地球.mkv` 下载到本地
- 把这个本地安装包上传到网盘
- 在 `/115` 下新建"工作资料"文件夹
- 网盘还有多少空间？现在有正在跑的上传任务吗？

底层只通过 [`clouddrive2-client`](https://github.com/DDSRem-Dev/clouddrive2-client) 与 CloudDrive2 通信，
MCP 协议由 [`FastMCP`](https://github.com/PrefectHQ/fastmcp) 提供，不自行实现协议、不直连 gRPC。

---

## 功能一览（14 个 MCP Tools）

| 分类 | Tool | 说明 |
|---|---|---|
| 浏览 | `cd2_list_files` | 列目录，目录优先排序，超量截断 |
| | `cd2_search_files` | 按文件名搜索，支持模糊匹配 |
| | `cd2_get_file_info` | 文件/目录详情 + 目录统计 |
| 组织 | `cd2_move_file` | 云盘内移动（目标同名则拒绝） |
| | `cd2_copy_file` | 云盘内复制（目标同名则拒绝） |
| | `cd2_create_folder` | 创建单层文件夹 |
| 删除 | `cd2_delete_file` | **两步确认**，默认只预览；根目录/挂载根强制拦截 |
| 传输 | `cd2_upload_file` | 1 MiB 分块上传，常量内存 |
| | `cd2_download_file` | 流式下载，`.part` 临时文件，失败自动清理 |
| | `cd2_get_download_url` | 只取 CD2 签发的下载链接 |
| 系统 | `cd2_get_status` | 连接 / 认证 / CD2 就绪状态 + 服务能力 |
| | `cd2_get_system_info` | CD2 系统信息（免认证） |
| | `cd2_get_space_info` | 总容量 / 已用 / 可用 / 使用率 |
| 任务 | `cd2_list_tasks` | 下载 / 上传 / 复制任务明细与进度（只读） |

## 环境要求

| 项 | 要求 |
|---|---|
| 系统 | Windows 10 / 11 |
| Python | 3.11+（实测 3.14.4） |
| CloudDrive2 | 本机已运行，gRPC 端口默认 `127.0.0.1:19798` |
| 其他 | 无需 Docker、数据库、公网 IP、独立 Web 服务 |

## 快速开始

### 1. 安装

```powershell
cd "D:\path\to\clouddrive2-mcp-tool"
.\scripts\install.bat
```

脚本会创建 `.venv`、安装依赖（FastMCP 优先用工作区本地源码，失败回退 PyPI）、
安装本项目，并生成 `config\config.yaml`。

### 2. 配置

编辑 `config\config.yaml`：

```yaml
clouddrive2:
  host: "127.0.0.1:19798"

transfer:
  download_dir: "D:/CD2-Downloads"  # 本地授权目录（下载落盘 + 上传源文件白名单）
```

**凭据不要写进 YAML**，统一放到项目根目录的 `.env`（见第 3 节）。YAML 里只保留 `host` 和 `download_dir` 即可。

> 认证用的是 **CloudDrive2 账号（cloudfs 账号）**，由 SDK 的 `authenticate()` 换 JWT Bearer。
> 它**不是 WebDAV 账号**，也不是 115/阿里云盘等网盘账号；CD2 关闭登录校验时留空即可跳过认证。
> 想用可限定权限、可吊销的 API 令牌，设 `CD2_API_TOKEN`（实验特性，见 [CONFIGURATION.md](./docs/CONFIGURATION.md)）。

### 3. 接入 AI 客户端

在 MCP 客户端（CodeBuddy / Cursor 等）里粘一段 JSON，改 3 个路径就行。账号、密码、令牌统一写在项目根目录的 `.env` 里，MCP 配置只引用它。

#### 3.1 完整配置（复制这段，改 3 处）

```json
{
  "mcpServers": {
    "clouddrive2": {
      "type": "stdio",
      "command": "D:\\path\\to\\clouddrive2-mcp-tool\\.venv\\Scripts\\python.exe",
      "args": ["-m", "cd2_assistant.main"],
      "env": {
        "CD2_CONFIG": "D:\\path\\to\\clouddrive2-mcp-tool\\config\\config.yaml",
        "CD2_DOTENV": "D:\\path\\to\\clouddrive2-mcp-tool\\.env",
        "PYTHONIOENCODING": "utf-8"
      }
    }
  }
}
```

#### 3.2 要改的 3 个地方

| # | 位置 | 改成什么 |
|---|---|---|
| 1 | `command` | 项目里 `.venv\Scripts\python.exe` 的**绝对路径**（在资源管理器地址栏复制） |
| 2 | `env.CD2_CONFIG` | 项目里 `config\config.yaml` 的**绝对路径** |
| 3 | `env.CD2_DOTENV` | 项目根目录 `.env` 的**绝对路径** |

> 其余都不用动：`args`、`type`、`PYTHONIOENCODING` 原样保留；`"clouddrive2"` 是服务名，随便起，别和已有服务重名即可。

#### 3.3 `.env` 里写什么

凭据写在项目根目录 `.env` 里（已被 `.gitignore` 忽略，不会进 Git）。用令牌：

```ini
CD2_API_TOKEN=你的令牌
```

用账号密码：

```ini
CD2_USERNAME=你的 CloudDrive2 账号
CD2_PASSWORD=你的密码
```

两者都写时**令牌优先**。CloudDrive2 不在本机时再加一行 `CD2_HOST=192.168.1.100:19798`。

#### 3.4 粘贴到哪

- **CodeBuddy**：设置 → MCP → 添加服务器（或编辑 JSON），把上面那段合并进 `mcpServers`。
- **Cursor**：打开 `~/.cursor/mcp.json`（或设置里的 MCP 面板），同样放进 `mcpServers`。

保存后**重启客户端**（或重载 MCP 服务）。

#### 3.5 验证是否成功

重启后对话里应能看到 14 个 `cd2_*` 工具（列目录、搜索、上传、下载等）。想单独确认凭据有没有读到，跑一次：

```powershell
.\.venv\Scripts\python.exe scripts\check_connection.py
```

输出里的 `认证方式` 显示 `token`（用令牌）或 `password`（用账号密码）就对了；显示 `none` 说明没读到凭据，检查 `CD2_DOTENV` 是否指向了正确的 `.env`。

#### 3.6 新手常见的 4 个坑

1. **命令写成一整行**：`"command": "python -m cd2_assistant.main"` 会报"找不到文件"，必须拆成 `command` + `args` 两个字段。
2. **路径只写单反斜杠**：`D:\path` 在 JSON 里是非法转义，要写 `D:\\path`（或正斜杠 `D:/path`）。
3. **用相对路径**：`command`、`CD2_CONFIG`、`CD2_DOTENV` 都要写**绝对路径**，客户端不会把项目目录当工作目录。
4. **`.env` 没配对**：`CD2_DOTENV` 必须指向真实存在的 `.env`，里面至少要有 `CD2_API_TOKEN`，或 `CD2_USERNAME` + `CD2_PASSWORD`。

### 手动运行（排障用）

```powershell
.\scripts\start.bat
```

stdio 模式下终端**不会有正常输出**，日志写在 `logs\app.log`；把 `logging.level` 调成 `DEBUG`
可以把日志同时打到 stderr。

## 安全设计

这是本项目最看重的部分：

| 风险 | 处理 |
|---|---|
| 凭据泄露 | 密码与 API 令牌用 `SecretStr` 承载，`repr` / 配置摘要自动打码；日志永不记录凭据 |
| 凭据进 Git | `config/config.yaml`、`.env`、`logs/` 均在 `.gitignore` |
| 凭据写在仓库里 | 推荐 `.env` / 进程环境变量注入；支持可吊销、可限权的 API 令牌模式 |
| 误删根目录 | 拒删 `/`；拒删层级为 1 的路径（如 `/115`，通常是整个云盘挂载点） |
| 误删文件 | 删除必须两步：默认 `confirm=false` 只返回预览与不可逆风险提示 |
| 静默覆盖 | SDK 未透出冲突策略，因此移动/复制前预检目标，存在同名即拒绝；上传/下载需显式 `overwrite=true` |
| 路径穿越 | CD2 路径统一规范化，拒绝 `..`；本地路径必须落在 `transfer.download_dir` 内（`resolve()` 后校验） |
| 任意命令执行 | 不使用 shell、不拼接系统命令、`os.system`/`subprocess` 不参与 CD2 操作 |
| 协议污染 | 日志只写 stderr 与文件；`show_banner=False`；`start.bat` 自身输出全部重定向到 stderr |

## 架构

```text
AI 客户端 (stdio JSON-RPC)
      │
   server.py            FastMCP 装配 + stdio 启动
      │
   tools/               14 个 Tool：参数校验 → 安全守卫 → 调适配层 → 结构化输出
      │
   adapters/cd2_adapter.py   唯一 SDK 入口：DTO 转换、异常翻译、上传下载编排
      │
   core/client_manager.py    连接复用、认证加锁、UNAUTHENTICATED 单次重试
      │
   clouddrive2-client 0.3.0  →  CloudDrive2 (gRPC 127.0.0.1:19798)
```

- 异常统一为 `CD2AssistantError` 家族（连接/认证/文件不存在/权限/操作/配置/本地 IO/路径安全），
  Tool 边界统一转成 `{"ok": false, "error": {...}}`，绝不把堆栈抛给模型；
- 上传走 `create_file` → 1 MiB `write_to_file` → `close_file`，句柄在 `finally` 中兜底关闭；
- 下载走 `get_download_url` + `requests` 流式落盘，先写 `.part` 再 `os.replace`。

详见 [docs/ARCHITECTURE.md](./docs/ARCHITECTURE.md)。

## 明确暂不支持

SDK 未包装相应 RPC，本项目**不绕过 SDK**、也不提供虚假工具：

断点续传 / 多线程分片、离线下载（磁力）、分享链接、加密文件夹、任务取消暂停恢复（v1 只读）、
全文/语义搜索、多 CD2 实例（后两项留给 Pro 版）。

SDK 能力矩阵与逐项证据见 [docs/SDK_ANALYSIS.md](./docs/SDK_ANALYSIS.md)。

## 目录结构

```text
├── src/cd2_assistant/
│   ├── main.py / config.py / server.py
│   ├── core/         exceptions.py  client_manager.py
│   ├── adapters/     cd2_adapter.py
│   ├── tools/        file / directory / transfer / system + common
│   └── utils/        logger.py  path_utils.py
├── config/           config.example.yaml
├── tests/            150 个单测 + stdio 端到端 + 默认跳过的集成测试
├── docs/             SDK 分析 / 架构 / 安装 / 配置 / 使用 / FAQ / 许可证决策
├── scripts/          install.bat  start.bat
├── pyproject.toml / requirements.txt / LICENSE
```

## 开发与测试

```powershell
# 运行全部单测（不访问真实网盘）
.\.venv\Scripts\python.exe -m pytest -q

# 覆盖率
.\.venv\Scripts\python.exe -m pytest --cov=cd2_assistant --cov-report=term-missing

# 真实环境集成测试（只读，默认跳过）
$env:CD2_RUN_INTEGRATION = "1"
$env:CD2_CONFIG = "config\config.yaml"
.\.venv\Scripts\python.exe -m pytest -m integration -v
```

测试策略：`unittest.mock`-free 的内存假 SDK（实现真实的方法签名与返回结构），
覆盖配置、路径安全、认证重试、异常映射、上传分块/短写、下载落盘/清理、删除守卫与 Tool 参数校验；
另有真实子进程验证 stdout 只输出 JSON-RPC。

## 文档

- [SDK 能力分析报告](./docs/SDK_ANALYSIS.md)
- [架构说明](./docs/ARCHITECTURE.md)
- [Windows 安装指南](./docs/INSTALL.md)
- [配置说明](./docs/CONFIGURATION.md)
- [使用指南（MCP 配置 + 工具速查）](./docs/USAGE.md)
- [常见问题](./docs/FAQ.md)
- [许可证决策待确认事项](./docs/LICENSE_DECISION.md)

## 许可证

**待定（TBD）**。Community/Pro 双版本的代码边界与分发方式尚未确定，详见
[LICENSE](./LICENSE) 与 [docs/LICENSE_DECISION.md](./docs/LICENSE_DECISION.md)。
在定稿前请勿再分发本项目。

## 依赖与致谢

- [clouddrive2-client](https://github.com/DDSRem-Dev/clouddrive2-client) — MIT
- [FastMCP](https://github.com/PrefectHQ/fastmcp) — Apache-2.0
- [grpcio](https://grpc.io/) — Apache-2.0 · [protobuf](https://protobuf.dev/) — BSD-3-Clause
- [pydantic](https://docs.pydantic.dev/) — MIT · [PyYAML](https://pyyaml.org/) — MIT · [requests](https://requests.readthedocs.io/) — Apache-2.0
