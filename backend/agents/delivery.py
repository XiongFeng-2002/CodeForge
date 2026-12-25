"""交付节点：验证通过后 interrupt 询问交付方式，resume 后执行复制 / 打包 / 不交付。

缓存目录语义（2026-09-15）：`.workspaces/<user>/<task>` 是临时缓存，交付动作
完成（打包、复制，或用户选择"不交付"）后**立即清理**；用户永远不会关联这个目录。
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from langgraph.types import interrupt

from backend.workspace.delivery import DeliveryService

if TYPE_CHECKING:
    from backend.agents.supervisor import SupervisorState


_PREVIEW_IGNORED = {"__pycache__", ".pytest_cache", ".ruff_cache", ".git", ".venv"}


def _build_preview(workspace: str, files: list[str], report: dict) -> dict:
    """交付确认前给用户看的产物摘要：文件树 + 主要文件预览 + 验证结论。"""
    root = Path(workspace)
    tree = sorted(
        str(path.relative_to(root))
        for path in root.rglob("*")
        if path.is_file()
        and not any(part in _PREVIEW_IGNORED for part in path.relative_to(root).parts)
    )
    previews: list[dict] = []
    for name in files:
        path = root / name
        if not path.is_file() or path.suffix not in {".py", ".md"}:
            continue
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        previews.append(
            {
                "path": name,
                "lines": len(lines),
                "head": "\n".join(lines[:40]),
            }
        )
    return {
        "files": tree,
        "previews": previews[:4],
        "verification": {
            "passed": bool(report.get("passed")),
            "probe_passed": report.get("probe_passed"),
        },
    }


def make_delivery_node(service: DeliveryService):
    """构造 supervisor 的 deliver 节点（BUILD 任务验证通过后进入交付交互）。"""

    def _perform(decision, workspace: str, user_id: str, task_id: str) -> dict:
        if not isinstance(decision, dict):
            raise TypeError("交付选择格式错误，应为 {mode: path|package|skip, ...}")
        mode = decision.get("mode")
        if mode == "path":
            target = str(decision.get("target_path") or "").strip()
            if not target:
                raise ValueError(
                    "复制交付需要填写目标路径；若不需要交付请选择跳过（临时工作区会清理）"
                )
            return {"mode": "path", "path": service.copy_to(workspace, target)}
        if mode == "package":
            return {"mode": "package", "path": service.package(workspace, user_id, task_id)}
        if mode == "skip":
            # 不交付 = 清理信号：不再保留工作区路径
            return {"mode": "skip", "path": ""}
        raise ValueError(f"不支持的交付模式: {mode}")

    def node(state: SupervisorState) -> dict:
        handoff = (state.get("worker_state") or {}).get("handoff_context") or {}
        # handoff 形如 {target, reason, context: {workspace, files, ...}}，取内层 context
        context = handoff.get("context") if isinstance(handoff, dict) else {}
        workspace = context.get("workspace")
        if not workspace:
            return {
                "events": [{"type": "delivery_skipped", "payload": {"reason": "无交付产物"}}]
            }

        report = (state.get("result") or {}).get("report") or {}
        preview = _build_preview(workspace, context.get("files") or [], report)
        decision = interrupt(
            {
                "action": "delivery_request",
                "project_type": "local",  # 后续按 Build 产物判定 local / web
                "workspace": workspace,
                "files": context.get("files") or [],
                "preview": preview,
                "verification": {
                    "passed": report.get("passed"),
                    "returncode": report.get("returncode"),
                },
                "options": [
                    {"mode": "package", "description": "打包为 zip（项目 + README）"},
                    {"mode": "path", "description": "复制到指定目录（需填写目标路径）"},
                    {"mode": "skip", "description": "不交付（临时工作区将被清理）"},
                ],
            }
        )

        user_id = (state.get("task") or {}).get("user_id", "anonymous")
        task_id = (state.get("task") or {}).get("id")
        try:
            delivery = _perform(decision, workspace, user_id, task_id)
        except (TypeError, ValueError) as exc:
            return {
                "status": "FAILED",
                "error": f"交付失败: {exc}",
                "events": [{"type": "delivery_failed", "payload": {"error": str(exc)}}],
            }

        result = dict(state.get("result") or {})
        result["delivery"] = delivery
        events: list[dict] = [{"type": "delivery_completed", "payload": delivery}]
        # 交付动作完成即清理临时工作区（打包/复制已完成，或用户选择不交付）
        try:
            removed = service.discard(workspace)
            events.append(
                {
                    "type": "workspace_cleaned",
                    "payload": {"path": workspace, "removed": removed},
                }
            )
        except Exception as exc:  # noqa: BLE001 - 清理失败不影响交付结果
            events.append(
                {
                    "type": "workspace_cleanup_failed",
                    "payload": {"path": workspace, "error": str(exc)},
                }
            )
        return {"status": "SUCCESS", "result": result, "events": events}

    return node


__all__ = ["make_delivery_node"]
