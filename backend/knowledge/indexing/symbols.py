"""符号索引：单仓库 Python 符号表（SQLite 持久化）。

代码场景里"这个符号定义在哪"不该靠向量相似度——标识符是离散且唯一的。本模块在
索引时用 AST 抽出函数 / 类 / 方法（含嵌套）与行范围，落成可直接精确查询的表。

设计约束：
- 不改变 chunk 布局，因此**不进 `store_version` 迁移**（避免为了符号表触发整仓重嵌）；
- 表可重建：文件增删改时同步维护；库缺失/为空时按已索引文件回填一次；
- 只为 `.py` 建索引，其它后缀返回空列表（多语言留给未来的 SCIP / tree-sitter）。
"""

from __future__ import annotations

import ast
import sqlite3
from pathlib import Path
from typing import Self

_SCHEMA = """
CREATE TABLE IF NOT EXISTS symbols (
    rel_path   TEXT NOT NULL,
    qualname   TEXT NOT NULL,
    name       TEXT NOT NULL,
    kind       TEXT NOT NULL,
    start_line INTEGER NOT NULL,
    end_line   INTEGER NOT NULL,
    signature  TEXT NOT NULL,
    PRIMARY KEY (rel_path, qualname)
);
CREATE INDEX IF NOT EXISTS idx_symbols_name ON symbols(name);
CREATE INDEX IF NOT EXISTS idx_symbols_rel ON symbols(rel_path);
"""

_SELECT_COLUMNS = (
    "rel_path, qualname, name, kind, start_line, end_line, signature"
)


def _signature(node: ast.AST) -> str:
    """尽力还原签名（参数 + 返回注解）；失败时退回空串。"""
    try:
        args = ast.unparse(node.args)  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001 - 解析失败不影响符号定位
        args = ""
    returns = ""
    annotation = getattr(node, "returns", None)
    if annotation is not None:
        try:
            returns = f" -> {ast.unparse(annotation)}"
        except Exception:  # noqa: BLE001
            returns = ""
    prefix = "async def " if isinstance(node, ast.AsyncFunctionDef) else "def "
    return f"{prefix}{node.name}({args}){returns}"  # type: ignore[attr-defined]


class _SymbolVisitor(ast.NodeVisitor):
    """收集函数 / 类定义（含方法与嵌套函数），qualname 由外层名字拼接。"""

    def __init__(self) -> None:
        self._stack: list[tuple[str, str]] = []
        self.symbols: list[dict] = []

    def _record(self, node: ast.AST, kind: str) -> None:
        name = node.name  # type: ignore[attr-defined]
        qualname = ".".join([*(item[1] for item in self._stack), name])
        self.symbols.append(
            {
                "qualname": qualname,
                "name": name,
                "kind": kind,
                "start_line": int(node.lineno),  # type: ignore[attr-defined]
                "end_line": int(
                    getattr(node, "end_lineno", None) or node.lineno  # type: ignore[attr-defined]
                ),
                "signature": (
                    f"class {name}" if kind == "class" else _signature(node)
                ),
            }
        )

    def _visit_callable(self, node: ast.AST, *, is_async: bool) -> None:
        in_class = bool(self._stack) and self._stack[-1][0] == "class"
        if in_class:
            kind = "async_method" if is_async else "method"
        else:
            kind = "async_function" if is_async else "function"
        self._record(node, kind)
        self._stack.append(("func", node.name))  # type: ignore[attr-defined]
        self.generic_visit(node)
        self._stack.pop()

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._visit_callable(node, is_async=False)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._visit_callable(node, is_async=True)

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self._record(node, "class")
        self._stack.append(("class", node.name))
        self.generic_visit(node)
        self._stack.pop()


def extract_symbols(rel_path: str, text: str) -> list[dict]:
    """抽取单个文件的符号定义；非 Python 或语法错误返回空列表。"""
    if not str(rel_path).endswith(".py"):
        return []
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return []
    visitor = _SymbolVisitor()
    visitor.visit(tree)
    return visitor.symbols


class SymbolStore:
    """按仓库文件持久化的符号表；以上下文管理器打开 / 关闭连接。"""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    def __enter__(self) -> Self:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.path))
        self._conn.executescript(_SCHEMA)
        return self

    def __exit__(self, *exc_info: object) -> None:
        self._conn.close()

    def replace_file(self, rel_path: str, symbols: list[dict]) -> None:
        """整文件替换该路径的符号（增量重写用）。"""
        self.delete_paths([rel_path])
        if not symbols:
            return
        self._conn.executemany(
            "INSERT OR REPLACE INTO symbols"
            " (rel_path, qualname, name, kind, start_line, end_line, signature)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    rel_path,
                    item["qualname"],
                    item["name"],
                    item["kind"],
                    item["start_line"],
                    item["end_line"],
                    item.get("signature", ""),
                )
                for item in symbols
            ],
        )
        self._conn.commit()

    def delete_paths(self, rel_paths: list[str]) -> None:
        if not rel_paths:
            return
        placeholders = ", ".join("?" for _ in rel_paths)
        self._conn.execute(
            f"DELETE FROM symbols WHERE rel_path IN ({placeholders})", rel_paths
        )
        self._conn.commit()

    def clear(self) -> None:
        self._conn.execute("DELETE FROM symbols")
        self._conn.commit()

    def list_paths(self) -> set[str]:
        """返回已有符号的文件路径（对账用）。"""
        rows = self._conn.execute("SELECT DISTINCT rel_path FROM symbols").fetchall()
        return {row[0] for row in rows}

    def counts(self) -> tuple[int, int]:
        """返回 (文件数, 符号数)。"""
        files = self._conn.execute(
            "SELECT COUNT(DISTINCT rel_path) FROM symbols"
        ).fetchone()[0]
        total = self._conn.execute("SELECT COUNT(*) FROM symbols").fetchone()[0]
        return int(files), int(total)

    def lookup(self, name: str, limit: int = 10) -> list[dict]:
        """按符号名查找定义：名字精确 > qualname 精确（`Class.method`）> 前缀；
        同级按路径与行号排序。"""
        query = str(name or "").strip()
        if not query:
            return []
        escaped = (
            query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        )
        rows = self._conn.execute(
            f"SELECT {_SELECT_COLUMNS} FROM symbols"
            " WHERE name = ? OR qualname = ? OR name LIKE ? ESCAPE '\\'"
            " ORDER BY CASE WHEN name = ? THEN 0 WHEN qualname = ? THEN 1 ELSE 2 END,"
            " rel_path, start_line"
            " LIMIT ?",
            (query, query, f"{escaped}%", query, query, max(1, int(limit))),
        ).fetchall()
        return [
            {
                "rel_path": rel_path,
                "qualname": qualname,
                "name": symbol_name,
                "kind": kind,
                "start_line": start_line,
                "end_line": end_line,
                "signature": signature,
            }
            for (
                rel_path,
                qualname,
                symbol_name,
                kind,
                start_line,
                end_line,
                signature,
            ) in rows
        ]


__all__ = ["SymbolStore", "extract_symbols"]
