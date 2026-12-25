"""Tool Registry（MCP 对齐）：注册 / 参数校验 / 权限 / 超时。

每个工具：name / description / inputSchema(JSON Schema) / permission / timeout。
permission 取值 read / write / execute；调用时声明 allowed 集合，越权抛 ToolPermissionError。
"""

from __future__ import annotations

import queue
import threading
from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass, field
from typing import Any


class ToolPermissionError(Exception):
    """工具调用越权。"""


class ToolTimeoutError(Exception):
    """工具调用超时。"""


@dataclass(frozen=True)
class ToolSpec:
    """工具定义，与 MCP 工具协议对齐。"""

    name: str
    description: str
    permission: str  # read / write / execute
    timeout: float = 30.0
    inputSchema: dict | None = None  # JSON Schema，required 用于参数校验


@dataclass
class ToolRegistry:
    """统一工具注册与调用入口。"""

    _tools: dict[str, tuple[ToolSpec, Callable[..., Any]]] = field(default_factory=dict)

    def register(self, spec: ToolSpec, fn: Callable[..., Any]) -> None:
        if spec.name in self._tools:
            raise ValueError(f"工具 {spec.name} 已注册")
        self._tools[spec.name] = (spec, fn)

    def invoke(self, name: str, **kwargs: Any) -> Any:
        if name not in self._tools:
            raise KeyError(f"未注册的工具: {name}")
        spec, fn = self._tools[name]

        allowed = kwargs.pop("allowed", None)
        if allowed is not None and spec.permission not in set(allowed):
            raise ToolPermissionError(
                f"工具 {name} 需要权限 {spec.permission!r}，当前允许: {sorted(allowed)}"
            )

        self._validate_arguments(spec, kwargs)
        return self._run_with_timeout(fn, spec, kwargs)

    def _validate_arguments(self, spec: ToolSpec, kwargs: dict[str, Any]) -> None:
        required = (spec.inputSchema or {}).get("required") or []
        missing = [name for name in required if name not in kwargs]
        if missing:
            raise TypeError(f"缺少必需参数: {', '.join(missing)}")

    def _run_with_timeout(self, fn: Callable[..., Any], spec: ToolSpec, kwargs: dict[str, Any]) -> Any:
        box: queue.Queue[tuple[str, Any]] = queue.Queue(maxsize=1)

        def _run() -> None:
            try:
                box.put(("ok", fn(**kwargs)))
            except BaseException as exc:  # noqa: BLE001 - 跨线程传播原始异常
                box.put(("err", exc))

        thread = threading.Thread(target=_run, daemon=True)
        thread.start()
        try:
            status, value = box.get(timeout=spec.timeout)
        except queue.Empty:
            raise ToolTimeoutError(f"工具 {spec.name} 执行超时（{spec.timeout}s）") from None
        if status == "err":
            raise value
        return value


def tool_spec_to_openai_schema(
    spec: ToolSpec,
    drop_params: tuple[str, ...] = (),
) -> dict:
    """把注册表 ToolSpec 转成 OpenAI function calling 的 tools 项。

    模型侧看到的 schema 只来自注册表（单一事实来源），worker 不再手写 dict。
    drop_params：对模型隐藏执行层注入的字段（如 read_file 的 root），
    避免模型传入任意路径；执行时由 worker 注入真实值。
    """
    parameters = deepcopy(spec.inputSchema) or {
        "type": "object",
        "properties": {},
        "additionalProperties": False,
    }
    properties = parameters.setdefault("properties", {})
    required = parameters.get("required")
    for name in drop_params:
        properties.pop(name, None)
        if required and name in required:
            required.remove(name)
    return {
        "type": "function",
        "function": {
            "name": spec.name,
            "description": spec.description,
            "parameters": parameters,
        },
    }
