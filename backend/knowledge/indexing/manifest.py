"""ManifestStore：每仓库索引快照（文件指纹 + 元数据），增量判定的依据。"""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path
from typing import Self

STORE_VERSION = "4"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS files (
    rel_path    TEXT PRIMARY KEY,
    fingerprint TEXT NOT NULL,
    chunk_count INTEGER NOT NULL DEFAULT 0,
    indexed_at  REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS file_chunks (
    rel_path      TEXT NOT NULL,
    chunk_id      TEXT NOT NULL,
    content_hash  TEXT NOT NULL,
    start_line    INTEGER NOT NULL,
    end_line      INTEGER NOT NULL,
    PRIMARY KEY (rel_path, chunk_id)
);
"""


class ManifestStore:
    """仓库索引清单；以上下文管理器打开/关闭 SQLite 连接。"""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    def __enter__(self) -> Self:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.path))
        self._conn.executescript(_SCHEMA)
        return self

    def __exit__(self, *exc_info: object) -> None:
        self._conn.commit()
        self._conn.close()

    def snapshot(self) -> dict[str, str]:
        """返回 rel_path → fingerprint。"""
        rows = self._conn.execute("SELECT rel_path, fingerprint FROM files").fetchall()
        return {rel_path: fingerprint for rel_path, fingerprint in rows}

    def ensure_version(self) -> None:
        if self.get_meta("store_version") is None:
            self.set_meta("store_version", STORE_VERSION)

    def get_meta(self, key: str) -> str | None:
        row = self._conn.execute(
            "SELECT value FROM meta WHERE key = ?", (key,)
        ).fetchone()
        return row[0] if row else None

    def set_meta(self, key: str, value: str) -> None:
        self._conn.execute(
            "INSERT INTO meta (key, value) VALUES (?, ?)"
            " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )
        self._conn.commit()

    def upsert_file(self, rel_path: str, fingerprint: str, chunk_count: int) -> None:
        self._conn.execute(
            "INSERT INTO files (rel_path, fingerprint, chunk_count, indexed_at)"
            " VALUES (?, ?, ?, ?)"
            " ON CONFLICT(rel_path) DO UPDATE SET"
            " fingerprint = excluded.fingerprint,"
            " chunk_count = excluded.chunk_count,"
            " indexed_at = excluded.indexed_at",
            (rel_path, fingerprint, chunk_count, time.time()),
        )
        self._conn.commit()

    def remove_file(self, rel_path: str) -> None:
        self._conn.execute("DELETE FROM file_chunks WHERE rel_path = ?", (rel_path,))
        self._conn.execute("DELETE FROM files WHERE rel_path = ?", (rel_path,))
        self._conn.commit()

    def chunk_rows(self, rel_path: str) -> list[dict]:
        """返回某文件的块级清单（chunk_id / content_hash / 行号），供复用判定。"""
        rows = self._conn.execute(
            "SELECT chunk_id, content_hash, start_line, end_line"
            " FROM file_chunks WHERE rel_path = ?",
            (rel_path,),
        ).fetchall()
        return [
            {
                "chunk_id": chunk_id,
                "content_hash": content_hash,
                "start_line": start_line,
                "end_line": end_line,
            }
            for chunk_id, content_hash, start_line, end_line in rows
        ]

    def replace_file_chunks(self, rel_path: str, rows: list[dict]) -> None:
        """整文件替换块级清单（先删旧再插新，与存储侧重写顺序一致）。"""
        self._conn.execute(
            "DELETE FROM file_chunks WHERE rel_path = ?", (rel_path,)
        )
        self._conn.executemany(
            "INSERT INTO file_chunks"
            " (rel_path, chunk_id, content_hash, start_line, end_line)"
            " VALUES (?, ?, ?, ?, ?)",
            [
                (
                    rel_path,
                    row["chunk_id"],
                    row["content_hash"],
                    row["start_line"],
                    row["end_line"],
                )
                for row in rows
            ],
        )
        self._conn.commit()

    def clear_file_chunks(self) -> None:
        """清空全部块级清单（算法版本变更后的迁移用）。"""
        self._conn.execute("DELETE FROM file_chunks")
        self._conn.commit()


__all__ = ["STORE_VERSION", "ManifestStore"]
