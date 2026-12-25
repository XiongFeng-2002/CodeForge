"""评测显著性检验：结果文件归一化 / 配对检验 / CLI 输出。"""

from __future__ import annotations

import json

import pytest

from backend.evaluation.significance import (
    compare,
    format_markdown,
    load_results,
    main,
    normalize,
    paired_test,
)


def test_normalize_reads_runs_summary_shape() -> None:
    payload = {
        "runs": 3,
        "tasks": [
            {
                "task_id": "e2e_a",
                "recall@5_mean": 0.5,
                "recall@5_std": 0.0,
                "mrr_mean": 0.25,
                "success_rate": 1.0,
            }
        ],
    }
    normalized = normalize(payload)
    assert normalized["e2e_a"] == {"recall@5": 0.5, "mrr": 0.25}


def test_normalize_reads_single_run_shape() -> None:
    payload = {
        "total": 1,
        "results": [
            {
                "task_id": "e2e_b",
                "metrics": {"recall@5": 1.0, "mrr": 1.0, "hit@1": 1},
            }
        ],
    }
    normalized = normalize(payload)
    assert normalized["e2e_b"]["recall@5"] == 1.0
    assert normalized["e2e_b"]["hit@1"] == 1.0


def test_normalize_averages_raw_run_rows() -> None:
    raw = [
        {"task_id": "e2e_c", "metrics": {"recall@5": 0.0}},
        {"task_id": "e2e_c", "metrics": {"recall@5": 1.0}},
    ]
    assert normalize(raw)["e2e_c"]["recall@5"] == 0.5


def test_normalize_rejects_unknown_shape() -> None:
    with pytest.raises(ValueError):
        normalize({"foo": "bar"})


def test_paired_test_all_zero_diffs_is_not_significant() -> None:
    mean, ci_low, ci_high, p_value = paired_test([0.0] * 8, iterations=500)
    assert mean == 0.0
    assert (ci_low, ci_high) == (0.0, 0.0)
    assert p_value == 1.0


def test_paired_test_consistent_shift_is_significant() -> None:
    mean, ci_low, ci_high, p_value = paired_test([0.1] * 10, iterations=1000)
    assert mean == pytest.approx(0.1)
    assert ci_low > 0.0
    assert ci_high == pytest.approx(0.1)
    assert p_value < 0.05


def test_paired_test_is_deterministic_for_same_seed() -> None:
    diffs = [0.5, 0.0, -0.5, 1.0, 0.0]
    assert paired_test(diffs, iterations=500, seed=7) == paired_test(
        diffs, iterations=500, seed=7
    )


def test_compare_reports_improved_and_regressed_tasks() -> None:
    base = {
        "e2e_up": {"recall@5": 0.5},
        "e2e_down": {"recall@5": 1.0},
        "e2e_flat": {"recall@5": 0.5},
    }
    current = {
        "e2e_up": {"recall@5": 1.0},
        "e2e_down": {"recall@5": 0.5},
        "e2e_flat": {"recall@5": 0.5},
    }
    results, info = compare(
        base, current, metrics=("recall@5",), iterations=500
    )
    assert info["common_tasks"] == 3
    result = results[0]
    assert result.n == 3
    assert result.improved == ["e2e_up"]
    assert result.regressed == ["e2e_down"]
    assert result.mean == pytest.approx(0.0)


def test_compare_uses_task_intersection_and_reports_missing() -> None:
    base = {"e2e_a": {"mrr": 1.0}, "e2e_b": {"mrr": 1.0}}
    current = {"e2e_a": {"mrr": 0.5}, "other_c": {"mrr": 1.0}}
    results, info = compare(base, current, metrics=("mrr",), iterations=200)
    assert info["common_tasks"] == 1
    assert info["missing_in_current"] == ["e2e_b"]
    assert info["missing_in_base"] == ["other_c"]
    assert results[0].n == 1


def test_compare_task_prefix_filters_scope() -> None:
    base = {"e2e_a": {"mrr": 1.0}, "retrieval_b": {"mrr": 1.0}}
    current = {"e2e_a": {"mrr": 1.0}, "retrieval_b": {"mrr": 0.0}}
    results, info = compare(
        base, current, metrics=("mrr",), task_prefix="e2e_", iterations=200
    )
    assert info["common_tasks"] == 1
    assert results[0].mean == 0.0


def test_compare_skips_metric_missing_from_one_side() -> None:
    base = {"e2e_a": {"mrr": 1.0}}
    current = {"e2e_a": {"recall@5": 1.0}}
    results, _ = compare(base, current, metrics=("mrr", "recall@5"), iterations=200)
    assert all(item.n == 0 for item in results)
    assert all(item.p_value == 1.0 for item in results)


def test_main_writes_text_markdown_and_json(tmp_path, capsys) -> None:
    base_path = tmp_path / "base.json"
    current_path = tmp_path / "current.json"
    base_path.write_text(
        json.dumps({"tasks": [{"task_id": "e2e_a", "recall@5_mean": 0.5}]}),
        encoding="utf-8",
    )
    current_path.write_text(
        json.dumps({"tasks": [{"task_id": "e2e_a", "recall@5_mean": 1.0}]}),
        encoding="utf-8",
    )
    markdown_path = tmp_path / "report.md"
    json_path = tmp_path / "report.json"

    code = main(
        [
            "--base",
            str(base_path),
            "--current",
            str(current_path),
            "--metrics",
            "recall@5",
            "--iterations",
            "200",
            "--markdown",
            str(markdown_path),
            "--json",
            str(json_path),
        ]
    )

    assert code == 0
    captured = capsys.readouterr()
    assert "配对显著性检验" in captured.out
    assert "recall@5" in captured.out
    markdown = markdown_path.read_text(encoding="utf-8")
    assert "| 指标 | 均值差 | 95% CI | p 值 |" in markdown
    payload = json.loads(json_path.read_text(encoding="utf-8"))
    assert payload["metrics"][0]["metric"] == "recall@5"
    assert payload["common_tasks"] == 1


def test_main_reports_error_for_unknown_shape(tmp_path, capsys) -> None:
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"foo": 1}), encoding="utf-8")
    code = main(["--base", str(bad), "--current", str(bad)])
    assert code == 2
    assert "读取结果文件失败" in capsys.readouterr().err


def test_load_results_reads_file(tmp_path) -> None:
    path = tmp_path / "r.json"
    path.write_text(
        json.dumps({"results": [{"task_id": "t", "metrics": {"mrr": 0.5}}]}),
        encoding="utf-8",
    )
    assert load_results(path)["t"]["mrr"] == 0.5


def test_format_markdown_lists_improved_and_regressed() -> None:
    base = {"e2e_up": {"mrr": 0.0}, "e2e_down": {"mrr": 1.0}}
    current = {"e2e_up": {"mrr": 1.0}, "e2e_down": {"mrr": 0.0}}
    results, info = compare(base, current, metrics=("mrr",), iterations=200)
    text = format_markdown(
        results,
        info,
        base_path="b.json",
        current_path="c.json",
        iterations=200,
    )
    assert "- 提升：e2e_up" in text
    assert "- 下降：e2e_down" in text
