"""仓库文件扫描：忽略无关目录 + 支持的后缀白名单（从 Codebase_RAG 思路迁移）。"""

from __future__ import annotations

from pathlib import Path

IGNORED_NAMES = {
    ".git",
    ".venv",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".tox",
    ".rag_index",
    ".chroma",
    ".workspaces",
    "__pycache__",
    "node_modules",
    "dist",
    "build",
    ".pytest_tmp",
}

SUPPORTED_SUFFIXES = {
    ".py",
    ".md",
    ".txt",
    ".toml",
    ".yaml",
    ".yml",
    ".json",
    ".rst",
}


def iter_source_files(repo_root: str | Path) -> list[Path]:
    """返回支持后缀的源文件（排序、按相对路径去重）。"""
    root = Path(repo_root).expanduser().resolve()
    files: list[Path] = []
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root)
        if any(part in IGNORED_NAMES or part.endswith(".egg-info") for part in relative.parts):
            continue
        if path.is_file() and path.suffix.lower() in SUPPORTED_SUFFIXES:
            files.append(path)
    return files


__all__ = ["IGNORED_NAMES", "SUPPORTED_SUFFIXES", "iter_source_files"]
