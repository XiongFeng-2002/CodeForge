"""B4② 全局 token 滚动预算：分层裁剪与降级顺序。"""

from __future__ import annotations

from backend.harness.context.planner import plan_context


def _chunk(text: str, width: int = 4) -> list[str]:
    return [text[index : index + width] for index in range(0, len(text), width)]


def test_plan_respects_layer_shares() -> None:
    # 每个 item 约 1 token（4 字符）
    window = _chunk("w" * (40 * 4))
    memory = _chunk("m" * (30 * 4))
    evidence = _chunk("e" * (50 * 4))

    planned = plan_context(
        100,
        window=window,
        memory=memory,
        evidence=evidence,
    )
    assert len(planned["window"]) == 30  # 30%
    assert len(planned["memory"]) == 20  # 20%
    assert len(planned["evidence"]) == 45  # 45%
    assert planned["dropped"] == {"window": 10, "memory": 10, "evidence": 5}


def test_window_drops_oldest_first() -> None:
    window = [f"第 {index} 轮" for index in range(8)]
    planned = plan_context(
        8,  # 每个 item 至少 1 token，只能留 2 条（30% ≈ 2）
        window=window,
        memory=[],
        evidence=[],
    )
    assert planned["window"] == window[-2:]


def test_memory_keeps_head_priority() -> None:
    memory = ["digest-1", "profile-1", "old-summary-1", "old-summary-2"]
    planned = plan_context(
        8,
        window=[],
        memory=memory,
        evidence=[],
    )
    # memory 20% ≈ 1 条：保留最前面的 digest
    assert planned["memory"] == ["digest-1"]


def test_no_budget_drops_everything() -> None:
    planned = plan_context(
        0,
        window=["a"],
        memory=["b"],
        evidence=["c"],
    )
    assert planned["window"] == []
    assert planned["memory"] == []
    assert planned["evidence"] == []
    assert planned["dropped"] == {"window": 1, "memory": 1, "evidence": 1}


def test_window_supports_role_tuples() -> None:
    """角色分层形态：window 元素是 (role, content)，裁剪仍从最旧开始。"""
    window = [
        ("user", "第一轮问题"),
        ("assistant", "第一轮回答"),
        ("user", "第二轮问题"),
        ("assistant", "第二轮回答"),
    ]
    planned = plan_context(
        8,  # 每个元素至少 1 token，30% ≈ 2 条
        window=window,
        memory=[],
        evidence=[],
    )
    assert planned["window"] == window[-2:]
