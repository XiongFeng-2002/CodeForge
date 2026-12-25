"""人工抽检工作单生成器：query + gold + 真实源码对照。

用法：python -m backend.evaluation.synthetic.review_worklist
输出：.eval_runs/synthetic_review_worklist.md

评审时逐条确认三件事：
1. 问题可答（正常人读得懂）；
2. 无歧义（不会答到仓库里其它文件）；
3. gold 正确（源码内容确实对应问题描述）。
"""

from __future__ import annotations

import tempfile
from pathlib import Path

from backend.evaluation.synthetic.corpus import (
    _DOMAIN_SPECS,
    _FileSpec,
    _render_file,
    build_synthetic_corpus,
)
from backend.evaluation.synthetic.queries import (
    SyntheticQuery,
    generate_queries,
    sample_for_review,
)

_SPECS = ("shop", "resilience", "observability")


def _file_spec(spec_name: str, rel_path: str) -> _FileSpec:
    for spec in _DOMAIN_SPECS[spec_name]:
        if spec.rel_path == rel_path:
            return spec
    raise KeyError(f"{spec_name} 中找不到文件 {rel_path}")


def build_review_worklist(
    output: Path = Path(".eval_runs/synthetic_review_worklist.md"),
    *,
    sample_size: int = 6,
    seed: int = 0,
) -> Path:
    queries: list[SyntheticQuery] = []
    with tempfile.TemporaryDirectory(prefix="codeforge-review-") as raw:
        for spec_name in _SPECS:
            _, targets = build_synthetic_corpus(
                spec_name, Path(raw) / spec_name, seed=seed
            )
            queries.extend(
                query
                for query in generate_queries(spec_name, targets)
                if not query.unanswerable
            )
    sample = sample_for_review(queries, sample_size, seed=seed)

    lines = [
        "# 合成评测人工抽检工作单",
        "",
        f"> 样本 {len(sample)}/{len(queries)}（约 20%），seed={seed} 可复现。",
        "> 评审三件事：可答性 / 无歧义（不会答到其它文件）/ gold 正确（源码确实对应问题）。",
        "> 每个 gold 附该文件完整源码（含同文件干扰函数，便于检查歧义）。",
        "",
    ]
    for index, query in enumerate(sample, start=1):
        spec_name = query.id.split("_", 2)[1]
        lines.extend(
            [
                f"## {index}. {query.id}（{query.tier}）",
                "",
                f"**问题**：{query.message}",
                "",
                f"**gold**：{', '.join(query.gold_ids)}",
                "",
            ]
        )
        for gold_id in query.gold_ids:
            # gold_id 形如 syn_<spec>_<function>
            function_name = gold_id.split("_", 2)[2]
            target_rel = next(
                file_spec.rel_path
                for file_spec in _DOMAIN_SPECS[spec_name]
                for fn in file_spec.functions
                if fn.target and fn.name == function_name
            )
            file_spec = _file_spec(spec_name, target_rel)
            lines.extend(
                [
                    f"**gold 文件源码**：`{target_rel}`",
                    "",
                    "```python",
                    _render_file(file_spec).rstrip(),
                    "```",
                    "",
                ]
            )
        lines.append("**评审结论**：（可答 / 有歧义？gold 是否正确？）")
        lines.append("")
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text("\n".join(lines), encoding="utf-8")
    return output


def main() -> int:
    path = build_review_worklist()
    print(f"抽检工作单已生成：{path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
