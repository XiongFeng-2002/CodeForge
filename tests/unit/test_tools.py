"""Tool Registry 约定测试：注册 / 参数校验 / 权限 / 超时 / 路径安全。"""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from backend.sandbox.local import LocalSandbox
from backend.tools.builtin_tools import (
    READ_FILE_SPEC,
    REPOSITORY_SUMMARY_SPEC,
    RUN_COMMAND_SPEC,
    WRITE_FILE_SPEC,
    create_default_registry,
    read_file,
    repository_summary,
)
from backend.tools.tool_registry import (
    ToolPermissionError,
    ToolRegistry,
    ToolSpec,
    ToolTimeoutError,
    tool_spec_to_openai_schema,
)


def test_read_file_within_root(tmp_path) -> None:
    (tmp_path / "a.txt").write_text("line1\nline2\nline3\n", encoding="utf-8")
    registry = ToolRegistry()
    registry.register(READ_FILE_SPEC, read_file)

    content = registry.invoke("read_file", root=str(tmp_path), relative_path="a.txt")
    assert content == "line1\nline2\nline3"

    window = registry.invoke(
        "read_file", root=str(tmp_path), relative_path="a.txt", start_line=2, end_line=3
    )
    assert window == "line2\nline3"


def test_read_file_escape_rejected(tmp_path, tmp_path_factory) -> None:
    outside = tmp_path_factory.mktemp("outside")
    (outside / "secret.txt").write_text("secret", encoding="utf-8")
    registry = ToolRegistry()
    registry.register(READ_FILE_SPEC, read_file)

    with pytest.raises(ValueError, match="路径越界"):
        registry.invoke(
            "read_file",
            root=str(tmp_path),
            relative_path=f"../{outside.name}/secret.txt",
        )


def test_required_argument_validation() -> None:
    registry = ToolRegistry()
    registry.register(READ_FILE_SPEC, read_file)
    with pytest.raises(TypeError, match="缺少必需参数"):
        registry.invoke("read_file", root=str(Path.cwd()))


def test_permission_guard() -> None:
    spec = ToolSpec(name="run_cmd", description="执行命令", permission="execute", timeout=1)
    registry = ToolRegistry()
    registry.register(spec, lambda command: "ok")

    with pytest.raises(ToolPermissionError):
        registry.invoke("run_cmd", allowed={"read"}, command="echo hi")
    assert registry.invoke("run_cmd", allowed={"read", "execute"}, command="echo hi") == "ok"


def test_timeout_enforced() -> None:
    spec = ToolSpec(name="slow", description="慢工具", permission="read", timeout=0.1)
    registry = ToolRegistry()
    registry.register(spec, lambda: time.sleep(5))

    with pytest.raises(ToolTimeoutError):
        registry.invoke("slow")


def test_duplicate_registration_rejected() -> None:
    registry = ToolRegistry()
    registry.register(READ_FILE_SPEC, read_file)
    with pytest.raises(ValueError, match="已注册"):
        registry.register(READ_FILE_SPEC, read_file)


def test_tool_spec_converts_to_openai_schema() -> None:
    schema = tool_spec_to_openai_schema(REPOSITORY_SUMMARY_SPEC)
    assert schema == {
        "type": "function",
        "function": {
            "name": "repository_summary",
            "description": REPOSITORY_SUMMARY_SPEC.description,
            "parameters": {
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
        },
    }


def test_repository_summary_tool_via_registry(tmp_path) -> None:
    (tmp_path / "main.py").write_text(
        '"""入口模块。"""\n\ndef run():\n    return "ok"\n', encoding="utf-8"
    )
    registry = create_default_registry()

    result = registry.invoke(
        "repository_summary", repo_path=str(tmp_path), allowed={"read"}
    )
    assert result["file_count"] == 1
    assert result["dir_count"] >= 1
    assert "main.py" in result["text"]

    # 只读工具在未授予 read 权限时越权拒绝
    with pytest.raises(ToolPermissionError):
        registry.invoke(
            "repository_summary", repo_path=str(tmp_path), allowed={"execute"}
        )


def test_repository_summary_impl_matches_registered_spec() -> None:
    registry = create_default_registry()
    spec = registry._tools["repository_summary"][0]
    assert spec is REPOSITORY_SUMMARY_SPEC
    assert repository_summary is registry._tools["repository_summary"][1]


def test_write_file_via_registry(tmp_path) -> None:
    registry = create_default_registry()
    result = registry.invoke(
        "write_file",
        root=str(tmp_path),
        relative_path="src/main.py",
        content="print('hi')",
        allowed={"write"},
    )
    assert result == {"path": "src/main.py", "chars": 11}
    assert (tmp_path / "src" / "main.py").read_text(encoding="utf-8") == "print('hi')"

    with pytest.raises(ValueError, match="路径越界"):
        registry.invoke(
            "write_file",
            root=str(tmp_path),
            relative_path="../evil.py",
            content="x",
            allowed={"write"},
        )

    with pytest.raises(ToolPermissionError):
        registry.invoke(
            "write_file",
            root=str(tmp_path),
            relative_path="no.txt",
            content="x",
            allowed={"read"},
        )


def test_run_command_via_registry_executes_whitelisted(tmp_path) -> None:
    registry = create_default_registry(sandbox=LocalSandbox())
    (tmp_path / "test_ok.py").write_text(
        "def test_ok():\n    assert True\n", encoding="utf-8"
    )

    result = registry.invoke(
        "run_command",
        root=str(tmp_path),
        argv=["python", "-m", "pytest", "-q"],
        allowed={"execute"},
        timeout=60,
    )
    assert result["passed"] is True
    assert result["returncode"] == 0


def test_run_command_rejects_non_whitelisted_command(tmp_path) -> None:
    registry = create_default_registry(sandbox=LocalSandbox())
    with pytest.raises(ValueError, match="白名单"):
        registry.invoke(
            "run_command",
            root=str(tmp_path),
            argv=["python", "-m", "pip", "install", "requests"],
            allowed={"execute"},
        )
    with pytest.raises(ValueError, match="只允许 python"):
        registry.invoke(
            "run_command",
            root=str(tmp_path),
            argv=["cmd", "/c", "dir"],
            allowed={"execute"},
        )
    with pytest.raises(ToolPermissionError):
        registry.invoke(
            "run_command",
            root=str(tmp_path),
            argv=["python", "-m", "pytest", "-q"],
            allowed={"read"},
        )


def test_run_command_spec_fields() -> None:
    assert RUN_COMMAND_SPEC.permission == "execute"
    assert WRITE_FILE_SPEC.permission == "write"
