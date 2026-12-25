"""MCP Server 适配层：把 ToolRegistry 的只读工具暴露为 MCP 协议工具。"""

from backend.mcp.server import build_mcp_http_app, build_mcp_server

__all__ = ["build_mcp_http_app", "build_mcp_server"]
