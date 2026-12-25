"""D1 权限策略：Agent→allowed 映射、越权拒绝与策略注入。"""

from __future__ import annotations

import pytest

from backend.harness.permissions.policy import (
    AGENT_PERMISSIONS,
    PERMISSION_EXECUTE,
    PERMISSION_READ,
    PERMISSION_WRITE,
    PermissionPolicy,
)
from backend.sandbox.local import LocalSandbox
from backend.tools.builtin_tools import create_default_registry
from backend.tools.tool_registry import ToolPermissionError


def test_default_policy_mapping() -> None:
    policy = PermissionPolicy()
    assert policy.allowed_for("assistant") == frozenset({PERMISSION_READ})
    assert policy.allowed_for("plan") == frozenset(
        {PERMISSION_READ, PERMISSION_WRITE}
    )
    assert policy.allowed_for("build") == frozenset({PERMISSION_WRITE})
    assert policy.allowed_for("verify") == frozenset(
        {PERMISSION_WRITE, PERMISSION_EXECUTE}
    )


def test_policy_rejects_unknown_agent() -> None:
    with pytest.raises(KeyError, match="未知 Agent"):
        PermissionPolicy().allowed_for("root")


def test_assistant_policy_cannot_write(tmp_path) -> None:
    registry = create_default_registry()
    allowed = PermissionPolicy().allowed_for("assistant")
    with pytest.raises(ToolPermissionError):
        registry.invoke(
            "write_file",
            root=str(tmp_path),
            relative_path="evil.py",
            content="x",
            allowed=allowed,
        )


def test_verify_policy_allows_write_and_whitelisted_execute(tmp_path) -> None:
    registry = create_default_registry(sandbox=LocalSandbox())
    allowed = PermissionPolicy().allowed_for("verify")

    registry.invoke(
        "write_file",
        root=str(tmp_path),
        relative_path="test_ok.py",
        content="def test_ok():\n    assert True\n",
        allowed=allowed,
    )
    result = registry.invoke(
        "run_command",
        root=str(tmp_path),
        argv=["python", "-m", "pytest", "-q"],
        allowed=allowed,
        timeout=60,
    )
    assert result["passed"] is True


def test_injected_policy_overrides_defaults(tmp_path) -> None:
    """策略可注入：把 build 降级为只读后，build 的写调用应被拒绝。"""
    registry = create_default_registry()
    policy = PermissionPolicy(mapping={"build": frozenset({PERMISSION_READ})})
    with pytest.raises(ToolPermissionError):
        registry.invoke(
            "write_file",
            root=str(tmp_path),
            relative_path="main.py",
            content="x",
            allowed=policy.allowed_for("build"),
        )


def test_mapping_constants_are_stable() -> None:
    assert AGENT_PERMISSIONS["assistant"] == frozenset({"read"})
    assert AGENT_PERMISSIONS["verify"] == frozenset({"write", "execute"})
