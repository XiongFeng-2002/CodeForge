"""Agent 契约：每个子 Agent 是一个 AgentSpec，build() 返回编译后的 LangGraph 子图。

子图输入：state["task"]（Task 快照，含 request）；
子图输出（partial update）：status / result / error / events(增量) / handoff。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class AgentSpec:
    """子 Agent 描述与子图工厂。"""

    name: str
    description: str
    build: Callable[[], Any]  # 返回编译后的 LangGraph 子图