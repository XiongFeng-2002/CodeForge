"""Supervisor 约定测试：意图路由 / 子 Agent 派发 / 移交协议 / 循环防护。"""

from __future__ import annotations

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, StateGraph

from backend.agents.base import AgentSpec
from backend.agents.intent import RuleIntentRouter
from backend.agents.stubs import default_agents
from backend.agents.supervisor import SupervisorState, build_supervisor


def _run(supervisor, message: str, task_type_hint: str | None = None) -> dict:
    request: dict = {"message": message}
    if task_type_hint:
        request["task_type_hint"] = task_type_hint
    initial = {
        "task": {
            "id": "test-task",
            "request": request,
        },
        "events": [],
        "handoff_count": 0,
        "max_handoffs": 3,
    }
    return supervisor.invoke(initial, config={"configurable": {"thread_id": "t-1"}})


def test_routes_error_message_to_verify_agent() -> None:
    supervisor = build_supervisor(agents=default_agents(), router=RuleIntentRouter())
    result = _run(supervisor, "帮我修复这个 ValueError 报错")
    assert result["status"] == "SUCCESS"
    assert result["result"]["agent"] == "verify"
    assert any(event["type"] == "routed" and event["payload"]["agent"] == "verify"
               for event in result["events"])


def test_routes_build_message_to_build_agent() -> None:
    supervisor = build_supervisor(agents=default_agents(), router=RuleIntentRouter())
    result = _run(supervisor, "帮我实现一个用户登录模块")
    assert result["result"]["agent"] == "build"


def test_routes_question_to_assistant() -> None:
    supervisor = build_supervisor(agents=default_agents(), router=RuleIntentRouter())
    result = _run(supervisor, "这个项目的目录结构是怎样的？")
    assert result["result"]["agent"] == "assistant"
    assert "answer" in result["result"]


def test_design_question_routes_to_assistant_not_build() -> None:
    supervisor = build_supervisor(agents=default_agents(), router=RuleIntentRouter())
    result = _run(supervisor, "介绍一下这个项目的设计")
    assert result["result"]["agent"] == "assistant"


def test_task_type_hint_overrides_router() -> None:
    supervisor = build_supervisor(agents=default_agents(), router=RuleIntentRouter())
    result = _run(supervisor, "随便一句话", task_type_hint="build")
    assert result["result"]["agent"] == "build"


def test_handoff_protocol_forwards_to_target() -> None:
    def assistant_node(state: SupervisorState) -> dict:
        return {
            "status": "SUCCESS",
            "result": {"agent": "assistant", "answer": "handoff 目标已执行"},
            "events": [],
        }

    def handing_agent_node(state: SupervisorState) -> dict:
        return {
            "handoff": {
                "target": "assistant",
                "reason": "需要检索上下文",
                "context": "任务现场快照",
                "attempt": 0,
            },
            "events": [],
        }

    def _assistant_graph():
        graph = StateGraph(SupervisorState)
        graph.add_node("assistant_impl", assistant_node)
        graph.set_entry_point("assistant_impl")
        graph.add_edge("assistant_impl", END)
        return graph.compile()

    def _handing_graph():
        graph = StateGraph(SupervisorState)
        graph.add_node("handing_impl", handing_agent_node)
        graph.set_entry_point("handing_impl")
        graph.add_edge("handing_impl", END)
        return graph.compile()

    supervisor = build_supervisor(
        agents={
            "assistant": AgentSpec("assistant", "问答", _assistant_graph),
            "verify": AgentSpec("verify", "验证", _handing_graph),
        },
        router=RuleIntentRouter(),
    )
    result = _run(supervisor, "帮我修复报错")
    assert result["status"] == "SUCCESS"
    assert result["result"]["agent"] == "assistant"
    handoff_events = [event for event in result["events"] if event["type"] == "handoff"]
    assert len(handoff_events) == 1
    assert handoff_events[0]["payload"]["target"] == "assistant"
    assert result["handoff_count"] == 1


def test_handoff_loop_guard_fails_after_max() -> None:
    def loop_node(state: SupervisorState) -> dict:
        return {
            "handoff": {
                "target": "loop",
                "reason": "无限移交",
                "context": "",
                "attempt": 0,
            },
            "events": [],
        }

    def _loop_graph():
        graph = StateGraph(SupervisorState)
        graph.add_node("loop_impl", loop_node)
        graph.set_entry_point("loop_impl")
        graph.add_edge("loop_impl", END)
        return graph.compile()

    class AlwaysLoopRouter:
        def route(self, message: str, request: dict | None = None) -> str:
            return "loop"

    supervisor = build_supervisor(
        agents={"loop": AgentSpec("loop", "循环测试", _loop_graph)},
        router=AlwaysLoopRouter(),
        max_handoffs=2,
    )
    result = _run(supervisor, "任意输入")
    assert result["status"] == "FAILED"
    assert "移交次数超限" in (result.get("error") or "")
    assert result["handoff_count"] == 2
    handoffs = [event for event in result["events"] if event["type"] == "handoff"]
    assert len(handoffs) == 2


def test_supervisor_uses_checkpointer_for_recovery() -> None:
    supervisor = build_supervisor(
        agents=default_agents(),
        router=RuleIntentRouter(),
        checkpointer=InMemorySaver(),
    )
    result = _run(supervisor, "这个功能怎么实现？")
    assert result["status"] == "SUCCESS"


def test_agent_without_terminal_status_fails_fast() -> None:
    def silent_node(state: SupervisorState) -> dict:
        # 既无 status 也无 handoff：supervisor 应判失败而不是无限重跑
        return {"events": []}

    def _silent_graph():
        graph = StateGraph(SupervisorState)
        graph.add_node("silent_impl", silent_node)
        graph.set_entry_point("silent_impl")
        graph.add_edge("silent_impl", END)
        return graph.compile()

    supervisor = build_supervisor(
        agents={"assistant": AgentSpec("assistant", "静默 Agent", _silent_graph)},
        router=RuleIntentRouter(),
    )
    result = _run(supervisor, "任意问题")
    assert result["status"] == "FAILED"
    assert "未返回终态" in (result.get("error") or "")
