"""内容感知切块：结构边界、父子分块、文档侧标注（文件名标签/图题）。"""

from backend.knowledge.chunking.structural_chunker import (
    chunk_text,
    generic_chunks,
    markdown_chunks,
    python_chunks,
)
from backend.knowledge.chunking.text_chunker import Chunk, chunk_lines, chunk_source_text

__all__ = [
    "Chunk",
    "chunk_lines",
    "chunk_source_text",
    "chunk_text",
    "generic_chunks",
    "markdown_chunks",
    "python_chunks",
]
