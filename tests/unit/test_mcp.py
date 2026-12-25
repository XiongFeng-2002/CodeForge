"""MCP Server 适配：工具列表 / 工具调用 / 越权隔离 / HTTP 挂载握手。"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from mcp.server.mcpserver.exceptions import ToolError

from backend.api.app import create_app
from backend.db.conversation_store import InMemoryConversationStore
from backend.db.store import InMemoryTaskStore
from backend.knowledge.embedding import MockEmbeddingProvider
from backend.knowledge.repo import Repo, RepoStatus
from backend.knowledge.repo_store import InMemoryRepoStore
from backend.knowledge.retrieval.rerank import MockReranker
from backend.knowledge.service import KnowledgeService
from backend.mcp.server import build_mcp_server


def _make_repo_root(tmp_path: Path, name: str = "repo") -> str:
    root = tmp_path / name
    root.mkdir()
    (root / "main.py").write_text(
        "def greet(name):\n    return f'hi {name}'\n",
        encoding="utf-8",
    )
    (root / "README.md").write_text("# demo repo\n", encoding="utf-8")
    return str(root.resolve())


def _make_server(tmp_path: Path):
    repo_store = InMemoryRepoStore()
    repo_store.create(
        Repo(
            id="repo_anon",
            user_id="anonymous",
            name="demo",
            repo_path=_make_repo_root(tmp_path),
            status=RepoStatus.READY,
        )
    )
    repo_store.create(
        Repo(
            id="repo_alice",
            user_id="alice",
            name="private",
            repo_path=_make_repo_root(tmp_path, "private"),
            status=RepoStatus.READY,
        )
    )
    return build_mcp_server(repo_store), repo_store


def _run(coro):
    return asyncio.run(coro)


def _tool_text(result) -> str:
    parts = [getattr(content, "text", "") or "" for content in result.content]
    return "".join(parts)


def test_mcp_exposes_only_read_tools(tmp_path) -> None:
    server, _ = _make_server(tmp_path)
    tools = _run(server.list_tools())

    assert {tool.name for tool in tools} == {"repository_summary", "read_file"}
    by_name = {tool.name: tool for tool in tools}

    summary_schema = by_name["repository_summary"].input_schema
    assert summary_schema.get("properties", {}).keys() == {"repo_id"}
    assert summary_schema.get("required") == ["repo_id"]

    read_schema = by_name["read_file"].input_schema
    assert set(read_schema.get("properties", {}).keys()) == {
        "repo_id",
        "relative_path",
        "start_line",
        "end_line",
    }
    assert "root" not in read_schema.get("properties", {})
    assert read_schema.get("required") == ["repo_id", "relative_path"]


def test_mcp_repository_summary_and_read_file(tmp_path) -> None:
    server, _ = _make_server(tmp_path)

    summary = _run(
        server.call_tool("repository_summary", {"repo_id": "repo_anon"})
    )
    assert "main.py" in _tool_text(summary)

    content = _run(
        server.call_tool(
            "read_file",
            {"repo_id": "repo_anon", "relative_path": "main.py"},
        )
    )
    assert "def greet" in _tool_text(content)


def test_mcp_rejects_unknown_repo(tmp_path) -> None:
    server, _ = _make_server(tmp_path)
    with pytest.raises(ToolError, match="仓库不存在"):
        _run(server.call_tool("read_file", {"repo_id": "ghost", "relative_path": "main.py"}))


def test_mcp_enforces_repo_ownership(tmp_path) -> None:
    server, _ = _make_server(tmp_path)
    # 直连无 X-User-Id 头 -> anonymous；alice 的仓库不可读
    with pytest.raises(ToolError, match="无权访问仓库"):
        _run(
            server.call_tool(
                "read_file",
                {"repo_id": "repo_alice", "relative_path": "main.py"},
            )
        )


def test_mcp_rejects_path_traversal(tmp_path) -> None:
    server, _ = _make_server(tmp_path)
    with pytest.raises(ToolError, match="路径越界|调用失败"):
        _run(
            server.call_tool(
                "read_file",
                {"repo_id": "repo_anon", "relative_path": "../secret.txt"},
            )
        )


def _make_http_app(tmp_path: Path):
    repo_store = InMemoryRepoStore()
    repo_store.create(
        Repo(
            id="repo_http",
            user_id="anonymous",
            name="demo",
            repo_path=_make_repo_root(tmp_path),
            status=RepoStatus.READY,
        )
    )
    repo_store.create(
        Repo(
            id="repo_alice",
            user_id="alice",
            name="alice-demo",
            repo_path=_make_repo_root(tmp_path, "alice-repo"),
            status=RepoStatus.READY,
        )
    )
    knowledge = KnowledgeService(
        repo_store=repo_store,
        embedding=MockEmbeddingProvider(dim=8),
        reranker=MockReranker(),
        knowledge_root=tmp_path / "knowledge",
        auto_index_on_register=False,
    )
    return create_app(
        store=InMemoryTaskStore(),
        conversation_store=InMemoryConversationStore(),
        repo_store=repo_store,
        supervisor_factory=lambda: None,
        knowledge_service=knowledge,
    )


def _jsonrpc(session_id: str | None = None, user_id: str | None = None) -> dict:
    headers = {
        "content-type": "application/json",
        "accept": "application/json, text/event-stream",
    }
    if session_id is not None:
        headers["mcp-session-id"] = session_id
    if user_id is not None:
        headers["x-user-id"] = user_id
    return headers


def test_mcp_mounted_http_handshake(tmp_path) -> None:
    app = _make_http_app(tmp_path)
    payload = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "pytest", "version": "0.1.0"},
        },
    }
    with TestClient(app) as client:
        first = client.post(
            "/mcp",
            json=payload,
            headers=_jsonrpc(),
        )
        assert first.status_code == 200
        session_id = first.headers.get("mcp-session-id")
        assert session_id
        assert '"serverInfo"' in first.text

        listed = client.post(
            "/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/list",
                "params": {},
            },
            headers=_jsonrpc(session_id),
        )
        assert listed.status_code == 200
        assert "repository_summary" in listed.text
        assert "read_file" in listed.text

        called = client.post(
            "/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {
                    "name": "read_file",
                    "arguments": {
                        "repo_id": "repo_alice",
                        "relative_path": "main.py",
                    },
                },
            },
            headers=_jsonrpc(session_id, user_id="alice"),
        )
        assert called.status_code == 200
        assert "def greet" in called.text

        denied = client.post(
            "/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {
                    "name": "read_file",
                    "arguments": {
                        "repo_id": "repo_alice",
                        "relative_path": "main.py",
                    },
                },
            },
            headers=_jsonrpc(session_id, user_id="bob"),
        )
        assert denied.status_code == 200
        assert "无权访问仓库" in denied.text
