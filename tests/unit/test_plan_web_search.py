"""Plan Worker 联网调研：模型决定调用 search_web 时注入外部资料。"""

from __future__ import annotations

import backend.agents.plan.graph as plan_graph_module
from backend.agents.plan.graph import plan_graph
from backend.workspace.manager import WorkspaceManager


class _FakeSearch:
    def __init__(self) -> None:
        self.queries: list[str] = []

    def search(self, query: str, max_results: int = 5):
        self.queries.append(query)
        return [
            {
                "title": "MockSearch 官方文档",
                "url": "https://example.com/docs",
                "snippet": "MockSearchHit 满减折扣参考实现",
            }
        ]


class _SearchPlanLLM:
    """探测轮请求 search_web；生成轮回写搜到的外部资料。"""

    def __init__(self) -> None:
        self.generate_content: list[str] = []

    def generate_with_tools(self, messages, tools):
        return {
            "content": "",
            "tool_calls": [
                {
                    "id": "web-1",
                    "name": "search_web",
                    "arguments": '{"query": "满减折扣算法 python"}',
                }
            ],
        }

    def generate(self, messages):
        last = str(messages[-1].get("content") or "")
        self.generate_content.append(last)
        return (
            "=== FILE: SPEC.md ===\n"
            "# Spec: 需求实现\n\n"
            "## 目标\n实现满减折扣计算器\n\n"
            "## 非目标\n无\n\n"
            "## 入口契约\nmain.py 中 run()\n\n"
            "## 文件结构\nmain.py、README.md\n\n"
            "## 验收标准\n可 import main\n"
        )


def _initial() -> dict:
    return {
        "task": {
            "id": "plan-web",
            "user_id": "eval",
            "type": "BUILD",
            "request": {"message": "帮我实现一个满减折扣计算器"},
        },
        "events": [],
        "handoff_count": 0,
        "max_handoffs": 5,
    }


def test_plan_calls_search_web_and_injects_results(
    tmp_path, monkeypatch
) -> None:
    workspace = WorkspaceManager(tmp_path / "workspaces")
    fake_search = _FakeSearch()
    llm = _SearchPlanLLM()
    monkeypatch.setattr(plan_graph_module, "create_llm_provider", lambda: llm)

    graph = plan_graph(workspace, web_search=fake_search)
    result = graph.invoke(_initial())

    assert result["status"] == "SUCCESS"
    assert fake_search.queries == ["满减折扣算法 python"]
    assert any(
        event["type"] == "plan_web_search"
        and event["payload"]["ok"] is True
        and event["payload"]["query"] == "满减折扣算法 python"
        for event in result["events"]
    )
    # 搜索结果以【工具观察】（不可信资料）形式进入最终生成上下文
    assert any("MockSearchHit" in content for content in llm.generate_content)
    spec_path = workspace.path("eval", "plan-web") / "SPEC.md"
    assert spec_path.is_file()


def test_plan_without_web_search_keeps_plain_path(tmp_path, monkeypatch) -> None:
    workspace = WorkspaceManager(tmp_path / "workspaces")

    class _PlainLLM:
        def generate(self, messages):
            return (
                "=== FILE: SPEC.md ===\n"
                "# Spec: 需求实现\n\n## 目标\nx\n\n## 文件结构\nmain.py\n"
            )

    monkeypatch.setattr(plan_graph_module, "create_llm_provider", lambda: _PlainLLM())
    graph = plan_graph(workspace)
    result = graph.invoke(_initial())

    assert result["status"] == "SUCCESS"
    assert not any(
        event["type"] == "plan_web_search" for event in result["events"]
    )
