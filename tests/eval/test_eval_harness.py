"""Eval Harness M1：种子任务全绿 + 指标计算正确。"""

from __future__ import annotations

from backend.evaluation import runner as eval_runner
from backend.evaluation.grader import (
    grade_answer_points,
    grade_build,
    grade_retrieval,
    graded_ndcg,
    retrieval_metrics,
)
from backend.evaluation.metrics import CountingEmbedding
from backend.evaluation.runner import (
    EvalTaskResult,
    _is_low_confidence,
    run_suite,
    summarize,
    summarize_runs,
)
from backend.evaluation.tasks import REGISTRY, TaskCategory
from backend.knowledge.embedding import MockEmbeddingProvider
from backend.knowledge.retrieval.rerank import MockReranker


def test_registry_covers_retrieval_and_build() -> None:
    categories = {task.category for task in REGISTRY}
    assert TaskCategory.ASSISTANT_RETRIEVAL in categories
    assert TaskCategory.BUILD in categories
    assert len(REGISTRY) >= 13
    assert any(task.real_only for task in REGISTRY)


def test_retrieval_metrics_math() -> None:
    metrics = retrieval_metrics(
        ["a.py", "b.py", "c.py"],
        {"b.py"},
    )
    assert metrics["hit@1"] == 0
    assert metrics["hit@3"] == 1
    assert metrics["hit@5"] == 1
    assert metrics["mrr"] == 0.5


def test_is_low_confidence_uses_rerank_top1_score() -> None:
    assert _is_low_confidence([{"rerank_score": 0.05}]) is True
    assert _is_low_confidence([{"rerank_score": 0.19}]) is True
    assert _is_low_confidence([{"rerank_score": 0.21}]) is False
    assert _is_low_confidence([{"rerank_score": 0.9}]) is False
    # 无 rerank 结果（rerank 关闭/空返回）不触发
    assert _is_low_confidence([]) is False
    assert _is_low_confidence([{"score": 0.05}]) is False


def test_retrieval_metrics_recall_ndcg_map_math() -> None:
    # 单金标在 rank2：recall 全或无，nDCG 惩罚靠后命中
    single = retrieval_metrics(["a.py", "b.py", "c.py"], {"b.py"})
    assert single["recall@1"] == 0.0
    assert single["recall@3"] == 1.0
    assert round(single["ndcg@3"], 4) == round(1 / 1.58496, 4)  # 1/log2(3)
    assert single["map"] == 0.5

    # 双金标都在 top5（rank1/rank3）：recall 反映找回比例，ndcg 对排序打折
    both = retrieval_metrics(
        ["a.py", "x.py", "b.py", "c.py"],
        {"a.py", "b.py"},
    )
    assert both["recall@1"] == 0.5
    assert both["recall@3"] == 1.0
    assert round(both["ndcg@3"], 4) == round(
        (1.0 + 1.0 / 2.0) / (1.0 + 1.0 / 1.58496), 4
    )
    assert round(both["map"], 4) == round((1.0 + 2.0 / 3.0) / 2.0, 4)

    # 双金标只找回一个（rank2）：recall=0.5，ndcg/map 均打折
    partial = retrieval_metrics(
        ["x.py", "a.py", "y.py"],
        {"a.py", "b.py"},
    )
    assert partial["recall@3"] == 0.5
    assert round(partial["map"], 4) == round(0.5 / 2.0, 4)
    assert partial["hit@3"] == 1  # 命中口径下算过，但排序/召回质量已量化


def test_graded_ndcg_weak_relevance_math() -> None:
    # README 排第 1、实现文件排第 2：二值口径是纯损失；
    # 分级口径（weak=0.25）只损失一部分，若 README 视为同等相关则无损
    ranked = ["README.md", "impl.py", "other.py"]
    strong = {"impl.py"}
    weak = {"README.md"}

    binary_loss = graded_ndcg(ranked, strong)  # weak 为空 -> 等价二值
    assert round(binary_loss, 4) == round(1 / 1.58496, 4)  # 1/log2(3)

    weak_gain = graded_ndcg(ranked, strong, weak, weak_gain=0.25)
    # DCG = 0.25/1 + 1/1.58496；IDCG = 1 + 0.25/1.58496
    assert 0.75 < weak_gain < 1.0

    full_relevant = graded_ndcg(ranked, strong, weak, weak_gain=1.0)
    assert round(full_relevant, 6) == 1.0


def test_grade_retrieval_exposes_graded_metrics() -> None:
    verdict = grade_retrieval(
        ["README.md", "impl.py"],
        {
            "rel_paths": ["impl.py"],
            "weak_rel_paths": ["README.md"],
            "weak_gain": 0.25,
        },
    )
    assert verdict["passed"] is True
    assert "ndcg_graded@5" in verdict
    assert verdict["ndcg_graded@5"] > verdict["ndcg@5"]


def test_grade_build_checks_files_and_verify() -> None:
    verdict = grade_build(
        ["main.py", "README.md"],
        verify_passed=True,
        expected={"files": ["main.py", "README.md"], "verify_passed": True},
    )
    assert verdict["passed"] is True
    assert verdict["missing_files"] == []

    failed = grade_build(
        ["main.py"],
        verify_passed=True,
        expected={"files": ["main.py", "README.md"], "verify_passed": True},
    )
    assert failed["passed"] is False
    assert failed["missing_files"] == ["README.md"]


def test_suite_runs_all_seed_tasks_green() -> None:
    results = run_suite()
    assert results
    assert all(result.success for result in results)
    summary = summarize(results)
    assert summary["success_rate"] == 1.0
    mock_count = sum(1 for task in REGISTRY if not task.real_only)
    assert summary["total"] == mock_count == 10
    retrieval_results = [
        result for result in results if result.category == "assistant_retrieval"
    ]
    assert retrieval_results
    assert all(
        "no_rerank_mrr" in result.metrics and "embedded_texts" in result.metrics
        for result in retrieval_results
    )
    assert all(result.metrics["embedded_texts"] > 0 for result in retrieval_results)


def test_real_mode_runs_retrieval_only_with_injected_providers(
    monkeypatch,
) -> None:
    captured: dict = {}

    def fake_providers(mode: str):
        captured["mode"] = mode
        return MockEmbeddingProvider(dim=16), MockReranker()

    monkeypatch.setattr(eval_runner, "_make_providers", fake_providers)
    results = run_suite(mode="real")

    assert captured["mode"] == "real"
    assert results
    assert all(result.category == "assistant_retrieval" for result in results)
    retrieval_count = sum(
        1 for task in REGISTRY if task.category is TaskCategory.ASSISTANT_RETRIEVAL
    )
    assert len(results) == retrieval_count
    assert len(results) > 6  # 真实标定包含语义难例


def test_run_suite_repeats_runs_in_isolated_envs(monkeypatch) -> None:
    def fake_providers(mode: str):
        return MockEmbeddingProvider(dim=16), MockReranker()

    monkeypatch.setattr(eval_runner, "_make_providers", fake_providers)
    results = run_suite(mode="real", runs=2)

    retrieval_count = sum(
        1 for task in REGISTRY if task.category is TaskCategory.ASSISTANT_RETRIEVAL
    )
    assert len(results) == retrieval_count * 2
    assert {result.run_index for result in results} == {0, 1}


def test_summarize_runs_computes_mean_std_and_success_rate() -> None:
    results = [
        EvalTaskResult(
            task_id="retrieval_semantic_backoff",
            category="assistant_retrieval",
            success=True,
            metrics={"mrr": 1.0, "hit@1": 1, "rerank_mrr_gain": 0.0},
            run_index=0,
        ),
        EvalTaskResult(
            task_id="retrieval_semantic_backoff",
            category="assistant_retrieval",
            success=True,
            metrics={"mrr": 1.0, "hit@1": 1, "rerank_mrr_gain": 0.0},
            run_index=1,
        ),
        EvalTaskResult(
            task_id="retrieval_semantic_backoff",
            category="assistant_retrieval",
            success=False,
            metrics={"mrr": 0.5, "hit@1": 0, "rerank_mrr_gain": 0.5},
            run_index=2,
        ),
    ]
    summary = summarize_runs(results, runs=3)

    assert summary["runs"] == 3
    assert summary["total_runs"] == 3
    assert summary["success_rate"] == round(2 / 3, 4)
    task = summary["tasks"][0]
    assert task["task_id"] == "retrieval_semantic_backoff"
    assert task["mrr_mean"] == round(2.5 / 3, 4)
    assert task["mrr_std"] > 0.0
    assert task["success_rate"] == round(2 / 3, 4)


def test_counting_embedding_counts_calls_and_texts() -> None:
    counting = CountingEmbedding(MockEmbeddingProvider(dim=4))
    counting.embed_texts(["a", "b"])
    counting.embed_texts(["c"])
    counting.embed_query("q")
    assert counting.embed_calls == 2
    assert counting.embedded_texts == 3
    assert counting.query_calls == 1


def test_grade_answer_points() -> None:
    answer = "仓库使用 retry 重试三次，失败后抛出异常，并记录日志。"
    verdict = grade_answer_points(
        answer,
        ["重试三次", "抛出异常", "记录日志", "完全无关点"],
    )
    assert verdict["points_hit"] == 3
    assert verdict["points_total"] == 4
    assert verdict["passed"] is False
