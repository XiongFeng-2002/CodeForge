"""MemoryService：任务终态沉淀 / 画像版本化 / 结构化召回 / 会话归档摘要。

写入是 Harness 策略（runner 终态钩子 / API / Assistant），不进 LangGraph 节点；
所有读写按 owner 过滤，跨用户不可见。
"""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path

from backend.harness.conversation import Conversation
from backend.harness.task import Task, TaskStatus
from backend.knowledge.repo_store import RepoStore
from backend.knowledge.retrieval.analyzer import tokenize_text
from backend.memory.entry import MemoryEntry, MemoryKind, MemoryStatus
from backend.memory.extract import llm_compact, llm_merge_decision
from backend.memory.store import MemoryStore

_RECENCY_WINDOW_DAYS = 30.0

# 记忆保留期（B3 策略，可调）
TASK_RETENTION_DAYS = 7
SESSION_DIGEST_RETENTION_DAYS = 14
PROFILE_RETENTION_DAYS = 30
IDLE_DIGEST_HOURS = 24
PROFILE_MERGE_THRESHOLD = 0.88
_NARRATIVE_INTERVAL = 5  # 每累计 5 个新滚出轮次做一次 LLM 叙事压缩


def _expiry_for(kind: MemoryKind) -> float | None:
    days = {
        MemoryKind.TASK: TASK_RETENTION_DAYS,
        MemoryKind.SESSION_DIGEST: SESSION_DIGEST_RETENTION_DAYS,
        MemoryKind.PROFILE: PROFILE_RETENTION_DAYS,
    }.get(kind)
    if days is None:
        return None
    return time.time() + days * 24 * 3600


class MemoryService:
    def __init__(
        self,
        store: MemoryStore,
        repo_store: RepoStore | None = None,
        extract: Callable[[Task], tuple[str, str] | None] | None = None,
        indexer=None,
        merge_judge=None,
    ) -> None:
        self._store = store
        self._repo_store = repo_store
        self._extract = extract
        self._indexer = indexer
        self._merge_judge = merge_judge or llm_merge_decision

    def _index_entry(self, entry: MemoryEntry) -> None:
        if self._indexer is not None:
            try:
                self._indexer.index(entry)
            except Exception:  # noqa: BLE001, S110 - 索引失败不阻断主流程
                pass

    def _drop_entry(self, entry: MemoryEntry) -> None:
        if self._indexer is not None:
            try:
                self._indexer.remove(entry)
            except Exception:  # noqa: BLE001, S110
                pass

    def record_task_memory(self, task: Task) -> MemoryEntry | None:
        """任务终态沉淀；非终态调用直接忽略。可注入提炼器产出 topic/content。"""
        if task.status not in {TaskStatus.SUCCESS, TaskStatus.FAILED}:
            return None
        result = task.result or {}
        agent = result.get("agent") if isinstance(result, dict) else None
        message = str((task.request or {}).get("message", ""))[:120]
        label = "成功" if task.status is TaskStatus.SUCCESS else "失败"
        title = f"{task.type.value} {label}: {message or '(空请求)'}"
        existing_context = self._existing_context(task.user_id)
        extracted = (
            self._extract(task, existing_context)
            if self._extract is not None
            else None
        )
        if extracted is not None:
            memory_kind, action, topic, summary = extracted
        else:
            memory_kind, action, topic, summary = "decision", "create", None, title
        if memory_kind == "skip" or action == "skip_duplicate":
            return None  # 闲聊/无新事实：不沉淀长期记忆
        content = summary or title
        if memory_kind == "user_preference":
            return self.save_profile(
                task.user_id,
                topic or message[:64],
                content,
                source="task_extract",
            )
        entry = MemoryEntry(
            owner=task.user_id,
            kind=MemoryKind.TASK,
            source="task_terminal",
            title=title[:200],
            content=content,
            topic=topic,
            payload={
                "task_type": task.type.value,
                "status": task.status.value,
                "agent": agent,
                "error": task.error,
                "result": result,
            },
            scope_conversation_id=task.conversation_id,
            task_id=task.id,
            expires_at=_expiry_for(MemoryKind.TASK),
        )
        repo_path = (task.request or {}).get("repo_path")
        if repo_path and self._repo_store is not None:
            repo = self._repo_store.find_by_path(
                task.user_id, str(Path(repo_path).expanduser().resolve())
            )
            if repo is not None:
                entry.scope_repo_id = repo.id
        created = self._store.create(entry)
        self._index_entry(created)
        return created

    def _existing_context(self, owner: str, limit: int = 6) -> str:
        """写前召回：把已有画像/任务记忆压成判断上下文（novelty/conflict 依据）。"""
        entries = [
            entry
            for entry in self._store.list(owner)
            if entry.kind in {MemoryKind.PROFILE, MemoryKind.TASK}
        ]
        entries.sort(key=lambda entry: entry.updated_at, reverse=True)
        lines = [
            f"[{entry.kind.value}] {entry.topic or entry.title}: {entry.content[:200]}"
            for entry in entries[:limit]
        ]
        return "\n".join(lines)

    def save_profile(
        self,
        owner: str,
        topic: str,
        content: str,
        *,
        source: str = "explicit",
        scope_repo_id: str | None = None,
    ) -> MemoryEntry:
        """画像写入：语义身份优先——相似命中 merge（LLM 确认），否则按 topic 覆盖/新建。"""
        existing = self._store.list(owner, kind=MemoryKind.PROFILE)
        previous = next((entry for entry in existing if entry.topic == topic), None)
        target = previous
        candidate_text = f"{topic}：{content}"

        if target is None and self._indexer is not None:
            try:
                candidates = self._indexer.similar_profiles(
                    owner, candidate_text, limit=5
                )
                by_id = {entry.id: entry for entry in existing}
                similar = [
                    (entry_id, score)
                    for entry_id, score in candidates
                    if score >= PROFILE_MERGE_THRESHOLD and entry_id in by_id
                ]
                if similar:
                    judge_target = self._merge_judge(
                        candidate_text,
                        [
                            (entry_id, by_id[entry_id].content)
                            for entry_id, _score in similar[:3]
                        ],
                    )
                    if judge_target != "new" and judge_target in by_id:
                        target = by_id[judge_target]
            except Exception:  # noqa: BLE001 - 语义召回失败回退 topic
                target = previous

        if target is None:
            topic_key = topic
            version = 1
            supersedes_id = None
        else:
            topic_key = target.topic or topic
            target.status = MemoryStatus.SUPERSEDED
            target.updated_at = time.time()
            self._store.update(target)
            self._drop_entry(target)
            version = target.version + 1
            supersedes_id = target.id
        entry = MemoryEntry(
            owner=owner,
            kind=MemoryKind.PROFILE,
            source=source,
            topic=topic_key,
            title=f"偏好：{topic_key}",
            content=content,
            scope_repo_id=scope_repo_id,
            version=version,
            supersedes_id=supersedes_id,
            expires_at=_expiry_for(MemoryKind.PROFILE),
        )
        created = self._store.create(entry)
        self._index_entry(created)
        return created

    def list_memory(
        self,
        owner: str,
        kind: MemoryKind | None = None,
    ) -> list[MemoryEntry]:
        return self._store.list(owner, kind=kind)

    def conversation_tasks(
        self,
        owner: str,
        conversation_id: str,
        *,
        exclude_task_ids: set[str] | tuple[str, ...] = (),
        limit: int = 3,
    ) -> list[MemoryEntry]:
        """按位置取更早轮次的会话任务摘要（短期记忆的"较早层"，不走词元检索）。"""
        exclude = set(exclude_task_ids)
        entries = [
            entry
            for entry in self._store.list(owner, kind=MemoryKind.TASK)
            if entry.scope_conversation_id == conversation_id
            and (entry.task_id is None or entry.task_id not in exclude)
        ]
        entries.sort(key=lambda entry: entry.updated_at, reverse=True)
        return entries[:limit]

    def valued_tasks(self, owner: str, tasks: list) -> list:
        """只保留已沉淀为 TASK 记忆的轮次（闲聊/skip 不进摘要）；无记忆时兼容全量。"""
        entries = self._store.list(owner, kind=MemoryKind.TASK)
        task_ids = {entry.task_id for entry in entries if entry.task_id}
        if not task_ids:
            return tasks
        return [task for task in tasks if task.id in task_ids]

    def owner_profile(
        self,
        owner: str,
        limit: int = 2,
    ) -> list[MemoryEntry]:
        """owner 级画像（无仓库/会话绑定的 PROFILE），短期上下文的"始终在场"层。"""
        entries = [
            entry
            for entry in self._store.list(owner)
            if entry.kind is MemoryKind.PROFILE
            and entry.scope_repo_id is None
            and entry.scope_conversation_id is None
        ]
        entries.sort(key=lambda entry: entry.updated_at, reverse=True)
        return entries[:limit]

    def latest_conversation_digest(
        self,
        owner: str,
        conversation_id: str,
    ) -> MemoryEntry | None:
        """当前会话最新的滚动摘要（SESSION_DIGEST，带版本）。"""
        entries = [
            entry
            for entry in self._store.list(owner)
            if entry.kind is MemoryKind.SESSION_DIGEST
            and entry.scope_conversation_id == conversation_id
        ]
        if not entries:
            return None
        entries.sort(key=lambda entry: entry.updated_at, reverse=True)
        return entries[0]

    def compact_conversation(
        self,
        owner: str,
        conversation_id: str,
        tasks: list,
        *,
        window: int = 6,
        max_chars: int = 4000,
        narrative: bool = False,
    ) -> MemoryEntry | None:
        """滚动压缩：窗口外轮次并入会话摘要。

        narrative=False：确定性逐行（兜底，始终可用）；
        narrative=True：每累计 NARRATIVE_INTERVAL 个新滚出轮次用 LLM 做
        增量叙事压缩（旧叙事 + 新增轮次 → 新叙事）；失败回退确定性行。
        已覆盖的 task 不重复。
        """
        older = tasks[:-window] if len(tasks) > window else []
        if not older:
            return None
        existing = self.latest_conversation_digest(owner, conversation_id)
        covered: set[str] = set()
        if existing is not None:
            covered = set((existing.payload or {}).get("covered_task_ids", []) or [])
        pending = [
            task
            for task in self.valued_tasks(owner, older)
            if task.id not in covered
        ]
        if not pending:
            return existing
        existing_is_narrative = bool(
            existing is not None
            and (existing.payload or {}).get("source") == "narrative"
        )
        if (
            narrative
            and existing_is_narrative
            and len(pending) < _NARRATIVE_INTERVAL
        ):
            return existing  # 攒够间隔再做 LLM，避免逐轮追加

        lines: list[str] = []
        for task in pending:
            message = str((task.request or {}).get("message", ""))[:120]
            result = task.result or {}
            agent = result.get("agent")
            if agent == "assistant" and result.get("answer"):
                reply = str(result["answer"])[:200]
            else:
                summary = result.get("summary")
                reply = str(summary or "")[:120] or ""
            status = getattr(task.status, "value", str(task.status))
            lines.append(f"- {task.type.value} {status}：{message}{' | ' + reply if reply else ''}")

        narrative_content: str | None = None
        payload_source = "lines"
        if narrative and len(pending) >= _NARRATIVE_INTERVAL:
            pending_source = "\n".join(lines)
            if existing_is_narrative:
                old_text = existing.content
                new_source = pending_source
            else:
                old_text = ""
                new_source = "\n".join(
                    [existing.content if existing is not None else "", pending_source]
                )
            narrative_content = llm_compact(old_text, new_source)
            if narrative_content:
                payload_source = "narrative"

        if narrative_content:
            content = narrative_content[-max_chars:]
        else:
            merged = [
                existing.content if existing is not None else "",
                "\n".join(lines),
            ]
            content = "\n".join(part for part in merged if part)[-max_chars:]
        new_entry = MemoryEntry(
            owner=owner,
            kind=MemoryKind.SESSION_DIGEST,
            source="conversation_digest",
            title=f"会话滚动摘要：{conversation_id}",
            content=content,
            payload={
                "covered_task_ids": sorted(
                    covered | {task.id for task in pending}
                )[-500:],
                "source": payload_source,
            },
            scope_conversation_id=conversation_id,
            expires_at=_expiry_for(MemoryKind.SESSION_DIGEST),
        )
        if existing is not None:
            existing.status = MemoryStatus.SUPERSEDED
            existing.updated_at = time.time()
            self._store.update(existing)
            self._drop_entry(existing)
            new_entry.version = existing.version + 1
            new_entry.supersedes_id = existing.id
        created = self._store.create(new_entry)
        self._index_entry(created)
        return created

    def search(
        self,
        owner: str,
        query: str = "",
        *,
        repo_id: str | None = None,
        conversation_id: str | None = None,
        kind: MemoryKind | None = None,
        limit: int = 5,
    ) -> list[MemoryEntry]:
        """结构化召回：owner 过滤 + 范围过滤 + 相关性门限 + 时效（v1 不引向量库）。

        范围语义：
        - repo_id：该仓库的任务记忆 + owner 级画像/会话摘要（不含无仓库任务记忆）；
        - conversation_id：该会话的任务记忆 + owner 级画像/摘要；
        - 都为空：owner 级（画像/摘要/无仓库任务记忆）。
        相关性：query 非空且零词元命中时不召回（杜绝按最近硬凑）。
        """
        entries = self._store.list(owner, kind=kind)
        if repo_id is not None:
            entries = [
                entry
                for entry in entries
                if entry.scope_repo_id == repo_id
                or (
                    entry.scope_repo_id is None
                    and entry.kind
                    in {MemoryKind.PROFILE, MemoryKind.SESSION_DIGEST}
                )
            ]
        elif conversation_id is not None:
            entries = [
                entry
                for entry in entries
                if entry.scope_conversation_id == conversation_id
                or (
                    entry.scope_conversation_id is None
                    and entry.scope_repo_id is None
                    and entry.kind
                    in {MemoryKind.PROFILE, MemoryKind.SESSION_DIGEST}
                )
            ]
        else:
            # 未指定仓库时只召回 owner 级记忆（画像/会话摘要），不混入各仓库任务记忆
            entries = [
                entry
                for entry in entries
                if entry.scope_repo_id is None
            ]

        terms = set(tokenize_text(query)) if query and query.strip() else set()
        semantic_by_id: dict[str, float] = {}
        if self._indexer is not None and query:
            try:
                for index, (entry_id, _score) in enumerate(
                    self._indexer.search(owner, query, limit=limit * 3)
                ):
                    semantic_by_id[entry_id] = 1.0 - min(index, 9) / 10.0
            except Exception:  # noqa: BLE001 - 向量召回失败退化为词元召回
                semantic_by_id = {}
        now = time.time()
        scored: list[tuple[float, MemoryEntry]] = []
        for entry in entries:
            hit_count = 0
            if terms:
                tokens = set(
                    tokenize_text(
                        f"{entry.topic or ''} {entry.title} {entry.content}"
                    )
                )
                hit_count = len(terms & tokens)
            semantic_bonus = semantic_by_id.get(entry.id, 0.0)
            if hit_count == 0 and semantic_bonus <= 0:
                continue  # 词元零命中且语义未召回：不靠时效硬凑
            age_days = max(0.0, (now - entry.updated_at) / 86400.0)
            recency = max(0.0, 1.0 - age_days / _RECENCY_WINDOW_DAYS) * 0.3
            scored.append((hit_count + semantic_bonus + recency, entry))
        scored.sort(key=lambda item: (-item[0], -item[1].updated_at))
        return [entry for _, entry in scored[:limit]]

    def delete(self, entry_id: str, owner: str) -> bool:
        """软删：保留审计痕迹，状态置 DELETED。"""
        entry = self._store.get(entry_id)
        if (
            entry is None
            or entry.owner != owner
            or entry.status is not MemoryStatus.ACTIVE
        ):
            return False
        entry.status = MemoryStatus.DELETED
        entry.updated_at = time.time()
        self._store.update(entry)
        self._drop_entry(entry)
        return True

    def archive_conversation(
        self,
        conversation: Conversation,
        tasks: list[Task],
    ) -> MemoryEntry:
        """会话归档：标记已归档并沉淀会话摘要。"""
        digest = self.summarize_conversation(conversation, tasks)
        # 摘要已沉淀：未消化的任务记忆过期，避免同一信息存两份
        self.expire_conversation_tasks(conversation.user_id, conversation.id)
        return digest

    def expire_due(self, now: float | None = None) -> int:
        """过期策略 sweep：expires_at 到期的 ACTIVE 条目置 EXPIRED 并移除向量。"""
        now = now or time.time()
        count = 0
        for entry in self._store.list_all():
            if (
                entry.status is MemoryStatus.ACTIVE
                and entry.expires_at is not None
                and entry.expires_at < now
            ):
                entry.status = MemoryStatus.EXPIRED
                entry.updated_at = time.time()
                self._store.update(entry)
                self._drop_entry(entry)
                count += 1
        return count

    def expire_repo_memory(self, owner: str, repo_id: str) -> int:
        """仓库删除级联：该仓库的任务记忆过期（画像/摘要保留）。"""
        count = 0
        for entry in self._store.list(owner, kind=MemoryKind.TASK):
            if (
                entry.status is MemoryStatus.ACTIVE
                and entry.scope_repo_id == repo_id
            ):
                entry.status = MemoryStatus.EXPIRED
                entry.updated_at = time.time()
                self._store.update(entry)
                self._drop_entry(entry)
                count += 1
        return count

    def expire_conversation_tasks(
        self,
        owner: str,
        conversation_id: str,
    ) -> int:
        """归档/会话生命周期：该会话未消化的任务记忆过期（摘要保留）。"""
        count = 0
        for entry in self._store.list(owner, kind=MemoryKind.TASK):
            if (
                entry.status is MemoryStatus.ACTIVE
                and entry.scope_conversation_id == conversation_id
            ):
                entry.status = MemoryStatus.EXPIRED
                entry.updated_at = time.time()
                self._store.update(entry)
                self._drop_entry(entry)
                count += 1
        return count

    def summarize_conversation(
        self,
        conversation: Conversation,
        tasks: list[Task],
    ) -> MemoryEntry:
        """沉淀会话长期记忆（SESSION_DIGEST，版本化覆盖），不改变会话可见性。"""
        return self.record_session_digest(
            conversation.user_id,
            conversation.id,
            conversation.title or conversation.id,
            build_digest_content(
                self.valued_tasks(conversation.user_id, tasks)
            ),
        )

    def record_session_digest(
        self,
        owner: str,
        conversation_id: str,
        title: str,
        content: str,
    ) -> MemoryEntry:
        """写入/覆盖会话摘要（版本化，supersede 旧版）。供同步与 worker 共用。"""
        existing = self.latest_conversation_digest(owner, conversation_id)
        entry = MemoryEntry(
            owner=owner,
            kind=MemoryKind.SESSION_DIGEST,
            source="conversation_digest",
            title=f"会话摘要：{title}",
            content=content,
            scope_conversation_id=conversation_id,
            expires_at=_expiry_for(MemoryKind.SESSION_DIGEST),
        )
        if existing is not None:
            existing.status = MemoryStatus.SUPERSEDED
            existing.updated_at = time.time()
            self._store.update(existing)
            self._drop_entry(existing)
            entry.version = existing.version + 1
            entry.supersedes_id = existing.id
        created = self._store.create(entry)
        self._index_entry(created)
        return created


def build_digest_content(tasks: list[Task]) -> str:
    """会话摘要的确定性源文本：每轮一行，供 LLM 摘要与兜底共用。"""
    lines: list[str] = []
    for task in tasks:
        if task.status not in {TaskStatus.SUCCESS, TaskStatus.FAILED}:
            continue
        result = task.result or {}
        agent = result.get("agent") if isinstance(result, dict) else None
        message = str((task.request or {}).get("message", ""))[:80]
        label = "成功" if task.status is TaskStatus.SUCCESS else "失败"
        lines.append(f"- {task.type.value} {label}（{agent or '-'}）: {message}")
    return "\n".join(lines) or "（该会话无可归档的任务记录）"


__all__ = ["MemoryService", "build_digest_content"]
