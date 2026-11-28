# 配置说明（CONFIGURATION）

配置文件默认路径：`config/config.yaml`（由 `config/config.example.yaml` 复制而来）。
优先级：**进程环境变量 > `.env` 文件 > YAML 文件 > 代码默认值**。

- `config/config.yaml`、`.env` 均已在 `.gitignore` 中，**不会被提交**；
- 账号、密码、API 令牌强烈建议只放在环境变量或 `.env` 里，**不要写进 YAML**。

## 1. 完整示例

```yaml
clouddrive2:
  host: "127.0.0.1:19798"
  username: ""
  password: ""
  timeout_seconds: 15

server:
  name: "CloudDrive2 MCP Tool"
  transport: "stdio"

transfer:
  download_dir: "D:/CD2-Downloads"
  overwrite: false
  chunk_size: 1048576
  max_list_entries: 200

logging:
  level: "INFO"
  file: "logs/app.log"
  max_bytes: 5242880
  backup_count: 3
```

## 2. 配置项说明

### clouddrive2

| 字段 | 默认值 | 说明 |
|---|---|---|
| `host` | `127.0.0.1:19798` | CD2 gRPC 地址，格式 `host:port`。可省略 `http://`；省略端口时自动补 `19798` |
| `username` | `""` | CloudDrive2 账号；建议用环境变量 `CD2_USERNAME` |
| `password` | `""` | CloudDrive2 密码；建议用环境变量 `CD2_PASSWORD` |
| `api_token` | `""` | CloudDrive2 API 令牌（实验特性）；建议用环境变量 `CD2_API_TOKEN`。填了就优先于账号密码 |
| `timeout_seconds` | `15` | HTTP 下载的连接超时基准（秒）。注意：clouddrive2-client 未透出单次 gRPC 调用超时参数，gRPC 侧超时由 SDK/通道控制 |

### 认证到底用什么账号？（重要）

本项目调用的是 CloudDrive2 的 **gRPC 接口**，不是 WebDAV，也不是某个网盘的原生 API：

| 问题 | 答案 |
|---|---|
| 是 WebDAV 账号密码吗？ | **不是**。WebDAV 是 CloudDrive2 对外提供的另一套服务（另一端口/协议），与本项目无关 |
| 是某个网盘（115/阿里云盘）的账号吗？ | **不是**。CD2 自己已经在内部登录了各网盘，本项目只面对 CD2 |
| 那是什么账号？ | **CloudDrive2 账号（cloudfs 账号）** 的用户名 + 密码，由 `clouddrive2-client` 的 `authenticate()` 调 `GetToken` 换成 JWT Bearer |
| 用 API 令牌吗？ | 默认**不用**。SDK 只暴露了用户名密码认证入口；API 令牌模式属**实验特性**，见下 |

三种认证方式（`auth_mode`，自动判定，优先级从上到下）：

| 模式 | 触发条件 | 行为 |
|---|---|---|
| `token` | 配置了 `api_token` / `CD2_API_TOKEN` | 把令牌作为 `Authorization: Bearer` 注入（**实验特性，未逐版本验证**） |
| `password` | 配置了 `username` | 调 `authenticate(username, password)` 换取 JWT |
| `none` | 两者都没配 | 跳过认证（适用于 CD2 关闭了登录校验的场景） |

> **API 令牌模式的限制**：`clouddrive2-client` 没有提供"用 API 令牌认证"的方法，
> 本项目是复用 SDK 公开属性 `jwt_token`（SDK 内部就是用它拼 Bearer 头）实现的，
> 没有直接构造 gRPC 请求、没有访问 stub。但它依赖 CD2 服务端接受 API 令牌作为 Bearer 凭据，
> **尚未在真实环境逐版本验证**。若报 `CD2_AUTH_ERROR`，请改回账号密码模式。
> API 令牌的好处是可在 CD2 中限定 `rootDir` 与权限、且可随时吊销，适合不想暴露主账号密码的场景。

### server

| 字段 | 默认值 | 说明 |
|---|---|---|
| `name` | `CloudDrive2 MCP Tool` | 显示在 AI 客户端中的服务名 |
| `transport` | `stdio` | **只能是 `stdio`**，填其它值会在启动时报配置错误 |

### transfer

| 字段 | 默认值 | 说明 |
|---|---|---|
| `download_dir` | `D:/CD2-Downloads` | **本地授权目录**（安全白名单）。下载只能落在此目录内，上传源文件也必须在此目录内。启动时若不存在会自动创建 |
| `overwrite` | `false` | 目标已存在时是否覆盖（上传/下载生效）。**移动/复制永远不覆盖** |
| `chunk_size` | `1048576`（1 MiB） | 上传分块大小与下载流式块大小，范围 64 KiB ~ 8 MiB |
| `max_list_entries` | `200` | 单次列目录/搜索默认返回上限，范围 1 ~ 1000 |

> 关于 `download_dir` 作为上传白名单：这是为了防止 AI 构造任意本地路径读取文件。
> 需要上传别处的文件时，请先把它移动到该目录，或把 `download_dir` 调整为一个更合适的
> 父目录（例如 `D:/CD2-Exchange`），然后用相对路径操作。

### logging

| 字段 | 默认值 | 说明 |
|---|---|---|
| `level` | `INFO` | `DEBUG` / `INFO` / `WARNING` / `ERROR` / `CRITICAL`（自动转大写） |
| `file` | `logs/app.log` | 日志文件，父目录自动创建；不可写时降级为仅 stderr，不阻塞启动 |
| `max_bytes` | `5242880` | 单文件滚动阈值（0 表示不滚动） |
| `backup_count` | `3` | 保留的历史日志份数 |

**日志只写 stderr 与文件，绝不写 stdout**（stdout 专供 MCP 协议）。

## 3. 环境变量

| 环境变量 | 对应配置项 |
|---|---|
| `CD2_CONFIG` | 配置文件路径（等价于 `--config`） |
| `CD2_DOTENV` | `.env` 文件路径（默认自动发现，见下节） |
| `CD2_HOST` | `clouddrive2.host` |
| `CD2_USERNAME` | `clouddrive2.username` |
| `CD2_PASSWORD` | `clouddrive2.password` |
| `CD2_API_TOKEN` | `clouddrive2.api_token`（实验特性） |
| `CD2_TIMEOUT_SECONDS` | `clouddrive2.timeout_seconds` |
| `CD2_SERVER_NAME` | `server.name` |
| `CD2_DOWNLOAD_DIR` | `transfer.download_dir` |
| `CD2_OVERWRITE` | `transfer.overwrite`（`true`/`false`/`1`/`0`） |
| `CD2_CHUNK_SIZE` | `transfer.chunk_size` |
| `CD2_MAX_LIST_ENTRIES` | `transfer.max_list_entries` |
| `CD2_LOG_LEVEL` | `logging.level` |
| `CD2_LOG_FILE` | `logging.file` |

空值会被忽略（不会覆盖 YAML 里的配置）。

Windows 设置方式：

```powershell
setx CD2_PASSWORD "你的密码"          # 永久（需重开终端）
$env:CD2_PASSWORD = "你的密码"        # 仅当前会话
```

## 4. `.env` 文件（推荐的本地做法）

`setx` 需要重开终端才生效，MCP 客户端的 `env` 块又要写进 JSON。若你不想两处都配，
可以在项目根目录或 `config/` 下放一个 `.env`（**已被 `.gitignore` 忽略**）：

```ini
# .env
CD2_USERNAME=你的账号
CD2_PASSWORD=你的密码
# 或者用 API 令牌（实验特性），填了就优先于账号密码
# CD2_API_TOKEN=你的令牌
```

查找顺序（找到第一个就用）：

1. `CD2_DOTENV` 指定的路径；
2. 配置文件同目录的 `.env`（即 `config/.env`）；
3. 当前工作目录的 `.env`（即项目根目录）。

解析规则：`KEY=VALUE`，支持 `#` 注释、空行、成对引号、可选的 `export ` 前缀。

优先级提醒：**进程环境变量 > `.env` > YAML**。所以你在 shell 里 `$env:CD2_PASSWORD=...`
会覆盖 `.env` 里的值。

> 程序内部调试时若显式传入环境变量映射（如单元测试），**不会**自动读取 `.env`，
> 除非显式指定 `dotenv_path`，避免被开发者本地文件干扰。

## 5. 安全建议

1. **凭据只放环境变量或 `.env`**：`config/config.yaml` 与 `.env` 都被 `.gitignore` 忽略，
   但请勿把密码/令牌写进其它会被提交的文件（如 `config.local.yaml` 改名后提交）。
2. `config.example.yaml` 里永远是空凭据，不要填真实值。
3. 日志不会输出密码、令牌、`authorization` metadata；`summary()` 里凭据一律显示为 `***`。
4. 下载链接包含临时令牌，工具返回时会附带提醒，请勿分享。
5. 优先考虑 **API 令牌**（可限定 rootDir/权限、可吊销）而不是主账号密码，但请先确认真机可用。
6. CD2 gRPC 是**明文（insecure）通道**，只应在 `127.0.0.1` 或完全可信的内网使用，不要把 19798 端口映射到公网。
7. `download_dir` 尽量选专用目录，不要指向 `C:\Windows`、用户主目录等敏感位置。

## 6. 常见配置错误

| 现象 | 原因 | 处理 |
|---|---|---|
| `[配置错误] 未找到配置文件` | 没复制示例 | 运行 `copy config\config.example.yaml config\config.yaml` |
| `clouddrive2.host 端口不合法` | 端口超出 1-65535 | 改成正确端口 |
| `配置校验失败 ... transport` | 把 transport 改成了 http | 改回 `stdio` |
| `transfer.download_dir 不是目录` | 该路径是个文件 | 换成目录路径 |
| 账号密码都对仍报 `CD2_AUTH_ERROR` | 用了网盘账号 / WebDAV 账号 | 改用 CloudDrive2 账号（cloudfs 账号），见本文"认证到底用什么账号" |
| 配了 `CD2_API_TOKEN` 仍报认证失败 | 服务端不接受令牌作为 Bearer | 改回 `CD2_USERNAME` + `CD2_PASSWORD` |
| 启动即退出且 stderr 只有一行 | 配置错误 | 按提示修配置后重试 |
