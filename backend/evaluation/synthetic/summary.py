"""合成评测三档对照汇总：读 .eval_runs 输出并打印可比表格。

用法：python -m backend.evaluation.synthetic.summary
（需要在跑完 baseline / rewrite-recall / adaptive 三档之后执行）
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

MODES = (
    ("baseline", "synthetic_baseline.json"),
    ("rewrite-recall", "synthetic_rewrite-recall.json"),
    ("adaptive", "synthetic_adaptive.json"),
)
_METRICS = ("mrr", "ndcg@5", "recall@5", "map")


def _load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _mean(tasks: list[dict], key: str) -> float:
    values = [float(task[f"{key}_mean"]) for task in tasks]
    return round(sum(values) / len(values), 4) if values else 0.0


def _tier(tasks: list[dict], suffix: str) -> list[dict]:
    if suffix == "L4":
        return [
            task for task in tasks if task["task_id"].endswith("_L4_chain")
        ]
    return [task for task in tasks if task["task_id"].endswith(f"_{suffix}")]


def summarize(run_dir: Path = Path(".eval_runs")) -> dict:
    """汇总三档整体指标、rerank 负优化任务数与 adaptive 触发率。"""
    rows: dict[str, dict] = {}
    for mode, filename in MODES:
        path = run_dir / filename
        if not path.exists():
            continue
        tasks = _load(path)["tasks"]
        rows[mode] = {
            metric: _mean(tasks, metric) for metric in _METRICS
        }
        rows[mode]["neg_rerank"] = sum(
            1
            for task in tasks
            if task.get("rerank_ndcg_gain_mean", 0.0) < 0
        )
        rows[mode]["tiers"] = {
            tier: {
                metric: _mean(_tier(tasks, tier), metric)
                for metric in _METRICS
            }
            for tier in ("L1", "L2", "L3", "L4")
        }

    triggered: list[str] = []
    total_tasks = 0
    raw_path = run_dir / "synthetic_adaptive_raw.json"
    if raw_path.exists():
        raw = _load(raw_path)
        total_tasks = len({row["task_id"] for row in raw})
        triggered = sorted(
            {
                row["task_id"]
                for row in raw
                if row["details"].get("adaptive_triggered")
            }
        )
    return {
        "modes": rows,
        "adaptive": {
            "triggered_tasks": triggered,
            "trigger_count": len(triggered),
            "total_tasks": total_tasks,
        },
    }


def render(summary: dict) -> str:
    lines = ["# 合成评测三档对照（runs=3）", ""]
    header = f"{'mode':14}" + "".join(f"{m:>10}" for m in _METRICS) + f"{'neg':>6}"
    lines.append(header)
    for mode, metrics in summary["modes"].items():
        row = f"{mode:14}"
        row += "".join(f"{metrics[m]:>10.4f}" for m in _METRICS)
        row += f"{metrics['neg_rerank']:>6}"
        lines.append(row)
    lines.append("")
    lines.append("按难度档（MRR / nDCG@5 / Recall@5 / MAP）：")
    for mode, metrics in summary["modes"].items():
        lines.append(f"- {mode}")
        for tier, tier_metrics in metrics["tiers"].items():
            values = "/".join(f"{tier_metrics[m]:.3f}" for m in _METRICS)
            lines.append(f"  - {tier}: {values}")
    adaptive = summary["adaptive"]
    lines.append("")
    lines.append(
        f"adaptive 改写触发：{adaptive['trigger_count']}/"
        f"{adaptive['total_tasks']} 任务（触发率 "
        f"{adaptive['trigger_count'] / max(1, adaptive['total_tasks']):.0%}）"
    )
    lines.append("触发任务：" + ", ".join(adaptive["triggered_tasks"]))
    return "\n".join(lines)


def main() -> int:
    summary = summarize()
    if not summary["modes"]:
        print("未找到 .eval_runs/synthetic_*.json，请先跑三档评测", file=sys.stderr)
        return 2
    print(render(summary))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
