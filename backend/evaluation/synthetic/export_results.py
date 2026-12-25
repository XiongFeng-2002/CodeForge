"""把合成评测结果导出为 Excel（多 sheet、对齐排版）。

用法（项目根，使用带 openpyxl 的 python）：
    python -m backend.evaluation.synthetic.export_results
输出：.eval_runs/EVAL_SYNTHETIC_RESULTS.xlsx
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from backend.evaluation.grader import graded_ndcg
from backend.evaluation.synthetic.corpus import build_synthetic_corpus
from backend.evaluation.synthetic.queries import build_synthetic_eval_tasks

RUN_DIR = Path(".eval_runs")
OUTPUT = RUN_DIR / "EVAL_SYNTHETIC_RESULTS.xlsx"
MODES = (
    ("baseline", "synthetic_baseline.json"),
    ("rewrite-recall", "synthetic_rewrite-recall.json"),
    ("adaptive", "synthetic_adaptive.json"),
)
METRICS = ("mrr", "ndcg@5", "recall@5", "map")


def _load(name: str) -> dict:
    return json.loads((RUN_DIR / name).read_text(encoding="utf-8"))


def _mean(tasks: list[dict], key: str) -> float:
    values = [float(task[f"{key}_mean"]) for task in tasks]
    return round(sum(values) / len(values), 4) if values else 0.0


def _tier_tasks(tasks: list[dict], tier: str) -> list[dict]:
    if tier == "L4":
        return [t for t in tasks if t["task_id"].endswith("_L4_chain")]
    return [t for t in tasks if t["task_id"].endswith(f"_{tier}")]


def _build_tasks() -> dict[str, dict]:
    tasks: dict[str, dict] = {}
    with tempfile.TemporaryDirectory(prefix="codeforge-export-") as raw:
        for spec in ("shop", "resilience", "observability"):
            _, targets = build_synthetic_corpus(
                spec, Path(raw) / spec, seed=0
            )
            for task in build_synthetic_eval_tasks(spec, targets, seed=0):
                tasks[task.id] = {
                    "query": task.message,
                    "expected": task.expected,
                }
    return tasks


def _style_sheet(ws, headers: list[str], widths: list[int]) -> None:
    header_fill = PatternFill("solid", fgColor="DDEBF7")
    for column, header in enumerate(headers, start=1):
        cell = ws.cell(row=1, column=column, value=header)
        cell.font = Font(bold=True)
        cell.fill = header_fill
        cell.alignment = Alignment(horizontal="center")
    for column, width in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(column)].width = width
    ws.freeze_panes = "A2"


def build_workbook() -> Workbook:
    wb = Workbook()
    summary = {mode: _load(filename) for mode, filename in MODES}
    tasks_by_mode = {
        mode: data["tasks"] for mode, data in summary.items()
    }
    task_meta = _build_tasks()

    # ---- Sheet 1：三档汇总 ----
    ws = wb.active
    ws.title = "三档汇总"
    headers = ["mode", "MRR", "nDCG@5", "Recall@5", "MAP", "说明"]
    rows = []
    for mode, tasks in tasks_by_mode.items():
        note = {
            "baseline": "原 query，不调改写",
            "rewrite-recall": "全量改写只进召回",
            "adaptive": "低置信才改写（见 adaptive 触发 sheet）",
        }[mode]
        rows.append(
            [mode, *[_mean(tasks, m) for m in METRICS], note]
        )
    _style_sheet(ws, headers, [16, 12, 12, 12, 12, 40])
    for row in rows:
        ws.append(row)

    # ---- Sheet 2：分档指标 ----
    ws = wb.create_sheet("分档指标")
    headers = ["mode", "档位", "MRR", "nDCG@5", "Recall@5", "MAP"]
    _style_sheet(ws, headers, [16, 8, 12, 12, 12, 12])
    for mode, tasks in tasks_by_mode.items():
        for tier in ("L1", "L2", "L3", "L4"):
            tier_tasks = _tier_tasks(tasks, tier)
            ws.append(
                [mode, tier, *[_mean(tier_tasks, m) for m in METRICS]]
            )

    # ---- Sheet 3：rerank 效应与 README 口径 ----
    ws = wb.create_sheet("rerank口径")
    headers = ["类别", "任务数", "平均 MRR gain", "平均 nDCG gain", "说明"]
    _style_sheet(ws, headers, [34, 10, 14, 14, 48])
    baseline = tasks_by_mode["baseline"]
    pos = [t for t in baseline if t.get("rerank_ndcg_gain_mean", 0) > 0]
    zero = [t for t in baseline if t.get("rerank_ndcg_gain_mean", 0) == 0]
    neg = [t for t in baseline if t.get("rerank_ndcg_gain_mean", 0) < 0]
    rows = [
        (
            "正优化",
            len(pos),
            _mean(pos, "rerank_mrr_gain"),
            _mean(pos, "rerank_ndcg_gain"),
            "gold 从融合序第 2-3 被拉回第 1",
        ),
        (
            "零变化",
            len(zero),
            _mean(zero, "rerank_mrr_gain"),
            _mean(zero, "rerank_ndcg_gain"),
            "本来已正确/顺序未变",
        ),
        (
            "负优化（README=0）",
            len(neg),
            _mean(neg, "rerank_mrr_gain"),
            _mean(neg, "rerank_ndcg_gain"),
            "gold 从第 1 被 README 挤到第 2",
        ),
        (
            "负优化（README=0.25 弱相关）",
            len([t for t in baseline if t.get("rerank_ndcg_graded_gain_mean", 0) < 0]),
            None,
            None,
            "把 README 当弱相关导览，负优化仍是同 6 条，损失收窄",
        ),
        (
            "负优化（README=1.0 完全相关）",
            0,
            None,
            None,
            "README 与实现文件等价时负优化归零（弱入口也算答案）",
        ),
    ]
    for row in rows:
        ws.append(list(row))

    # ---- Sheet 4：负优化任务明细 ----
    ws = wb.create_sheet("负优化明细")
    headers = [
        "任务",
        "档",
        "query",
        "gold（强相关）",
        "no_rerank top3",
        "rerank top3",
        "二值 nDCG gain",
        "弱相关 0.25 gain",
        "README=1.0 仍负?",
    ]
    _style_sheet(ws, headers, [34, 6, 52, 30, 40, 40, 14, 16, 14])
    raw = _load("synthetic_baseline_raw.json")
    raw_rows: dict[str, dict] = {}
    for row in raw:
        raw_rows.setdefault(row["task_id"], row)
    for task in baseline:
        if task.get("rerank_ndcg_gain_mean", 0) >= 0:
            continue
        task_id = task["task_id"]
        raw_row = raw_rows[task_id]
        meta = task_meta[task_id]
        tier = "L4" if task_id.endswith("_L4_chain") else task_id.rsplit("_", 1)[1]
        strong = sorted(meta["expected"].get("rel_paths", []))
        weak = set(meta["expected"].get("weak_rel_paths", []))
        off = raw_row["details"]["ranked_without"][:3]
        on = raw_row["details"]["ranked_with_rerank"][:3]
        full_gain = graded_ndcg(on, set(strong), weak, 1.0) - graded_ndcg(
            off, set(strong), weak, 1.0
        )
        ws.append(
            [
                task_id,
                tier,
                raw_row["details"]["original_query"],
                ", ".join(strong),
                " > ".join(off),
                " > ".join(on),
                task["rerank_ndcg_gain_mean"],
                task["rerank_ndcg_graded_gain_mean"],
                "是" if full_gain < 0 else "否",
            ]
        )

    # ---- Sheet 5：adaptive 触发 ----
    ws = wb.create_sheet("adaptive触发")
    headers = ["任务", "档", "query"]
    _style_sheet(ws, headers, [42, 6, 70])
    adaptive_raw = _load("synthetic_adaptive_raw.json")
    triggered = sorted(
        {
            row["task_id"]
            for row in adaptive_raw
            if row["details"].get("adaptive_triggered")
        }
    )
    for task_id in triggered:
        tier = (
            "L4"
            if task_id.endswith("_L4_chain")
            else task_id.rsplit("_", 1)[1]
        )
        ws.append([task_id, tier, task_meta[task_id]["query"]])

    # ---- Sheet 6：任务与 gold 清单（30 条） ----
    ws = wb.create_sheet("任务-Gold清单")
    headers = ["任务", "档", "query", "gold（强相关）", "README 弱相关"]
    _style_sheet(ws, headers, [38, 6, 70, 34, 16])
    for task_id, meta in sorted(task_meta.items()):
        tier = (
            "L4"
            if task_id.endswith("_L4_chain")
            else task_id.rsplit("_", 1)[1]
        )
        ws.append(
            [
                task_id,
                tier,
                meta["query"],
                ", ".join(sorted(meta["expected"].get("rel_paths", []))),
                "是" if meta["expected"].get("weak_rel_paths") else "否",
            ]
        )

    # ---- Sheet 7（可选）：问法稳健性（需先跑 paraphrase suite） ----
    if (RUN_DIR / "synthetic_paraphrase.json").exists():
        from backend.evaluation.synthetic.robustness import (
            summarize_robustness,
        )

        ws = wb.create_sheet("问法稳健性")
        headers = [
            "gold",
            "档",
            "原问法 hit@1",
            "原问法 MRR",
            "变体数",
            "变体 hit@1（mean）",
            "变体 hit@1（min-max）",
            "变体 MRR（mean）",
            "变体 MRR（min-max）",
            "稳定",
        ]
        _style_sheet(
            ws, headers, [34, 6, 14, 14, 8, 16, 22, 16, 22, 8]
        )
        robustness = summarize_robustness()
        for block in robustness["blocks"]:
            hit = block["hit1"]
            mrr = block["mrr"]
            ws.append(
                [
                    block["gold"],
                    block["tier"],
                    block["original_hit1"],
                    block["original_mrr"],
                    block["variant_count"],
                    hit["mean"],
                    (
                        f"{hit['min']:.3f} - {hit['max']:.3f}"
                        if hit["min"] is not None
                        else "—"
                    ),
                    mrr["mean"],
                    (
                        f"{mrr['min']:.3f} - {mrr['max']:.3f}"
                        if mrr["min"] is not None
                        else "—"
                    ),
                    "是" if block["stable"] else "否",
                ]
            )
    return wb


def main() -> int:
    RUN_DIR.mkdir(exist_ok=True)
    wb = build_workbook()
    wb.save(OUTPUT)
    print(f"已导出：{OUTPUT.resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
