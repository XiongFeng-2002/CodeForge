"""Eval CLI：python -m backend.evaluation.run [--real|--agent] [--runs N]
[--baseline path] [--workers N] [--query-mode ...]

默认 mock：确定性、离线、可进 CI（回归）；--real：embedding/rerank 走
.env 配置的真实模型，只跑检索任务；--runs N 跨多次运行聚合 mean/std，
结果写 .eval_runs/latest_real.json。--query-mode 用于检索策略对照
（baseline/rewrite-full/rewrite-recall/adaptive/adaptive-rrf），
rewrite-* / adaptive / adaptive-rrf 启用真实 LLM，结果写
.eval_runs/exp_{mode}.json。
--agent：真实 LLM 跑 Agent
端到端 BUILD 任务（Docker 沙箱执行 pytest，--workers 控制并发），结果写
.eval_runs/latest_agent.json。--suite synthetic：合成语料评测（需 --real），
--seed 控制语料种子，--specs 限定域（逗号分隔），结果写 .eval_runs/。
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path


def main(argv: list[str] | None = None) -> int:
    args = argv if argv is not None else sys.argv[1:]
    real = "--real" in args
    agent = "--agent" in args
    only: str | None = None
    if "--only" in args:
        index = args.index("--only")
        if index + 1 >= len(args):
            print("--only 需要任务 ID", file=sys.stderr)
            return 2
        only = args[index + 1]
    max_workers = 1
    if "--workers" in args:
        index = args.index("--workers")
        if index + 1 >= len(args):
            print("--workers 需要正整数", file=sys.stderr)
            return 2
        try:
            max_workers = max(1, int(args[index + 1]))
        except ValueError:
            print("--workers 需要正整数", file=sys.stderr)
            return 2
    query_mode = "baseline"
    if "--query-mode" in args:
        index = args.index("--query-mode")
        if index + 1 >= len(args):
            print("--query-mode 需要参数", file=sys.stderr)
            return 2
        query_mode = args[index + 1]
        if query_mode not in {
            "baseline",
            "rewrite-full",
            "rewrite-recall",
            "adaptive",
            "adaptive-rrf",
        }:
            print(
                "--query-mode 仅支持 baseline|rewrite-full|rewrite-recall|"
                "adaptive|adaptive-rrf",
                file=sys.stderr,
            )
            return 2
    runs = 1
    if "--runs" in args:
        runs_index = args.index("--runs")
        if runs_index + 1 >= len(args):
            print("--runs 需要正整数", file=sys.stderr)
            return 2
        try:
            runs = int(args[runs_index + 1])
        except ValueError:
            print("--runs 需要正整数", file=sys.stderr)
            return 2
        if runs < 1:
            print("--runs 需要正整数", file=sys.stderr)
            return 2
    suite = "default"
    if "--suite" in args:
        index = args.index("--suite")
        if index + 1 >= len(args):
            print("--suite 需要参数", file=sys.stderr)
            return 2
        suite = args[index + 1]
        if suite not in {"default", "synthetic", "paraphrase"}:
            print("--suite 仅支持 default|synthetic|paraphrase", file=sys.stderr)
            return 2
    synthetic_seed = 0
    if "--seed" in args:
        index = args.index("--seed")
        if index + 1 >= len(args):
            print("--seed 需要整数", file=sys.stderr)
            return 2
        try:
            synthetic_seed = int(args[index + 1])
        except ValueError:
            print("--seed 需要整数", file=sys.stderr)
            return 2
    synthetic_specs: tuple[str, ...] | None = None
    if "--specs" in args:
        index = args.index("--specs")
        if index + 1 >= len(args):
            print("--specs 需要逗号分隔的语料名", file=sys.stderr)
            return 2
        synthetic_specs = tuple(
            item.strip()
            for item in args[index + 1].split(",")
            if item.strip()
        )
    # LLM 默认保持 mock：--real 只标定检索链，不碰真实大模型；
    # query-mode=rewrite-* 与 --agent（端到端 Build）需要真实 LLM，放开约束
    if query_mode == "baseline" and not agent:
        os.environ.setdefault("LLM_PROVIDER", "mock")
    else:
        os.environ.pop("LLM_PROVIDER", None)
    if real:
        # 真实标定：RAG 走 .env（siliconflow），不强制 mock
        os.environ.pop("RAG_PROVIDER", None)
        mode = "real"
    elif agent:
        # Agent 端到端：RAG 不参与；LLM 已放开走 .env 真实模型
        os.environ.pop("RAG_PROVIDER", None)
        mode = "agent"
    else:
        # 回归主链强制 mock：确定性、离线、可进 CI
        os.environ.setdefault("RAG_PROVIDER", "mock")
        mode = "mock"
    os.environ.setdefault("KNOWLEDGE_AUTO_INDEX", "false")
    from backend.evaluation.runner import run_suite, summarize, summarize_runs

    if suite in {"synthetic", "paraphrase"} and not real:
        print(
            f"--suite {suite} 需要 --real（真实 embedding/rerank）",
            file=sys.stderr,
        )
        return 2

    baseline_path: Path | None = None
    if "--baseline" in args:
        index = args.index("--baseline")
        if index + 1 >= len(args):
            print("--baseline 需要文件路径", file=sys.stderr)
            return 2
        baseline_path = Path(args[index + 1])

    raw_results = run_suite(
        mode=mode,
        runs=runs,
        query_mode=query_mode,
        max_workers=max_workers,
        only=only,
        suite=suite,
        synthetic_specs=synthetic_specs,
        synthetic_seed=synthetic_seed,
    )
    if real or agent or runs > 1:
        summary = summarize_runs(raw_results, runs)
    else:
        summary = summarize(raw_results)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    latest_dir = Path(".eval_runs")
    latest_dir.mkdir(exist_ok=True)
    if agent:
        output_name = "latest_agent.json"
    elif suite == "synthetic":
        output_name = f"synthetic_{query_mode}.json"
    elif suite == "paraphrase":
        output_name = "synthetic_paraphrase.json"
    elif query_mode != "baseline":
        output_name = f"exp_{query_mode}.json"
    else:
        output_name = "latest_real.json" if real else "latest.json"
    (latest_dir / output_name).write_text(
        json.dumps(summary, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    if real or agent:
        # 聚合之外保留每次运行的原始明细（含排序），便于复现与诊断
        raw_rows = [
            {
                "task_id": result.task_id,
                "run_index": result.run_index,
                "success": result.success,
                "metrics": result.metrics,
                "details": result.details,
                "duration_ms": result.duration_ms,
            }
            for result in raw_results
        ]
        if agent:
            raw_name = "latest_agent_raw.json"
        elif suite == "synthetic":
            raw_name = f"synthetic_{query_mode}_raw.json"
        elif suite == "paraphrase":
            raw_name = "synthetic_paraphrase_raw.json"
        elif query_mode != "baseline":
            raw_name = f"exp_{query_mode}_raw.json"
        else:
            raw_name = "latest_real_raw.json"
        (latest_dir / raw_name).write_text(
            json.dumps(raw_rows, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        print(
            f"真实标定结果已写入 .eval_runs/{output_name}（{raw_name}）",
            file=sys.stderr,
        )

    if baseline_path is None or not baseline_path.exists():
        return 0
    baseline = json.loads(baseline_path.read_text(encoding="utf-8"))
    baseline_rate = baseline.get("success_rate", 1.0)
    if summary["success_rate"] < baseline_rate:
        print(
            f"成功率下降：{summary['success_rate']} < 基线 {baseline_rate}",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
