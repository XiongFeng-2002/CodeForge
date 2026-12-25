"""MCP Server 适配层：ToolRegistry 只读工具 -> MCP 协议工具。

对齐点（企业形态）：
- MCP 是外部智能体/客户端接入 CodeForge 的标准协议入口（与 REST/SSE 并列），
  工具定义与执行仍走 ToolRegistry + PermissionPolicy（单一事实来源），
  本层只做 schema 收窄与调用上下文注入（repo 绑定 / 用户身份 / 权限集合）；
- 用户身份来自 HTTP 头 X-User-Id（原型最小鉴权，缺省 anonymous，与 REST 一致）。
  repo_id 作为工具参数显式传入——外部 MCP 客户端普遍无法携带自定义请求头，
  但仓库归属校验在服务端执行，跨用户访问在调用前即被拒绝；
- write / execute 权限面不对 MCP 暴露（与 assistant 一致，只读检索）；
- 越权 / 仓库不存在 / 路径越界等以 MCP ToolError 返回（工具级错误，可读且非崩溃）；
- 每次调用落 codeforge.mcp 审计日志：user / repo / tool / 耗时 / 结果。

当前暴露工具：
- repository_summary(repo_id)：仓库结构概览；
- read_file(repo_id, relative_path[, start_line, end_line])：读取仓库内文件。

挂载说明（MCP SDK 2.x）：streamable_http_app 自身带 lifespan 负责会话管理器，
挂到已有 FastAPI 后子应用 lifespan 不会被执行，因此由父应用 lifespan 显式
进入 server.session_manager.run()；子应用内部路由路径固定为 "/"（Mount 会
剥掉 /mcp 前缀）。
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.context import Context
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings

from backend.harness.permissions.policy import PermissionPolicy
from backend.knowledge.repo import Repo
from backend.knowledge.repo_store import RepoStore
from backend.tools.builtin_tools import (
    READ_FILE_SPEC,
    REPOSITORY_SUMMARY_SPEC,
    create_default_registry,
)
from backend.tools.tool_registry import ToolPermissionError, ToolRegistry

logger = logging.getLogger("codeforge.mcp")

# MCP 面 = assistant 同款只读权限（read）。
MCP_AGENT_IDENTITY = "assistant"
MCP_USER_HEADER = "x-user-id"


def _ctx_headers(ctx: Context | None) -> dict[str, str]:
    try:
        raw = getattr(ctx, "headers", None) if ctx is not None else None
    except Exception:  # noqa: BLE001 - 直连调用（无 HTTP 请求上下文）时无请求头
        raw = None
    if not raw:
        return {}
    return {str(key).lower(): str(value) for key, value in raw.items()}


def _caller_user_id(ctx: Context | None) -> str:
    value = _ctx_headers(ctx).get(MCP_USER_HEADER)
    return (value or "anonymous").strip() or "anonymous"


def _resolve_repo(repo_store: RepoStore, repo_id: str, user_id: str) -> Repo:
    repo_id = (repo_id or "").strip()
    if not repo_id:
        raise ToolError("缺少 repo_id：MCP 工具必须绑定当前调用者名下的仓库")
    repo = repo_store.get(repo_id)
    if repo is None:
        raise ToolError(f"仓库不存在: {repo_id}")
    if repo.user_id != user_id:
        raise ToolError(
            f"无权访问仓库 {repo_id}（归属 {repo.user_id}，当前身份 {user_id}）"
        )
    return repo


def _invoke_sync(
    registry: ToolRegistry,
    policy: PermissionPolicy,
    repo_store: RepoStore,
    *,
    name: str,
    user_id: str,
    repo_id: str,
    params: dict[str, Any],
) -> str:
    """同步执行（由 asyncio.to_thread 承载）：绑定仓库 -> 注入 root -> 注册表调用。"""
    repo = _resolve_repo(repo_store, repo_id, user_id)
    allowed = policy.allowed_for(MCP_AGENT_IDENTITY)
    if name == "repository_summary":
        args: dict[str, Any] = {"repo_path": repo.repo_path}
    elif name == "read_file":
        args = {"root": repo.repo_path, **params}
    else:
        raise ToolError(f"MCP 未暴露工具: {name}")
    try:
        result = registry.invoke(name, allowed=allowed, **args)
    except ToolPermissionError as exc:
        raise ToolError(f"权限不足，无法调用 {name}") from exc
    except (KeyError, TypeError, ValueError) as exc:
        raise ToolError(f"{name} 调用失败: {exc}") from exc

    if name == "repository_summary":
        return result["text"]
    if isinstance(result, str):
        return result
    raise ToolError(f"{name} 返回了意外结果类型: {type(result).__name__}")


def build_mcp_server(
    repo_store: RepoStore,
    *,
    registry: ToolRegistry | None = None,
    policy: PermissionPolicy | None = None,
) -> MCPServer:
    """构造 CodeForge MCP Server（工具注册 + 执行上下文绑定）。

    registry 缺省为内置注册表；MCP 只读面仅暴露
    repository_summary / read_file 两个工具（spec 与实现都在注册表内）。
    """
    registry = registry or create_default_registry()
    policy = policy or PermissionPolicy()
    server = MCPServer(name="codeforge", title="CodeForge", version="0.1.0")

    async def _call(
        name: str,
        repo_id: str,
        params: dict[str, Any],
        ctx: Context | None,
    ) -> str:
        started = time.perf_counter()
        user_id = _caller_user_id(ctx)
        error: str | None = None
        try:
            result = await asyncio.to_thread(
                _invoke_sync,
                registry,
                policy,
                repo_store,
                name=name,
                user_id=user_id,
                repo_id=repo_id,
                params=params,
            )
        except ToolError as exc:
            error = str(exc)
            raise
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"
            raise ToolError(f"{name} 调用失败: {error}") from exc
        finally:
            elapsed_ms = (time.perf_counter() - started) * 1000
            logger.info(
                "mcp_call tool=%s user=%s repo=%s ok=%s error=%s ms=%.0f",
                name,
                user_id,
                repo_id,
                "error" if error else "ok",
                error or "",
                elapsed_ms,
            )
        return result

    async def repository_summary(repo_id: str, ctx: Context) -> str:
        """获取仓库整体结构概览（目录分布 / 文件清单 / 模块与函数）。"""
        return await _call(
            REPOSITORY_SUMMARY_SPEC.name,
            repo_id,
            {},
            ctx,
        )

    async def read_file(
        repo_id: str,
        relative_path: str,
        ctx: Context,
        start_line: int | None = None,
        end_line: int | None = None,
    ) -> str:
        """读取仓库内文本文件，可选行窗口；越界 / 符号链接目标会被拒绝。"""
        return await _call(
            READ_FILE_SPEC.name,
            repo_id,
            {
                "relative_path": relative_path,
                "start_line": start_line,
                "end_line": end_line,
            },
            ctx,
        )

    server.add_tool(
        repository_summary,
        name=REPOSITORY_SUMMARY_SPEC.name,
        description=REPOSITORY_SUMMARY_SPEC.description
        + " 需要传入当前调用者有权访问的 repo_id。",
    )
    server.add_tool(
        read_file,
        name=READ_FILE_SPEC.name,
        description=READ_FILE_SPEC.description
        + " 文件相对仓库根目录；需要传入当前调用者有权访问的 repo_id。",
    )
    return server


def build_mcp_http_app(
    repo_store: RepoStore,
    *,
    registry: ToolRegistry | None = None,
    policy: PermissionPolicy | None = None,
) -> tuple[MCPServer, Any]:
    """构造 (MCP Server, ASGI 子应用)：父应用 mount 到 /mcp 并在 lifespan 常驻会话管理器。

    streamable_http_path 固定为 "/"：Starlette Mount 会把 /mcp 前缀剥掉，
    子应用内部路由从根路径开始匹配。开发期关闭 DNS rebinding 校验
    （TestClient / 局域网 IP 的 Host 不固定）；上线前应在网关侧收敛。
    """
    server = build_mcp_server(repo_store, registry=registry, policy=policy)
    asgi = server.streamable_http_app(
        streamable_http_path="/",
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=False
        ),
    )
    return server, asgi


__all__ = [
    "MCP_AGENT_IDENTITY",
    "build_mcp_http_app",
    "build_mcp_server",
]
