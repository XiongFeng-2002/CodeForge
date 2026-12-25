"""外部检索：Web 搜索 provider（plan 联网调研的只读资料源）。"""

from backend.search.web import (
    TavilyWebSearch,
    WebSearchProvider,
    create_web_search,
    format_search_results,
)

__all__ = [
    "TavilyWebSearch",
    "WebSearchProvider",
    "create_web_search",
    "format_search_results",
]
