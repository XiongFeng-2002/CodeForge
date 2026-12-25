"""Web 搜索 provider（Tavily，可选自定义兼容端点）。

企业口径：
- 联网搜索是 plan 阶段的只读资料源，不是沙箱执行环境的网络通道（沙箱保持断网）；
- 搜索结果来自外部、不可信：格式化时统一带来源 URL，且只作为上下文资料注入，
  绝不进入指令通道（prompt 注入防护同仓库内容）；
- 未配置 provider / API key 时搜索工具**不注册**（fail-closed），
  不允许用假数据冒充搜索结果污染规划。
"""

from __future__ import annotations

from typing import Protocol, TypedDict

import httpx

from backend.config import SearchSettings


class SearchResult(TypedDict):
    title: str
    url: str
    snippet: str


class WebSearchProvider(Protocol):
    """统一 Web 搜索接口：query -> 带来源的结果列表。"""

    def search(self, query: str, max_results: int = 5) -> list[SearchResult]: ...


class TavilyWebSearch:
    """Tavily（https://tavily.com，API key 形如 tvly-*）。"""

    def __init__(
        self,
        api_key: str,
        *,
        base_url: str | None = None,
        timeout: float = 10.0,
        max_results: int = 5,
    ) -> None:
        self.api_key = api_key
        self.base_url = base_url or "https://api.tavily.com/search"
        self.timeout = timeout
        self.max_results = max(1, min(max_results, 10))

    def search(self, query: str, max_results: int = 5) -> list[SearchResult]:
        response = httpx.post(
            self.base_url,
            json={
                "query": query,
                "max_results": max(1, min(max_results, 10)),
                "search_depth": "basic",
            },
            headers={"Authorization": f"Bearer {self.api_key}"},
            timeout=self.timeout,
        )
        response.raise_for_status()
        results: list[SearchResult] = []
        for item in response.json().get("results") or []:
            results.append(
                {
                    "title": str(item.get("title") or ""),
                    "url": str(item.get("url") or ""),
                    "snippet": str(item.get("content") or item.get("snippet") or ""),
                }
            )
        return results


def create_web_search(settings: SearchSettings) -> WebSearchProvider | None:
    """按配置构造搜索 provider；无 provider / 无 key 返回 None（工具不注册）。"""
    provider = (settings.provider or "none").strip().lower()
    if provider == "none":
        return None
    api_key = (settings.api_key or "").strip()
    if not api_key:
        return None
    if provider == "tavily":
        return TavilyWebSearch(
            api_key,
            base_url=settings.base_url,
            timeout=settings.timeout,
            max_results=settings.max_results,
        )
    raise ValueError(
        f"不支持的 SEARCH_PROVIDER: {settings.provider}（可用 none/tavily）"
    )


def format_search_results(query: str, results: list[SearchResult]) -> str:
    """把搜索结果渲染成带来源、可注入上下文的文本。"""
    if not results:
        return f"search_web：未找到与 {query!r} 相关的外部资料。"
    lines = [f"search_web 命中 {len(results)} 条外部资料（查询 {query!r}）："]
    for index, result in enumerate(results, start=1):
        lines.append(
            f"{index}. {result.get('title') or '(无标题)'}\n"
            f"   URL: {result.get('url') or '(无链接)'}\n"
            f"   {result.get('snippet') or '(无摘要)'}"
        )
    return "\n".join(lines)


__all__ = [
    "SearchResult",
    "TavilyWebSearch",
    "WebSearchProvider",
    "create_web_search",
    "format_search_results",
]
