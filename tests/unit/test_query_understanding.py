"""对话查询理解：小模型主改写 + 规则兜底（适配测试环境 mock）。"""

from __future__ import annotations

from backend.agents.query_understanding import QueryUnderstanding, create_query_understanding


class _FakeQueryLLM:
    def generate(self, messages):
        return "retry 函数的错误处理机制是如何设计的"


class _BrokenQueryLLM:
    def generate(self, messages):
        raise RuntimeError("query model unavailable")


class _CountingQueryLLM:
    def __init__(self) -> None:
        self.calls = 0

    def generate(self, messages):
        self.calls += 1
        return "改写过的问题"


def test_query_understanding_uses_llm_when_available() -> None:
    understanding = QueryUnderstanding(_FakeQueryLLM())
    rewritten = understanding.rewrite(
        "那它的错误处理是怎么设计的呢",
        previous_message="解释一下 retry 函数做了什么",
        history=["用户：解释一下 retry 函数做了什么\n回复：retry 支持重试"],
    )
    assert rewritten == "retry 函数的错误处理机制是如何设计的"


def test_query_understanding_falls_back_on_llm_failure() -> None:
    understanding = QueryUnderstanding(_BrokenQueryLLM())
    rewritten = understanding.rewrite(
        "那它的错误处理是怎么设计的呢",
        previous_message="解释一下 retry 函数做了什么",
    )
    assert rewritten == (
        "解释一下 retry 函数做了什么 —— 追问：那它的错误处理是怎么设计的呢"
    )


def test_factory_returns_rule_fallback_in_mock_env() -> None:
    # conftest 强制 LLM_PROVIDER=mock：工厂不应创建会联网的小模型
    understanding = create_query_understanding()
    rewritten = understanding.rewrite(
        "那它呢",
        previous_message="解释一下 retry 函数做了什么",
    )
    assert rewritten == "解释一下 retry 函数做了什么 —— 追问：那它呢"


def test_marker_gate_skips_llm_when_no_pronoun() -> None:
    llm = _CountingQueryLLM()
    understanding = QueryUnderstanding(llm)

    unchanged = understanding.rewrite(
        "实现一个 LRU 脚本",
        previous_message="解释一下 retry 函数做了什么",
    )
    assert unchanged == "实现一个 LRU 脚本"
    assert llm.calls == 0

    rewritten = understanding.rewrite(
        "那它的错误处理是怎么设计的呢",
        previous_message="解释一下 retry 函数做了什么",
    )
    assert rewritten == "改写过的问题"
    assert llm.calls == 1


def test_rewrite_any_rewrites_even_without_pronoun() -> None:
    llm = _CountingQueryLLM()
    understanding = QueryUnderstanding(llm)
    assert (
        understanding.rewrite_any(
            "retry 的错误处理实现",
            history=["用户：解释 retry\n回复：retry 支持重试"],
        )
        == "改写过的问题"
    )
    assert llm.calls == 1
