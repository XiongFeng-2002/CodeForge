"""Sandbox 接口约定：在隔离工作区内执行命令，返回真实执行证据。"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol


class SandboxUnavailableError(RuntimeError):
    """要求容器隔离但沙箱不可用（守护进程未运行 / 镜像未构建）。

    约定：`SANDBOX_MODE=docker` 时**不做静默降级**——不可用即抛错，让任务
    明确失败，避免"以为是隔离验证、实际跑在本地"。
    """


@dataclass(frozen=True)
class ExecutionResult:
    returncode: int
    output: str
    timed_out: bool = False

    @property
    def passed(self) -> bool:
        return self.returncode == 0 and not self.timed_out


class Sandbox(Protocol):
    def run(self, workspace: str | Path, args: list[str], timeout: int = 60) -> ExecutionResult:
        """在工作区目录内执行命令（argv[0]=python 时按实现解析解释器）。"""
        ...


def sandbox_backend(sandbox) -> str:
    """返回沙箱执行后端标签（docker / local / 自定义类名），供事件审计记录。"""
    name = type(sandbox).__name__.lower()
    if "docker" in name:
        return "docker"
    if "local" in name:
        return "local"
    return name or "unknown"


__all__ = [
    "ExecutionResult",
    "Sandbox",
    "SandboxUnavailableError",
    "sandbox_backend",
]
