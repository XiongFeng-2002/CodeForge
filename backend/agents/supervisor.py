"""Supervisor 编排：意图路由 -> 派发子 Agent -> 移交监督 -> 收尾。

状态分区（TypedDict）：
- task：任务快照（id / request）
- events：事件序列（带 reducer，按 seq 去重）
- handoff_count / max_handoffs：移交计数与上限（防循环）
- status / result / error：执行结果
- current_agent：当前派发的 Agent
- handoff：子 Agent 申请的移交
"""

from __future__ import annotations

import operator
from collections.abc import Callable
from typing import Annotated, Any, TypedDict

from langgraph.graph import END, StateGraph

from backend.agents.delivery import make_delivery_node
from backend.workspace.delivery import DeliveryService


class HandoffRequest(TypedDict):
    target: str
    reason: str
    context: str
    attempt: int


class SupervisorState(TypedDict):
    task: dict
    events: Annotated[list[dict], operator.add]
    handoff_count: int
    max_handoffs: int
    current_agent: str | None
    status: str | None
    result: dict | None
    error: str | None
    handoff: HandoffRequest | None
    worker_state: dict  # worker 子图内部中间状态（设计测试/执行结果等，不回流父图）


def _route_node(router) -> Callable[[SupervisorState], dict]:
    def route(state: SupervisorState) -> dict:
        request = state.get("task", {}).get("request", {})
        agent_name = router.route(request.get("message", ""), request)
        return {
            "current_agent": agent_name,
            "events": [{"type": "routed", "payload": {"agent": agent_name}}],
        }

    return route


def _invoke_agent_node(agents: dict[str, Any]) -> Callable[[SupervisorState], dict]:
    def invoke(state: SupervisorState) -> dict:
        agent_name = state.get("current_agent")
        if agent_name not in agents:
            return {
                "status": "FAILED",
                "error": f"未知 Agent: {agent_name}",
                "events": [],
            }

        spec = agents[agent_name]
        before = list(state.get("events", []))
        added: list[dict] = [{"type": "agent_started", "payload": {"agent": agent_name}}]

        # 子图只回传增量字段；events 增量 = 子图合并后 events 减去调用前长度
        sub_state = spec.build().invoke(state)
        merged_events = list(sub_state.get("events", []))
        added.extend(merged_events[len(before):])
        added.append({"type": "agent_completed", "payload": {"agent": agent_name}})

        status = sub_state.get("status")
        handoff = sub_state.get("handoff")
        # 防呆：子 Agent 未返回终态且未申请移交 -> 判失败，避免 supervisor 无限重跑
        if status is None and not handoff:
            status = "FAILED"
            sub_state = {
                **sub_state,
                "status": status,
                "error": f"Agent {agent_name} 未返回终态且未申请移交",
            }

        return {
            "status": status,
            "result": sub_state.get("result"),
            "error": sub_state.get("error"),
            "handoff": handoff,
            "events": added,
        }

    return invoke


def _handle_handoff_node(
    agents: dict[str, Any],
    max_handoffs: int,
) -> Callable[[SupervisorState], dict]:
    def handle(state: SupervisorState) -> dict:
        handoff = state.get("handoff") or {}
        target = handoff.get("target", "")
        new_count = state.get("handoff_count", 0) + 1

        added: list[dict] = [
            {
                "type": "handoff",
                "payload": {
                    "target": target,
                    "reason": handoff.get("reason", ""),
                    "context": handoff.get("context", ""),
                },
            }
        ]

        if target not in agents:
            return {
                "status": "FAILED",
                "error": f"移交目标不存在: {target}",
                "handoff": None,
                "handoff_count": new_count,
                "events": added,
            }

        if new_count >= max_handoffs:
            return {
                "status": "FAILED",
                "error": f"移交次数超限（{max_handoffs}），任务中止",
                "handoff": None,
                "handoff_count": new_count,
                "events": added,
            }

        return {
            "current_agent": target,
            "handoff": None,
            "handoff_count": new_count,
            # 移交 = 换下一个 worker 干活：清空上一位的终态，避免残留 SUCCESS 直接收尾
            "status": None,
            "result": None,
            "error": None,
            # 移交上下文快照写入 worker_state，供目标 worker 使用
            "worker_state": {"handoff_context": handoff},
            "events": added,
        }

    return handle


def build_supervisor(
    *,
    agents: dict[str, Any],
    router: Any,
    checkpointer: Any = None,
    max_handoffs: int = 3,
    delivery: DeliveryService | None = None,
):
    """构建并编译 Supervisor 图。

    delivery 传入时：BUILD 任务验证通过后进入交付交互（interrupt 询问 → resume 执行）。
    """
    graph = StateGraph(SupervisorState)
    base_route = _route_node(router)

    def _plan_first_route(state: SupervisorState) -> dict:
        """BUILD 类需求先进 Plan（Spec-Driven），显式 task_type_hint=build 除外。

        只有 agents 注册了 plan worker 才启用（default_agents/测试 stub 不受影响）；
        评测任务带 task_type_hint=build（需求已规格化）直接实现。
        """
        routed = base_route(state)
        if routed.get("current_agent") == "build" and "plan" in agents:
            request = (state.get("task") or {}).get("request") or {}
            hint = str(request.get("task_type_hint") or "").strip().lower()
            if hint != "build":
                routed["current_agent"] = "plan"
                for event in routed.get("events", []):
                    if event.get("type") == "routed":
                        event["payload"]["agent"] = "plan"
        return routed

    graph.add_node("route", _plan_first_route)
    graph.add_node("invoke_agent", _invoke_agent_node(agents))
    graph.add_node("handle_handoff", _handle_handoff_node(agents, max_handoffs))
    if delivery is not None:
        graph.add_node("deliver", make_delivery_node(delivery))

    def _needs_delivery(state: SupervisorState) -> bool:
        return (
            delivery is not None
            and state.get("status") in {"SUCCESS", "DEGRADED"}
            and (state.get("task") or {}).get("type") == "BUILD"
        )

    def _after_invoke(state: SupervisorState) -> str:
        if state.get("handoff"):
            return "handle_handoff"
        if state.get("status") in {
            "SUCCESS",
            "FAILED",
            "WAITING_HUMAN",
            "DEGRADED",
        }:
            return "deliver" if _needs_delivery(state) else END
        return "invoke_agent"

    def _after_handoff(state: SupervisorState) -> str:
        if state.get("status") in {
            "SUCCESS",
            "FAILED",
            "WAITING_HUMAN",
            "DEGRADED",
        }:
            return "deliver" if _needs_delivery(state) else END
        return "invoke_agent"

    graph.set_entry_point("route")
    graph.add_edge("route", "invoke_agent")
    path_map: dict[str, str] = {
        "invoke_agent": "invoke_agent",
        "handle_handoff": "handle_handoff",
        END: END,
    }
    if delivery is not None:
        path_map["deliver"] = "deliver"
        graph.add_edge("deliver", END)
    graph.add_conditional_edges("invoke_agent", _after_invoke, path_map)
    graph.add_conditional_edges("handle_handoff", _after_handoff, path_map)

    return graph.compile(checkpointer=checkpointer)
