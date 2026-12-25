"""问法稳健性汇总：原问法 vs LLM 问法变体，按 gold 聚合 hit@1 / MRR。

输入（需先跑真实评测）：
  .eval_runs/synthetic_baseline.json      原问法（runs 聚合）
  .eval_runs/synthetic_paraphrase.json    54 条变体（runs 聚合）
输出：
  .eval_runs/paraphrase_robustness.{md,json}

口径：一个 gold/tier 为一个样本；变体分布用 3 条变体各自的 runs 均值，
稳定命中 = 该档所有变体 hit@1 均值都等于 1.0（跨 runs 不抖动）。
"""

from __future__ import annotations

import json
import re
import statistics
from pathlib import Path

RUN_DIR = Path(".eval_runs")
BASELINE_FILE = RUN_DIR / "synthetic_baseline.json"
PARAPHRASE_FILE = RUN_DIR / "synthetic_paraphrase.json"
OUTPUT_JSON = RUN_DIR / "paraphrase_robustness.json"
OUTPUT_MD = RUN_DIR / "paraphrase_robustness.md"

_VARIANT_RE = re.compile(r"^para_(.+)_(L[1-4])_v(\d+)$")
_ORIGINAL_RE = re.compile(r"^(.+)_(L[1-3])$")
_KEYS = ("hit@1", "mrr", "ndcg@5", "recall@5")


def _load_tasks(path: Path) -> dict[str, dict]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    return {row["task_id"]: row for row in payload["tasks"]}


def _metric(row: dict, key: str) -> float | None:
    value = row.get(f"{key}_mean")
    return float(value) if isinstance(value, (int, float)) else None


def _describe(values: list[float]) -> dict:
    if not values:
        return {"mean": None, "min": None, "max": None, "std": None}
    return {
        "mean": round(statistics.mean(values), 4),
        "min": round(min(values), 4),
        "max": round(max(values), 4),
        "std": round(statistics.stdev(values), 4) if len(values) > 1 else 0.0,
    }


def summarize_robustness(
    run_dir: Path = RUN_DIR,
) -> dict:
    """聚合原问法与变体，返回逐 gold/tier 块 + 汇总。"""
    baseline_path = run_dir / BASELINE_FILE.name
    paraphrase_path = run_dir / PARAPHRASE_FILE.name
    if not baseline_path.exists() or not paraphrase_path.exists():
        raise FileNotFoundError(
            "缺少 baseline / paraphrase 聚合结果，请先跑："
            "python -m backend.evaluation.run --real --suite synthetic "
            "--query-mode baseline --runs 3\n"
            "python -m backend.evaluation.run --real --suite paraphrase --runs 3"
        )
    baseline = _load_tasks(baseline_path)
    variants = _load_tasks(paraphrase_path)

    original_by_key: dict[tuple[str, str], dict] = {}
    for task_id, row in baseline.items():
        match = _ORIGINAL_RE.match(task_id)
        if not match:
            continue
        tier = match.group(2)
        if tier not in {"L2", "L3"}:
            continue
        original_by_key[(match.group(1), tier)] = row

    variant_groups: dict[tuple[str, str], list[dict]] = {}
    for task_id, row in variants.items():
        match = _VARIANT_RE.match(task_id)
        if not match:
            continue
        variant_groups.setdefault((match.group(1), match.group(2)), []).append(
            row
        )

    blocks: list[dict] = []
    for key in sorted(variant_groups):
        gold, tier = key
        original = original_by_key.get(key)
        group = variant_groups[key]
        hit1 = [
            value
            for value in (_metric(row, "hit@1") for row in group)
            if value is not None
        ]
        mrr = [
            value
            for value in (_metric(row, "mrr") for row in group)
            if value is not None
        ]
        ndcg = [
            value
            for value in (_metric(row, "ndcg@5") for row in group)
            if value is not None
        ]
        recall = [
            value
            for value in (_metric(row, "recall@5") for row in group)
            if value is not None
        ]
        hit1_desc = _describe(hit1)
        mrr_desc = _describe(mrr)
        blocks.append(
            {
                "gold": gold,
                "tier": tier,
                "original_hit1": _metric(original, "hit@1")
                if original
                else None,
                "original_mrr": _metric(original, "mrr")
                if original
                else None,
                "variant_count": len(group),
                "hit1": hit1_desc,
                "mrr": mrr_desc,
                "ndcg5": _describe(ndcg),
                "recall5": _describe(recall),
                "stable": all(value == 1.0 for value in hit1),
            }
        )

    def _overall(blocks_subset: list[dict], key: str) -> dict:
        values = [
            block[key]["mean"]
            for block in blocks_subset
            if block[key]["mean"] is not None
        ]
        return _describe(values)

    tiers = {
        tier: [b for b in blocks if b["tier"] == tier]
        for tier in ("L2", "L3")
    }
    totals: dict[str, dict] = {}
    for tier_name, subset in tiers.items():
        totals[tier_name] = {
            "original_hit1": _describe(
                [
                    float(block["original_hit1"])
                    for block in subset
                    if block["original_hit1"] is not None
                ]
            ),
            "original_mrr": _describe(
                [
                    float(block["original_mrr"])
                    for block in subset
                    if block["original_mrr"] is not None
                ]
            ),
            "hit1": _overall(subset, "hit1"),
            "mrr": _overall(subset, "mrr"),
            "stable_blocks": sum(1 for block in subset if block["stable"]),
            "blocks": len(subset),
        }
    totals["overall"] = {
        "original_hit1": _describe(
            [
                float(block["original_hit1"])
                for block in blocks
                if block["original_hit1"] is not None
            ]
        ),
        "original_mrr": _describe(
            [
                float(block["original_mrr"])
                for block in blocks
                if block["original_mrr"] is not None
            ]
        ),
        "hit1": _overall(blocks, "hit1"),
        "mrr": _overall(blocks, "mrr"),
        "stable_blocks": sum(1 for block in blocks if block["stable"]),
        "blocks": len(blocks),
    }
    return {"blocks": blocks, "totals": totals}


def _fmt(value: float | None) -> str:
    return "—" if value is None else f"{value:.3f}"


def _fmt_range(desc: dict) -> str:
    if desc["mean"] is None:
        return "—"
    return f"{desc['mean']:.3f}（{desc['min']:.3f}-{desc['max']:.3f}）"


def render(summary: dict) -> str:
    lines = [
        "# 问法稳健性（原问法 vs LLM 变体）",
        "",
        (
            "口径：每个 gold/tier 为一行；变体列统计该档 3 条变体的跨 runs 均值"
            "（mean/min-max）；稳定 = 3 条变体 hit@1 均值全部为 1.0。"
        ),
        "",
        "| gold | 档 | 原 hit@1 | 原 MRR | 变体数 | 变体 hit@1 | 变体 MRR | 稳定 |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for block in summary["blocks"]:
        lines.append(
            "| {gold} | {tier} | {o_hit} | {o_mrr} | {n} | {hit} | {mrr} | {stable} |".format(
                gold=block["gold"],
                tier=block["tier"],
                o_hit=_fmt(block["original_hit1"]),
                o_mrr=_fmt(block["original_mrr"]),
                n=block["variant_count"],
                hit=_fmt_range(block["hit1"]),
                mrr=_fmt_range(block["mrr"]),
                stable="是" if block["stable"] else "否",
            )
        )
    lines.extend(["", "分档汇总（按 gold/tier 块等权）：", ""])
    for tier in ("L2", "L3", "overall"):
        data = summary["totals"][tier]
        lines.append(
            f"- {tier}: 原 hit@1 {_fmt(data['original_hit1']['mean'])} / "
            f"原 MRR {_fmt(data['original_mrr']['mean'])}；变体 hit@1 "
            f"{_fmt(data['hit1']['mean'])}（{_fmt(data['hit1']['min'])}-"
            f"{_fmt(data['hit1']['max'])}）、MRR {_fmt(data['mrr']['mean'])}；"
            f"稳定 {data['stable_blocks']}/{data['blocks']}"
        )
    return "\n".join(lines)


def main() -> int:
    summary = summarize_robustness()
    RUN_DIR.mkdir(exist_ok=True)
    OUTPUT_JSON.write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    OUTPUT_MD.write_text(render(summary) + "\n", encoding="utf-8")
    print(f"问法稳健性汇总已写入 {OUTPUT_MD}（{OUTPUT_JSON}）")
    print(render(summary))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = ["summarize_robustness"]
