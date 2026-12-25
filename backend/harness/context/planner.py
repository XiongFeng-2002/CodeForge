"""全局 token 滚动预算（B4②）：超预算按优先级逐级降级，而不是尾部截断。

分层预算（available 之外的 5% 留作 slack，给 ContextBuilder 的 per-item
截断兜底）：
- memory（更早摘要/画像）：20%，优先丢；
- window（最近对话原文）：30%，从最旧开始丢；元素可以是 (role, content) 元组
  （角色分层形态）或纯字符串（历史兼容）；
- evidence（检索证据）：45%，最后才降级。

系统提示与当前问题不在本规划范围内：调用方保证它们永远完整在场。
"""

from __future__ import annotations

from backend.harness.context import estimate_tokens

MEMORY_SHARE = 0.20
WINDOW_SHARE = 0.30
EVIDENCE_SHARE = 0.45


def _tokens_of(item: object) -> int:
    """元素 token 估算：支持 (role, content) 元组与纯字符串两种形态。"""
    if isinstance(item, (tuple, list)) and len(item) == 2:
        return estimate_tokens(str(item[1]))
    return estimate_tokens(str(item))


def _fit_recent(items: list, max_tokens: int) -> list:
    """从最旧开始丢，保留最近（输入为时间正序）。"""
    kept: list = []
    total = 0
    for item in reversed(items):
        token = _tokens_of(item)
        if kept and total + token > max_tokens:
            break
        kept.append(item)
        total += token
    kept.reverse()
    return kept


def _fit_priority(items: list[str], max_tokens: int) -> list[str]:
    """保留列表前部（调用方已按重要度排序），超出即丢尾部。"""
    kept: list[str] = []
    total = 0
    for item in items:
        token = estimate_tokens(item)
        if kept and total + token > max_tokens:
            break
        kept.append(item)
        total += token
    return kept


def plan_context(
    available_tokens: int,
    *,
    window: list,
    memory: list[str],
    evidence: list[str],
) -> dict:
    """按分层预算裁剪各层，返回保留列表与 dropped 统计（供审计）。"""
    if available_tokens <= 0:
        return {
            "window": [],
            "memory": [],
            "evidence": [],
            "dropped": {
                "window": len(window),
                "memory": len(memory),
                "evidence": len(evidence),
            },
        }
    planned_window = _fit_recent(window, int(available_tokens * WINDOW_SHARE))
    planned_memory = _fit_priority(memory, int(available_tokens * MEMORY_SHARE))
    planned_evidence = _fit_priority(
        evidence, int(available_tokens * EVIDENCE_SHARE)
    )
    return {
        "window": planned_window,
        "memory": planned_memory,
        "evidence": planned_evidence,
        "dropped": {
            "window": len(window) - len(planned_window),
            "memory": len(memory) - len(planned_memory),
            "evidence": len(evidence) - len(planned_evidence),
        },
    }


__all__ = [
    "EVIDENCE_SHARE",
    "MEMORY_SHARE",
    "WINDOW_SHARE",
    "plan_context",
]
