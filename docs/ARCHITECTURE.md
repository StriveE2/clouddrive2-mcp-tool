# 架构说明（Architecture）

本文档描述 CloudDrive2 MCP Tool v1（Community 版）的分层设计、关键约束与扩展点。

---

## 1. 总览

```mermaid
graph TD
    A["MCP 客户端 (CodeBuddy / Cursor)"] -->|"stdio JSON-RPC"| B["server.py<br/>FastMCP 注册与启动"]
    B --> C["tools 层<br/>file / directory / transfer / system"]
    C --> D["adapters/cd2_adapter.py<br/>唯一 SDK 入口 · DTO 转换 · 异常翻译"]
    D --> E["core/client_manager.py<br/>连接 / 认证 / 重试 / 关闭"]
    E --> F["clouddrive2-client 0.3.0"]
    F --> G["CloudDrive2 本地服务<br/>127.0.0.1:19798 (gRPC)"]
    C --> H["utils/path_utils.py<br/>路径规范化与安全守卫"]
    C --> I["config.py<br/>YAML + 环境变量"]
    J["utils/logger.py<br/>stderr + 滚动文件"] -.-> C
    J -.-> D
```

数据流：

```text
工具调用
  → 参数校验（Pydantic / 类型注解）
  → path_utils 安全校验（规范化 / 防穿越 / 防删根 / 白名单）
  → adapter 方法
  → SDK
  → protobuf 转 DTO
  → 结构化 dict 返回
```

任何一层异常都在 **tool 边界**统一转为 `{"ok": false, "error": {"type": ..., "message": ...}}`，不向客户端抛栈。

---

## 2. 分层职责

| 层 | 模块 | 职责 | 禁止事项 |
|---|---|---|---|
| 入口 | `main.py`、`server.py` | 解析参数、加载配置、初始化日志、构建 ClientManager/Adapter、注册 Tool、以 stdio 启动 | 不写业务逻辑，不直接调用 SDK |
| 工具 | `tools/*.py` | 定义 MCP Tool、参数校验、安全守卫、调用 adapter、格式化输出 | **不得 `import clouddrive2_client`** |
| 适配 | `adapters/cd2_adapter.py` | 唯一的 SDK 调用入口；protobuf → DTO；SDK 异常 → 内部异常；上传下载的事务编排 | 不解析配置，不输出面向用户的文案 |
| 核心 | `core/client_manager.py`、`core/exceptions.py` | 客户端生命周期、认证加锁与单次重试、内部异常定义与映射 | 不感知 MCP |
| 基础设施 | `config.py`、`utils/logger.py`、`utils/path_utils.py` | 配置加载与校验、日志初始化、路径安全 | 不调用 SDK |

**硬性规则**：`grep -r "clouddrive2_client" src/` 只允许在 `adapters/cd2_adapter.py` 与 `core/client_manager.py` 命中。

---

## 3. 异常体系与映射

### 3.1 异常类型

```python
CD2AssistantError            # 统一基类，携带 code / detail
├── ConfigurationError       # 配置文件缺失、字段非法、路径不可用
├── CD2ConnectionError       # 连不上 CD2（服务未启动、端口错、超时）
├── CD2AuthenticationError   # 用户名密码错误、token 失效
├── CD2FileNotFoundError     # 文件 / 目录不存在（含父目录不存在）
├── CD2PermissionError       # 权限不足 / 云盘锁定（isLocked）
├── CD2OperationError        # 其他 CD2 业务失败
├── LocalFileError           # 本地文件 IO 问题（不存在、无权限、磁盘满）
└── PathSafetyError          # 路径穿越、根目录保护、越界访问
```

### 3.2 `grpc.RpcError` → 内部异常

| `grpc.StatusCode` | 内部异常 |
|---|---|
| `UNAVAILABLE`、`DEADLINE_EXCEEDED`、`UNKNOWN` | `CD2ConnectionError` |
| `UNAUTHENTICATED` | `CD2AuthenticationError` |
| `PERMISSION_DENIED` | `CD2PermissionError` |
| `NOT_FOUND` | `CD2FileNotFoundError` |
| `INVALID_ARGUMENT`、`ALREADY_EXISTS`、`FAILED_PRECONDITION`、`RESOURCE_EXHAUSTED`、其余 | `CD2OperationError` |

### 3.3 业务失败（`success=False`）→ 内部异常

SDK 大量返回 `FileOperationResult(success=False, errorMessage="...")` 而不抛异常，适配层按 `errorMessage` 小写关键词升级：

| 关键词 | 内部异常 |
|---|---|
| `not found`、`does not exist`、`不存在` | `CD2FileNotFoundError` |
| `permission`、`denied`、`forbidden`、`权限` | `CD2PermissionError` |
| `already exists`、`已存在` | `CD2OperationError`（附"目标已存在"提示） |
| 其他 | `CD2OperationError`（透传原始 `errorMessage`） |

---

## 4. 连接与认证生命周期

```text
ClientManager.__init__(address, username, password)
        │
        ├── 懒创建 CloudDriveClient（首次使用时建 channel）
        ├── authenticate() 加 threading.Lock 保护
        │      └── 失败 → CD2AuthenticationError（附带中文排查建议）
        └── _call(fn) 统一包装：
                try:   return fn(client)
                except grpc.RpcError as e:
                    if e.code() == UNAUTHENTICATED and not retried:
                        重新 authenticate() 后重试一次
                    否则翻译并抛出内部异常
```

要点：

- **不做定时刷新**：SDK 不返回 token 过期时间，只做"遇到 401 重认证一次"。
- **单次重试上限**：避免密码错误时无限重试。
- `get_system_info()` 免认证 → `cd2_get_status` 可以在认证失败时仍返回"CD2 在线但登录失败"。
- 进程退出时 `atexit` 调用 `close()`；`close()` 幂等。

---

## 5. 安全守卫

### 5.1 CD2 路径

```text
normalize_cd2_path(path)：
  - 强制以 "/" 开头（"115/电影" → "/115/电影"）
  - 反斜杠统一为 "/"
  - 折叠重复斜杠
  - 拒绝 ".." 段（PathSafetyError）
  - 拒绝空串、纯空白
  - 去除末尾斜杠（除根 "/"）
```

### 5.2 删除保护

| 规则 | 说明 |
|---|---|
| 拒 `/` | 绝对禁止 |
| 拒单层路径（`/115`） | 视为云盘挂载根，禁止整盘删除 |
| `confirm=False`（默认） | 返回"预览 + 不可逆风险提示"，不执行删除 |
| `confirm=True` | 才真正调用 `delete_file` |
| `permanent=True` | 额外要求 `confirm=True`，并在描述中标注"仅部分云盘支持，且不可恢复" |

### 5.3 本地路径白名单

```text
resolve_local_path(raw, allowed_dir)：
  1. Path(raw).expanduser()
  2. 相对路径 → 相对 allowed_dir 解析
  3. .resolve() 消除符号链接与 ".."
  4. 必须 is_relative_to(allowed_dir.resolve())，否则 PathSafetyError
```

下载落盘、上传源文件均走此函数，杜绝 AI 构造任意本地路径读写。

### 5.4 覆盖防护

SDK 的 `move_file` / `copy_file` **未透出 `conflictPolicy`**，服务端默认行为未知。

| 操作 | 策略 |
|---|---|
| 移动 / 复制 | 先 `find_file_by_path(目标/文件名)` 预检；存在则**一律拒绝**，提示用户改名或先删除 |
| 上传 | 目标同名存在 → 默认拒绝；`transfer.overwrite: true` 时允许（SDK `create_file` 会覆盖） |
| 下载 | 本地文件存在 → 默认拒绝；`transfer.overwrite: true` 或工具参数 `overwrite=true` 时允许；先写 `.part` 再 `os.replace` |

### 5.5 其他

- 不使用 `shell=True`、不拼接系统命令、`os.system` / `subprocess` 一律不用于 CD2 操作。
- 日志与返回结果不含密码、token、`authorization` metadata。
- gRPC 为 `insecure_channel`，文档提示仅在 `127.0.0.1` 或可信内网使用。

---

## 6. 上传与下载实现

### 6.1 上传（1 MiB 分块）

```text
1. 校验本地文件存在且是文件 → 取 os.stat().st_size
2. 解析 clouddrive2-client 目标父目录（normalize + 目标同名预检）
3. handle = client.create_file(parent_dir, file_name)；handle <= 0 → CD2OperationError
4. with open(local, "rb") as f:
       offset = 0
       while chunk := f.read(1 MiB):
           written = client.write_to_file(handle, offset, chunk)
           if written != len(chunk): raise CD2OperationError("写入不完整")
           offset += written
           if offset % (10% of size) 跨越: log 进度
5. client.close_file(handle)（finally 中兜底，避免句柄泄漏）
```

特性：常量内存（最大 1 MiB + 1 读缓冲）；异常路径保证 `close_file`；不整文件读入。

### 6.2 下载（`requests` 流式）

```text
1. info = client.get_download_url(cd2_path)
2. url = info.directUrl 或 拼接(info.downloadUrlPath 替换 {SCHEME}/{HOST}/{PREVIEW} 后加 CD2 基址)
3. headers = info.additionalHeaders + UA(info.userAgent)
4. requests.get(url, stream=True, timeout=(10, 60))
5. 非 200 → 映射为明确错误（404 → 文件不存在，403 → 链接失效，5xx → CD2 内部错误）
6. 写 <target>.part，iter_content(1 MiB)，校验 Content-Length 与实收字节
7. 成功后 os.replace(.part, target)；失败则清理 .part
```

特性：常量内存；`.part` 避免半成品；磁盘不足 → `LocalFileError("磁盘空间不足")`。

---

## 7. stdio 纯净性

- 所有日志 handler：`StreamHandler(sys.stderr)` + `RotatingFileHandler`。**没有 stdout handler**。
- `setup_logging()` 启动时移除 root logger 上任何指向 `sys.stdout` 的 handler。
- `mcp.run(transport="stdio", show_banner=False)`：关闭 FastMCP 启动横幅，避免污染协议流。
- 代码中禁止 `print()`（唯一例外：`main.py` 在**配置错误**时向 stderr 输出中文提示并以非 0 退出）。

---

## 8. 扩展点（Pro 预留，不实现）

| 扩展点 | 形式 | 说明 |
|---|---|---|
| 适配层契约 | `CD2AdapterProtocol`（`typing.Protocol`） | tools 依赖协议而非具体类，Pro 可注入增强实现（仍复用同一 SDK 调用代码） |
| 搜索增强 | 预留 `SearchProvider` 注释位 | 全文 / 语义搜索在 Pro 侧实现，底层仍调用 `get_search_results` |
| 操作审计 | 预留 `AuditSink` 注释位 | Pro 记录每次工具调用的审计事件 |
| 多实例 | `ClientManager` 已按"单实例一 manager"设计 | Pro 可用 `dict[str, ClientManager]` 管理多个 CD2 |

**不做**：授权系统、License 校验、功能开关阉割。Community 版功能完整。

---

## 9. 目录结构

```text
clouddrive2-mcp-tool/
├── pyproject.toml                 # 构建、依赖、脚本入口、pytest 配置
├── requirements.txt               # 锁定版本的可复现安装清单
├── .gitignore                     # 忽略 config.yaml / logs / .venv / *.part
├── LICENSE                        # 许可证待定声明
├── README.md
├── config/config.example.yaml
├── src/cd2_assistant/
│   ├── __init__.py
│   ├── main.py                    # 入口
│   ├── config.py                  # Pydantic 配置模型 + 加载
│   ├── server.py                  # FastMCP 装配
│   ├── core/
│   │   ├── exceptions.py
│   │   └── client_manager.py
│   ├── adapters/
│   │   └── cd2_adapter.py
│   ├── tools/
│   │   ├── file_tools.py
│   │   ├── directory_tools.py
│   │   ├── transfer_tools.py
│   │   └── system_tools.py
│   └── utils/
│       ├── logger.py
│       └── path_utils.py
├── tests/
├── docs/
└── scripts/
```

---

## 10. 可测试性设计

FastMCP 4.x 的 `@mcp.tool(...)` 装饰器返回 `FunctionTool` 对象而非原函数。为保证单测可直调，每个 Tool 采用：

```python
def list_files_impl(adapter, path, max_entries) -> dict:      # 纯实现，可直接单测
    ...

def register(mcp, adapter, config) -> None:
    @mcp.tool(name="cd2_list_files", description="...")
    def cd2_list_files(path: str = "/", max_entries: int = 200) -> dict:
        return list_files_impl(adapter, path, max_entries)
```

单测直接测 `*_impl` 与 adapter；`register()` 只在集成冒烟中验证能否完成注册。
