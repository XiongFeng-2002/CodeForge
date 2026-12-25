"""行级切块：按容量边界切分，块尾保留重叠行防止语义截断（通用兜底实现）。

结构感知切块（Python AST / Markdown 标题）见 structural_chunker.py；
调用方（索引引擎）通过统一入口 chunk_text 选择实现，不感知差异。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass


@dataclass(frozen=True)
class Chunk:
    rel_path: str
    start_line: int
    end_line: int
    text: str


def chunk_lines(
    rel_path: str,
    lines: Sequence[str],
    *,
    base_line: int = 1,
    max_chars: int = 800,
    overlap_chars: int = 100,
) -> list[Chunk]:
    if not lines:
        return []
    chunks: list[Chunk] = []
    buffer: list[str] = []
    size = 0
    start_line = base_line

    for offset, line in enumerate(lines):
        line_no = base_line + offset
        add = len(line) + 1
        if buffer and size + add > max_chars:
            chunks.append(Chunk(rel_path, start_line, line_no - 1, "\n".join(buffer)))
            overlap: list[str] = []
            overlap_size = 0
            for tail_line in reversed(buffer):
                tail_add = len(tail_line) + 1
                if overlap_size + tail_add > overlap_chars:
                    break
                overlap.append(tail_line)
                overlap_size += tail_add
            overlap.reverse()
            buffer = overlap
            size = overlap_size
            start_line = line_no - len(overlap)
        buffer.append(line)
        size += add

    if buffer:
        chunks.append(Chunk(rel_path, start_line, base_line + len(lines) - 1, "\n".join(buffer)))
    return chunks


def chunk_source_text(
    rel_path: str,
    text: str,
    max_chars: int = 800,
    overlap_chars: int = 100,
) -> list[Chunk]:
    """通用行级切块（保留给无结构后缀文件与显式调用）。"""
    return chunk_lines(
        rel_path,
        text.splitlines() or [""],
        max_chars=max_chars,
        overlap_chars=overlap_chars,
    )


__all__ = ["Chunk", "chunk_lines", "chunk_source_text"]
