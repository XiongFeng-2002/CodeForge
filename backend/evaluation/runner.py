"""Eval 运行器：隔离环境下跑任务集并产出结构化结果（M1）。"""

from __future__ import annotations

import statistics
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from tempfile import TemporaryDirectory

from backend.agents.intent import RuleIntentRouter
from backend.agents.stubs import real_agents
from backend.agents.supervisor import build_supervisor
from backend.api.runner import TaskRunner
from backend.db.store import InMemoryTaskStore, TaskEventBus
from backend.evaluation.corpora import build_corpus
from backend.evaluation.grader import grade_build, grade_retrieval
from backend.evaluation.metrics import CountingEmbedding
from backend.evaluation.query import (
    IdentityQueryRewriter,
    QueryRewriter,
    build_query_rewriter,
)
from backend.evaluation.tasks import REGISTRY, EvalTask, TaskCategory
from backend.harness.task import Task, TaskType
from backend.knowledge.embedding import MockEmbeddingProvider
from backend.knowledge.repo import Repo
from backend.knowledge.repo_store import InMemoryRepoStore
from backend.knowledge.retrieval.rerank import MockReranker
from backend.knowledge.service import KnowledgeService
from backend.sandbox.base import Sandbox
from backend.sandbox.factory import create_sandbox
from backend.workspace.manager import WorkspaceManager

# 检索判分指标键（grader.retrieval_metrics 的子集，进入结构化输出）
_METRIC_KEYS = {
    "hit@1",
    "hit@3",
    "hit@5",
    "recall@1",
    "recall@3",
    "recall@5",
    "ndcg@1",
    "ndcg@3",
    "ndcg@5",
    "ndcg_graded@1",
    "ndcg_graded@3",
    "ndcg_graded@5",
    "mrr",
    "map",
}

# 低置信触发阈值：第一轮原 query rerank 的 top1 绝对分低于此值才改写重查
# （依据：失败切片的 gold rerank 分全部 <=0.11，成功任务普遍 >=0.3；
#  0.2 作为"低置信"宽判，宁可多触发少数 query 也不漏救）
_LOW_CONFIDENCE_RERANK_SCORE = 0.2


def _is_low_confidence(
    first_hits: list[dict],
    threshold: float = _LOW_CONFIDENCE_RERANK_SCORE,
) -> bool:
    """第一轮 rerank top1 绝对分低于阈值 → 判定低置信，值得改写重查。"""
    top_score = first_hits[0].get("rerank_score") if first_hits else None
    return top_score is not None and top_score < threshold


def _top_rerank_score(hits: list[dict]) -> float:
    """命中集合里最高的 rerank 分（与产品 assistant 采纳口径一致）。"""
    scores = [
        float(hit["rerank_score"])
        for hit in hits
        if hit.get("rerank_score") is not None
    ]
    return max(scores, default=0.0)


@dataclass
class EvalTaskResult:
    task_id: str
    category: str
    success: bool
    metrics: dict = field(default_factory=dict)
    details: dict = field(default_factory=dict)
    duration_ms: float = 0.0
    run_index: int = 0


def _make_providers(mode: str):
    """按模式创建 embedding/reranker：mock 确定性离线，real 读 .env 真模型。"""
    if mode == "real":
        from backend.config import get_settings
        from backend.knowledge.embedding import create_embedding_provider
        from backend.knowledge.retrieval.rerank import create_reranker

        settings = get_settings()
        return create_embedding_provider(settings.rag), create_reranker(settings.rag)
    return MockEmbeddingProvider(dim=16), MockReranker()


def _dedupe_by_path(hits: list[dict]) -> list[dict]:
    """检索命中按文件去重（同文件多 chunk 只保留最高排位）。"""
    seen: set[str] = set()
    deduped: list[dict] = []
    for hit in hits:
        rel_path = hit["rel_path"]
        if rel_path not in seen:
            seen.add(rel_path)
            deduped.append(hit)
    return deduped


def _run_retrieval_task(
    task: EvalTask,
    tmp: Path,
    mode: str = "mock",
    shared: tuple[Repo, KnowledgeService, CountingEmbedding] | None = None,
    query_mode: str = "baseline",
    query_rewriter: QueryRewriter | None = None,
) -> EvalTaskResult:
    started = time.monotonic()
    original_query = task.message
    rewritten = (
        query_rewriter.rewrite(original_query)
        if query_rewriter is not None
        else original_query
    )
    # 实验档位决定"召回 query"与"精排 query"（搜索在 knowledge 就绪后执行）：
    # baseline          原 query 召回 + 原 query 精排；
    # rewrite-full      改写 query 召回 + 改写 query 精排；
    # rewrite-recall    改写 query 召回 + 原 query 精排（对照）；
    # adaptive          先原 query 跑一轮，top1 rerank 分低才触发改写重查
    #                   （重查 = 改写召回 + 原 query 精排，与 rewrite-recall 一致）。
    # adaptive-rrf      1A：低置信 → Q2 改写重查（召回 Q2 + 精排 Q1）→
    #                   仍低置信再回退 RRF(Q1)（产品 assistant 同路径）。
    triggered = False
    rewrite_attempted = False
    rrf_fallback_used = False
    first_top1_score: float | None = None
    search_query, rerank_query = original_query, None
    if query_mode == "rewrite-full":
        search_query = rewritten
    elif query_mode == "rewrite-recall":
        search_query, rerank_query = rewritten, original_query
    if shared is not None:
        # 共享语料（企业化 P0）：语料已在 suite 级索引一次，这里只做检索
        repo, knowledge, embedding = shared
    else:
        repo_path = task.build_fixture(tmp / "repo")
        store = InMemoryRepoStore()
        repo = Repo(user_id="eval", name=task.id, repo_path=repo_path)
        store.create(repo)
        embedding, reranker = _make_providers(mode)
        embedding = CountingEmbedding(embedding)
        knowledge = KnowledgeService(
            repo_store=store,
            embedding=embedding,
            reranker=reranker,
            knowledge_root=tmp / "knowledge",
            auto_index_on_register=False,
        )
        knowledge.index(repo)
    if query_mode in {"adaptive", "adaptive-rrf"}:
        first = knowledge.search(
            repo,
            original_query,
            top_k=5,
            use_rerank=True,
        )
        first_no_rerank = knowledge.search(
            repo,
            original_query,
            top_k=5,
            use_rerank=False,
        )
        first_top1_score = first[0].get("rerank_score") if first else None
        low_confidence = _is_low_confidence(first)
        hits, hits_no_rerank = first, first_no_rerank
        if query_mode == "adaptive-rrf":
            # 1A：先给改写重查一次机会（Q2 只进召回，精排锚 Q1）
            if (
                low_confidence
                and query_rewriter is not None
                and not isinstance(query_rewriter, IdentityQueryRewriter)
            ):
                rewritten = query_rewriter.rewrite(original_query)
                rewrite_attempted = True
                retry_hits = knowledge.search(
                    repo,
                    rewritten,
                    top_k=5,
                    use_rerank=True,
                    rerank_query=original_query,
                )
                retry_no_rerank = knowledge.search(
                    repo,
                    rewritten,
                    top_k=5,
                    use_rerank=False,
                )
                if _top_rerank_score(retry_hits) > _top_rerank_score(first):
                    hits, hits_no_rerank = retry_hits, retry_no_rerank
            # 改写后仍低置信（或改写不可用）→ RRF(Q1) 保底
            if not hits or _is_low_confidence(hits):
                hits, hits_no_rerank = first_no_rerank, first_no_rerank
                rrf_fallback_used = True
            triggered = rewrite_attempted or rrf_fallback_used
        elif (
            query_mode == "adaptive"
            and low_confidence
            and query_rewriter is not None
            and not isinstance(query_rewriter, IdentityQueryRewriter)
        ):
            rewritten = query_rewriter.rewrite(original_query)
            hits = knowledge.search(
                repo,
                rewritten,
                top_k=5,
                use_rerank=True,
                rerank_query=original_query,
            )
            hits_no_rerank = knowledge.search(
                repo,
                rewritten,
                top_k=5,
                use_rerank=False,
            )
            triggered = True
    else:
        hits = knowledge.search(
            repo,
            search_query,
            top_k=5,
            use_rerank=True,
            rerank_query=rerank_query,
        )
        hits_no_rerank = knowledge.search(
            repo,
            search_query,
            top_k=5,
            use_rerank=False,
        )
    if shared is None:
        knowledge.close()
    ranked = [hit["rel_path"] for hit in _dedupe_by_path(hits)]
    ranked_no_rerank = [hit["rel_path"] for hit in _dedupe_by_path(hits_no_rerank)]
    verdict = grade_retrieval(ranked, task.expected)
    metrics: dict = {key: value for key, value in verdict.items() if key in _METRIC_KEYS}
    metrics["embedded_texts"] = embedding.embedded_texts
    metrics["embed_calls"] = embedding.embed_calls
    metrics["query_calls"] = embedding.query_calls
    no_rerank_metrics = grade_retrieval(ranked_no_rerank, task.expected)
    metrics.update(
        {
            f"no_rerank_{key}": value
            for key, value in no_rerank_metrics.items()
            if key in _METRIC_KEYS
        }
    )
    metrics["rerank_mrr_gain"] = round(
        metrics["mrr"] - metrics["no_rerank_mrr"], 6
    )
    metrics["rerank_ndcg_gain"] = round(
        metrics["ndcg@5"] - metrics["no_rerank_ndcg@5"], 6
    )
    metrics["rerank_ndcg_graded_gain"] = round(
        metrics["ndcg_graded@5"] - metrics["no_rerank_ndcg_graded@5"], 6
    )
    return EvalTaskResult(
        task_id=task.id,
        category=task.category.value,
        success=bool(verdict["passed"]),
        metrics=metrics,
        details={
            "ranked_with_rerank": ranked,
            "ranked_without": ranked_no_rerank,
            "original_query": original_query,
            "rewritten_query": rewritten,
            "adaptive_triggered": triggered,
            "first_rerank_top1_score": first_top1_score,
            "rrf_fallback_used": rrf_fallback_used,
            "rewrite_attempted": rewrite_attempted,
        },
        duration_ms=round((time.monotonic() - started) * 1000, 1),
    )


def _run_build_task(
    task: EvalTask,
    tmp: Path,
    mode: str = "mock",
    sandbox: Sandbox | None = None,
) -> EvalTaskResult:
    started = time.monotonic()
    task.build_fixture(tmp / "repo")
    workspace = WorkspaceManager(tmp / "workspaces")
    supervisor = build_supervisor(
        agents=real_agents(workspace=workspace, sandbox=sandbox),
        router=RuleIntentRouter(),
    )
    store = InMemoryTaskStore()
    runner = TaskRunner(store, TaskEventBus(), lambda: supervisor)
    created = Task(
        type=TaskType.BUILD,
        user_id="eval",
        request={"message": task.message, "task_type_hint": "build"},
    )
    store.create(created)
    runner.run(created)

    workdir = workspace.path("eval", created.id)
    files_found = sorted(path.name for path in workdir.iterdir() if path.is_file())
    result = created.result or {}
    report = result.get("report") or {}
    verify_passed = bool(report.get("passed"))
    verdict = grade_build(files_found, verify_passed, task.expected)
    return EvalTaskResult(
        task_id=task.id,
        category=task.category.value,
        success=bool(verdict["passed"]),
        metrics={"verify_passed": int(verify_passed)},
        details={
            "status": created.status.value,
            "files": files_found,
            "missing": verdict["missing_files"],
            "mode": mode,
            "verify_attempts": sum(
                1
                for event in created.events
                if event.type == "verify_failed"
            ),
            "events": [event.type for event in created.events],
            "pytest_returncode": report.get("returncode"),
        },
        duration_ms=round((time.monotonic() - started) * 1000, 1),
    )


def run_suite(
    mode: str = "mock",
    runs: int = 1,
    query_mode: str = "baseline",
    max_workers: int = 1,
    only: str | None = None,
    suite: str = "default",
    synthetic_specs: tuple[str, ...] | None = None,
    synthetic_seed: int = 0,
) -> list[EvalTaskResult]:
    """跑任务集 runs 次：mock 全量（回归）；real 只跑检索任务；agent 跑端到端 Build。

    共享语料任务（corpus 非空）在同一 run 内只索引一次，批量检索，
    避免每条 query 各建一份索引（企业"语料快照 + query-gold 对"形态）；
    runs>1 用于真实标定方差：每次 run 都是干净的隔离环境；
    agent 模式任务相互独立，可用 max_workers 并发（默认 1 保持回归串行）。
    """
    results: list[EvalTaskResult] = []
    query_rewriter = build_query_rewriter(query_mode)
    with TemporaryDirectory(prefix="codeforge-eval-") as raw_tmp:
        base = Path(raw_tmp)
        if suite in {"synthetic", "paraphrase"}:
            if mode != "real":
                raise ValueError(
                    f"{suite} 评测需要真实 embedding/rerank（mode='real'）"
                )
            if suite == "paraphrase":
                from backend.evaluation.synthetic.paraphrase import (
                    build_paraphrase_eval_tasks,
                    load_paraphrase_records,
                )

                registry = build_paraphrase_eval_tasks(
                    load_paraphrase_records(),
                    seed=synthetic_seed,
                )
            else:
                from backend.evaluation.synthetic.corpus import (
                    build_synthetic_corpus,
                )
                from backend.evaluation.synthetic.queries import (
                    build_synthetic_eval_tasks,
                )

                specs = synthetic_specs or (
                    "shop",
                    "resilience",
                    "observability",
                )
                registry = []
                for spec in specs:
                    _, targets = build_synthetic_corpus(
                        spec,
                        base / f"synth_manifest_{spec}",
                        seed=synthetic_seed,
                    )
                    registry.extend(
                        build_synthetic_eval_tasks(
                            spec,
                            targets,
                            seed=synthetic_seed,
                        )
                    )
        elif mode == "mock":
            # 回归：跳过语义难例（mock 无语义向量，会误伤全绿）
            registry = [task for task in REGISTRY if not task.real_only]
        elif mode == "agent":
            # Agent 端到端：真实 LLM 跑 BUILD 任务（real_only 的具体行为任务）
            registry = [
                task
                for task in REGISTRY
                if task.category is TaskCategory.BUILD and task.real_only
            ]
        else:
            # 真实标定：全部检索任务（含难例）
            registry = [
                task
                for task in REGISTRY
                if task.category is TaskCategory.ASSISTANT_RETRIEVAL
            ]
        if only is not None:
            registry = [task for task in registry if task.id == only]
        agent_sandbox: Sandbox | None = None
        if mode == "agent":
            # Docker 沙箱执行 LLM 生成的 pytest；Docker 不可用时工厂回退本地并告警
            agent_sandbox = create_sandbox("docker")
        for run_index in range(runs):
            run_dir = base / uuid.uuid4().hex[:8]
            run_dir.mkdir()
            if mode == "agent":
                task_dirs = {
                    task.id: (run_dir / f"task_{task.id}") for task in registry
                }
                for directory in task_dirs.values():
                    directory.mkdir(parents=True, exist_ok=True)
                with ThreadPoolExecutor(
                    max_workers=max(1, max_workers)
                ) as pool:
                    futures = {
                        task.id: pool.submit(
                            _run_build_task,
                            task,
                            task_dirs[task.id],
                            mode,
                            agent_sandbox,
                        )
                        for task in registry
                    }
                    for task in registry:
                        try:
                            result = futures[task.id].result()
                        except Exception as exc:  # noqa: BLE001 - 单任务异常隔离
                            result = EvalTaskResult(
                                task_id=task.id,
                                category=TaskCategory.BUILD.value,
                                success=False,
                                metrics={},
                                details={"error": f"任务执行异常: {exc}"},
                                duration_ms=0.0,
                            )
                        result.run_index = run_index
                        results.append(result)
                continue
            corpus_services: dict[
                str, tuple[Repo, KnowledgeService, CountingEmbedding]
            ] = {}
            try:
                for task in registry:
                    if task.category is TaskCategory.ASSISTANT_RETRIEVAL:
                        shared: tuple[
                            Repo, KnowledgeService, CountingEmbedding
                        ] | None = None
                        if task.corpus is not None:
                            shared = corpus_services.get(task.corpus)
                            if shared is None:
                                corpus_dir = run_dir / (
                                    "corpus_" + task.corpus.replace(":", "_")
                                )
                                repo_path = build_corpus(
                                    task.corpus, corpus_dir
                                )
                                repo = Repo(
                                    user_id="eval",
                                    name=task.corpus,
                                    repo_path=repo_path,
                                )
                                store = InMemoryRepoStore()
                                store.create(repo)
                                embedding, reranker = _make_providers(mode)
                                embedding = CountingEmbedding(embedding)
                                knowledge = KnowledgeService(
                                    repo_store=store,
                                    embedding=embedding,
                                    reranker=reranker,
                                    knowledge_root=run_dir / "knowledge",
                                    auto_index_on_register=False,
                                )
                                knowledge.index(repo)
                                shared = (repo, knowledge, embedding)
                                corpus_services[task.corpus] = shared
                            result = _run_retrieval_task(
                                task,
                                run_dir,
                                mode=mode,
                                shared=shared,
                                query_mode=query_mode,
                                query_rewriter=query_rewriter,
                            )
                        else:
                            task_dir = run_dir / f"task_{task.id}"
                            task_dir.mkdir(parents=True)
                            result = _run_retrieval_task(
                                task,
                                task_dir,
                                mode=mode,
                                query_mode=query_mode,
                                query_rewriter=query_rewriter,
                            )
                    elif task.category is TaskCategory.BUILD:
                        task_dir = run_dir / f"task_{task.id}"
                        task_dir.mkdir(parents=True)
                        result = _run_build_task(task, task_dir)
                    else:
                        continue
                    result.run_index = run_index
                    results.append(result)
            finally:
                for _, knowledge, _ in corpus_services.values():
                    knowledge.close()
    return results


def summarize(results: list[EvalTaskResult]) -> dict:
    total = len(results)
    passed = sum(1 for result in results if result.success)
    return {
        "total": total,
        "passed": passed,
        "success_rate": round(passed / total, 4) if total else 0.0,
        "avg_duration_ms": round(
            sum(result.duration_ms for result in results) / total, 1
        )
        if total
        else 0.0,
        "results": [
            {
                "task_id": result.task_id,
                "category": result.category,
                "success": result.success,
                "metrics": result.metrics,
                "details": result.details,
                "duration_ms": result.duration_ms,
            }
            for result in results
        ],
    }


def summarize_runs(results: list[EvalTaskResult], runs: int) -> dict:
    """跨 runs 聚合：每任务输出数值指标的 mean/std 与通过率。"""
    by_task: dict[str, list[EvalTaskResult]] = {}
    for result in results:
        by_task.setdefault(result.task_id, []).append(result)

    task_rows: list[dict] = []
    for task_id, items in by_task.items():
        row: dict = {"task_id": task_id, "runs": len(items)}
        numeric_keys = [
            key
            for key, value in items[0].metrics.items()
            if isinstance(value, (int, float)) and not isinstance(value, bool)
        ]
        for key in numeric_keys:
            values = [float(item.metrics[key]) for item in items]
            row[f"{key}_mean"] = round(statistics.mean(values), 4)
            row[f"{key}_std"] = (
                round(statistics.stdev(values), 4) if len(values) > 1 else 0.0
            )
        row["success_rate"] = round(
            sum(1 for item in items if item.success) / len(items), 4
        )
        task_rows.append(row)

    total = len(results)
    passed = sum(1 for result in results if result.success)
    return {
        "runs": runs,
        "total_runs": total,
        "success_rate": round(passed / total, 4) if total else 0.0,
        "tasks": task_rows,
    }


__all__ = ["EvalTaskResult", "run_suite", "summarize", "summarize_runs"]
