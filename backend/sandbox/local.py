"""本地沙箱（开发兜底）：用当前 venv 解释器直接 subprocess 执行。"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from backend.sandbox.base import ExecutionResult


class LocalSandbox:
    def run(self, workspace: str | Path, args: list[str], timeout: int = 60) -> ExecutionResult:
        argv = list(args)
        if argv and argv[0].lower() in {"python", "python3"}:
            argv[0] = sys.executable
        try:
            completed = subprocess.run(
                argv,
                cwd=str(workspace),
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
            return ExecutionResult(
                returncode=completed.returncode,
                output=(completed.stdout or completed.stderr)[-4000:],
            )
        except subprocess.TimeoutExpired:
            return ExecutionResult(returncode=124, output=f"执行超时（{timeout}s）", timed_out=True)
        except Exception as exc:  # noqa: BLE001 - 兜底
            return ExecutionResult(returncode=127, output=f"命令启动失败: {exc}")


__all__ = ["LocalSandbox"]
