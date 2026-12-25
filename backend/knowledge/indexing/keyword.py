"""Bm25KeywordStore：单仓库 BM25 关键词索引（SQLite 持久化）。

向量召回改由 Chroma 承担后，SQLite 只保留“文本 + 行号 + 词项倒排”，
与稠密通道以 chunk_id 对齐，供 RRF 混合检索使用。
"""

from __future__ import annotations

import math
import sqlite3
from collections import Counter
from pathlib import Path
from typing import Self

_SCHEMA = """
CREATE TABLE IF NOT EXISTS chunks (
    chunk_id    TEXT PRIMARY KEY,
    rel_path    TEXT NOT NULL,
    start_line  INTEGER NOT NULL,
    end_line    INTEGER NOT NULL,
    text        TEXT NOT NULL,
    num_tokens  INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS terms (
    term     TEXT NOT NULL,
    chunk_id TEXT NOT NULL,
    freq     INTEGER NOT NULL,
    PRIMARY KEY (term, chunk_id)
);
CREATE INDEX IF NOT EXISTS idx_terms_term ON terms(term);
CREATE INDEX IF NOT EXISTS idx_chunks_rel ON chunks(rel_path);
"""

_K1 = 1.5
_K_B = 0.75


class Bm25KeywordStore:
    """按仓库文件持久化的 SQLite BM25 索引；以上下文管理器打开/关闭连接。"""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    def __enter__(self) -> Self:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.path))
        self._conn.executescript(_SCHEMA)
        return self

    def __exit__(self, *exc_info: object) -> None:
        self._conn.close()

    def save_chunks(self, chunks: list[dict]) -> None:
        """全量写入（调用方保证先清空索引目录）。chunk 字段见 RepoIndexer。"""
        if not chunks:
            return
        chunk_rows = [
            (
                chunk["chunk_id"],
                chunk["rel_path"],
                chunk["start_line"],
                chunk["end_line"],
                chunk["text"],
                len(chunk["tokens"]) or 1,
            )
            for chunk in chunks
        ]
        self._conn.executemany(
            "INSERT INTO chunks (chunk_id, rel_path, start_line, end_line, text, num_tokens)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            chunk_rows,
        )
        term_rows = [
            (term, chunk["chunk_id"], freq)
            for chunk in chunks
            for term, freq in Counter(chunk["tokens"]).items()
        ]
        self._conn.executemany(
            "INSERT INTO terms (term, chunk_id, freq) VALUES (?, ?, ?)",
            term_rows,
        )
        self._conn.commit()

    def counts(self) -> tuple[int, int]:
        """返回 (文件数, 块数)。"""
        files = self._conn.execute(
            "SELECT COUNT(DISTINCT rel_path) FROM chunks"
        ).fetchone()[0]
        chunks = self._conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
        return files, chunks

    def delete_paths(self, rel_paths: list[str]) -> None:
        """按文件删除全部旧 chunk 与词项（增量重写用）。"""
        if not rel_paths:
            return
        placeholders = ", ".join("?" for _ in rel_paths)
        self._conn.execute(
            f"DELETE FROM terms WHERE chunk_id IN"
            f" (SELECT chunk_id FROM chunks WHERE rel_path IN ({placeholders}))",
            rel_paths,
        )
        self._conn.execute(
            f"DELETE FROM chunks WHERE rel_path IN ({placeholders})",
            rel_paths,
        )
        self._conn.commit()

    def delete_chunk_ids(self, chunk_ids: list[str]) -> None:
        """按 chunk_id 删除（块级增量：只清被替换/删除的块）。"""
        if not chunk_ids:
            return
        placeholders = ", ".join("?" for _ in chunk_ids)
        self._conn.execute(
            f"DELETE FROM terms WHERE chunk_id IN ({placeholders})",
            chunk_ids,
        )
        self._conn.execute(
            f"DELETE FROM chunks WHERE chunk_id IN ({placeholders})",
            chunk_ids,
        )
        self._conn.commit()

    def update_chunk_meta(
        self,
        chunk_id: str,
        start_line: int,
        end_line: int,
    ) -> None:
        """复用块只刷新行号（向量/词项不变）。"""
        self._conn.execute(
            "UPDATE chunks SET start_line = ?, end_line = ? WHERE chunk_id = ?",
            (start_line, end_line, chunk_id),
        )
        self._conn.commit()

    def list_paths(self) -> set[str]:
        """返回当前索引中的文件路径（对账用）。"""
        rows = self._conn.execute("SELECT DISTINCT rel_path FROM chunks").fetchall()
        return {row[0] for row in rows}

    def records(self) -> dict[str, dict]:
        """返回 chunk_id → 行元数据，供混合检索结果回填。"""
        rows = self._conn.execute(
            "SELECT chunk_id, rel_path, start_line, end_line, text FROM chunks"
        ).fetchall()
        return {
            chunk_id: {
                "chunk_id": chunk_id,
                "rel_path": rel_path,
                "start_line": start_line,
                "end_line": end_line,
                "text": text,
            }
            for chunk_id, rel_path, start_line, end_line, text in rows
        }

    def search(self, terms: list[str], top_k: int) -> list[tuple[str, float]]:
        """BM25 关键词召回：df 来自倒排表，文档长度取切块词元数。"""
        if not terms:
            return []
        total, avg_len = self._conn.execute(
            "SELECT COUNT(*), COALESCE(AVG(num_tokens), 0) FROM chunks"
        ).fetchone()
        if not total:
            return []
        avg_len = avg_len or 1.0
        scores: dict[str, float] = {}
        for term in set(terms):
            postings = self._conn.execute(
                "SELECT t.chunk_id, t.freq, c.num_tokens"
                " FROM terms t JOIN chunks c ON c.chunk_id = t.chunk_id"
                " WHERE t.term = ?",
                (term,),
            ).fetchall()
            if not postings:
                continue
            df = len(postings)
            idf = math.log(1.0 + (total - df + 0.5) / (df + 0.5))
            for chunk_id, freq, num_tokens in postings:
                length = num_tokens or 1
                denom = freq + _K1 * (1.0 - _K_B + _K_B * length / avg_len)
                scores[chunk_id] = scores.get(chunk_id, 0.0) + idf * (
                    freq * (_K1 + 1.0) / denom
                )
        ordered = sorted(scores.items(), key=lambda item: item[1], reverse=True)
        return [(chunk_id, round(score, 6)) for chunk_id, score in ordered[:top_k]]


__all__ = ["Bm25KeywordStore"]
