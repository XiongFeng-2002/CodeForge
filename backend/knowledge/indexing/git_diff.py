"""git 拉取式变更检测（无侵入：不改用户 hook，只读 git）。

策略：
- repo_path 是 git 工作树根（含 .git 或本身在 git 内）才走 git；
- HEAD 变化 → diff 旧 HEAD..新 HEAD 拿变更文件；
- 未提交/未跟踪的改动 → git diff HEAD + untracked 列表兜底（本地开发者常未提交）；
- 非 git / git 不可用 / 无提交 → 返回 mode=fallback，由调用方全扫指纹。
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class GitChanges:
    mode: str  # "git" | "fallback"
    head: str | None
    changed: list[str] | None  # None=需全扫；[]=无变化；否则为变更文件清单


def _run_git(repo_root: Path, *args: str) -> bytes | None:
    try:
        result = subprocess.run(
            ["git", "-C", str(repo_root), *args],
            capture_output=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return result.stdout if result.returncode == 0 else None


def _decode_nul_list(raw: bytes | None) -> list[str]:
    if not raw:
        return []
    return [
        item.decode("utf-8", errors="replace")
        for item in raw.split(b"\x00")
        if item
    ]


def detect_changes(repo_root: str | Path, last_head: str | None) -> GitChanges:
    """返回变更清单；无法使用 git 时由调用方回退到全目录扫描。"""
    root = Path(repo_root).expanduser().resolve()
    toplevel_raw = _run_git(root, "rev-parse", "--show-toplevel")
    if toplevel_raw is None:
        return GitChanges(mode="fallback", head=None, changed=None)
    toplevel = Path(toplevel_raw.decode("utf-8", errors="replace").strip()).resolve()
    if toplevel != root:
        # 注册的是 git 仓库的子目录：统一回退全扫，避免相对路径错位
        return GitChanges(mode="fallback", head=None, changed=None)

    head_raw = _run_git(root, "rev-parse", "HEAD")
    if head_raw is None:
        return GitChanges(mode="fallback", head=None, changed=None)
    head = head_raw.decode("utf-8").strip()

    changed: set[str] = set()
    if last_head and last_head != head:
        changed.update(
            _decode_nul_list(
                _run_git(root, "diff", "--name-only", "-z", last_head, head)
            )
        )
    # 工作区未提交改动（含暂存）+ 未跟踪文件（本地开发者常见未提交状态）
    changed.update(_decode_nul_list(_run_git(root, "diff", "--name-only", "-z", "HEAD")))
    changed.update(
        _decode_nul_list(_run_git(root, "ls-files", "--others", "--exclude-standard", "-z"))
    )
    return GitChanges(mode="git", head=head, changed=sorted(changed))


__all__ = ["GitChanges", "detect_changes"]
