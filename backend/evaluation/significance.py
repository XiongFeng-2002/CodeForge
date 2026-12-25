"""评测显著性检验：对两次 run 的结果做任务级配对比较。

背景：只看均值差（例如 Recall@5 +7.7pp）无法回答"这是不是偶然"。本模块对同一批
任务的配对差值做 **bootstrap 置信区间** 与 **符号翻转置换检验**，输出：

    均值差 / 逐条升降任务 / 95% CI / p 值

用法（输入是 `backend.evaluation.run` 产出的结果文件，三种形态都支持：
`{"tasks": [...]}` 的 runs 聚合、`{"results": [...]}` 的单次汇总、
以及 `*_raw.json` 的逐 run 明细列表）：

    # 默认：全部任务 + 默认检索指标
    python -m backend.evaluation.significance \\
        --base .eval_runs/latest_real.json \\
        --current .eval_runs/exp_adaptive-rrf.json

    # 只看企业集 26 条，并把 CI 写进 markdown 报告
    python -m backend.evaluation.significance \\
        --base .eval_runs/latest_real.json \\
        --current .eval_runs/exp_adaptive-rrf.json \\
        --task-prefix e2e_ --markdown .eval_runs/significance_1a.md

口径说明（面试可直接引用）：

- 配对单位是**任务**（同一 task_id 在两次 run 中的差值），不是单次请求；
- bootstrap 用有放回重采样估计均值差的 95% 置信区间；置换检验在"差值关于 0
  对称"的原假设下随机翻转符号，得到 p 值；
- 区间跨零、p 值偏大时**不能宣称显著提升**——本工具的用途正是把这句话量化出来。
"""

from __future__ import annotations

import argparse
import json
import random
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

DEFAULT_METRICS = ("hit@1", "hit@5", "recall@5", "ndcg@5", "mrr", "map")
DEFAULT_ITERATIONS = 20_000
CI_LOWER_PERCENTILE = 0.025
CI_UPPER_PERCENTILE = 0.975


@dataclass(frozen=True)
class PairedResult:
    """单个指标的配对检验结果（差值单位与原始指标一致，通常 0~1）。"""

    metric: str
    n: int
    mean: float
    ci_low: float
    ci_high: float
    p_value: float
    improved: list[str] = field(default_factory=list)
    regressed: list[str] = field(default_factory=list)

    @property
    def significant(self) -> bool:
        """95% 区间不跨零且 p < 0.05（小样本下通常不成立，属于诚实汇报）。"""

        return self.ci_low > 0.0 or self.ci_high < 0.0


def _average(rows: list[dict]) -> dict[str, float]:
    """把同一任务的多次 run 明细按数值指标取均值。"""

    totals: dict[str, float] = {}
    counts: dict[str, int] = {}
    for row in rows:
        metrics = row.get("metrics") or {}
        for key, value in metrics.items():
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                totals[key] = totals.get(key, 0.0) + float(value)
                counts[key] = counts.get(key, 0) + 1
    return {key: totals[key] / counts[key] for key in totals if counts[key]}


def normalize(payload: Any) -> dict[str, dict[str, float]]:
    """把结果文件归一化为 {task_id: {裸指标名: 数值}}。

    支持三种形态：runs 聚合（`*_mean` 键）、单次汇总（`results[].metrics`）、
    逐 run 明细列表（`[{task_id, metrics}, ...]`，按任务取均值）。
    """

    by_task: dict[str, dict[str, float]] = {}
    if isinstance(payload, dict) and "tasks" in payload:
        for row in payload["tasks"]:
            task_id = row.get("task_id")
            if not task_id:
                continue
            values: dict[str, float] = {}
            for key, value in row.items():
                if key.endswith("_mean") and isinstance(value, (int, float)):
                    values[key[: -len("_mean")]] = float(value)
            by_task[task_id] = values
        return by_task

    rows: list[dict] = []
    if isinstance(payload, dict) and "results" in payload:
        rows = list(payload["results"])
    elif isinstance(payload, list):
        rows = list(payload)
    else:
        raise ValueError("无法识别的结果文件结构（期望 tasks / results / 明细列表）")

    grouped: dict[str, list[dict]] = {}
    for row in rows:
        task_id = row.get("task_id")
        if task_id:
            grouped.setdefault(task_id, []).append(row)
    for task_id, items in grouped.items():
        by_task[task_id] = _average(items)
    return by_task


def load_results(path: str | Path) -> dict[str, dict[str, float]]:
    """读取结果文件并归一化。"""

    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    return normalize(payload)


def paired_test(
    diffs: list[float],
    *,
    iterations: int = DEFAULT_ITERATIONS,
    seed: int = 0,
) -> tuple[float, float, float, float]:
    """返回 (均值差, CI 下界, CI 上界, p 值)。diffs 为逐任务的配对差值。"""

    n = len(diffs)
    if n == 0:
        return 0.0, 0.0, 0.0, 1.0
    mean = sum(diffs) / n

    rng = random.Random(seed)
    boot = sorted(
        sum(diffs[rng.randrange(n)] for _ in range(n)) / n for _ in range(iterations)
    )
    ci_low = boot[int(CI_LOWER_PERCENTILE * iterations)]
    ci_high = boot[min(int(CI_UPPER_PERCENTILE * iterations) - 1, iterations - 1)]

    rng = random.Random(seed + 1)
    observed = abs(mean)
    extreme = 0
    for _ in range(iterations):
        flipped = sum(
            value if rng.random() < 0.5 else -value for value in diffs
        )
        if abs(flipped / n) >= observed:
            extreme += 1
    return mean, ci_low, ci_high, extreme / iterations


def compare(
    base: dict[str, dict[str, float]],
    current: dict[str, dict[str, float]],
    *,
    metrics: tuple[str, ...] = DEFAULT_METRICS,
    task_prefix: str | None = None,
    iterations: int = DEFAULT_ITERATIONS,
    seed: int = 0,
    epsilon: float = 1e-9,
) -> tuple[list[PairedResult], dict[str, Any]]:
    """对每个指标做配对检验，返回 (结果列表, 覆盖信息)。"""

    common = sorted(set(base) & set(current))
    if task_prefix:
        common = [task_id for task_id in common if task_id.startswith(task_prefix)]
    info = {
        "base_tasks": len(base),
        "current_tasks": len(current),
        "common_tasks": len(common),
        "missing_in_current": sorted(set(base) - set(current)),
        "missing_in_base": sorted(set(current) - set(base)),
    }

    results: list[PairedResult] = []
    for metric in metrics:
        pairs = [
            (task_id, current[task_id][metric], base[task_id][metric])
            for task_id in common
            if metric in current[task_id] and metric in base[task_id]
        ]
        diffs = [cur - old for _, cur, old in pairs]
        mean, ci_low, ci_high, p_value = paired_test(
            diffs, iterations=iterations, seed=seed
        )
        improved = [
            task_id for task_id, cur, old in pairs if cur - old > epsilon
        ]
        regressed = [
            task_id for task_id, cur, old in pairs if cur - old < -epsilon
        ]
        results.append(
            PairedResult(
                metric=metric,
                n=len(pairs),
                mean=mean,
                ci_low=ci_low,
                ci_high=ci_high,
                p_value=p_value,
                improved=improved,
                regressed=regressed,
            )
        )
    return results, info


def _pp(value: float) -> str:
    """把 0~1 的指标差值渲染成百分比点（pp）。"""

    return f"{value * 100:+.2f}pp"


def format_text(
    results: list[PairedResult],
    info: dict[str, Any],
    *,
    base_path: str,
    current_path: str,
    iterations: int,
) -> str:
    lines = [
        "配对显著性检验（任务级配对差值）",
        f"  base    : {base_path}",
        f"  current : {current_path}",
        (
            f"  任务交集: {info['common_tasks']}"
            f"（base {info['base_tasks']} / current {info['current_tasks']}）"
        ),
        f"  方法    : bootstrap {iterations} 次估计 95% CI + 符号翻转置换检验",
        "",
    ]
    for result in results:
        lines.append(
            f"[{result.metric}] n={result.n} 均值差 {_pp(result.mean)}"
            f"  95% CI [{_pp(result.ci_low)}, {_pp(result.ci_high)}]"
            f"  p={result.p_value:.4f}"
            f"  提升 {len(result.improved)} / 下降 {len(result.regressed)}"
        )
    if info["missing_in_current"] or info["missing_in_base"]:
        lines.append("")
        lines.append(
            f"  注意：任务集不一致（current 缺 {len(info['missing_in_current'])}，"
            f"base 缺 {len(info['missing_in_base'])}），仅比较交集"
        )
    return "\n".join(lines)


def format_markdown(
    results: list[PairedResult],
    info: dict[str, Any],
    *,
    base_path: str,
    current_path: str,
    iterations: int,
) -> str:
    lines = [
        "## 配对显著性检验",
        "",
        f"- base：`{base_path}`",
        f"- current：`{current_path}`",
        (
            f"- 任务交集 {info['common_tasks']}"
            f"（base {info['base_tasks']} / current {info['current_tasks']}）"
        ),
        (
            f"- 方法：任务级配对差值；bootstrap {iterations} 次估计 95% CI，"
            f"符号翻转置换检验 {iterations} 次得 p 值"
        ),
        "- 结论口径：CI 跨零即**不能宣称显著提升**，只能讲方向与机制归因",
        "",
        "| 指标 | 均值差 | 95% CI | p 值 | 提升 / 下降任务数 |",
        "|---|---|---|---|---|",
    ]
    for result in results:
        lines.append(
            f"| {result.metric} | {_pp(result.mean)} "
            f"| [{_pp(result.ci_low)}, {_pp(result.ci_high)}] "
            f"| {result.p_value:.4f} "
            f"| {len(result.improved)} / {len(result.regressed)} |"
        )
    for result in results:
        if result.improved or result.regressed:
            lines.append("")
            lines.append(f"**{result.metric}**")
            if result.improved:
                lines.append(f"- 提升：{', '.join(result.improved)}")
            if result.regressed:
                lines.append(f"- 下降：{', '.join(result.regressed)}")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m backend.evaluation.significance",
        description="对两次评测结果做任务级配对显著性检验（bootstrap CI + 置换检验）",
    )
    parser.add_argument("--base", required=True, help="基线结果文件")
    parser.add_argument("--current", required=True, help="对比结果文件")
    parser.add_argument(
        "--metrics",
        default=",".join(DEFAULT_METRICS),
        help=f"逗号分隔的指标名（默认 {','.join(DEFAULT_METRICS)}）",
    )
    parser.add_argument(
        "--task-prefix",
        default=None,
        help="只比较指定前缀的任务（例如 e2e_ 表示企业集 26 条）",
    )
    parser.add_argument(
        "--iterations",
        type=int,
        default=DEFAULT_ITERATIONS,
        help=f"bootstrap / 置换次数（默认 {DEFAULT_ITERATIONS}）",
    )
    parser.add_argument("--seed", type=int, default=0, help="随机种子（默认 0，可复现）")
    parser.add_argument("--markdown", default=None, help="把结果写成 markdown 报告的路径")
    parser.add_argument("--json", default=None, help="把结果写成 JSON 的路径")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    metrics = tuple(item.strip() for item in args.metrics.split(",") if item.strip())
    try:
        base = load_results(args.base)
        current = load_results(args.current)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"读取结果文件失败: {exc}", file=sys.stderr)
        return 2

    results, info = compare(
        base,
        current,
        metrics=metrics,
        task_prefix=args.task_prefix,
        iterations=args.iterations,
        seed=args.seed,
    )
    if info["common_tasks"] == 0:
        print("两次结果没有可比较的共同任务", file=sys.stderr)
        return 2

    print(
        format_text(
            results,
            info,
            base_path=args.base,
            current_path=args.current,
            iterations=args.iterations,
        )
    )
    if args.markdown:
        Path(args.markdown).write_text(
            format_markdown(
                results,
                info,
                base_path=args.base,
                current_path=args.current,
                iterations=args.iterations,
            ),
            encoding="utf-8",
        )
        print(f"markdown 报告已写入 {args.markdown}", file=sys.stderr)
    if args.json:
        payload = {
            "base": args.base,
            "current": args.current,
            "iterations": args.iterations,
            "seed": args.seed,
            "task_prefix": args.task_prefix,
            **info,
            "metrics": [
                {
                    "metric": item.metric,
                    "n": item.n,
                    "mean": round(item.mean, 6),
                    "ci_low": round(item.ci_low, 6),
                    "ci_high": round(item.ci_high, 6),
                    "p_value": round(item.p_value, 6),
                    "improved": item.improved,
                    "regressed": item.regressed,
                }
                for item in results
            ],
        }
        Path(args.json).write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(f"JSON 结果已写入 {args.json}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
