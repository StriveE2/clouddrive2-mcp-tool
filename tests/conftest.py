"""pytest 公共夹具：一个内存版 CloudDrive2 SDK 替身。

设计原则：
- **只模拟 clouddrive2-client 的真实方法签名与返回结构**（protobuf message 用
  ``SimpleNamespace`` 等价替代），不模拟 CD2 的业务规则；
- 生成器（``get_sub_files`` / ``get_search_results``）保持惰性，异常在迭代时抛，
  与 SDK 真实行为一致；
- 提供可注入的故障点（认证失败、UNAUTHENTICATED、写入短写），用于验证异常翻译。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Iterator

import grpc
import pytest

from cd2_assistant.adapters.cd2_adapter import CD2Adapter
from cd2_assistant.config import AppConfig, CloudDrive2Config
from cd2_assistant.core.client_manager import ClientManager


class FakeRpcError(grpc.RpcError):
    """构造可控 StatusCode 的 RpcError。"""

    def __init__(self, code: grpc.StatusCode, details: str = "") -> None:
        super().__init__(details)
        self._code = code
        self._details = details

    def code(self) -> grpc.StatusCode:  # type: ignore[override]
        return self._code

    def details(self) -> str:  # type: ignore[override]
        return self._details

    def __str__(self) -> str:
        return f"<FakeRpcError {self._code.name}: {self._details}>"


@dataclass
class FakeNode:
    """内存文件树中的节点。"""

    path: str
    is_dir: bool
    size: int = 0


def parent_path(path: str) -> str:
    if path == "/":
        return ""
    head, _, _ = path.rpartition("/")
    return head or "/"


def child_path(parent: str, name: str) -> str:
    return f"/{name}" if parent == "/" else f"{parent}/{name}"


class FakeCloudDriveClient:
    """clouddrive2-client 的内存替身，实现本项目实际用到的全部方法。"""

    def __init__(self) -> None:
        self.files: dict[str, FakeNode] = {
            "/": FakeNode("/", True),
            "/115": FakeNode("/115", True),
            "/115/电影": FakeNode("/115/电影", True),
            "/115/电影/流浪地球.mkv": FakeNode("/115/电影/流浪地球.mkv", False, 2048),
            "/115/文档": FakeNode("/115/文档", True),
            "/115/文档/说明.txt": FakeNode("/115/文档/说明.txt", False, 128),
        }
        self.authenticated: bool | None = None
        self.auth_calls = 0
        self.auth_result = True
        self.jwt_token: str | None = None
        self.closed = False
        self.calls: list[str] = []

        # 故障注入
        self.expire_next_call = False
        self.expire_always = False
        self.fail_code: grpc.StatusCode | None = None
        self.short_write = False
        self.use_direct_url = True
        self.can_delete_permanently = True
        self.can_search = True
        self.upload_chunks: list[bytes] = []
        self.closed_handles: list[int] = []
        # 模拟 CD2 1.1.3 的真实行为：有 totalCount 但明细为空
        self.upload_list_without_details = False
        # 服务级 RPC（SDK 未封装，仅 proto 提供）
        self.restarted = 0
        self.stub = SimpleNamespace(RestartService=self._restart_service)

    # ---------------------------------------------------------- 服务级 RPC

    def _create_authorized_metadata(self) -> list[tuple[str, str]]:
        return [("authorization", f"Bearer {self.jwt_token or ''}")]

    def _restart_service(self, request: object, metadata: object = None) -> None:
        del request, metadata
        self.restarted += 1
        self.calls.append("restart_service")

    # ---------------------------------------------------------- 生命周期

    def close(self) -> None:
        self.closed = True

    def authenticate(self, username: str, password: str) -> bool:
        self.calls.append("authenticate")
        self.auth_calls += 1
        if not self.auth_result:
            return False
        self.authenticated = True
        return True

    # ---------------------------------------------------------- 内部工具

    def _check_faults(self) -> None:
        if self.fail_code is not None:
            code, self.fail_code = self.fail_code, None
            raise FakeRpcError(code, "injected failure")
        if self.expire_next_call:
            self.expire_next_call = False
            raise FakeRpcError(grpc.StatusCode.UNAUTHENTICATED, "token expired")
        if self.expire_always:
            raise FakeRpcError(grpc.StatusCode.UNAUTHENTICATED, "token expired")

    def _message(self, node: FakeNode) -> SimpleNamespace:
        name = node.path.rstrip("/").rpartition("/")[2]
        return SimpleNamespace(
            id=f"id:{node.path}",
            name=name,
            fullPathName=node.path,
            size=node.size,
            fileType=0 if node.is_dir else 1,
            isDirectory=node.is_dir,
            isCloudRoot=node.path.count("/") == 1,
            isForbidden=False,
            canDeletePermanently=False if node.is_dir else self.can_delete_permanently,
            canSearch=self.can_search,
            createTime=None,
            writeTime=None,
        )

    def _children(self, path: str) -> list[FakeNode]:
        return [node for node in self.files.values() if parent_path(node.path) == path]

    # ---------------------------------------------------------- 系统

    def get_system_info(self) -> SimpleNamespace:
        self.calls.append("get_system_info")
        self._check_faults()
        return SimpleNamespace(
            IsLogin=True,
            UserName="tester",
            SystemReady=True,
            SystemMessage="",
            hasError=False,
        )

    def get_service_capabilities(self) -> SimpleNamespace:
        self.calls.append("get_service_capabilities")
        self._check_faults()
        return SimpleNamespace(canRestart=True, canUpdate=False)

    # ---------------------------------------------------------- 目录与搜索

    def get_sub_files(
        self, path: str, force_refresh: bool = False
    ) -> Iterator[SimpleNamespace]:
        self.calls.append(f"get_sub_files:{path}")
        self._check_faults()
        node = self.files.get(path)
        if node is None:
            raise FakeRpcError(grpc.StatusCode.NOT_FOUND, f"path not found: {path}")
        if not node.is_dir:
            raise FakeRpcError(grpc.StatusCode.INVALID_ARGUMENT, f"not a directory: {path}")
        for child in self._children(path):
            yield self._message(child)

    def get_search_results(
        self,
        path: str,
        search_for: str,
        force_refresh: bool = False,
        fuzzy_match: bool = False,
        content_search: bool = False,
    ) -> Iterator[SimpleNamespace]:
        self.calls.append(f"get_search_results:{path}:{search_for}")
        self._check_faults()
        if path not in self.files:
            raise FakeRpcError(grpc.StatusCode.NOT_FOUND, f"path not found: {path}")
        prefix = path.rstrip("/") + "/"
        for node in sorted(self.files.values(), key=lambda item: item.path):
            if not node.path.startswith(prefix):
                continue
            if search_for in node.path.rpartition("/")[2]:
                yield self._message(node)

    def find_file_by_path(self, path: str) -> SimpleNamespace:
        self.calls.append(f"find_file_by_path:{path}")
        self._check_faults()
        node = self.files.get(path)
        if node is None:
            return SimpleNamespace()  # 真实 SDK 对不存在路径可能返回空 message
        return self._message(node)

    def get_file_detail_properties(self, path: str) -> SimpleNamespace:
        self.calls.append(f"get_file_detail_properties:{path}")
        self._check_faults()
        if path not in self.files:
            raise FakeRpcError(grpc.StatusCode.NOT_FOUND, path)
        children = [node for node in self.files.values() if node.path.startswith(path + "/")]
        return SimpleNamespace(
            totalFileCount=sum(1 for node in children if not node.is_dir),
            totalFolderCount=sum(1 for node in children if node.is_dir),
            totalSize=sum(node.size for node in children),
            isFaved=False,
            isShared=False,
            originalPath="",
        )

    # ---------------------------------------------------------- 写操作

    def create_folder(self, parent_path_: str, folder_name: str) -> SimpleNamespace:
        self.calls.append(f"create_folder:{parent_path_}/{folder_name}")
        self._check_faults()
        target = child_path(parent_path_, folder_name)
        if target in self.files:
            return SimpleNamespace(
                folderCreated=SimpleNamespace(),
                result=SimpleNamespace(success=False, errorMessage="folder already exists"),
            )
        self.files[target] = FakeNode(target, True)
        return SimpleNamespace(
            folderCreated=self._message(self.files[target]),
            result=SimpleNamespace(success=True, errorMessage=""),
        )

    def _remove_tree(self, path: str) -> None:
        for key in [key for key in self.files if key == path or key.startswith(path + "/")]:
            del self.files[key]

    def delete_file(self, file_path: str) -> SimpleNamespace:
        self.calls.append(f"delete_file:{file_path}")
        self._check_faults()
        if file_path not in self.files:
            return SimpleNamespace(success=False, errorMessage="file not found", resultFilePaths=[])
        self._remove_tree(file_path)
        return SimpleNamespace(success=True, errorMessage="", resultFilePaths=[])

    def delete_file_permanently(self, file_path: str) -> SimpleNamespace:
        self.calls.append(f"delete_file_permanently:{file_path}")
        self._check_faults()
        if file_path not in self.files:
            return SimpleNamespace(success=False, errorMessage="file not found", resultFilePaths=[])
        self._remove_tree(file_path)
        return SimpleNamespace(success=True, errorMessage="", resultFilePaths=[])

    def delete_files(self, file_paths: list[str]) -> SimpleNamespace:
        self.calls.append(f"delete_files:{len(file_paths)}")
        self._check_faults()
        removed: list[str] = []
        for path in file_paths:
            if path in self.files:
                self._remove_tree(path)
                removed.append(path)
        return SimpleNamespace(success=True, errorMessage="", resultFilePaths=removed)

    def delete_files_permanently(self, file_paths: list[str]) -> SimpleNamespace:
        self.calls.append(f"delete_files_permanently:{len(file_paths)}")
        self._check_faults()
        removed: list[str] = []
        for path in file_paths:
            if path in self.files:
                self._remove_tree(path)
                removed.append(path)
        return SimpleNamespace(success=True, errorMessage="", resultFilePaths=removed)

    def move_file(self, the_file_paths: list[str], dest_path: str) -> SimpleNamespace:
        self.calls.append(f"move_file:{the_file_paths}->{dest_path}")
        self._check_faults()
        results: list[str] = []
        for source in the_file_paths:
            node = self.files.pop(source, None)
            if node is None:
                continue
            target = child_path(dest_path, node.path.rpartition("/")[2])
            self.files[target] = FakeNode(target, node.is_dir, node.size)
            for key in [key for key in self.files if key.startswith(source + "/")]:
                moved = target + key[len(source) :]
                self.files[moved] = FakeNode(moved, self.files[key].is_dir, self.files[key].size)
                del self.files[key]
            results.append(target)
        return SimpleNamespace(success=True, errorMessage="", resultFilePaths=results)

    def copy_file(self, the_file_paths: list[str], dest_path: str) -> SimpleNamespace:
        self.calls.append(f"copy_file:{the_file_paths}->{dest_path}")
        self._check_faults()
        results: list[str] = []
        for source in the_file_paths:
            node = self.files.get(source)
            if node is None:
                continue
            target = child_path(dest_path, node.path.rpartition("/")[2])
            self.files[target] = FakeNode(target, node.is_dir, node.size)
            results.append(target)
        return SimpleNamespace(success=True, errorMessage="", resultFilePaths=results)

    # ---------------------------------------------------------- 空间与任务

    def get_space_info(self, path: str = "/") -> SimpleNamespace:
        self.calls.append(f"get_space_info:{path}")
        self._check_faults()
        return SimpleNamespace(totalSpace=10_000, usedSpace=2_500, freeSpace=7_500)

    def get_all_tasks_count(self) -> SimpleNamespace:
        self.calls.append("get_all_tasks_count")
        self._check_faults()
        return SimpleNamespace(
            downloadCount=1,
            uploadCount=1,
            copyTaskCount=0,
            hasUpdate=False,
            pushMessage=SimpleNamespace(clouddriveVersion="0.9.0"),
        )

    def get_download_file_list(self) -> SimpleNamespace:
        self.calls.append("get_download_file_list")
        self._check_faults()
        return SimpleNamespace(
            globalBytesPerSecond=1024.0,
            downloadFiles=[
                SimpleNamespace(
                    filePath="/115/电影/流浪地球.mkv",
                    fileLength=2048,
                    downloadThreadCount=4,
                    detailDownloadInfo="已下载 50%",
                    lastDownloadError="",
                    bytesPerSecond=512.0,
                )
            ],
        )

    def get_upload_file_list(
        self, get_all: bool = True, items_per_page: int = 0, page_number: int = 0
    ) -> SimpleNamespace:
        self.calls.append("get_upload_file_list")
        self._check_faults()
        if self.upload_list_without_details:
            return SimpleNamespace(
                totalCount=2537,
                globalBytesPerSecond=0.0,
                totalBytes=0,
                finishedBytes=0,
                uploadFiles=[],
            )
        return SimpleNamespace(
            totalCount=1,
            globalBytesPerSecond=0.0,
            totalBytes=1024,
            finishedBytes=512,
            uploadFiles=[
                SimpleNamespace(
                    key="upload-1",
                    destPath="/115/文档/说明.txt",
                    size=1024,
                    transferedBytes=512,
                    status="Transfer",
                    errorMessage="",
                    operatorType=0,
                    statusEnum=3,
                )
            ],
        )

    def get_copy_tasks(self) -> SimpleNamespace:
        self.calls.append("get_copy_tasks")
        self._check_faults()
        return SimpleNamespace(
            copyTasks=[
                SimpleNamespace(
                    sourcePath="/115/电影",
                    destPath="/115/备份",
                    status=1,
                    paused=False,
                    totalFiles=3,
                    uploadedFiles=1,
                    failedFiles=0,
                    totalBytes=4096,
                    uploadedBytes=1024,
                    errors=[],
                )
            ]
        )

    # ---------------------------------------------------------- 下载

    def get_download_url(self, path: str) -> SimpleNamespace:
        self.calls.append(f"get_download_url:{path}")
        self._check_faults()
        if path not in self.files:
            raise FakeRpcError(grpc.StatusCode.NOT_FOUND, path)
        if self.use_direct_url:
            return SimpleNamespace(
                directUrl=f"http://cdn.local/{path.lstrip('/')}",
                downloadUrlPath="",
                expiresIn=600,
                userAgent="CD2-UA",
                additionalHeaders={"X-Cloud": "115"},
            )
        return SimpleNamespace(
            directUrl="",
            downloadUrlPath=f"/static/{{SCHEME}}/{{HOST}}/{{PREVIEW}}{path}",
            expiresIn=None,
            userAgent="",
            additionalHeaders={},
        )

    # ---------------------------------------------------------- 上传（句柄写入）

    def create_file(self, parent_path_: str, file_name: str) -> int:
        self.calls.append(f"create_file:{parent_path_}/{file_name}")
        self._check_faults()
        self._pending = {
            "parent": parent_path_,
            "name": file_name,
            "buffer": bytearray(),
        }
        return 1001

    def write_to_file(
        self, file_handle: int, start_pos: int, data: bytes, close_file: bool = False
    ) -> int:
        self.calls.append(f"write_to_file:{file_handle}:{start_pos}:{len(data)}")
        self._check_faults()
        pending = getattr(self, "_pending", None)
        if pending is None:
            return 0
        if self.short_write:
            return max(0, len(data) - 1)
        self.upload_chunks.append(bytes(data))
        if len(pending["buffer"]) < start_pos:
            pending["buffer"].extend(b"\x00" * (start_pos - len(pending["buffer"])))
        pending["buffer"][start_pos : start_pos + len(data)] = data
        return len(data)

    def close_file(self, file_handle: int) -> bool:
        self.calls.append(f"close_file:{file_handle}")
        self.closed_handles.append(file_handle)
        pending = getattr(self, "_pending", None)
        if pending is None:
            return False
        target = child_path(pending["parent"], pending["name"])
        self.files[target] = FakeNode(target, False, len(pending["buffer"]))
        self._pending = None
        return True


# ---------------------------------------------------------------- 夹具


@pytest.fixture()
def fake_client() -> FakeCloudDriveClient:
    return FakeCloudDriveClient()


@pytest.fixture()
def cd2_config() -> CloudDrive2Config:
    return CloudDrive2Config(
        host="127.0.0.1:19798",
        username="admin",
        password="secret",  # type: ignore[arg-type]  # Pydantic 会转 SecretStr
        timeout_seconds=5,
    )


@pytest.fixture()
def manager(cd2_config: CloudDrive2Config, fake_client: FakeCloudDriveClient) -> ClientManager:
    return ClientManager(cd2_config, client_factory=lambda address: fake_client)


@pytest.fixture()
def adapter(manager: ClientManager) -> CD2Adapter:
    return CD2Adapter(
        manager,
        chunk_size=64 * 1024,
        max_list_entries=10,
        http_timeout=2,
    )


@pytest.fixture()
def app_config(tmp_path: Path) -> AppConfig:
    base = AppConfig()
    transfer = base.transfer.model_copy(
        update={
            "download_dir": tmp_path / "downloads",
            "chunk_size": 64 * 1024,
            "max_list_entries": 10,
            "overwrite": False,
        }
    )
    return base.model_copy(update={"transfer": transfer})
