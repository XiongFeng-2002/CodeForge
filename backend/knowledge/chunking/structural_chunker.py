"""结构感知切块：Python AST / Markdown 标题 / 段落与代码围栏。

设计口径：
- Python：模块头/顶层语句成块；顶层函数独立；类采用混合策略——整体体积小
  时整类一块（保留上下文），大类拆为“类头块 + 方法块”；装饰器随其修饰的
  定义归属（ast.lineno 从 def 开始，需回看 decorator_list）；
- Markdown：先按 h1-h3 分段，段内再按空行/段落切分，代码围栏（```/~~~）
  内部不因空行断开；
- 其余文本：先按空行段落切分，段落超长才退化为行窗口；
- 所有单元超长时仍由 chunk_lines 行窗口兜底，避免无限大块。
"""

from __future__ import annotations

import ast
import re

from backend.knowledge.chunking.text_chunker import Chunk, chunk_lines

_HEADING_RE = re.compile(r"^(#{1,3})\s+(.*)$")
_FENCE_START_RE = re.compile(r"^\s*(```|~~~)")


def _fill_coverage(sections: list[tuple[int, int]], total_lines: int) -> list[tuple[int, int]]:
    """把区间列表连续覆盖到整个文件：空隙归前一区间，首尾收口。"""
    if not sections:
        return [(1, total_lines)] if total_lines >= 1 else []
    filled: list[tuple[int, int]] = []
    if sections[0][0] > 1:
        filled.append((1, sections[0][0] - 1))
    for start, end in sections:
        if filled and start > filled[-1][1] + 1:
            prev_start, _ = filled[-1]
            filled[-1] = (prev_start, start - 1)
        filled.append((start, end))
    if filled and filled[-1][1] < total_lines:
        prev_start, _ = filled[-1]
        filled[-1] = (prev_start, total_lines)
    return filled


def _blank_split(
    lines: list[str],
    lo: int,
    hi: int,
    *,
    fence_aware: bool = False,
) -> list[tuple[int, int]]:
    """按空行切块区间；单个空行收尾进前一块，纯空行区间丢弃。

    fence_aware=True 时 Markdown 代码围栏内部的空行不触发切分。
    """
    units: list[tuple[int, int]] = []
    start = lo
    in_fence = False
    for index in range(lo, hi + 1):
        line = lines[index - 1]
        stripped = line.strip()
        if fence_aware:
            if not in_fence and _FENCE_START_RE.match(line):
                in_fence = True
            elif in_fence and stripped.startswith(("```", "~~~")):
                in_fence = False
        if not in_fence and not stripped:
            if index > start:
                units.append((start, index))
            start = index + 1
    if start <= hi:
        units.append((start, hi))
    return units


def _chunk_sections(
    rel_path: str,
    lines: list[str],
    sections: list[tuple[int, int]],
    *,
    max_chars: int,
    overlap_chars: int,
) -> list[Chunk]:
    chunks: list[Chunk] = []
    for start, end in sections:
        if start < 1 or end > len(lines):
            continue
        chunks.extend(
            chunk_lines(
                rel_path,
                lines[start - 1 : end],
                base_line=start,
                max_chars=max_chars,
                overlap_chars=overlap_chars,
            )
        )
    return chunks


def _node_start(node: ast.AST) -> int:
    """定义起始行：带装饰器时回看到 decorator 首行。"""
    decorators = getattr(node, "decorator_list", None)
    if decorators:
        return min(node.lineno, decorators[0].lineno)
    return node.lineno


def _class_ranges(
    node: ast.ClassDef,
    lines: list[str],
    max_chars: int,
) -> list[tuple[int, int]]:
    """类区间：小类整块；大类 = 类头 + 直接方法（各自独立）+ 类级语句。"""
    start = _node_start(node)
    end = node.end_lineno
    methods = [
        statement
        for statement in node.body
        if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef))
    ]
    size = sum(len(line) + 1 for line in lines[start - 1 : end])
    if not methods or size <= max_chars:
        return [(start, end)]

    ranges: list[tuple[int, int]] = []
    plain: list[ast.stmt] = []
    seen_method = False
    header_end = start - 1
    for statement in node.body:
        if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if not seen_method:
                # 类头 = 类定义行 + 方法前的 docstring/属性，直到第一个方法
                header_end = (
                    plain[-1].end_lineno if plain else _node_start(statement) - 1
                )
                ranges.append((start, max(start, header_end)))
                plain.clear()
                seen_method = True
            else:
                if plain:
                    ranges.append((plain[0].lineno, plain[-1].end_lineno))
                    plain.clear()
            ranges.append((_node_start(statement), statement.end_lineno))
        else:
            plain.append(statement)
    if plain:
        if seen_method:
            ranges.append((plain[0].lineno, plain[-1].end_lineno))
        else:
            ranges.append((start, plain[-1].end_lineno))

    if not ranges:
        return [(start, end)]
    ranges.sort()
    return ranges


def _python_sections(text: str, max_chars: int) -> list[tuple[int, int]] | None:
    """Python 结构区间；语法错误返回 None 由调用方走兜底。"""
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return None
    lines = text.splitlines() or [""]

    ranges: list[tuple[int, int]] = []
    plain: list[ast.stmt] = []

    def flush_plain() -> None:
        if plain:
            ranges.append((plain[0].lineno, plain[-1].end_lineno))
            plain.clear()

    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            flush_plain()
            ranges.append((_node_start(node), node.end_lineno))
        elif isinstance(node, ast.ClassDef):
            flush_plain()
            ranges.extend(_class_ranges(node, lines, max_chars))
        else:
            plain.append(node)
    flush_plain()

    return _fill_coverage(ranges, len(lines))


def _markdown_sections(text: str) -> list[tuple[int, int]]:
    lines = text.splitlines() or [""]
    sections: list[tuple[int, int]] = []
    current_start = 1
    for line_no, line in enumerate(lines, start=1):
        if _HEADING_RE.match(line):
            if line_no > current_start:
                sections.append((current_start, line_no - 1))
            current_start = line_no
    sections.append((current_start, len(lines)))
    return [(start, end) for start, end in sections if end >= start]


def python_chunks(
    rel_path: str,
    text: str,
    *,
    max_chars: int = 800,
    overlap_chars: int = 100,
) -> list[Chunk] | None:
    """Python AST 切块；语法错误时返回 None（由调用方决定兜底）。"""
    sections = _python_sections(text, max_chars)
    if sections is None:
        return None
    lines = text.splitlines() or [""]
    return _chunk_sections(
        rel_path,
        lines,
        sections,
        max_chars=max_chars,
        overlap_chars=overlap_chars,
    )


def markdown_chunks(
    rel_path: str,
    text: str,
    *,
    max_chars: int = 800,
    overlap_chars: int = 100,
) -> list[Chunk]:
    """Markdown：标题段 + 段内空行/段落 + 代码围栏保护。"""
    lines = text.splitlines() or [""]
    chunks: list[Chunk] = []
    for start, end in _markdown_sections(text):
        for unit_start, unit_end in _blank_split(
            lines, start, end, fence_aware=True
        ):
            chunks.extend(
                chunk_lines(
                    rel_path,
                    lines[unit_start - 1 : unit_end],
                    base_line=unit_start,
                    max_chars=max_chars,
                    overlap_chars=overlap_chars,
                )
            )
    return chunks


def generic_chunks(
    rel_path: str,
    text: str,
    *,
    max_chars: int = 800,
    overlap_chars: int = 100,
) -> list[Chunk]:
    """通用文本：先按空行段落切，段落超长再由行窗口兜底。"""
    lines = text.splitlines() or [""]
    sections = _blank_split(lines, 1, len(lines), fence_aware=False)
    return _chunk_sections(
        rel_path,
        lines,
        sections,
        max_chars=max_chars,
        overlap_chars=overlap_chars,
    )


def chunk_text(
    rel_path: str,
    text: str,
    *,
    max_chars: int = 800,
    overlap_chars: int = 100,
) -> list[Chunk]:
    """按文件后缀分派：Python/Markdown 结构切块，其余段落级兜底。"""
    if not text or not text.strip():
        return []
    suffix = rel_path.rsplit(".", 1)[-1].lower() if "." in rel_path else ""
    if suffix == "py":
        chunks = python_chunks(
            rel_path,
            text,
            max_chars=max_chars,
            overlap_chars=overlap_chars,
        )
        if chunks is not None:
            return chunks
    elif suffix in {"md", "markdown"}:
        return markdown_chunks(
            rel_path,
            text,
            max_chars=max_chars,
            overlap_chars=overlap_chars,
        )
    return generic_chunks(
        rel_path,
        text,
        max_chars=max_chars,
        overlap_chars=overlap_chars,
    )


__all__ = ["chunk_text", "generic_chunks", "markdown_chunks", "python_chunks"]
