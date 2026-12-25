"""结构感知切块：Python AST / Markdown 标题 / 语法错误兜底 / 引擎接线。"""

from __future__ import annotations

from itertools import pairwise
from pathlib import Path

from backend.knowledge.chunking import (
    chunk_text,
    generic_chunks,
    markdown_chunks,
    python_chunks,
)
from backend.knowledge.indexing.engine import chunk_rel_path

_PY_SOURCE = (
    '"""module docs"""\n'
    "import os\n"
    "\n"
    "def add(a, b):\n"
    "    return a + b\n"
    "\n"
    "def multiply(a, b):\n"
    "    return a * b\n"
    "\n"
    "class Calc:\n"
    "    def run(self):\n"
    "        return add(1, 2)\n"
)


def _chunk_containing(chunks, marker: str):
    return next(chunk for chunk in chunks if marker in chunk.text)


def test_python_chunks_keep_functions_and_class_isolated() -> None:
    chunks = python_chunks("mod.py", _PY_SOURCE, overlap_chars=0)

    header = _chunk_containing(chunks, '"""module docs"""')
    assert "def add" not in header.text
    assert "import os" in header.text

    add_chunk = _chunk_containing(chunks, "return a + b")
    assert "def add" in add_chunk.text
    assert "def multiply" not in add_chunk.text
    assert "class Calc" not in add_chunk.text

    multiply_chunk = _chunk_containing(chunks, "return a * b")
    assert "def multiply" in multiply_chunk.text
    assert "class Calc" not in multiply_chunk.text

    class_chunk = _chunk_containing(chunks, "class Calc")
    assert "def run" in class_chunk.text

    # 无重叠时整体可无损重建（无跨单元合并、无遗漏）
    assert "\n".join(chunk.text for chunk in chunks) == _PY_SOURCE.rstrip("\n")


def test_python_chunks_line_numbers_are_contiguous() -> None:
    chunks = python_chunks("mod.py", _PY_SOURCE, overlap_chars=0)
    assert chunks[0].start_line == 1
    assert chunks[-1].end_line == len(_PY_SOURCE.splitlines())
    for previous, current in pairwise(chunks):
        assert current.start_line == previous.end_line + 1


def test_markdown_chunks_split_by_headings() -> None:
    text = "# Title\nintro paragraph\n\n## Setup\nrun setup\n\n## Config\nload config\n"
    chunks = markdown_chunks("README.md", text, overlap_chars=0)

    title_chunk = _chunk_containing(chunks, "# Title")
    assert "## Setup" not in title_chunk.text
    assert "intro paragraph" in title_chunk.text

    setup_chunk = _chunk_containing(chunks, "## Setup")
    assert "## Config" not in setup_chunk.text
    assert "run setup" in setup_chunk.text
    assert "\n".join(chunk.text for chunk in chunks) == text.rstrip("\n")


def test_python_syntax_error_falls_back_to_line_chunks() -> None:
    broken = "def broken(:\n    return 1\n"
    assert python_chunks("bad.py", broken) is None
    fallback = chunk_text("bad.py", broken)
    assert fallback
    assert "def broken(:" in fallback[0].text


def test_engine_uses_structural_chunking_for_py(tmp_path) -> None:
    root = Path(tmp_path)
    (root / "calc.py").write_text(_PY_SOURCE, encoding="utf-8")
    chunks = chunk_rel_path(str(root), "calc.py")

    assert len(chunks) >= 3
    add_chunk = next(chunk for chunk in chunks if "return a + b" in chunk["text"])
    assert "def multiply" not in add_chunk["text"]
    assert add_chunk["chunk_id"].startswith("calc.py:")


def test_decorator_attached_to_function_chunk() -> None:
    source = (
        "import os\n\n"
        "@deco\n"
        "def f():\n"
        "    return 1\n\n"
        "@deco2\n"
        "def g():\n"
        "    return 2\n"
    )
    chunks = python_chunks("m.py", source, overlap_chars=0)

    function_chunk = _chunk_containing(chunks, "def f()")
    assert "@deco" in function_chunk.text
    assert "@deco2" not in function_chunk.text
    assert "\n".join(chunk.text for chunk in chunks) == source.rstrip("\n")


def test_large_class_splits_header_and_methods() -> None:
    source = (
        'class Big:\n'
        '    """doc"""\n'
        "    def one(self):\n"
        "        x = 1\n"
        "        return x\n\n"
        "    def two(self):\n"
        "        y = 2\n"
        "        return y\n\n"
        "    def three(self):\n"
        "        z = 3\n"
        "        return z\n"
    )
    chunks = python_chunks("big.py", source, max_chars=120, overlap_chars=0)

    head_chunk = _chunk_containing(chunks, "class Big")
    assert '"""doc"""' in head_chunk.text
    assert "def one" not in head_chunk.text

    one_chunk = _chunk_containing(chunks, "def one")
    assert "def two" not in one_chunk.text
    two_chunk = _chunk_containing(chunks, "def two")
    assert "def three" not in two_chunk.text
    assert "\n".join(chunk.text for chunk in chunks) == source.rstrip("\n")


def test_markdown_code_fence_not_split_by_inner_blank() -> None:
    text = (
        "# Guide\n\n"
        "```python\n"
        "def f():\n\n"
        "    return 1\n"
        "```\n\n"
        "Done\n"
    )
    chunks = markdown_chunks("README.md", text, overlap_chars=0)

    fence_chunk = _chunk_containing(chunks, "def f()")
    assert "```python" in fence_chunk.text
    assert "return 1" in fence_chunk.text
    assert "Done" not in fence_chunk.text


def test_generic_text_splits_by_paragraphs() -> None:
    text = "first paragraph\n\nsecond paragraph\n\nthird paragraph"
    chunks = generic_chunks("notes.txt", text, overlap_chars=0)

    assert len(chunks) == 3
    assert "first paragraph" in chunks[0].text
    assert "second paragraph" not in chunks[0].text
    assert "second paragraph" in chunks[1].text
    assert "third paragraph" in chunks[2].text


def test_empty_text_returns_no_chunks() -> None:
    assert chunk_text("empty.py", "") == []
    assert chunk_text("notes.txt", "   \n  ") == []
