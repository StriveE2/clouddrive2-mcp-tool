# 常见问题（FAQ）

## 1. 客户端里工具列表是空的 / 连不上 MCP 服务

**Q**：AI 客户端显示服务已连接，但没有任何 `cd2_*` 工具。

**A**：按顺序排查：

1. 在终端手动运行 `scripts\start.bat`，看是否立刻退出并打印 `[配置错误] ...`；
2. 检查 MCP 配置里的 `command` 是否是 `.venv\Scripts\python.exe` 的**绝对路径**；
3. 检查 `args` 里的 `--config` 是否也是绝对路径（部分客户端不会使用项目目录作为 cwd）；
4. 看 `logs\app.log` 最后几行，确认服务确实启动成功（应包含 `MCP 服务已装配`）。

## 2. 日志里出现"stdout 污染"类问题

**Q**：我在代码里加了 `print()`，客户端就断开了。

**A**：stdio 模式下 **stdout 只能输出 MCP 协议帧**。任何 `print()`、第三方库的进度条、
`chcp` 输出都会破坏协议流。请统一使用 `get_logger(...)`，它只会写 stderr 与文件。
`scripts\start.bat` 已经把自身输出全部重定向到 stderr。

## 3. 报 `CD2_CONNECTION_ERROR：无法连接 CloudDrive2 服务`

**Q**：提示连不上 CD2。

**A**：

1. 确认 CloudDrive2 客户端正在运行；
2. 确认 CD2 的 API/服务端口已开启，默认 `127.0.0.1:19798`；
3. 如果改过端口，同步修改 `clouddrive2.host`（格式必须是 `host:port`，不要写 `http://`）；
4. 在 PowerShell 里验证端口：`Test-NetConnection 127.0.0.1 -Port 19798`。

## 4. 报 `CD2_AUTH_ERROR：认证未通过`

**Q**：账号密码肯定是对的。

**A**：

- CD2 的账号体系是 **CloudDrive2 自己的账号（cloudfs 账号）**，不是你某个网盘的账号，
  也**不是 WebDAV 账号**（WebDAV 是 CD2 对外提供的另一套服务，不走本项目这条 gRPC 通道）；
- 如果你的 CD2 没开登录校验，把 `username` 和 `password` 都留空即可（会跳过认证）；
- 用 `setx CD2_PASSWORD` 设置密码后，需要**重开终端 / 重启客户端**才生效；
  改用 `.env` 文件则重启服务即可；
- 也可以先用 `cd2_get_status` 看 `system.user` 是否有值。

### 4.1 用的是 WebDAV 账号还是 API 令牌？

都不是，默认是 **CloudDrive2 账号的用户名 + 密码**：

| 凭据类型 | 是否使用 | 说明 |
|---|---|---|
| WebDAV 账号密码 | ❌ | CD2 的 WebDAV 服务是另一个端口/协议，与本项目无关 |
| 网盘（115/阿里云盘等）账号 | ❌ | CD2 内部已登录各网盘，本项目只面对 CD2 |
| CloudDrive2 账号密码 | ✅ 默认 | `clouddrive2-client` 的 `authenticate()` 调 `GetToken` 换 JWT Bearer |
| CloudDrive2 API 令牌 | ⚠️ 实验 | 配 `CD2_API_TOKEN` 时启用；SDK 没有令牌入口，本项目复用其 Bearer 机制，需真机验证 |

API 令牌的好处是可在 CD2 里限定 `rootDir` 与权限、可随时吊销，比存主账号密码更安全。
如果你的 CD2 版本不接受令牌作为 Bearer，会报 `CD2_AUTH_ERROR`，改回账号密码即可。
详见 [CONFIGURATION.md](./CONFIGURATION.md#认证到底用什么账号重要)。

## 5. 下载失败，提示 HTTP 403 / 链接失效

**Q**：`cd2_download_file` 报"下载地址被拒绝"。

**A**：SDK 的下载地址是**临时签名链接**，部分云盘的有效期很短或需要特定 UA/请求头。
本项目会自动带上 CloudDrive2 返回的 `userAgent` 与 `additionalHeaders`。如果仍然 403：

1. 重试一次（会重新签发链接）；
2. 用 `cd2_get_download_url` 拿到链接后，在浏览器里验证是否可访问；
3. 某些云盘（如部分个人网盘）不支持 HTTP 直链下载，只能通过 CloudDrive2 挂载盘取文件——
   这类情况属于 SDK/云盘能力限制，本项目不做绕过。

## 6. 上传很慢 / 卡住

**Q**：上传大文件时进度长时间不动。

**A**：

- 上传是**经 CD2 分块写入**，速度取决于云盘本身与 CD2 的上传队列，可用 `cd2_list_tasks` 查看；
- 如果 `write_to_file` 返回的写入字节数少于请求长度，工具会直接报错（不会静默丢数据）；
- 可以调整 `transfer.chunk_size`（默认 1 MiB），网络较差时可尝试 256 KiB，但会变慢；
- 上传失败会在 `finally` 中关闭文件句柄，不会在 CD2 里留下"僵尸句柄"。

## 7. 为什么移动/复制明明同名也要报错？

**Q**：我想覆盖目标文件，工具却拒绝。

**A**：`clouddrive2-client` 的 `move_file` / `copy_file` **没有暴露冲突策略参数**
（proto 里有 `conflictPolicy`，但 SDK 未透出），服务端默认行为不可预期。
为避免静默覆盖数据，本项目在移动/复制前会预检目标，存在同名项即拒绝。
处理办法：先改名、或先删除目标项。上传/下载则可以用 `overwrite=true` 显式覆盖。

## 8. 删除为什么要点两次？

**Q**：第一次调用 `cd2_delete_file` 只返回了预览。

**A**：这是**故意的安全设计**。默认 `confirm=false` 时只返回目标信息与不可逆风险提示，
必须由用户明确同意后，再以 `confirm=true` 调用才会真正删除。
另外 `/`（根目录）和层级为 1 的路径（如 `/115`，通常是整个云盘挂载点）永远拒绝删除。

## 9. 中文乱码

**Q**：终端里中文是乱码。

**A**：Windows 控制台默认 GBK。`scripts\start.bat` 已执行 `chcp 65001`；日志文件统一以 UTF-8 写入。
如果自己用 `python -c` 调试时出现 `UnicodeEncodeError`，先执行：

```powershell
$env:PYTHONIOENCODING = "utf-8"
chcp 65001
```

## 10. 支持哪些 CD2 能力？哪些明确不支持？

**A**：

支持：列目录、搜索、文件信息、建目录、移动、复制、删除（回收站/永久）、上传、下载、取下载链接、
系统状态、存储空间、任务查询（下载/上传/复制）。

明确不支持（SDK 未包装对应 RPC，本项目不绕过 SDK）：

- 断点续传、多线程分片上传；
- 离线下载 / 磁力链接、分享链接；
- 加密文件夹；
- 任务的取消 / 暂停 / 恢复（v1 只读查询）；
- 全文 / 语义搜索（留给 Pro 版）；
- 多 CD2 实例管理（留给 Pro 版）。

## 11. 真实环境集成测试怎么跑？

```powershell
$env:CD2_RUN_INTEGRATION = "1"
$env:CD2_CONFIG = "config\config.yaml"
.\.venv\Scripts\python.exe -m pytest -m integration -v
```

集成测试**只做只读校验**（状态、列根目录、空间、任务），不会删除任何文件。
需要验证写操作时，请手动新建一个测试目录按 [USAGE.md](./USAGE.md) 的示例逐步执行。
