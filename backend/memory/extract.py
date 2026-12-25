"""任务记忆提炼（B2）：把任务终态沉淀为结构化摘要。

记录时把"复述用户消息"升级为可检索、可展示的摘要：
- topic：主题标签（供检索/分组）；
- summary：做了什么 / 结论 / 涉及文件（写入 content）。
LLM 不可用/输出不可解析时回退确定性规则（调用方决定），不阻塞任务收尾。
"""

from __future__ import annotations

from typing import Any

from backend.harness.task import Task
from backend.llm import create_llm_provider

EXTRACT_PROMPT = """你是记忆提炼助手。根据一条已完成/失败的任务记录和"已有记忆"，
先判断它是否值得沉淀、是否与已有记忆重复/冲突，再提炼：
memory：分类，取以下之一：
- user_preference：用户在表达跨会话稳定偏好（如"以后注释用中文"）；
- decision：任务关键决策/结果（如"改用环境变量存密钥"）；
- fact：值得记住的事实/结论；
- skip：闲聊、寒暄、一次性提问且无新事实（不沉淀长期记忆）。
action：写入动作，取以下之一：
- create：新信息，需要记录；
- update：与已有记忆相关（偏好变更/冲突修正），应更新旧值；
- skip_duplicate：与已有记忆重复且无新信息，跳过。
topic：主题标签（一句话，10~20 字，如 "LRU 缓存实现"、"注释语言偏好"）；
summary：结构化摘要（60~120 字），包含：做了什么 / 结论或关键结果 /
涉及的文件或产物（若有）。
只依据任务记录与已有记忆，不要编造。输出格式（严格遵循，不要输出其它内容）：
memory: <user_preference|decision|fact|skip>
action: <create|update|skip_duplicate>
topic: <主题>
summary: <摘要>
"""

MERGE_PROMPT = """你是记忆合并助手。新候选记忆可能与已有画像指向同一维度
（只是说法不同），也可能确实不同。判断应执行的动作：
- merge:<已有画像 id>：语义上是同一条画像的更新/修正；
- new：与任何已有画像都不同，需要新建。
只依据候选与已有画像，不要编造。只输出一行，例如：
merge: abc123def
或
new
"""

COMPACT_PROMPT = """你是会话记忆压缩助手。已有一段滚动摘要（可能已多次压缩），
现在新增了若干轮对话。把两者合并成一段更新后的连贯中文叙事摘要：
- 保留跨轮因果：需求 → 修改/决策及原因 → 结果/产物；
- 不要逐条罗列，写成 80~200 字的段落；
- 只输出更新后的摘要正文，不要解释。
"""


def _task_snapshot(task: Task) -> dict[str, Any]:
    result = task.result or {}
    events = [event.type for event in task.events[-20:]]
    return {
        "type": task.type.value,
        "status": task.status.value,
        "message": (task.request or {}).get("message", ""),
        "result": {
            "agent": result.get("agent"),
            "answer_head": str(result.get("answer") or "")[:500],
            "report": {
                key: result.get("report", {}).get(key)
                for key in ("passed", "probe_passed")
            }
            if isinstance(result.get("report"), dict)
            else None,
            "files": result.get("files"),
            "error": result.get("error") or (task.error or ""),
        },
        "events_tail": events,
    }


def llm_extract(
    task: Task,
    existing: str = "",
) -> tuple[str, str, str, str] | None:
    """LLM 分类 + 新颖性判断 + 提炼；失败返回 None（调用方回退确定性逻辑）。"""
    try:
        provider = create_llm_provider()
        text = provider.generate(
            [
                {
                    "role": "system",
                    "content": EXTRACT_PROMPT,
                },
                {
                    "role": "user",
                    "content": (
                        "已有记忆：\n"
                        f"{existing[:2000] or '（无）'}\n\n"
                        "任务记录：\n"
                        + repr(_task_snapshot(task))[:4000]
                    ),
                },
            ]
        )
    except Exception:  # noqa: BLE001 - 提炼失败不阻塞任务收尾
        return None
    memory: str | None = None
    action: str | None = None
    topic: str | None = None
    summary: str | None = None
    for line in (text or "").splitlines():
        line = line.strip()
        if line.lower().startswith("memory:"):
            memory = line.split(":", 1)[1].strip().lower()
        elif line.lower().startswith("action:"):
            action = line.split(":", 1)[1].strip().lower()
        elif line.lower().startswith("topic:"):
            topic = line.split(":", 1)[1].strip()
        elif line.lower().startswith("summary:"):
            summary = line.split(":", 1)[1].strip()
    if memory not in {"user_preference", "decision", "fact", "skip"}:
        return None
    if action not in {"create", "update", "skip_duplicate"}:
        action = "create"
    if not topic or not summary:
        return None
    return memory, action, topic[:80], summary[:400]


def llm_merge_decision(
    candidate: str,
    existing: list[tuple[str, str]],
) -> str:
    """LLM 判断候选画像应 merge 到哪条已有画像；不可用时回退第一条语义候选。"""
    try:
        provider = create_llm_provider()
        text = provider.generate(
            [
                {"role": "system", "content": MERGE_PROMPT},
                {
                    "role": "user",
                    "content": (
                        f"候选画像：{candidate[:500]}\n\n已有画像：\n"
                        + "\n".join(
                            f"- {entry_id}: {content[:300]}"
                            for entry_id, content in existing
                        )
                    ),
                },
            ]
        )
    except Exception:  # noqa: BLE001 - 判断失败走语义回退
        return existing[0][0] if existing else "new"
    first = (text or "").strip().splitlines()[0] if text else "new"
    if first.lower().startswith("merge:"):
        merge_id = first.split(":", 1)[1].strip()
        if merge_id and any(entry_id == merge_id for entry_id, _ in existing):
            return merge_id
    return "new" if first.lower() == "new" else (existing[0][0] if existing else "new")


def llm_compact(existing: str, source: str) -> str | None:
    """增量 LLM 压缩：旧摘要 + 新滚出轮次 → 新叙事摘要；失败返回 None。"""
    try:
        provider = create_llm_provider()
        text = provider.generate(
            [
                {"role": "system", "content": COMPACT_PROMPT},
                {
                    "role": "user",
                    "content": (
                        f"已有滚动摘要：\n{existing or '（无）'}\n\n"
                        f"新增轮次：\n{source[:6000]}"
                    ),
                },
            ]
        )
    except Exception:  # noqa: BLE001 - 压缩失败走确定性兜底
        return None
    content = (text or "").strip()
    return content[:4000] if content else None


__all__ = [
    "COMPACT_PROMPT",
    "EXTRACT_PROMPT",
    "MERGE_PROMPT",
    "llm_compact",
    "llm_extract",
    "llm_merge_decision",
]
