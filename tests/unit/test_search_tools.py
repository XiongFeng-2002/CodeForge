"""search_code / search_web 工具与 Web 搜索 provider 适配。"""

from __future__ import annotations

import pytest

from backend.search.web import (
    TavilyWebSearch,
    format_search_results,
)
from backend.tools.builtin_tools import SEARCH_CODE_SPEC, create_default_registry


def _make_repo(tmp_path) -> str:
    root = tmp_path / "repo"
    (root / "src").mkdir(parents=True)
    (root / "src" / "mod.py").write_text(
        "def add(a, b):\n    return a + b\n\n\ndef greet(name):\n    return name\n",
        encoding="utf-8",
    )
    (root / "README.md").write_text("# add function doc\n", encoding="utf-8")
    return str(root.resolve())


def test_search_code_returns_line_hits(tmp_path) -> None:
    root = _make_repo(tmp_path)
    registry = create_default_registry()

    result = registry.invoke(
        "search_code",
        root=root,
        query="def add",
        file_pattern="*.py",
        allowed={"read"},
    )
    assert "找到" in result
    assert "src/mod.py:1:" in result
    assert "README.md" not in result

    all_files = registry.invoke(
        "search_code", root=root, query="add", allowed={"read"}
    )
    assert "src/mod.py:1:" in all_files
    assert "README.md:1:" in all_files


def test_search_code_no_match_and_validation(tmp_path) -> None:
    root = _make_repo(tmp_path)
    registry = create_default_registry()

    empty = registry.invoke(
        "search_code", root=root, query="不存在的关键词", allowed={"read"}
    )
    assert "未找到" in empty

    with pytest.raises(ValueError, match="缺少 query"):
        registry.invoke("search_code", root=root, query=" ", allowed={"read"})
    with pytest.raises(ValueError, match="根目录不存在"):
        registry.invoke(
            "search_code", root=str(tmp_path / "ghost"), query="x", allowed={"read"}
        )


def test_search_code_spec_requires_query() -> None:
    assert SEARCH_CODE_SPEC.inputSchema["required"] == ["query"]


class _FakeResponse:
    def __init__(self, payload: dict) -> None:
        self._payload = payload

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict:
        return self._payload


def test_tavily_provider_adapts_results(monkeypatch) -> None:
    import backend.search.web as web_module

    def fake_post(url, **kwargs):
        assert url == "https://api.tavily.com/search"
        assert kwargs["json"]["query"] == "latest fastapi"
        assert kwargs["headers"]["Authorization"].startswith("Bearer ")
        return _FakeResponse(
            {
                "results": [
                    {
                        "title": "FastAPI docs",
                        "url": "https://fastapi.tiangolo.com",
                        "content": "Latest release notes",
                    }
                ]
            }
        )

    monkeypatch.setattr(web_module.httpx, "post", fake_post)
    results = TavilyWebSearch("tvly-test").search("latest fastapi")
    assert results == [
        {
            "title": "FastAPI docs",
            "url": "https://fastapi.tiangolo.com",
            "snippet": "Latest release notes",
        }
    ]


def test_format_search_results_renders_sources() -> None:
    text = format_search_results(
        "q",
        [
            {
                "title": "Doc",
                "url": "https://example.com",
                "snippet": "官方说明",
            }
        ],
    )
    assert "https://example.com" in text
    assert "官方说明" in text
    assert "search_web 命中 1 条" in text
    empty = format_search_results("q", [])
    assert "未找到" in empty
