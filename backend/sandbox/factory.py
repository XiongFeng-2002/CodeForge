"""沙箱工厂：默认 docker（容器隔离）；local 必须显式选择且不提供隔离。

安全约定（2026-09-15 起）：
- `mode=docker` 时**不静默降级**——Docker 守护进程不可用或镜像不存在时直接抛
  `SandboxUnavailableError`，任务失败并给出可操作的报错，避免"以为是隔离验证、
  实际跑在本地"；
- `mode=local` 视为开发/测试形态：明确打 warning，其验证结果不得作为隔离证据。
"""

from __future__ import annotations

import logging
import shutil
import subprocess

from backend.sandbox.base import Sandbox, SandboxUnavailableError
from backend.sandbox.docker import DockerSandbox
from backend.sandbox.local import LocalSandbox

logger = logging.getLogger(__name__)


def _docker_available() -> bool:
    if shutil.which("docker") is None:
        return False
    try:
        result = subprocess.run(
            ["docker", "info"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        return result.returncode == 0
    except Exception:  # noqa: BLE001
        return False


def _image_available(image: str) -> bool:
    """镜像预检：不存在时提前报错，而不是等到第一次验证才失败。"""
    try:
        import docker

        client = docker.from_env()
        client.images.get(image)
        return True
    except Exception:  # noqa: BLE001 - 任何查询失败都按"不可用"处理
        return False


def create_sandbox(
    mode: str = "docker",
    image: str = "codeforge-sandbox:latest",
    *,
    memory_mb: int = 512,
    cpus: float = 1.0,
    network_disabled: bool = True,
) -> Sandbox:
    """构造沙箱；docker 不可用时抛错，不做静默回退。"""
    if mode != "docker":
        logger.warning(
            "SANDBOX_MODE=%s：代码验证未使用独立容器隔离"
            "（仅限开发/测试，结果不得作为隔离验证证据）",
            mode,
        )
        return LocalSandbox()
    if not _docker_available():
        raise SandboxUnavailableError(
            "SANDBOX_MODE=docker 但 Docker 守护进程不可用：请启动 Docker 后重试；"
            "确需无隔离运行请显式设置 SANDBOX_MODE=local（结果不作为隔离证据）。"
        )
    if not _image_available(image):
        raise SandboxUnavailableError(
            f"沙箱镜像不存在：{image}。请先构建：docker build -t {image} infra/sandbox"
        )
    return DockerSandbox(
        image=image,
        memory_mb=memory_mb,
        cpus=cpus,
        network_disabled=network_disabled,
    )


__all__ = ["create_sandbox"]
