"""仓库结构概览（corpus overview）：回答"仓库有哪些功能/模块"的聚合数据。

向量检索适合"定位某段代码"；"这个仓库有什么"需要全貌。概览由文件树 +
每个源文件的结构摘要（Python：docstring/类/函数名；Markdown：标题）组成，
供 repo_summary 工具/Agent 概览类问题使用。纯离线提取，不调模型。
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

from backend.knowledge.ingestion.scanner import SUPPORTED_SUFFIXES, iter_source_files

_MD_HEADING = re.compile(r"^#{1,4}\s+(.*)$")


def _python_structure(text: str) -> list[str]:
    """提取模块 docstring、类名、函数名，作为模块结构摘要。"""
    lines: list[str] = []
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return ["（语法错误，无法解析结构）"]
    module_doc = ast.get_docstring(tree)
    if module_doc:
        lines.append(f"模块说明：{module_doc.strip().splitlines()[0][:120]}")
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            lines.append(f"函数 {node.name}")
        elif isinstance(node, ast.ClassDef):
            lines.append(f"类 {node.name}")
    return lines


def _file_structure(rel_path: str, text: str) -> list[str]:
    suffix = rel_path.rsplit(".", 1)[-1].lower() if "." in rel_path else ""
    if suffix == "py":
        return _python_structure(text)
    if suffix in {"md", "markdown"}:
        headings = [
            match.group(1).strip()
            for line in text.splitlines()
            if (match := _MD_HEADING.match(line))
        ]
        return headings[:40]
    first_lines = [line.strip() for line in text.splitlines()[:5] if line.strip()]
    return first_lines[:3]


def build_repo_summary(repo_root: str | Path) -> dict:
    """生成仓库结构概览：文件树 + 各文件结构摘要 + 目录分布。"""
    root = Path(repo_root).expanduser().resolve()
    files = [
        path.relative_to(root).as_posix()
        for path in sorted(iter_source_files(root))
        if path.is_file()
    ]
    entries: list[dict] = []
    dir_counts: dict[str, int] = {}
    for rel in files:
        try:
            text = (root / rel).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        structure = _file_structure(rel, text)
        entries.append({"path": rel, "structure": structure})
        parent = rel.rsplit("/", 1)[0] if "/" in rel else "."
        dir_counts[parent] = dir_counts.get(parent, 0) + 1
    return {
        "files": files,
        "entries": entries,
        "dirs": [
            {"path": path, "files": count}
            for path, count in sorted(dir_counts.items())
        ],
    }


def format_repo_summary(summary: dict, max_entries: int = 60) -> str:
    """把概览格式化成给 LLM 的紧凑文本（目录分布 + 文件结构摘要）。"""
    lines = ["仓库结构概览："]
    dirs = summary.get("dirs") or []
    if dirs:
        lines.append("目录：" + ", ".join(f"{d['path']}({d['files']})" for d in dirs))
    for entry in (summary.get("entries") or [])[:max_entries]:
        structure = "；".join(entry.get("structure") or [])
        suffix = f"：{structure}" if structure else ""
        lines.append(f"- {entry['path']}{suffix}")
    if len(summary.get("entries") or []) > max_entries:
        lines.append(f"…（共 {len(summary['entries'])} 个文件，已截断）")
    return "\n".join(lines)


__all__ = ["SUPPORTED_SUFFIXES", "build_repo_summary", "format_repo_summary"]
