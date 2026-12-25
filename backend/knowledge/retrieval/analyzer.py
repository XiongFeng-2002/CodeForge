"""检索文本分析：中英文代码/文档统一 token 化。

英文标识符按 snake_case 拆分，中文按单字 + 二元组切分；入库与查询共用
同一套分析器，保证两侧词项一致。
"""

from __future__ import annotations

import re

_WORD_RE = re.compile(r"[a-z][a-z0-9_]*")
_CJK_RE = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbf]+")

_STOPWORDS = {
    "the",
    "a",
    "an",
    "of",
    "in",
    "on",
    "for",
    "to",
    "and",
    "or",
    "is",
    "are",
    "was",
    "were",
    "be",
    "been",
    "with",
    "at",
    "by",
    "as",
    "this",
    "that",
    "it",
    "its",
    "will",
    "can",
    "should",
    "may",
    "use",
    "used",
}


def tokenize_text(text: str) -> list[str]:
    """返回小写词元列表（保留重复，供 BM25 词频统计）。"""
    tokens: list[str] = []
    for word in _WORD_RE.findall(text.lower()):
        for part in word.split("_"):
            if part and part not in _STOPWORDS:
                tokens.append(part)
    for run in _CJK_RE.findall(text):
        tokens.extend(ch for ch in run)
        if len(run) > 1:
            tokens.extend(run[index : index + 2] for index in range(len(run) - 1))
    return tokens


__all__ = ["tokenize_text"]
