"""符号索引：AST 抽取、SQLite 存取、与增量索引的联动。"""

from __future__ import annotations

from pathlib import Path

from backend.knowledge.embedding import MockEmbeddingProvider
from backend.knowledge.indexing.symbols import SymbolStore, extract_symbols
from backend.knowledge.repo import Repo
from backend.knowledge.repo_store import InMemoryRepoStore
from backend.knowledge.service import KnowledgeService

SAMPLE = '''
import os

CONSTANT = 1


def top_level(a, b=2):
    return a + b


async def async_top(x: int) -> str:
    return str(x)


class Greeter:
    """示例类。"""

    name = "g"

    def greet(self, who):
        def inner():
            return who

        return inner()

    async def greet_async(self):
        return 1
'''


def _service(tmp_path: Path) -> tuple[KnowledgeService, InMemoryRepoStore]:
    repo_store = InMemoryRepoStore()
    service = KnowledgeService(
        repo_store=repo_store,
        embedding=MockEmbeddingProvider(dim=8),
        knowledge_root=tmp_path / "knowledge",
        auto_index_on_register=False,
    )
    return service, repo_store


def test_extract_symbols_collects_defs_and_methods() -> None:
    symbols = extract_symbols("demo.py", SAMPLE)
    by_qualname = {item["qualname"]: item for item in symbols}

    assert by_qualname["top_level"]["kind"] == "function"
    assert by_qualname["top_level"]["start_line"] > 0
    assert by_qualname["async_top"]["kind"] == "async_function"
    assert "-> str" in by_qualname["async_top"]["signature"]
    assert by_qualname["Greeter"]["kind"] == "class"
    assert by_qualname["Greeter"]["signature"] == "class Greeter"
    assert by_qualname["Greeter.greet"]["kind"] == "method"
    assert by_qualname["Greeter.greet_async"]["kind"] == "async_method"
    # 嵌套函数用外层名字拼 qualname
    assert by_qualname["Greeter.greet.inner"]["kind"] == "function"


def test_extract_symbols_ignores_non_python_and_broken_files() -> None:
    assert extract_symbols("README.md", "# 标题") == []
    assert extract_symbols("broken.py", "def broken(:\n") == []


def test_symbol_store_lookup_prefers_exact_match(tmp_path: Path) -> None:
    with SymbolStore(tmp_path / "symbols.sqlite") as store:
        store.replace_file(
            "a.py",
            [
                {"qualname": "login", "name": "login", "kind": "function",
                 "start_line": 1, "end_line": 3, "signature": "def login()"},
            ],
        )
        store.replace_file(
            "b.py",
            [
                {"qualname": "login_required", "name": "login_required",
                 "kind": "function", "start_line": 5, "end_line": 7,
                 "signature": "def login_required()"},
                {"qualname": "Auth.login", "name": "login", "kind": "method",
                 "start_line": 20, "end_line": 25, "signature": "def login(self)"},
            ],
        )

        hits = store.lookup("login")
        assert [item["rel_path"] for item in hits[:2]] == ["a.py", "b.py"]
        assert all(item["name"] == "login" for item in hits[:2])
        assert hits[-1]["name"] == "login_required"

        assert store.counts() == (2, 3)
        assert store.list_paths() == {"a.py", "b.py"}

        store.delete_paths(["b.py"])
        assert [item["rel_path"] for item in store.lookup("login")] == ["a.py"]


def test_symbol_store_lookup_escapes_like_wildcards(tmp_path: Path) -> None:
    with SymbolStore(tmp_path / "symbols.sqlite") as store:
        store.replace_file(
            "a.py",
            [
                {"qualname": "a_b", "name": "a_b", "kind": "function",
                 "start_line": 1, "end_line": 1, "signature": ""},
                {"qualname": "axb", "name": "axb", "kind": "function",
                 "start_line": 2, "end_line": 2, "signature": ""},
            ],
        )
        hits = store.lookup("a_b")
        assert [item["name"] for item in hits] == ["a_b"]


def test_index_builds_symbol_table_and_find_symbols(tmp_path: Path) -> None:
    service, repo_store = _service(tmp_path)
    root = tmp_path / "repo"
    root.mkdir()
    (root / "auth.py").write_text(SAMPLE, encoding="utf-8")
    repo = Repo(user_id="alice", repo_path=str(root), name="repo")
    repo_store.create(repo)

    stats = service.index(repo)
    repo = repo_store.get(repo.id)

    assert stats["symbols"] >= 6
    hits = service.find_symbols(repo, "Greeter.greet")
    assert hits and hits[0]["rel_path"] == "auth.py"
    assert hits[0]["kind"] == "method"

    prefix_hits = service.find_symbols(repo, "top")
    assert any(item["name"] == "top_level" for item in prefix_hits)


def test_index_updates_and_removes_symbols_incrementally(tmp_path: Path) -> None:
    service, repo_store = _service(tmp_path)
    root = tmp_path / "repo"
    root.mkdir()
    target = root / "auth.py"
    target.write_text("def login():\n    return True\n", encoding="utf-8")
    repo = Repo(user_id="alice", repo_path=str(root), name="repo")
    repo_store.create(repo)
    service.index(repo)
    repo = repo_store.get(repo.id)

    assert service.find_symbols(repo, "login")
    assert not service.find_symbols(repo, "logout")

    target.write_text(
        "def logout():\n    return True\n", encoding="utf-8"
    )
    service.index(repo_store.get(repo.id))
    repo = repo_store.get(repo.id)

    assert not service.find_symbols(repo, "login")
    assert service.find_symbols(repo, "logout")

    target.unlink()
    service.index(repo_store.get(repo.id))
    repo = repo_store.get(repo.id)
    assert service.find_symbols(repo, "logout") == []


def test_symbol_table_is_backfilled_when_missing(tmp_path: Path) -> None:
    service, repo_store = _service(tmp_path)
    root = tmp_path / "repo"
    root.mkdir()
    (root / "auth.py").write_text("def login():\n    return True\n", encoding="utf-8")
    repo = Repo(user_id="alice", repo_path=str(root), name="repo")
    repo_store.create(repo)
    service.index(repo)
    repo = repo_store.get(repo.id)
    assert service.find_symbols(repo, "login")

    # 模拟升级形态：符号库被删掉，但 chunk/manifest 还在
    symbols_path = service._symbols_path(repo)
    symbols_path.unlink()
    assert service.find_symbols(repo, "login") == []

    stats = service.index(repo_store.get(repo.id))
    repo = repo_store.get(repo.id)
    assert stats["symbols"] >= 1
    assert service.find_symbols(repo, "login")


def test_find_symbols_returns_empty_for_unindexed_repo(tmp_path: Path) -> None:
    service, repo_store = _service(tmp_path)
    root = tmp_path / "repo"
    root.mkdir()
    repo = Repo(user_id="alice", repo_path=str(root), name="repo")
    repo_store.create(repo)
    assert service.find_symbols(repo, "login") == []
