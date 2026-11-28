# 使用指南（USAGE）

## 1. 在 AI 客户端中配置 MCP

本项目通过 **stdio** 被客户端拉起。把下面配置加入你的 MCP 客户端配置文件（CodeBuddy / Cursor 等），
**路径请改成你机器上的绝对路径**：

```json
{
  "mcpServers": {
    "clouddrive2": {
      "command": "D:\\Develop\\clouddrive2-mcp-tool\\.venv\\Scripts\\python.exe",
      "args": [
        "-m",
        "cd2_assistant.main",
        "--config",
        "D:\\Develop\\clouddrive2-mcp-tool\\config\\config.yaml"
      ],
      "env": {
        "CD2_USERNAME": "你的 CloudDrive2 账号",
        "CD2_PASSWORD": "你的 CloudDrive2 密码"
      }
    }
  }
}
```

要点：

- `command` 指向虚拟环境里的 `python.exe`，**不要**用 `python`（可能解析到别的解释器）；
- 凭据用的是 **CloudDrive2 账号（cloudfs 账号）**，不是 WebDAV 账号，也不是网盘账号；
- 不想在 JSON 里写密码，可以删掉 `env`，改用项目根目录的 `.env` 文件或系统环境变量
  `setx CD2_PASSWORD "..."`（优先级：进程环境变量 > `.env` > YAML）；
- 想用可限定权限、可吊销的 **API 令牌**，把 `env` 里的两项换成 `"CD2_API_TOKEN": "..."` 即可
  （实验特性，见 [CONFIGURATION.md](./CONFIGURATION.md)）；
- 部分客户端支持 `"cwd"` 字段，若不支持请全部使用绝对路径（如上）；
- 配置改动后需要重启客户端或重新加载 MCP 服务。

> 排障提示：如果客户端显示"工具列表为空"或"MCP 服务无响应"，先用 `scripts\start.bat`
> 在终端手动跑一次，看 stderr 里的中文错误提示。

## 2. 对话示例

```text
帮我看看网盘根目录有哪些文件夹
→ cd2_list_files(path="/")

搜索一下文件名包含"电影"的文件
→ cd2_search_files(keyword="电影", path="/")

把 /115/文档/报告.pdf 移动到 /115/工作资料
→ cd2_move_file(source_paths=["/115/文档/报告.pdf"], dest_dir="/115/工作资料")

下载 /115/电影/流浪地球.mkv 到本地
→ cd2_download_file(cd2_path="/115/电影/流浪地球.mkv")

把 D:\CD2-Downloads\setup.exe 上传到 /115/软件
→ cd2_upload_file(local_path="setup.exe", cd2_dir="/115/软件")

在 /115 下新建一个"工作资料"文件夹
→ cd2_create_folder(parent_path="/115", folder_name="工作资料")

网盘还有多少空间？
→ cd2_get_space_info(path="/")

现在有正在跑的上传下载任务吗？
→ cd2_list_tasks(kind="all")

把 /115/文档/临时文件 删掉
→ 第一次：cd2_delete_file(path="/115/文档/临时文件")            # 只返回预览
→ 用户确认后：cd2_delete_file(path="/115/文档/临时文件", confirm=true)
```

## 3. 工具速查表

| Tool | 参数 | 说明 | 风险 |
|---|---|---|---|
| `cd2_list_files` | `path="/"`, `max_entries=200` | 列目录（目录优先排序，超限截断） | 只读 |
| `cd2_search_files` | `keyword`, `path="/"`, `fuzzy=false`, `max_entries=200` | 按文件名搜索 | 只读 |
| `cd2_get_file_info` | `path` | 文件/目录详情 + 目录统计 | 只读 |
| `cd2_move_file` | `source_paths[]`, `dest_dir` | 云盘内移动 | 目标同名则拒绝 |
| `cd2_copy_file` | `source_paths[]`, `dest_dir` | 云盘内复制 | 目标同名则拒绝，占空间 |
| `cd2_create_folder` | `parent_path`, `folder_name` | 建单层目录 | 父目录须存在 |
| `cd2_delete_file` | `path`, `confirm=false`, `permanent=false` | 删除 | **不可逆**，默认只预览 |
| `cd2_upload_file` | `local_path`, `cd2_dir`, `overwrite=null` | 1 MiB 分块上传 | 源文件须在授权目录内 |
| `cd2_download_file` | `cd2_path`, `local_path=null`, `overwrite=null` | 流式下载 | 落地须在授权目录内 |
| `cd2_get_download_url` | `cd2_path` | 只取下载链接 | 链接含临时令牌 |
| `cd2_get_status` | — | 连接/认证/系统状态 | 只读 |
| `cd2_get_system_info` | — | CD2 系统信息（免认证） | 只读 |
| `cd2_get_space_info` | `path="/"` | 总容量/已用/可用 | 只读 |
| `cd2_list_tasks` | `kind="all"`, `limit=50` | 上传/下载/复制任务 | 只读，不会取消任务 |

## 4. 返回结构

成功：

```json
{
  "ok": true,
  "tool": "cd2_list_files",
  "path": "/115",
  "count": 2,
  "truncated": false,
  "entries": [
    { "name": "电影", "path": "/115/电影", "entry_type": "directory", "is_dir": true,
      "size": null, "size_text": "-", "modified": "2026-11-20 21:03:11", "created": "-",
      "is_cloud_root": false, "is_forbidden": false, "can_delete_permanently": false }
  ]
}
```

失败（不会抛栈）：

```json
{
  "ok": false,
  "tool": "cd2_list_files",
  "error": {
    "type": "CD2_CONNECTION_ERROR",
    "message": "列出目录 /115 失败：无法连接 CloudDrive2 服务。请确认 CloudDrive2 客户端已启动，且 clouddrive2.host 配置正确（默认 127.0.0.1:19798）",
    "detail": "[UNAVAILABLE] failed to connect to all addresses"
  }
}
```

### 错误类型对照

| `error.type` | 含义 | 建议动作 |
|---|---|---|
| `CONFIG_ERROR` | 配置缺失/非法 | 检查 `config.yaml` 与环境变量 |
| `CD2_CONNECTION_ERROR` | 连不上 CD2 | 启动 CloudDrive2、确认 `host` 与端口 |
| `CD2_AUTH_ERROR` | 账号密码错误 / 登录态失效 | 检查 `username`/`password` |
| `CD2_FILE_NOT_FOUND` | 路径不存在 | 先用 `cd2_list_files` 确认 |
| `CD2_PERMISSION_DENIED` | 权限不足 / 云盘锁定 | 去官方客户端确认权限 |
| `CD2_OPERATION_ERROR` | 其他 CD2 业务失败 | 看 `detail` 原文 |
| `LOCAL_FILE_ERROR` | 本地文件问题 | 检查路径、权限、磁盘空间 |
| `PATH_SAFETY_ERROR` | 命中安全拦截 | 换路径；根目录/挂载根不可删 |

## 5. 行为约定

1. **删除必须两步**：先不带 `confirm`（只预览），用户明确同意后再 `confirm=true`。
2. **不静默覆盖**：移动、复制、上传、下载遇到同名目标一律拒绝，需要用户改名或显式 `overwrite=true`。
3. **本地白名单**：上传源文件、下载落地路径都必须位于 `transfer.download_dir` 之内。
4. **大文件**：上传按 1 MiB 分块、下载按 1 MiB 流式落盘，内存占用恒定。
5. **任务只读**：v1 不提供取消/暂停任务的工具，避免误操作后台任务。
