"""工具权限策略（D1）：按 Agent 身份给出 allowed 权限集合。

约定：worker 不再自行声明"我能用什么权限"，只声明自己的身份；
权限来源收敛到本模块的 Agent→permission 映射。registry.invoke 仍做
最终越权校验（allowed 集合 × 工具 spec.permission），策略错误只会
导致调用被拒，不会扩大权限。
"""

from __future__ import annotations

PERMISSION_READ = "read"
PERMISSION_WRITE = "write"
PERMISSION_EXECUTE = "execute"

# Agent → 允许的权限类别（工具权限粒度 read/write/execute）。
# assistant：只读情报（检索/结构概览）；plan：调研读取 + 工作区落盘（SPEC）；
# build：工作区落盘；
# verify：落盘（写探测测试）+ 白名单执行（烟测/探测）。
AGENT_PERMISSIONS: dict[str, frozenset[str]] = {
    "assistant": frozenset({PERMISSION_READ}),
    "plan": frozenset({PERMISSION_READ, PERMISSION_WRITE}),
    "build": frozenset({PERMISSION_WRITE}),
    "verify": frozenset({PERMISSION_WRITE, PERMISSION_EXECUTE}),
}


class PermissionPolicy:
    """权限来源：agent 身份 → allowed 权限集合（默认内置映射，可注入覆盖）。"""

    def __init__(self, mapping: dict[str, frozenset[str]] | None = None) -> None:
        self._mapping = mapping or AGENT_PERMISSIONS

    def allowed_for(self, agent: str) -> frozenset[str]:
        allowed = self._mapping.get(agent)
        if allowed is None:
            raise KeyError(f"未知 Agent/权限策略: {agent!r}")
        return allowed


__all__ = [
    "AGENT_PERMISSIONS",
    "PERMISSION_EXECUTE",
    "PERMISSION_READ",
    "PERMISSION_WRITE",
    "PermissionPolicy",
]
