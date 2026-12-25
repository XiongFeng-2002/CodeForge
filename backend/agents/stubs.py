"""开发期 stub 子 Agent：让 Supervisor 闭环先跑通，后续逐个替换为真实实现。"""

from __future__ import annotations

from typing import Any

from langgraph.graph import END, StateGraph

from backend.agents.base import AgentSpec
from backend.agents.supervisor import SupervisorState
from backend.llm import create_llm_provider
from backend.sandbox.base import Sandbox
from backend.sandbox.local import LocalSandbox
from backend.workspace.manager import WorkspaceManager


def _stub_graph(agent_name: str, result_key: str | None = None):
    """构造一个立即成功的 stub 子图。"""

    def node(state: SupervisorState) -> dict:
        result: dict[str, Any] = {"agent": agent_name}
        if result_key:
            result[result_key] = f"{agent_name} stub：已接收任务（待接入真实实现）"
        return {"status": "SUCCESS", "result": result, "events": []}

    graph = StateGraph(SupervisorState)
    graph.add_node("stub", node)
    graph.set_entry_point("stub")
    graph.add_edge("stub", END)
    return graph.compile()


def _make_assistant_stub():
    """Assistant stub：真实调用 LLM（.env 配好 LLM_* 即走真实模型，测试强制 mock）。"""

    def node(state: SupervisorState) -> dict:
        request = state["task"].get("request", {})
        message = request.get("message", "")
        provider = create_llm_provider()
        answer = provider.generate([{"role": "user", "content": message}])
        return {
            "status": "SUCCESS",
            "result": {"agent": "assistant", "answer": answer},
            "events": [],
        }

    graph = StateGraph(SupervisorState)
    graph.add_node("assistant_stub", node)
    graph.set_entry_point("assistant_stub")
    graph.add_edge("assistant_stub", END)
    return graph.compile()


def default_agents() -> dict[str, AgentSpec]:
    """返回三个 stub Worker（assistant 带 answer、verify 带 report，供 API 展示）。"""
    return {
        "assistant": AgentSpec("assistant", "知识问答（stub）", _make_assistant_stub),
        "build": AgentSpec("build", "代码生成与改进（stub）", lambda: _stub_graph("build")),
        "verify": AgentSpec("verify", "测试设计与验证（stub）", lambda: _stub_graph("verify", "report")),
    }


def real_agents(
    workspace: WorkspaceManager | None = None,
    sandbox: Sandbox | None = None,
    knowledge_service=None,
    repo_store=None,
    memory_service=None,
    emit=None,
    task_store=None,
    web_search=None,
) -> dict[str, AgentSpec]:
    """真实 Worker 注册：
    assistant（注入 knowledge/repo 后为“检索举证问答”，否则降级纯 LLM stub）/
    build（LLM 生成代码）/ verify（测试验证）。
    """
    from backend.agents.assistant.graph import assistant_graph
    from backend.agents.build.graph import build_graph
    from backend.agents.plan.graph import plan_graph
    from backend.agents.verify.graph import verify_graph

    ws = workspace or WorkspaceManager()
    sandbox = sandbox or LocalSandbox()
    assistant_spec = (
        AgentSpec(
            "assistant",
            "知识问答（检索举证）",
            lambda: assistant_graph(
                repo_store=repo_store,
                knowledge=knowledge_service,
                memory_service=memory_service,
                emit=emit,
                task_store=task_store,
            ),
        )
        if knowledge_service is not None and repo_store is not None
        else AgentSpec("assistant", "知识问答", _make_assistant_stub)
    )
    return {
        "assistant": assistant_spec,
        "plan": AgentSpec(
            "plan",
            "项目规划（需求 → 结构化规格 SPEC.md）",
            lambda: plan_graph(ws, web_search=web_search),
        ),
        "build": AgentSpec("build", "代码生成与改进", lambda: build_graph(ws)),
        "verify": AgentSpec("verify", "测试设计与验证", lambda: verify_graph(ws, sandbox)),
    }


__all__ = ["default_agents", "real_agents"]
