"""Answer-level 实验：README-first 排序是否影响最终 LLM 答案质量。

针对 rerank 负优化的 6 条 L2/L4 任务，每组跑三个证据条件：
- rerank：rerank 后 top5（README 往往第 1，实现文件第 2）；
- rrf    ：RRF 融合序 top5（实现文件第 1）；
- readme ：只有 README 全文（对照组：弱相关入口单独能否支撑答案）。

判分原则（不用 LLM judge 做主判据）：
- 规则信号：是否提及 gold 实现文件/函数（target_mentioned_any/all）、
  是否只引 README 未给实现（readme_only）；
- 事实点宽松命中数（facts_hit）；
- 最终人工复核：输出 18 条完整答案供人工判定"答案是否正确解释目标函数"。

用法：python -m backend.evaluation.synthetic.answer_experiment
（真实 embedding/rerank + 真实 LLM，需网络与 key）
输出：.eval_runs/answer_experiment.md / .csv
"""

from __future__ import annotations

import tempfile
from pathlib import Path

from backend.config import get_settings
from backend.evaluation.synthetic.corpus import build_synthetic_corpus
from backend.evaluation.synthetic.queries import build_synthetic_eval_tasks
from backend.knowledge.embedding import create_embedding_provider
from backend.knowledge.repo import Repo
from backend.knowledge.repo_store import InMemoryRepoStore
from backend.knowledge.retrieval.rerank import create_reranker
from backend.knowledge.service import KnowledgeService
from backend.llm import create_llm_provider

RUN_DIR = Path(".eval_runs")

# 6 条负优化任务（baseline 本批），附判分用宽松事实 token（答案命中任一即可记 1）
EXPERIMENT_TASKS: dict[str, dict] = {
    "syn_shop_apply_discount_L2": {
        "facts": [
            ["normal", "普通", "原价"],
            ["member", "会员"],
            ["vip", "vip", "尊享"],
            ["0.95", "95", "9.5"],
            ["0.9", "90", "9折", "九折"],
        ]
    },
    "syn_resilience_run_with_retry_L2": {
        "facts": [
            ["重试", "retry"],
            ["退避", "delay", "等待", "sleep"],
            ["3", "三次", "attempts"],
            ["失败", "exception", "异常"],
        ]
    },
    "syn_resilience_circuit_allows_L2": {
        "facts": [
            ["5", "五次", "5 次", "5次"],
            ["失败", "failure"],
            ["放行", "open", "熔断", "拒绝"],
        ]
    },
    "syn_resilience_compute_backoff_L2": {
        "facts": [
            ["指数", "2", "翻倍", "base"],
            ["上限", "cap", "封顶"],
            ["attempt", "次"],
        ]
    },
    "syn_observability_evaluate_alert_L2": {
        "facts": [
            ["warning", "警告"],
            ["critical", "严重", "critical"],
            ["阈值", "threshold"],
        ]
    },
    "syn_observability_L4_chain": {
        "facts": [
            ["计数", "加一", "increment", "counter"],
            ["告警", "warning", "critical", "阈值"],
        ]
    },
}

SYSTEM_PROMPT = (
    "你是代码仓库问答助手。只依据【检索证据】回答问题：先说明目标函数的"
    "行为/边界，再标注你引用的文件路径（如 README.md 或具体代码文件）。"
    "证据里没有的内容不要编造；如果只有导览信息没有实现细节，请明确说明"
    "‘只有导览，无法给出实现细节’。"
)


def _evidence_text(hits: list[dict]) -> str:
    parts = []
    for hit in hits:
        location = f"{hit['rel_path']}:{hit['start_line']}-{hit['end_line']}"
        parts.append(f"[{location}]\n{hit['text']}")
    return "\n\n".join(parts)


def _facts_hit(answer: str, groups: list[list[str]]) -> int:
    """每个 fact group 命中任一 token 记 1；宽松事实覆盖计数。"""
    return sum(
        1
        for group in groups
        if any(token in answer for token in group)
    )


def _rule_verdict(answer: str, expected_paths: list[str], function_names: list[str]) -> dict:
    mentioned_any = any(
        path in answer or name in answer
        for path in expected_paths
        for name in [path.rsplit("/", 1)[-1], *function_names]
    )
    mentioned_all = all(
        any(path in answer or name in answer for name in [path.rsplit("/", 1)[-1], *function_names])
        for path in expected_paths
    )
    readme_only = ("README" in answer or "说明文档" in answer) and not mentioned_any
    return {
        "target_mentioned_any": mentioned_any,
        "target_mentioned_all": mentioned_all,
        "readme_only": readme_only,
    }


def run_experiment() -> Path:
    settings = get_settings()
    embedding = create_embedding_provider(settings.rag)
    reranker = create_reranker(settings.rag)
    llm = create_llm_provider(settings.llm)

    with tempfile.TemporaryDirectory(prefix="codeforge-answer-") as raw:
        services: dict[str, KnowledgeService] = {}
        readme_services: dict[str, tuple[Repo, KnowledgeService]] = {}
        tasks: dict[str, dict] = {}
        for spec in ("shop", "resilience", "observability"):
            corpus_root, targets = build_synthetic_corpus(
                spec, Path(raw) / spec, seed=0
            )
            repo_store = InMemoryRepoStore()
            repo = Repo(
                user_id="eval",
                name=f"syn_{spec}",
                repo_path=corpus_root,
            )
            repo_store.create(repo)
            knowledge = KnowledgeService(
                repo_store=repo_store,
                embedding=embedding,
                reranker=reranker,
                knowledge_root=Path(raw) / f"knowledge_{spec}",
                auto_index_on_register=False,
            )
            knowledge.index(repo)
            services[spec] = (repo, knowledge)
            # readme_only 对照组：只把 README 建成独立语料，经真实切块+检索，
            # 只返回 README 命中的 chunks（不是手工整篇塞入）
            readme_root = Path(raw) / f"readme_only_{spec}"
            readme_root.mkdir(parents=True)
            readme_src = Path(corpus_root) / "README.md"
            (readme_root / "README.md").write_text(
                readme_src.read_text(encoding="utf-8"), encoding="utf-8"
            )
            readme_store = InMemoryRepoStore()
            readme_repo = Repo(
                user_id="eval",
                name=f"readme_{spec}",
                repo_path=str(readme_root),
            )
            readme_store.create(readme_repo)
            readme_knowledge = KnowledgeService(
                repo_store=readme_store,
                embedding=embedding,
                reranker=reranker,
                knowledge_root=Path(raw) / f"knowledge_readme_{spec}",
                auto_index_on_register=False,
            )
            readme_knowledge.index(readme_repo)
            readme_services[spec] = (readme_repo, readme_knowledge)
            for task in build_synthetic_eval_tasks(spec, targets, seed=0):
                if task.id in EXPERIMENT_TASKS:
                    tasks[task.id] = {
                        "query": task.message,
                        "expected_paths": sorted(
                            task.expected.get("rel_paths", [])
                        ),
                        "spec": spec,
                    }

        rows: list[dict] = []
        readme_chunk_counts: dict[str, int] = {}
        for task_id, meta in tasks.items():
            spec = meta["spec"]
            repo, knowledge = services[spec]
            readme_repo, readme_knowledge = readme_services[spec]
            query = meta["query"]
            rerank_hits = knowledge.search(
                repo, query, top_k=5, use_rerank=True
            )
            rrf_hits = knowledge.search(
                repo, query, top_k=5, use_rerank=False
            )
            function_names = [
                task_id.split("_", 2)[2].rsplit("_", 1)[0]
            ] if not task_id.endswith("_L4_chain") else [
                "increment_counter",
                "evaluate_alert",
            ]
            conditions = {
                "rerank": rerank_hits,
                "rrf": rrf_hits,
                "readme_only": readme_knowledge.search(
                    readme_repo, query, top_k=5, use_rerank=True
                ),
            }
            for condition, hits in conditions.items():
                evidence = _evidence_text(hits)
                if condition == "readme_only":
                    readme_chunk_counts.setdefault(task_id, len(hits))
                messages = [
                    {"role": "system", "content": SYSTEM_PROMPT},
                    {
                        "role": "user",
                        "content": f"问题：{query}\n\n【检索证据】\n{evidence}\n\n请回答。",
                    },
                ]
                answer = llm.generate(messages)
                verdict = _rule_verdict(
                    answer, meta["expected_paths"], function_names
                )
                facts_hit = _facts_hit(
                    answer, EXPERIMENT_TASKS[task_id]["facts"]
                )
                evidence_for_output = (
                    evidence if condition == "readme_only" else ""
                )
                rows.append(
                    {
                        "task_id": task_id,
                        "condition": condition,
                        "query": query,
                        "gold": ", ".join(meta["expected_paths"]),
                        "answer": answer,
                        "facts_hit": facts_hit,
                        "evidence": evidence_for_output,
                        **verdict,
                    }
                )
        for _, knowledge in services.values():
            knowledge.close()
        for _, knowledge in readme_services.values():
            knowledge.close()

    RUN_DIR.mkdir(exist_ok=True)
    md_path = RUN_DIR / "answer_experiment.md"
    csv_path = RUN_DIR / "answer_experiment.csv"
    lines = [
        "# Answer-level 实验：README-first 是否影响最终答案",
        "",
        "> 人工复核列：对每条回答判定「能正确解释目标函数」= 通过 / 部分 / 不通过 / 证据不足。",
        "",
        "> readme_only 条件：README 被单独建成语料，经真实切块与检索后仅返回",
        "> README 命中的 chunks（每个任务喂入 chunk 数见下），不是整篇手工塞入。",
        "",
        "readme_only 每组喂入 chunk 数：",
    ]
    for task_id, count in readme_chunk_counts.items():
        lines.append(f"- {task_id}: {count} chunks")
    lines.extend(
        [
            "",
        "| # | 任务 | 条件 | 提及任一 gold | 提及全部 gold | 仅 README | 事实命中 |",
        "|---|---|---|---|---|---|---|",
        ]
    )
    for index, row in enumerate(rows, start=1):
        lines.append(
            f"| {index} | {row['task_id']} | {row['condition']} | "
            f"{row['target_mentioned_any']} | {row['target_mentioned_all']} | "
            f"{row['readme_only']} | {row['facts_hit']} |"
        )
        lines.extend(
            [
                "",
                f"**Q{index}**：{row['query']}",
                "",
            ]
        )
        if row["condition"] == "readme_only":
            lines.extend(
                [
                    f"**readme_only 证据 chunks（{row['condition']}）**：",
                    "",
                    row["evidence"],
                    "",
                ]
            )
        lines.extend(
            [
                f"**A{index}**（{row['condition']}）：",
                "",
                row["answer"],
                "",
                "人工复核结论：",
                "",
            ]
        )
    md_path.write_text("\n".join(lines), encoding="utf-8")
    csv_path.write_text(
        "task_id,condition,query,gold,facts_hit,"
        "target_mentioned_any,target_mentioned_all,readme_only,answer\n"
        + "".join(
            ",".join(
                [
                    row["task_id"],
                    row["condition"],
                    '"' + row["query"].replace('"', '""') + '"',
                    '"' + row["gold"].replace('"', '""') + '"',
                    str(row["facts_hit"]),
                    str(row["target_mentioned_any"]),
                    str(row["target_mentioned_all"]),
                    str(row["readme_only"]),
                    '"' + row["answer"].replace('"', '""') + '"',
                ]
            )
            + "\n"
            for row in rows
        ),
        encoding="utf-8",
    )
    return md_path


def main() -> int:
    path = run_experiment()
    print(f"answer-level 实验结果已写出：{path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
