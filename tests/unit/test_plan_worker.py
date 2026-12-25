"""Plan Worker 测试：需求 → SPEC.md 产物与 handoff；supervisor plan-first 路由。"""

from __future__ import annotations

from langgraph.graph import END, StateGraph

from backend.agents.base import AgentSpec
from backend.agents.intent import RuleIntentRouter
from backend.agents.plan.graph import plan_graph
from backend.agents.supervisor import SupervisorState, build_supervisor
from backend.workspace.manager import WorkspaceManager


def _initial(message: str, task_type_hint: str | None = None) -> dict:
    request: dict = {"message": message}
    if task_type_hint:
        request["task_type_hint"] = task_type_hint
    return {
        "task": {
            "id": "plan-test",
            "user_id": "eval",
            "type": "BUILD",
            "request": request,
        },
        "events": [],
        "handoff_count": 0,
        "max_handoffs": 5,
    }


def test_plan_graph_writes_spec_and_hands_off_to_build(tmp_path) -> None:
    workspace = WorkspaceManager(tmp_path / "workspaces")
    graph = plan_graph(workspace)
    result = graph.invoke(_initial("帮我实现一个满减折扣计算器"))

    assert result["status"] == "SUCCESS"
    assert result["result"]["agent"] == "plan"
    assert result["handoff"]["target"] == "build"
    assert "SPEC.md" in result["handoff"]["context"]["files"]

    spec_path = workspace.path("eval", "plan-test") / "SPEC.md"
    assert spec_path.is_file()
    spec = spec_path.read_text(encoding="utf-8")
    assert "# Spec" in spec
    assert "## 目标" in spec  # mock LLM 输出不可解析 → fallback 结构化规格
    assert any(
        event["type"] == "plan_generated" for event in result["events"]
    )


def _stub_agent(agent_name: str):
    def node(state: SupervisorState) -> dict:
        return {
            "status": "SUCCESS",
            "result": {"agent": agent_name},
            "events": [],
        }

    graph = StateGraph(SupervisorState)
    graph.add_node("stub", node)
    graph.set_entry_point("stub")
    graph.add_edge("stub", END)
    return graph.compile()


def _agents_with_plan() -> dict:
    return {
        "assistant": AgentSpec("assistant", "qa", lambda: _stub_agent("assistant")),
        "plan": AgentSpec("plan", "plan", lambda: _stub_agent("plan")),
        "build": AgentSpec("build", "build", lambda: _stub_agent("build")),
        "verify": AgentSpec("verify", "verify", lambda: _stub_agent("verify")),
    }


def test_supervisor_routes_build_to_plan_first_without_hint() -> None:
    supervisor = build_supervisor(
        agents=_agents_with_plan(),
        router=RuleIntentRouter(),
    )
    result = supervisor.invoke(
        _initial("帮我实现一个满减折扣计算器"),
        config={"configurable": {"thread_id": "t-1"}},
    )
    assert result["result"]["agent"] == "plan"
    assert any(
        event["type"] == "routed" and event["payload"]["agent"] == "plan"
        for event in result["events"]
    )


def test_supervisor_build_hint_bypasses_plan() -> None:
    supervisor = build_supervisor(
        agents=_agents_with_plan(),
        router=RuleIntentRouter(),
    )
    result = supervisor.invoke(
        _initial("帮我实现一个满减折扣计算器", task_type_hint="build"),
        config={"configurable": {"thread_id": "t-2"}},
    )
    assert result["result"]["agent"] == "build"


def test_supervisor_without_plan_keeps_build_routing() -> None:
    agents = {
        "assistant": AgentSpec("assistant", "qa", lambda: _stub_agent("assistant")),
        "build": AgentSpec("build", "build", lambda: _stub_agent("build")),
        "verify": AgentSpec("verify", "verify", lambda: _stub_agent("verify")),
    }
    supervisor = build_supervisor(agents=agents, router=RuleIntentRouter())
    result = supervisor.invoke(
        _initial("帮我实现一个计算器"),
        config={"configurable": {"thread_id": "t-3"}},
    )
    assert result["result"]["agent"] == "build"


__all__: list[str] = []
