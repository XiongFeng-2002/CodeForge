"""索引引擎：文件扫描/指纹 + 行级切块 + token 化。

v2（增量）：扫描只产出“相对路径 + 内容指纹”，由 KnowledgeService 对照
manifest 决定哪些文件需要重新切块/embedding；未变化文件不进入本模块。
embedding 由调用方批量注入，避免按文件逐个请求。
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path

from backend.knowledge.chunking import chunk_text
from backend.knowledge.ingestion.scanner import SUPPORTED_SUFFIXES, iter_source_files
from backend.knowledge.retrieval.analyzer import tokenize_text

MAX_FILE_BYTES = 1_000_000
_BINARY_SNIFF_BYTES = 8192


@dataclass(frozen=True)
class ScanFile:
    """扫描产物：相对路径 + 内容指纹（sha256）。"""

    rel_path: str
    fingerprint: str


def read_text_file(path: Path, max_bytes: int = MAX_FILE_BYTES) -> str | None:
    """读取文本类源文件；超大或疑似二进制返回 None（跳过）。"""
    if path.stat().st_size > max_bytes:
        return None
    data = path.read_bytes()
    if b"\x00" in data[:_BINARY_SNIFF_BYTES]:
        return None
    return data.decode("utf-8", errors="replace")


def _read_indexable_bytes(path: Path, max_bytes: int = MAX_FILE_BYTES) -> bytes | None:
    if path.stat().st_size > max_bytes:
        return None
    data = path.read_bytes()
    if b"\x00" in data[:_BINARY_SNIFF_BYTES]:
        return None
    return data


def fingerprint_rel_path(repo_root: str | Path, rel_path: str) -> str | None:
    """计算单个相对路径文件的内容指纹；非白名单/二进制/超大返回 None。"""
    root = Path(repo_root).expanduser().resolve()
    path = root / rel_path
    if path.suffix.lower() not in SUPPORTED_SUFFIXES or not path.is_file():
        return None
    data = _read_indexable_bytes(path)
    if data is None:
        return None
    return hashlib.sha256(data).hexdigest()


def scan_files(repo_root: str | Path) -> list[ScanFile]:
    """扫描仓库内可索引文件并计算内容指纹（不切块、不 embedding）。"""
    root = Path(repo_root).expanduser().resolve()
    scanned: list[ScanFile] = []
    for path in iter_source_files(root):
        data = _read_indexable_bytes(path)
        if data is None:
            continue
        rel_path = path.relative_to(root).as_posix()
        scanned.append(
            ScanFile(rel_path=rel_path, fingerprint=hashlib.sha256(data).hexdigest())
        )
    return scanned


def chunk_rel_path(
    repo_root: str | Path,
    rel_path: str,
    *,
    max_chars: int = 800,
    overlap_chars: int = 100,
    max_file_bytes: int = MAX_FILE_BYTES,
) -> list[dict]:
    """按相对路径切块并 token 化；embedding 留空由调用方批量填充。"""
    root = Path(repo_root).expanduser().resolve()
    path = root / rel_path
    text = read_text_file(path, max_file_bytes)
    if text is None:
        return []
    built: list[dict] = []
    raw_chunks = chunk_text(
        rel_path,
        text,
        max_chars=max_chars,
        overlap_chars=overlap_chars,
    )
    seen_hashes: dict[str, int] = {}
    for chunk in raw_chunks:
        content_hash = hashlib.sha256(chunk.text.encode("utf-8")).hexdigest()
        ordinal = seen_hashes.get(content_hash, 0) + 1
        seen_hashes[content_hash] = ordinal
        built.append(
            {
                # 稳定 ID：与行号无关，内容不变即可复用；相同内容按出现次序区分
                "chunk_id": f"{chunk.rel_path}:{content_hash[:12]}:{ordinal}",
                "rel_path": chunk.rel_path,
                "start_line": chunk.start_line,
                "end_line": chunk.end_line,
                "text": chunk.text,
                "embedding": [],
                "tokens": tokenize_text(chunk.text),
                "content_hash": content_hash,
            }
        )
    return built


__all__ = [
    "MAX_FILE_BYTES",
    "ScanFile",
    "chunk_rel_path",
    "fingerprint_rel_path",
    "read_text_file",
    "scan_files",
]
