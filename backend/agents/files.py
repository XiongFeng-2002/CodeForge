"""LLM 输出文件块解析：=== FILE: path === 内容 格式。"""

from __future__ import annotations

import re

FILE_BLOCK_RE = re.compile(
    r"^=== FILE:\s*(.+?)\s*===\s*\n(.*?)(?=^=== FILE:|\Z)",
    re.MULTILINE | re.DOTALL,
)


def parse_file_blocks(text: str) -> list[tuple[str, str]]:
    """解析 LLM 输出的多文件块，返回 [(相对路径, 内容)]。"""
    blocks: list[tuple[str, str]] = []
    for match in FILE_BLOCK_RE.finditer(text or ""):
        relative_path = match.group(1).strip()
        content = _strip_markdown_fence(match.group(2))
        if relative_path and not relative_path.startswith(("/", "\\")):
            blocks.append((relative_path, content))
    return blocks


def _strip_markdown_fence(content: str) -> str:
    """LLM 常把代码包在 ```python ... ``` 围栏里，写文件前剥掉。"""
    lines = content.splitlines()
    if lines and lines[0].strip().startswith("```"):
        lines = lines[1:]
    if lines and lines[-1].strip() == "```":
        lines = lines[:-1]
    return "\n".join(lines).rstrip()


__all__ = ["_strip_markdown_fence", "parse_file_blocks"]
