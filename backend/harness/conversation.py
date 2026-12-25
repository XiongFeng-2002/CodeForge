"""Conversation（会话）实体与多轮引用解析约定。

多轮粒度：一个用户消息 = 一个 Task；Conversation 是容器（多轮连续性）。
交付交互是同一 Task 的 resume（WAITING_HUMAN），不新建 Task。
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field

from backend.agents.intent import ASSISTANT_WORDS, VERIFY_WORDS


@dataclass
class Conversation:
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    user_id: str = "anonymous"
    title: str | None = None
    repo_path: str | None = None  # 会话绑定的仓库（None=通用会话）；A 方案：一个仓库一个会话
    created_at: float = field(default_factory=time.time)
    archived_at: float | None = None

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "user_id": self.user_id,
            "title": self.title,
            "repo_path": self.repo_path,
            "created_at": self.created_at,
            "archived_at": self.archived_at,
        }


# 引用上一任务的高信号词（原型期规则；后续升级为会话级 LLM 分类）
FOLLOWUP_MARKERS = (
    "加上", "改成", "修改", "调整", "优化", "删除", "去掉", "不要", "算了",
    "这个", "那个", "它", "再做一个", "打包", "部署", "报错", "一直失败",
    "重新", "继续", "补充",
)

# 指代消歧 v1：消息含指代词且存在上一轮时，把上一轮主题并入检索 query。
# 企业演进：替换为独立小模型查询理解（QUERY_* 配置已预留），本规则作兜底。
REFERENTIAL_MARKERS = (
    "它", "这个", "那个", "这些", "那些", "上面", "以上", "刚才",
    "前一个", "上一步", "之前说的", "刚刚",
)


def resolve_reference(message: str, last_task: dict | None) -> str | None:
    """判断新消息是否引用上一个任务。"""
    if last_task is None:
        return None
    if any(marker in message for marker in FOLLOWUP_MARKERS):
        return last_task["id"]
    return None


def build_retrieval_query(
    message: str,
    previous_message: str | None = None,
) -> str:
    """把指代不明的追问改写为自包含检索 query（上一轮主题 + 本轮追问）。"""
    if previous_message and any(
        marker in message for marker in REFERENTIAL_MARKERS
    ):
        return f"{previous_message} —— 追问：{message}"
    return message


def is_resume_reply(last_task: dict | None) -> bool:
    """交付交互挂起时，用户新消息视为对该 Task 的 resume 回复。"""
    return last_task is not None and last_task.get("status") == "WAITING_HUMAN"


def conversation_intent(message: str, referenced_task_id: str | None, router) -> str:
    """会话级意图（原型规则）：引用上一任务且非提问/验证 → 修改（build）。"""
    if referenced_task_id is None:
        return router.route(message)
    lowered = message.lower()
    if any(word in lowered for word in ASSISTANT_WORDS):
        return "assistant"
    if any(word in lowered for word in VERIFY_WORDS):
        return "verify"
    return "build"


__all__ = [
    "FOLLOWUP_MARKERS",
    "REFERENTIAL_MARKERS",
    "Conversation",
    "build_retrieval_query",
    "conversation_intent",
    "is_resume_reply",
    "resolve_reference",
]
