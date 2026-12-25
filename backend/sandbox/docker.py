"""Docker 沙箱（docker-py）：容器作为受管资源——身份标签 / 超时 kill / 用完移除 / 孤儿回收。"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import docker

from backend.sandbox.base import ExecutionResult, SandboxUnavailableError

LABEL_KEY = "codeforge.sandbox"


class DockerSandbox:
    """容器生命周期：detach 创建（带标签）→ 轮询退出 → 超时 kill → 移除。

    cleanup_orphans() 用于服务启动时回收崩溃残留的容器（按标签过滤）。
    """

    def __init__(
        self,
        image: str = "codeforge-sandbox:latest",
        *,
        memory_mb: int = 512,
        cpus: float = 1.0,
        network_disabled: bool = True,
    ) -> None:
        self.image = image
        self.memory_mb = memory_mb
        self.cpus = cpus
        self.network_disabled = network_disabled

    def run(self, workspace: str | Path, args: list[str], timeout: int = 60) -> ExecutionResult:
        client = docker.from_env()
        container: Any = None
        try:
            container = client.containers.run(
                self.image,
                args,
                detach=True,
                working_dir="/workspace",
                volumes={
                    str(Path(workspace).resolve()): {"bind": "/workspace", "mode": "rw"}
                },
                labels={LABEL_KEY: "true"},
                mem_limit=f"{self.memory_mb}m",
                nano_cpus=int(self.cpus * 1_000_000_000),
                network_disabled=self.network_disabled,
            )

            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                container.reload()
                if container.status == "exited":
                    break
                time.sleep(0.2)
            else:
                container.kill()
                output = self._logs(container)
                container.remove(force=True)
                return ExecutionResult(
                    returncode=124,
                    output=f"容器执行超时（{timeout}s），已 kill 并移除\n{output[-3000:]}",
                    timed_out=True,
                )

            exit_code = int(container.attrs["State"]["ExitCode"])
            output = self._logs(container)
            container.remove(force=True)
            return ExecutionResult(returncode=exit_code, output=output[-4000:])
        except docker.errors.ImageNotFound as exc:
            if container is not None:
                try:
                    container.remove(force=True)
                except Exception:  # noqa: BLE001, S110 - 清理失败忽略
                    pass
            raise SandboxUnavailableError(
                f"沙箱镜像不存在：{self.image}。请先构建："
                f"docker build -t {self.image} infra/sandbox"
            ) from exc
        except Exception as exc:  # noqa: BLE001 - 兜底：尽力清理容器
            if container is not None:
                try:
                    container.remove(force=True)
                except Exception:  # noqa: BLE001, S110 - 清理失败忽略
                    pass
            return ExecutionResult(returncode=127, output=f"Docker 执行失败: {exc}")

    def cleanup_orphans(self) -> int:
        """回收崩溃残留容器：按标签列出并 kill + remove。返回清理数量。"""
        client = docker.from_env()
        removed = 0
        for container in client.containers.list(all=True, filters={"label": LABEL_KEY}):
            try:
                container.kill()
            except docker.errors.NotFound:
                pass
            except docker.errors.APIError:
                pass  # 已停止的容器 kill 会报错，忽略
            try:
                container.remove(force=True)
                removed += 1
            except docker.errors.NotFound:
                pass
        return removed

    @staticmethod
    def _logs(container: Any) -> str:
        try:
            raw = container.logs(stdout=True, stderr=True)
            return (raw or b"").decode("utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            return ""


__all__ = ["DockerSandbox"]
