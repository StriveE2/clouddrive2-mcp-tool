# clouddrive2-client SDK 能力分析报告

> 阶段一交付物。所有结论均来自实际源码、proto 定义与 PyPI 元数据核实，**未虚构任何方法**。
>
> - 调研对象：`clouddrive2-client` 0.3.0（源码目录 `clouddrive2-client-master/`）
> - 调研方式：通读 `src/clouddrive2_client/client.py`（全量 926 行）、`proto/clouddrive.proto`（关键消息体）、`README.md`、`pyproject.toml`、`LICENSE`、PyPI JSON API、本机 `pip install --dry-run` 依赖解析实测
> - 调研日期：2026-11-24

---

## 1. SDK 基础信息（已核实）

| 项目 | 核实结果 |
|---|---|
| 包名 | `clouddrive2-client` |
| 最新稳定版 | **0.3.0**（PyPI 2026-03-30 发布；源码 `__init__.py` 中 `__version__ = "0.3.0"`） |
| `requires-python` | `>=3.10`（本项目要求 3.11+，兼容） |
| 运行时依赖 | 仅 `grpcio`、`protobuf`（无其他依赖） |
| 公开导出 | `CloudDriveClient`、`DEFAULT_CHANNEL_OPTIONS` |
| 许可证 | **MIT**（Copyright 2026 DDSRem），可商用、可静态链接进闭源 Pro，无传染性 |
| 成熟度 | PyPI 标记 `Development Status :: 4 - Beta`，0.1.0 → 0.3.0 共 6 个版本，API 可能变动 → **必须锁死 `==0.3.0`** |
| 是否异步 | **否，全部为同步阻塞调用，无任何 async API** |
| 实现方式 | 直接包装 `clouddrive_pb2_grpc.CloudDriveFileSrvStub`，`insecure_channel`（无 TLS），JWT 通过 metadata `authorization: Bearer {token}` 传递 |
| 异常体系 | **无自定义异常类**，失败抛 `grpc.RpcError`（`_InactiveRpcError`）或 `TypeError/ValueError`；另有大量"返回对象 `success=False` 但不抛异常"的业务失败 |

### 1.1 protobuf 版本风险（已定位）

`clouddrive_pb2.py` 头部由 protoc **6.31.1** 生成，并在导入时执行：

```python
_runtime_version.ValidateProtobufRuntimeVersion(
    _runtime_version.Domain.PUBLIC, 6, 31, 1, '', 'clouddrive.proto'
)
```

而本机实测 `pip install --dry-run` 会解析出 **protobuf 7.36.2**。若运行时版本校验失败，处理方式：锁定 `protobuf>=6.31.1,<7`（并同步确认 grpcio 可解析）。

---

## 2. 初始化与认证（真实签名）

```python
CloudDriveClient(address: str, options: Sequence[Tuple[str, Any]] | None = None)
# 默认 DEFAULT_CHANNEL_OPTIONS:
#   grpc.keepalive_time_ms=30000, grpc.keepalive_timeout_ms=10000,
#   grpc.keepalive_permit_without_calls=True, grpc.http2.max_pings_without_data=0

close() -> None                                  # 关闭 gRPC channel
authenticate(username: str, password: str) -> bool   # 内部 GetToken，成功则存 self.jwt_token
_create_authorized_metadata() -> List[tuple]     # 内部方法，构造 Bearer metadata
```

关键结论：

1. `authenticate()` **只返回 `bool`**，不返回 token 过期时间，也不抛业务异常（`success=False` 时返回 `False`）。token 过期后 SDK 不会自动续期，后续 RPC 表现为 `grpc.RpcError(UNAUTHENTICATED)`。
2. 适配层必须实现"捕获 `UNAUTHENTICATED` → 重新 `authenticate` → 重试一次"的闭环，不做臆测式定时刷新。
3. `get_system_info()` 标注为**免认证**，可用于区分"CD2 服务未启动"与"账号密码错误"。
4. 密码只作为入参传递，SDK 内部不落日志；但**本项目日志绝不能记录入参、metadata 或 token**。
5. `address` 形如 `"127.0.0.1:19798"`，与配置文件的 `clouddrive2.host` 完全对应。

---

## 3. 能力矩阵

| 功能 | SDK 对应方法 | 参数和返回值 | 是否支持 |
|---|---|---|---|
| 认证 | `authenticate` | `(username: str, password: str) -> bool` | 是 |
| 连接状态 / 系统信息 | `get_system_info` | `() -> CloudDriveSystemInfo(IsLogin, UserName, SystemReady, SystemMessage, hasError)` | 是（免认证） |
| 服务能力 | `get_service_capabilities` | `() -> ServiceCapabilities` | 是 |
| 目录列表 | `get_sub_files` | `(path: str, force_refresh: bool = False) -> Iterator[CloudDriveFile]` | 是（流式生成器，需自行物化 + 限量） |
| 文件搜索 | `get_search_results` | `(path, search_for, force_refresh=False, fuzzy_match=False, content_search=False) -> Iterator[CloudDriveFile]` | 是（内容检索依赖云盘 `canContentSearch`） |
| 文件 / 目录信息 | `find_file_by_path` | `(path: str) -> CloudDriveFile` | 是（不存在时的行为待真机验证） |
| 目录统计详情 | `get_file_detail_properties` | `(path: str) -> FileDetailProperties(totalFileCount, totalFolderCount, totalSize, isFaved, isShared, originalPath)` | 是 |
| 创建目录 | `create_folder` | `(parent_path: str, folder_name: str) -> CreateFolderResult(folderCreated, result)` | 是（**仅单层，无 mkdir -p**） |
| 移动 | `move_file` | `(the_file_paths: List[str], dest_path: str) -> FileOperationResult` | 是（**不支持指定冲突策略**） |
| 复制 | `copy_file` | `(the_file_paths: List[str], dest_path: str) -> FileOperationResult` | 是（**不支持指定冲突策略**） |
| 重命名 | `rename_file` / `rename_files` | `(file_path, new_name)` / `(renames: List[Tuple[str, str]]) -> FileOperationResult` | 是（超出 v1 范围，暂不开放） |
| 删除文件 / 目录 | `delete_file` / `delete_files` | `(file_path) -> FileOperationResult` / `(paths: List[str]) -> FileOperationResult` | 是（默认进回收站，前提是云盘支持） |
| 永久删除 | `delete_file_permanently` / `delete_files_permanently` | 同上 | 是（proto 注释：当前仅阿里云盘支持） |
| 存储空间 | `get_space_info` | `(path: str = "/") -> SpaceInfo(totalSpace, usedSpace, freeSpace)` | 是 |
| 任务总数 | `get_all_tasks_count` | `() -> GetAllTasksCountResult(downloadCount, uploadCount, copyTaskCount, hasUpdate, pushMessage)` | 是 |
| 下载任务 | `get_download_file_count` / `get_download_file_list` | `() -> GetDownloadFileListResult(globalBytesPerSecond, downloadFiles[...])` | 是 |
| 上传任务 | `get_upload_file_count` / `get_upload_file_list` | `(get_all=True, items_per_page=0, page_number=0) -> GetUploadFileListResult` | 是（**未暴露** proto 的 status / operatorType 过滤） |
| 复制 / 合并任务 | `get_copy_tasks` / `get_merge_tasks` | `() -> GetCopyTaskResult` / `GetMergeTasksResult` | 是 |
| 任务控制 | `cancel/pause/resume_upload_files(keys)`、`cancel_all_upload_files()` 等 | `() -> None` | 是（v1 不开放，仅查询） |
| **上传（本地 → 网盘）** | `create_file` + `write_to_file` + `close_file` | `create_file(parent_path, file_name) -> int fileHandle`；`write_to_file(file_handle, start_pos, data: bytes, close_file=False) -> int bytesWritten`；`close_file(file_handle) -> bool` | **支持，但只能分块写入**（SDK 无"上传本地文件"的一步到位方法） |
| 上传（服务端拉取通道） | `start_remote_upload` + `remote_upload_channel` + `remote_read_data` + `remote_hash_progress` | 见 §4 | 支持但需双向流并发，v1 不采用 |
| **下载（网盘 → 本地）** | `get_download_url` | `(path, preview=False, lazy_read=False, get_direct_url=True) -> DownloadUrlPathInfo` | **仅部分支持：SDK 只签发下载地址，没有"写入本地文件"的原语** |
| 目录树遍历 | `walk` | `(top, min_depth=0, max_depth=-1, refresh=False) -> Iterator[Tuple[str, CloudDriveFile]]` | 是 |
| 磁盘缓存规则 | `set_folder_disk_cache` / `remove_folder_disk_cache` / `list_disk_cache_folders` | 见 §4 | 是（超出 v1 范围） |

---

## 4. 已核实的完整方法清单

> 以下为 `CloudDriveClient` 的**全部**公开方法，本项目只允许调用这些方法。

### 生命周期与认证

```python
CloudDriveClient(address, options=None)
close() -> None
authenticate(username, password) -> bool
```

### 系统与能力

```python
get_system_info()                                  # 免认证 -> CloudDriveSystemInfo
get_service_capabilities()                         # -> ServiceCapabilities
```

### 文件与目录

```python
get_sub_files(path, force_refresh=False) -> Iterator[CloudDriveFile]
get_search_results(path, search_for, force_refresh=False, fuzzy_match=False, content_search=False) -> Iterator[CloudDriveFile]
find_file_by_path(path) -> CloudDriveFile
get_file_detail_properties(path) -> FileDetailProperties
get_space_info(path="/") -> SpaceInfo
get_cloud_memberships(path="/") -> CloudMemberships
create_folder(parent_path, folder_name) -> CreateFolderResult
create_encrypted_folder(parent_path, folder_name, password, save_password=True) -> CreateFolderResult
unlock_encrypted_file(path, password, permanent_unlock=False) -> FileOperationResult
lock_encrypted_file(path) -> FileOperationResult
delete_file(file_path) -> FileOperationResult
delete_file_permanently(file_path) -> FileOperationResult
delete_files(paths: List[str]) -> FileOperationResult
delete_files_permanently(paths: List[str]) -> FileOperationResult
rename_file(file_path, new_name) -> FileOperationResult
rename_files(renames: List[Tuple[str, str]]) -> FileOperationResult
move_file(the_file_paths: List[str], dest_path) -> FileOperationResult
copy_file(the_file_paths: List[str], dest_path) -> FileOperationResult
walk(top, min_depth=0, max_depth=-1, refresh=False) -> Iterator[Tuple[str, CloudDriveFile]]
```

### 上传（分块写入）

```python
create_file(parent_path, file_name) -> int          # fileHandle，<=0 表示失败
write_to_file(file_handle, start_pos, data: bytes, close_file=False) -> int   # bytesWritten
close_file(file_handle) -> bool
```

### 上传（远程拉取通道，v1 不采用）

```python
start_remote_upload(file_path, file_size, known_hashes=None, client_can_calculate_hashes=True)  # -> RemoteUploadStarted(upload_id)
remote_upload_channel(device_id="clouddrive2_client")     # 服务端推流
remote_read_data(upload_id, offset, length, data, is_last_chunk, lazy_read=False)
remote_upload_control_cancel(upload_id) -> None
remote_hash_progress(upload_id, bytes_hashed, total_bytes, hash_type, hash_value=None, block_hashes=None)
```

### 下载

```python
get_download_url(path, preview=False, lazy_read=False, get_direct_url=True) -> DownloadUrlPathInfo
# DownloadUrlPathInfo:
#   downloadUrlPath: str            # 含占位符 {SCHEME}/{HOST}/{PREVIEW} 的相对路径
#   expiresIn: Optional[int]        # 秒；None 表示不过期
#   directUrl: Optional[str]        # 直链，存在时优先于 downloadUrlPath
#   userAgent: Optional[str]        # 访问 directUrl 时需使用的 UA
#   additionalHeaders: map<str,str> # 访问 directUrl 时需附加的请求头
```

### 任务管理

```python
get_all_tasks_count() -> GetAllTasksCountResult
get_download_file_count() -> GetDownloadFileCountResult
get_download_file_list() -> GetDownloadFileListResult
get_upload_file_count() -> GetUploadFileCountResult
get_upload_file_list(get_all=True, items_per_page=0, page_number=0) -> GetUploadFileListResult
static upload_terminal_enums() -> Tuple[set[int], Optional[int]]   # 判断上传任务终态
cancel_all_upload_files() -> None
cancel_upload_files(keys: List[str]) -> None
pause_all_upload_files() -> None
pause_upload_files(keys: List[str]) -> None
resume_all_upload_files() -> None
resume_upload_files(keys: List[str]) -> None
get_copy_tasks() -> GetCopyTaskResult
get_merge_tasks() -> GetMergeTasksResult
cancel_merge_task(source_path, dest_path) -> None
cancel_copy_task(source_path, dest_path) -> None
pause_copy_task(source_path, dest_path, pause=True) -> None
restart_copy_task(source_path, dest_path) -> None
remove_completed_copy_tasks() -> None
remove_all_copy_tasks()
remove_copy_tasks(task_keys: List[str])
pause_all_copy_tasks(pause=True)
pause_copy_tasks(task_keys, pause=True)
resume_all_copy_tasks()
resume_copy_tasks(task_keys)
```

### 磁盘缓存

```python
set_folder_disk_cache(path, max_file_size=0, min_file_size=0, extension_filter_mode=0, extensions=None, enabled=True) -> None
remove_folder_disk_cache(path) -> None
list_disk_cache_folders() -> ListDiskCacheFoldersReply
local_create_folder(parent_folder, folder_name) -> LocalCreateFolderResult
```

---

## 5. proto 中存在但 SDK 未包装的能力（**本项目严禁调用**）

`clouddrive.proto` 的 `CloudDriveFileSrv` 服务还定义了下列 RPC，SDK **没有**提供对应封装。按项目约束，这类能力一律标记为"暂不支持"，不得通过 `client.stub` 直接调用：

- 账号体系：`Login`、`Register`、`SendConfirmEmail`、`ConfirmEmail`、`GetAccountStatus`、`SendResetAccountEmail`、`ResetAccount`、`GetApiTokenInfo`
- API 令牌管理：`CreateToken`、`ModifyToken`、`RemoveToken`、`ListTokens`（**注意**：本项目支持把已有令牌
  作为 Bearer 凭据使用，但这是复用 SDK 公开属性 `jwt_token` 的**实验特性**，不是调用上述 RPC；
  令牌的创建/吊销请仍在 CloudDrive2 客户端里完成）
- 双因素认证：`Check2FAStatus`、`Setup2FA`、`Enable2FA`、`Disable2FA`、`GetRecoveryCodes`、`RegenerateRecoveryCodes`、`LoginWith2FA`、`LoginWithThirdPartyAccount`
- 会话管理：`GetSessions`、`RevokeSession`、`RevokeOtherSessions`
- 离线下载：`AddOfflineFiles`、`RemoveOfflineFiles`、`ListOfflineFilesByPath`、`ListAllOfflineFiles`、`GetOfflineQuotaInfo`、`ClearOfflineFiles`、`RestartOfflineTask`
- 分享链接：`AddSharedLink` 及相关
- 挂载点管理、文件系统变更订阅、推送消息流、日志流
- 参数级能力缺口：
  - `ListSubFileRequest.checkExpires`（SDK 未透出）
  - `MoveFileRequest.conflictPolicy` / `CopyFileRequest.conflictPolicy`（Overwrite=0 / Rename=1 / Skip=2，**SDK 未透出**）
  - `GetUploadFileListRequest.statusFilter` / `operatorTypeFilter` / `filter`（SDK 未透出）

---

## 6. 影响架构设计的硬约束

1. **无异常类型体系**
   SDK 只抛 `grpc.RpcError`。适配层必须按 `grpc.StatusCode` 映射内部异常，并额外处理 `FileOperationResult.success == False` 这类"业务失败但不抛异常"的返回。

2. **返回值是 protobuf message**
   `CloudDriveFile` 有 40+ 字段，不能直接进 MCP 响应。适配层必须转成只含 AI 需要字段的 DTO。

3. **`get_sub_files` / `get_search_results` 是生成器**
   必须强制 `max_entries` 上限，否则大目录会撑爆 MCP 响应与模型上下文。

4. **move / copy 无法指定冲突策略**
   proto 里有 `conflictPolicy`，但 SDK 方法签名没透出，服务端默认行为未知（很可能是 Overwrite）。因此工具层必须先 `find_file_by_path` 预检目标是否存在，存在则拒绝。

5. **上传 / 下载都是"分块 + 自行管理"**
   上传：`create_file` → 1 MiB 分块 `write_to_file` → `close_file`；下载：`get_download_url` + HTTP 流式落盘。二者都必须常量内存。

6. **同步 SDK + 异步宿主**
   FastMCP 4.x 的 `@mcp.tool` 默认 `run_in_thread=True`，同步工具在线程池执行，不会阻塞事件循环；gRPC channel / stub 线程安全，唯一共享可变状态是 JWT，需加锁。

7. **无 TLS**
   `insecure_channel`，只适用于 `127.0.0.1` / 内网可信地址，文档中必须提示不要把 CD2 gRPC 端口暴露到公网。

---

## 7. 依赖与许可证分析

| 依赖 | 实测解析版本（Python 3.14） | 许可证 | 结论 |
|---|---|---|---|
| clouddrive2-client | 0.3.0 | MIT | 可用，锁定 `==0.3.0` |
| grpcio | 1.85.3 | Apache-2.0 | 可用 |
| protobuf | 7.36.2 | BSD-3-Clause | 需实测与 gencode 6.31.1 兼容，必要时 `<7` |
| fastmcp | 4.2.5 | Apache-2.0 | 可用，`requires-python >=3.11` |
| pydantic | 2.14.4 | MIT | 可用 |
| PyYAML | 6.0.3（本机已装） | MIT | 可用 |
| requests | 2.34.2（本机已装） | Apache-2.0 | 可用，用于流式下载 |
| pytest | 9.1.1（本机已装） | MIT | 可用 |

许可证结论：

- 全部三方依赖为 MIT / Apache-2.0 / BSD，**不会阻碍** AGPL-3.0-or-later 或闭源 Pro 的分发。
- 本项目自身的许可证**暂不定稿**，详见 `docs/LICENSE_DECISION.md`。

---

## 8. v1 功能清单

### 已实现（14 个 MCP Tool）

| Tool | 依赖的 SDK 方法 |
|---|---|
| `cd2_get_status` | `get_system_info`、`get_service_capabilities` |
| `cd2_get_system_info` | `get_system_info` |
| `cd2_list_files` | `get_sub_files` |
| `cd2_search_files` | `get_search_results` |
| `cd2_get_file_info` | `find_file_by_path`、`get_file_detail_properties` |
| `cd2_create_folder` | `create_folder`、`find_file_by_path` |
| `cd2_move_file` | `find_file_by_path`、`move_file` |
| `cd2_copy_file` | `find_file_by_path`、`copy_file` |
| `cd2_delete_file` | `find_file_by_path`、`delete_file`、`delete_file_permanently` |
| `cd2_upload_file` | `create_file`、`write_to_file`、`close_file` |
| `cd2_download_file` | `get_download_url`（+ `requests` 流式落盘） |
| `cd2_get_download_url` | `get_download_url` |
| `cd2_get_space_info` | `get_space_info` |
| `cd2_list_tasks` | `get_all_tasks_count`、`get_download_file_list`、`get_upload_file_list`、`get_copy_tasks` |

### 明确暂不支持（不提供虚假 Tool）

| 能力 | 原因 |
|---|---|
| 断点续传 | SDK 无对应封装 |
| 离线下载 / 磁力链接 | `AddOfflineFiles` 未包装 |
| 分享链接 | `AddSharedLink` 未包装 |
| 加密文件夹 | 有 SDK 方法，但 v1 不做（安全与交互复杂） |
| 任务取消 / 暂停 / 恢复 | SDK 支持，但破坏性操作风险高，v1 仅开放查询 |
| 全文 / 语义搜索 | 依赖云盘 `canContentSearch`，留给 Pro |
| 多 CD2 实例 | 留给 Pro |
| 重命名 | SDK 支持（`rename_file`），v1 未纳入 Tool 集，可用"移动"间接实现 |
| 磁盘缓存规则管理 | SDK 支持，超出 v1 范围 |

---

## 9. 待真机验证清单（阶段五执行）

| # | 验证项 | 影响 |
|---|---|---|
| 1 | `find_file_by_path` 对不存在路径：返回空对象还是抛 `NOT_FOUND` | 决定"存在性预检"的实现方式 |
| 2 | `delete_file` 删除非空目录：是否递归、是否报错 | 决定删除 Tool 的提示文案 |
| 3 | `move_file` / `copy_file` 目标同名时的服务端默认策略 | 决定冲突预检的严格程度 |
| 4 | `get_download_url` 返回的 `downloadUrlPath` 占位符拼接规则，以及是否需要额外 Authorization | 决定下载实现 |
| 5 | `directUrl` 是否普遍存在；`userAgent` / `additionalHeaders` 是否必需 | 决定直链分支可用率 |
| 6 | `create_file` / `write_to_file` 写云盘路径是否触发正常上传任务、`bytesWritten` 是否可能小于请求长度 | 决定上传实现的分块与校验 |
| 7 | `authenticate` 密码错误时返回 `False` 还是抛 `RpcError` | 决定认证错误分支 |
| 8 | protobuf 7 与 gencode 6.31.1 的运行时校验是否通过 | 决定是否锁 `protobuf<7` |
| 9 | `get_space_info("/")` 在未挂载云盘时的返回值 | 决定空间信息 Tool 的错误提示 |
