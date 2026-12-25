"""合成 query 生成器：难度分档、gold 关联、负例与 EvalTask 转换。"""

from __future__ import annotations

from backend.evaluation.synthetic.corpus import build_synthetic_corpus
from backend.evaluation.synthetic.paraphrase import (
    build_paraphrase_eval_tasks,
)
from backend.evaluation.synthetic.queries import (
    build_synthetic_eval_tasks,
    generate_queries,
    sample_for_review,
)


def _targets(spec_name: str, tmp_path):
    return build_synthetic_corpus(spec_name, tmp_path / spec_name)


def test_tiered_queries_cover_every_target(tmp_path) -> None:
    _, targets = _targets("shop", tmp_path)
    queries = generate_queries("shop", targets)

    by_id = {query.id: query for query in queries}
    for target in targets:
        for tier in ("L1", "L2", "L3"):
            query = by_id[f"syn_shop_{target.function}_{tier}"]
            assert query.gold_ids == (target.id,)
            if tier == "L1":
                assert target.function in query.message
            else:
                assert target.function not in query.message
    # L4 双 gold
    l4 = by_id["syn_shop_L4_chain"]
    assert l4.tier == "L4"
    assert len(l4.gold_ids) == 2
    # 负例
    negatives = [q for q in queries if q.tier == "NEG"]
    assert len(negatives) == 2
    assert all(q.unanswerable and not q.gold_ids for q in negatives)
    # 确定性
    again = generate_queries("shop", targets)
    assert [q.to_dict() for q in queries] == [q.to_dict() for q in again]


def test_l3_uses_colloquial_material(tmp_path) -> None:
    _, targets = _targets("resilience", tmp_path)
    queries = generate_queries("resilience", targets)
    retry = next(
        q for q in queries if q.id == "syn_resilience_run_with_retry_L3"
    )
    assert "自动重试" in retry.message
    assert "run_with_retry" not in retry.message


def test_l2_uses_natural_wording(tmp_path) -> None:
    _, targets = _targets("shop", tmp_path)
    queries = generate_queries("shop", targets)
    l2 = next(q for q in queries if q.id == "syn_shop_apply_discount_L2")
    assert "按会员等级给商品价格打折" in l2.message
    assert "：" not in l2.message
    assert "apply_discount" not in l2.message


def test_all_three_specs_generate_full_suite(tmp_path) -> None:
    total_tasks = 0
    for spec_name in ("shop", "resilience", "observability"):
        _, targets = _targets(spec_name, tmp_path)
        tasks = build_synthetic_eval_tasks(spec_name, targets, seed=7)
        # 每目标 L1/L2/L3 + 每域 1 条 L4
        assert len(tasks) == 10
        assert len({task.id for task in tasks}) == 10
        assert all(task.real_only for task in tasks)
        assert all(task.corpus == f"synthetic:{spec_name}:7" for task in tasks)
        assert all(task.expected["rel_paths"] for task in tasks)
        total_tasks += len(tasks)
    assert total_tasks == 30


def test_review_sampling_is_deterministic(tmp_path) -> None:
    _, targets = _targets("shop", tmp_path)
    queries = generate_queries("shop", targets)
    sample_a = sample_for_review(queries, 5, seed=3)
    sample_b = sample_for_review(queries, 5, seed=3)
    assert [q.id for q in sample_a] == [q.id for q in sample_b]
    assert len(sample_a) == 5


def test_paraphrase_tasks_expand_records() -> None:
    records = [
        {
            "spec": "shop",
            "gold": "syn_shop_apply_discount",
            "tier": "L2",
            "rel_path": "shop/pricing.py",
            "variants": ["问法一", "问法二", "问法三"],
        },
        {
            "spec": "resilience",
            "gold": "syn_resilience_run_with_retry",
            "tier": "L3",
            "rel_path": "resilience/retry.py",
            "variants": ["问法四"],
        },
    ]
    tasks = build_paraphrase_eval_tasks(records, seed=0)
    assert [task.id for task in tasks] == [
        "para_syn_shop_apply_discount_L2_v1",
        "para_syn_shop_apply_discount_L2_v2",
        "para_syn_shop_apply_discount_L2_v3",
        "para_syn_resilience_run_with_retry_L3_v1",
    ]
    for task in tasks:
        assert task.real_only
        assert task.category.value == "assistant_retrieval"
        assert task.expected["weak_rel_paths"] == ["README.md"]
    assert tasks[0].corpus == "synthetic:shop:0"
    assert tasks[0].message == "问法一"
    assert tasks[-1].corpus == "synthetic:resilience:0"
