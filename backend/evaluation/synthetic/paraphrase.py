"""评测问法扩写：同一 gold 用 LLM 生成更多自然问法。

范围：v0 = 3 个代表 gold（每域一个，人工抽检用）；
      full = 全部 9 个 gold（每域 3 个）× L2/L3 各扩 3 个变体。
gold 不变，只增加问法多样性；用于"问法稳健性"评测，而不是替代 30 条基线。

过滤规则（防止 LLM 越界）：
- 不含目标函数名 / 相关文件名（防变体退化成 L1 精确问法）；
- 与原句或其它变体相似度 > 0.85 丢弃（防轻微改写刷量）；
- 长度在 4..120 字符之间。

输出：v0 写 .eval_runs/paraphrase_variants.{json,md}；
      full 写 backend/evaluation/synthetic/data/paraphrase_variants.json
      （固定数据集，供 --suite paraphrase 消费）+ .eval_runs/
      paraphrase_variants_full.md（供人工抽检）。
"""

from __future__ import annotations

import difflib
import json
import sys
import tempfile
from pathlib import Path

from backend.config import LLMSettings, QuerySettings, get_settings
from backend.evaluation.synthetic.corpus import build_synthetic_corpus
from backend.evaluation.synthetic.queries import generate_queries
from backend.evaluation.tasks import EvalTask, TaskCategory
from backend.llm import create_llm_provider
from backend.llm.base import ChatMessage

RUN_DIR = Path(".eval_runs")
ALL_SPECS = ("shop", "resilience", "observability")
_DATA_DIR = Path(__file__).resolve().parent / "data"
VARIANT_DATA_FILE = _DATA_DIR / "paraphrase_variants.json"
VARIANT_COUNT = 3
SELECTED = {
    "shop": "apply_discount",
    "resilience": "run_with_retry",
    "observability": "evaluate_alert",
}
_PILOT = "v0"
_FULL = "full"

PROMPT_TEMPLATE = (
    "你是代码仓库问答评测助手。下面是一条针对仓库功能的【原问法】。"
    "请生成 {count} 条语义相同但表达不同的自然中文问法，仍用于定位"
    "“实现逻辑在哪个文件”。\n"
    "要求：\n"
    "1. 不得出现任何函数名、文件名或代码标识符；\n"
    "2. 保持原问法的语体（L2=规范书面语义描述，L3=口语化大白话）与难度；\n"
    "3. 每条都要换表达方式（换句式/换视角/换说法），不要只替换个别词；\n"
    "4. 只输出 JSON：{{\"variants\": [\"...\", ...]}}。\n\n"
    "原问法：{question}"
)


def _query_llm():
    settings = get_settings()
    query: QuerySettings = settings.query
    if not (query.api_key or query.base_url or query.model_id or query.provider):
        raise RuntimeError("paraphrase 需要 QUERY_*（真实小模型）配置")
    llm_settings = LLMSettings(
        provider=query.provider or "openai-compatible",
        api_key=query.api_key,
        base_url=query.base_url,
        model_id=query.model_id,
        timeout=query.timeout,
        temperature=query.temperature,
        max_tokens=query.max_tokens,
        disable_thinking=query.disable_thinking,
    )
    return create_llm_provider(llm_settings)


def _generate_variants(llm, question: str) -> list[str]:
    messages: list[ChatMessage] = [
        {
            "role": "system",
            "content": "你输出严格 JSON，不要输出其它内容。",
        },
        {
            "role": "user",
            "content": PROMPT_TEMPLATE.format(
                count=VARIANT_COUNT, question=question
            ),
        },
    ]
    text = llm.generate(messages).strip()
    try:
        payload = json.loads(text[text.find("{") : text.rfind("}") + 1])
    except (ValueError, TypeError):
        return []
    values = payload.get("variants")
    if not isinstance(values, list):
        return []
    return [str(item).strip() for item in values if str(item).strip()]


def _keep(
    variant: str,
    *,
    function_name: str,
    file_tokens: list[str],
    existing: list[str],
) -> bool:
    lowered = variant.casefold()
    if function_name.casefold() in lowered:
        return False
    if any(token in lowered for token in file_tokens):
        return False
    if not (4 <= len(variant) <= 120):
        return False
    for other in existing:
        ratio = difflib.SequenceMatcher(None, variant, other).ratio()
        if ratio > 0.85:
            return False
    return True


def _select_targets(spec: str, targets: list, scope: str) -> list:
    """按 scope 选 gold：v0 只取每个域的代表函数，full 取全部。"""
    if scope == _FULL:
        return list(targets)
    wanted = SELECTED[spec]
    return [target for target in targets if target.function == wanted]


def run_paraphrase(scope: str = _PILOT) -> dict:
    """生成并过滤 LLM 问法变体，写数据集与人工抽检清单。"""
    llm = _query_llm()
    llm_ok = True
    records: list[dict] = []
    with tempfile.TemporaryDirectory(prefix="codeforge-para-") as raw:
        for spec in ALL_SPECS:
            _, targets = build_synthetic_corpus(
                spec, Path(raw) / spec, seed=0
            )
            for target in _select_targets(spec, targets, scope):
                file_tokens = [
                    target.rel_path.casefold(),
                    target.rel_path.rsplit("/", 1)[-1].casefold(),
                ]
                queries = {
                    q.tier: q
                    for q in generate_queries(spec, targets)
                    if q.gold_ids == (target.id,)
                }
                for tier in ("L2", "L3"):
                    question = queries[tier].message
                    raw_variants = _generate_variants(llm, question)
                    kept: list[str] = []
                    for variant in raw_variants:
                        if _keep(
                            variant,
                            function_name=target.function,
                            file_tokens=file_tokens,
                            existing=[question, *kept],
                        ):
                            kept.append(variant)
                        if len(kept) >= VARIANT_COUNT:
                            break
                    if not kept:
                        llm_ok = False
                        kept = [question]  # 兜底：保留原句，避免产出空集
                    records.append(
                        {
                            "spec": spec,
                            "gold": target.id,
                            "function": target.function,
                            "rel_path": target.rel_path,
                            "tier": tier,
                            "original": question,
                            "variants": kept,
                            "generated": len(raw_variants),
                            "dropped": len(raw_variants) - len(kept),
                        }
                    )

    payload = {
        "mode": scope,
        "generated_by_llm": llm_ok,
        "variant_count": VARIANT_COUNT,
        "records": records,
    }
    RUN_DIR.mkdir(exist_ok=True)
    if scope == _FULL:
        _DATA_DIR.mkdir(exist_ok=True)
        VARIANT_DATA_FILE.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        md_path = RUN_DIR / "paraphrase_variants_full.md"
    else:
        (RUN_DIR / "paraphrase_variants.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        md_path = RUN_DIR / "paraphrase_variants.md"
    _write_review_markdown(md_path, records, llm_ok, scope)
    return {
        "records": len(records),
        "llm_ok": llm_ok,
        "md": str(md_path),
    }


def _write_review_markdown(
    md_path: Path, records: list[dict], llm_ok: bool, scope: str
) -> None:
    title = "全部 9 个 gold" if scope == _FULL else "3 个代表 gold（阶段 A）"
    lines = [
        f"# 评测问法扩写抽检清单（{title}）",
        "",
        f"> LLM 生成状态：{'正常' if llm_ok else '部分失败（已用原问法兜底）'}",
        "> 请抽检：可答性 / 是否含代码标识符 / 语体是否保持 L2 或 L3 / 是否真换了说法。",
        "",
    ]
    for index, record in enumerate(records, start=1):
        lines.extend(
            [
                f"## {index}. {record['gold']}（{record['tier']}）",
                "",
                f"原问法：{record['original']}",
                "",
                "变体：",
            ]
        )
        lines.extend(
            f"{n}. {variant}" for n, variant in enumerate(record["variants"], 1)
        )
        lines.append("")
        lines.append(
            f"生成 {record['generated']} 条，过滤掉 {record['dropped']} 条。"
        )
        lines.append("")
    md_path.write_text("\n".join(lines), encoding="utf-8")


def load_paraphrase_records(
    path: Path | str | None = None,
) -> list[dict]:
    """读取固定数据集（full 模式产出），返回 records。"""
    target = Path(path) if path is not None else VARIANT_DATA_FILE
    payload = json.loads(target.read_text(encoding="utf-8"))
    if not isinstance(payload, dict) or payload.get("mode") != _FULL:
        raise RuntimeError(
            f"{target} 不是 full 数据集（mode != {_FULL!r}），"
            "请先运行 python -m backend.evaluation.synthetic.paraphrase --full"
        )
    records = payload.get("records")
    if not isinstance(records, list):
        raise TypeError(f"{target} 缺少 records")
    return records


def build_paraphrase_eval_tasks(
    records: list[dict],
    *,
    seed: int = 0,
) -> list[EvalTask]:
    """把问法变体转成 runner 可执行的 EvalTask（只测变体，不重复原问法）。

    id 格式 para_<gold>_<tier>_v<n>，便于按 gold/tier 聚合；语料复用
    synthetic:<spec>:<seed> 共享索引；L2/L3 与基线一致把 README 当弱相关。
    """
    tasks: list[EvalTask] = []
    for record in records:
        spec = record["spec"]
        tier = record["tier"]
        rel_path = record["rel_path"]
        gold_id = record["gold"]
        for index, variant in enumerate(record["variants"], start=1):
            expected: dict = {"rel_paths": [rel_path]}
            if tier != "L1":
                expected["weak_rel_paths"] = ["README.md"]
                expected["weak_gain"] = 0.25
            tasks.append(
                EvalTask(
                    id=f"para_{gold_id}_{tier}_v{index}",
                    category=TaskCategory.ASSISTANT_RETRIEVAL,
                    description=(
                        f"问法稳健性 {tier} 变体：{variant[:40]}"
                    ),
                    message=variant,
                    expected=expected,
                    corpus=f"synthetic:{spec}:{seed}",
                    real_only=True,
                )
            )
    return tasks


def main() -> int:
    scope = _FULL if "--full" in sys.argv else _PILOT
    result = run_paraphrase(scope)
    print(
        f"paraphrase {scope} 完成：{result['records']} 条素材，"
        f"LLM 正常={result['llm_ok']}；清单：{result['md']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
