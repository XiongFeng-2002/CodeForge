"""合成语料生成器（gold 注入器）。

目标：生成"真实可索引"的合成代码仓库，并在生成时注入 gold——评测答案
（rel_path / function / 行号 / 描述）由本构造器确定，不依赖任何 LLM 标注，
从源头规避"被测模型自证"。

约束：
- 生成的 .py 可解析、可执行（AST 切块 / BM25 / embedding 链路与真实代码同构）；
- 每文件同时生成目标函数与相似干扰函数（干扰不进 gold，用来制造检索难度）；
- 生成确定性：同 spec 同 seed 输出一致；默认只在调用方给定的临时目录写文件。

语料形态：<domain>/<file>.py + 公共 common/ 噪声模块（不进 gold）。
当前域：shop / resilience / observability。
"""

from __future__ import annotations

import ast
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

GOLD_SCHEMA_VERSION = 1


@dataclass(frozen=True)
class GoldTarget:
    """一条 gold：问题答案 = 语料中某文件的某个函数。"""

    id: str
    rel_path: str  # 相对语料根，POSIX 风格，如 shop/pricing.py
    function: str
    line: int
    description: str

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "rel_path": self.rel_path,
            "function": self.function,
            "line": self.line,
            "description": self.description,
        }


@dataclass(frozen=True)
class _Function:
    name: str
    signature: str
    doc: str
    body: str
    target: bool = False
    description: str = ""
    # L2 自然问句素材（语义问法，不含标识符）
    l2: str = ""
    # 口语化问法素材（L3 用）：模拟不熟悉内部命名/术语的用户
    colloquial: str = ""


@dataclass(frozen=True)
class _FileSpec:
    rel_path: str
    header: str
    functions: tuple[_Function, ...] = field(default_factory=tuple)
    imports: tuple[str, ...] = field(default_factory=tuple)
    globals: tuple[str, ...] = field(default_factory=tuple)


def _function(
    name: str,
    signature: str,
    doc: str,
    body: str,
    *,
    target: bool = False,
    description: str = "",
    l2: str = "",
    colloquial: str = "",
) -> _Function:
    return _Function(
        name=name,
        signature=signature,
        doc=doc,
        body=body,
        target=target,
        description=description,
        l2=l2,
        colloquial=colloquial,
    )


def _render_file(file_spec: _FileSpec) -> str:
    """把文件 spec 渲染成 PEP8 风格 UTF-8 Python 源码。"""
    parts = [f'"""{file_spec.header}"""', ""]
    parts.extend(file_spec.imports)
    if file_spec.imports:
        parts.append("")
    parts.extend(file_spec.globals)
    if file_spec.globals:
        parts.append("")
    for index, fn in enumerate(file_spec.functions):
        if index > 0:
            parts.extend(["", ""])
        parts.append(f"def {fn.name}{fn.signature}:")
        parts.append(f'    """{fn.doc}"""')
        parts.extend(f"    {line}" for line in fn.body.splitlines())
    return "\n".join(parts).rstrip() + "\n"


# ---------------- 域 1：shop（价格 / 订单 / 支付） ----------------
_SHOP_FILES: tuple[_FileSpec, ...] = (
    _FileSpec(
        rel_path="shop/pricing.py",
        header="价格与折扣计算模块：会员等级折扣、税费计算。",
        functions=(
            _function(
                "apply_discount",
                "(price: float, level: str) -> float",
                "按会员等级对原价打折：normal 无折扣，member 95 折，vip 9 折。",
                'levels = {"normal": 1.0, "member": 0.95, "vip": 0.9}\n'
                "return round(price * levels.get(level, 1.0), 2)",
                target=True,
                description="会员等级折扣计算：normal/member/vip 对应不同折扣率",
                l2="按会员等级给商品价格打折，折扣率分别怎么定",
                colloquial="老会员买东西想打个折，折扣按等级怎么算？",
            ),
            _function(
                "apply_tax",
                "(price: float, rate: float = 0.13) -> float",
                "按税率计算含税价，rate 默认 13%。",
                "return round(price * (1 + rate), 2)",
            ),
        ),
    ),
    _FileSpec(
        rel_path="shop/orders.py",
        header="订单模块：创建订单、取消订单、汇总金额。",
        functions=(
            _function(
                "create_order",
                "(items: list[dict]) -> dict",
                "根据商品清单创建订单：生成订单号并计算商品总价。",
                'total = sum(item.get("price", 0) for item in items)\n'
                'return {"order_id": f"ORD-{len(items)}", "total": total, '
                '"status": "created"}',
                target=True,
                description="创建订单并计算商品总价，返回订单号与状态",
                l2="根据商品清单生成一笔订单并把总价算出来",
                colloquial="把购物车里的东西变成一单，总价也顺便算出来",
            ),
            _function(
                "cancel_order",
                "(order_id: str) -> dict",
                "取消订单；仅当订单处于 created 状态时才允许。",
                'return {"order_id": order_id, "status": "cancelled"}',
            ),
        ),
    ),
    _FileSpec(
        rel_path="shop/payments.py",
        header="支付模块：发起支付与退款。",
        functions=(
            _function(
                "pay_order",
                "(order_id: str, amount: float) -> dict",
                "对订单发起支付；金额大于 0 才允许并返回 paid 状态。",
                'if amount <= 0:\n    raise ValueError("amount must be positive")\n'
                'return {"order_id": order_id, "amount": amount, "status": "paid"}',
                target=True,
                description="对订单发起支付，金额为正才放行，返回支付状态",
                l2="对订单发起支付，同时要求金额必须大于零",
                colloquial="下单完要去付款，钱得是正的才让付",
            ),
            _function(
                "refund_order",
                "(order_id: str, amount: float) -> dict",
                "对已支付订单退款，返回 refunded 状态。",
                'return {"order_id": order_id, "amount": amount, "status": "refunded"}',
            ),
        ),
    ),
)


# ---------------- 域 2：resilience（重试 / 熔断 / 退避） ----------------
_RESILIENCE_FILES: tuple[_FileSpec, ...] = (
    _FileSpec(
        rel_path="resilience/retry.py",
        header="重试与超时工具：网络请求的退避重试与超时保护。",
        imports=("import time",),
        functions=(
            _function(
                "run_with_retry",
                "(fn, attempts: int = 3, base_delay: float = 0.1)",
                "调用 fn，失败按指数退避重试；attempts 次仍失败抛 RuntimeError。",
                "delay = base_delay\n"
                "for attempt in range(attempts):\n"
                "    try:\n"
                "        return fn()\n"
                "    except Exception:\n"
                "        if attempt == attempts - 1:\n"
                "            raise RuntimeError('retry failed') from None\n"
                "        time.sleep(delay)\n"
                "        delay *= 2\n"
                "return None",
                target=True,
                description="对可失败调用做指数退避重试，用尽尝试后抛错",
                l2="对容易失败的调用自动重试，每次失败后隔一会再试",
                colloquial="网络偶尔抖一下，希望自动重试几次再放弃，别一次失败就报错",
            ),
            _function(
                "run_with_timeout",
                "(fn, seconds: float)",
                "给调用加超时保护：超时抛 TimeoutError。",
                'if seconds <= 0:\n    raise ValueError("seconds must be positive")\n'
                "try:\n"
                "    return fn()\n"
                "except Exception:\n"
                "    raise TimeoutError('call timed out') from None",
            ),
        ),
    ),
    _FileSpec(
        rel_path="resilience/circuit.py",
        header="熔断器状态判定：连续失败计数与开闸放行。",
        functions=(
            _function(
                "circuit_allows",
                "(state: dict) -> bool",
                "熔断器是否放行：连续失败超过 5 次则 open 拒绝请求。",
                'failures = int(state.get("failures", 0))\n'
                "if failures >= 5:\n"
                "    return False\n"
                'return state.get("open", False) is False',
                target=True,
                description="熔断开关：连续失败过多时拒绝放行，防止雪崩",
                l2="连续失败次数多了就拦住请求不再放行",
                colloquial="下游老是失败，先挡一下请求，别把后面全拖垮",
            ),
            _function(
                "record_failure",
                "(state: dict) -> int",
                "记录一次失败并返回累计失败次数。",
                'failures = int(state.get("failures", 0)) + 1\n'
                'state["failures"] = failures\n'
                "return failures",
            ),
        ),
    ),
    _FileSpec(
        rel_path="resilience/backoff.py",
        header="退避间隔计算：指数增长并限制上限。",
        functions=(
            _function(
                "compute_backoff",
                "(attempt: int, base: float = 0.1, cap: float = 2.0) -> float",
                "按尝试次数计算指数退避间隔并限制上限，防止无界等待。",
                "delay = base * (2 ** max(attempt, 0))\n"
                "return min(delay, cap)",
                target=True,
                description="指数退避间隔计算：随尝试次数增长并设上限",
                l2="重试的等待间隔怎样随尝试次数增长且不无限拉长",
                colloquial="重试间隔要越等越久，但又不能无限拉长",
            ),
            _function(
                "is_retryable",
                "(error: Exception) -> bool",
                "判断异常是否值得重试：参数错误类不重试。",
                "return not isinstance(error, ValueError)",
            ),
        ),
    ),
)


# ---------------- 域 3：observability（指标 / 告警 / 日志） ----------------
_OBSERVABILITY_FILES: tuple[_FileSpec, ...] = (
    _FileSpec(
        rel_path="observability/metrics.py",
        header="指标采集：计数器累加与水位值记录。",
        globals=("_counters: dict[str, int] = {}", "_gauges: dict[str, float] = {}"),
        functions=(
            _function(
                "increment_counter",
                "(name: str, delta: int = 1) -> int",
                "计数器累加 delta（默认 1）并返回当前值。",
                "current = _counters.get(name, 0) + delta\n"
                "_counters[name] = current\n"
                "return current",
                target=True,
                description="事件计数器：同名指标每次加一/加 delta，可查累计值",
                l2="给某个事件计数，每发生一次就加一",
                colloquial="想统计某个事件一共发生了多少次，每次来就加一",
            ),
            _function(
                "set_gauge",
                "(name: str, value: float) -> float",
                "记录当前水位值（覆盖式，不累计）。",
                "_gauges[name] = value\n"
                "return value",
            ),
        ),
    ),
    _FileSpec(
        rel_path="observability/alerts.py",
        header="阈值告警：分级判定 warning / critical。",
        functions=(
            _function(
                "evaluate_alert",
                "(value: float, warn: float, critical: float) -> str",
                "按阈值分级：达到 critical 返回 critical，达到 warn 返回 warning。",
                "if value >= critical:\n"
                "    return 'critical'\n"
                "if value >= warn:\n"
                "    return 'warning'\n"
                "return 'ok'",
                target=True,
                description="告警分级判定：不同阈值对应 warning/critical 级别",
                l2="数值超过阈值时输出不同级别的告警",
                colloquial="超过一定数值要提醒，超得更狠就得升级成严重告警",
            ),
            _function(
                "resolve_alert",
                "(alert_id: str, state: dict) -> dict",
                "标记告警已解决。",
                'state[alert_id] = "resolved"\n'
                'return {"alert_id": alert_id, "status": "resolved"}',
            ),
        ),
    ),
    _FileSpec(
        rel_path="observability/logs.py",
        header="结构化日志：JSON 输出与日志轮转。",
        imports=("import json",),
        functions=(
            _function(
                "format_log",
                "(level: str, message: str, **fields) -> str",
                "把日志格式化为带 level/message/扩展字段的 JSON 行。",
                'payload = {"level": level, "message": message, **fields}\n'
                "return json.dumps(payload, ensure_ascii=False)",
                target=True,
                description="结构化日志格式化：输出可检索的 JSON 行",
                l2="把日志整理成带级别和关键字段的 JSON 格式",
                colloquial="日志想带上关键字结构化输出，方便后面统一检索",
            ),
            _function(
                "rotate_logs",
                "(max_bytes: int = 10485760) -> int",
                "按体积上限估算应保留的日志分片数。",
                "return max(1, max_bytes // (1024 * 1024))",
            ),
        ),
    ),
)


# ---------------- 公共噪声模块（干扰检索，不进 gold） ----------------
_NOISE_FILES: tuple[_FileSpec, ...] = (
    _FileSpec(
        rel_path="common/string_utils.py",
        header="通用字符串工具（与评测域无关的公共函数）。",
        functions=(
            _function(
                "normalize_keyword",
                "(text: str) -> str",
                "关键词规范化：去空白、去符号并转小写。",
                'cleaned = "".join(ch for ch in text if ch.isalnum())\n'
                "return cleaned.lower()",
            ),
            _function(
                "wrap_lines",
                "(text: str, width: int = 80) -> list[str]",
                "把长文本按宽度折行。",
                'return [text[i : i + width] for i in range(0, len(text), width)]',
            ),
        ),
    ),
    _FileSpec(
        rel_path="common/time_utils.py",
        header="通用时间工具（与评测域无关的公共函数）。",
        imports=("import datetime",),
        functions=(
            _function(
                "to_iso",
                "(timestamp: float) -> str",
                "把时间戳转成 ISO-8601 字符串。",
                "value = datetime.datetime.fromtimestamp(timestamp)\n"
                "return value.isoformat()",
            ),
            _function(
                "days_between",
                "(start: str, end: str) -> int",
                "计算两个 ISO 日期相差的天数。",
                'a = datetime.date.fromisoformat(start)\n'
                'b = datetime.date.fromisoformat(end)\n'
                "return (b - a).days",
            ),
        ),
    ),
)

_DOMAIN_SPECS: dict[str, tuple[_FileSpec, ...]] = {
    "shop": _SHOP_FILES,
    "resilience": _RESILIENCE_FILES,
    "observability": _OBSERVABILITY_FILES,
}


def gold_path_for(root: Path | str) -> Path:
    """gold 清单路径：放在语料目录之外（sidecar），避免元数据被索引泄漏。"""
    root_path = Path(root)
    return root_path.with_name(root_path.name + ".gold.json")


def _function_line(source: str, function_name: str) -> int:
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if (
            isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name == function_name
        ):
            return node.lineno
    raise AssertionError(f"生成源码中找不到函数 {function_name}")


def build_synthetic_corpus(
    spec_name: str,
    root: Path | str,
    seed: int = 0,
) -> tuple[str, list[GoldTarget]]:
    """生成合成仓库（域文件 + 公共噪声）并注入 gold，返回 (根目录, targets)。"""
    if spec_name not in _DOMAIN_SPECS:
        raise KeyError(
            f"未知合成语料: {spec_name}（可用: {sorted(_DOMAIN_SPECS)}）"
        )
    root_path = Path(root)
    root_path.mkdir(parents=True, exist_ok=True)
    targets: list[GoldTarget] = []

    all_file_specs = [*_DOMAIN_SPECS[spec_name], *_NOISE_FILES]
    for file_spec in all_file_specs:
        destination = root_path / file_spec.rel_path
        destination.parent.mkdir(parents=True, exist_ok=True)
        source = _render_file(file_spec)
        destination.write_text(source, encoding="utf-8")
        for fn in file_spec.functions:
            if not fn.target:
                continue
            targets.append(
                GoldTarget(
                    id=f"syn_{spec_name}_{fn.name}",
                    rel_path=file_spec.rel_path,
                    function=fn.name,
                    line=_function_line(source, fn.name),
                    description=fn.description or fn.doc,
                )
            )

    readme_lines = [
        f"# {spec_name} 合成仓库",
        "",
        "用于代码定位评测：gold 由生成器注入，噪声模块不在评测答案内。",
        "",
        "文件：",
    ]
    readme_lines.extend(f"- {spec.rel_path}：{spec.header}" for spec in all_file_specs)
    (root_path / "README.md").write_text(
        "\n".join(readme_lines) + "\n", encoding="utf-8"
    )

    gold_path = gold_path_for(root_path)
    gold_path.write_text(
        json.dumps(
            {
                "schema_version": GOLD_SCHEMA_VERSION,
                "spec": spec_name,
                "seed": seed,
                "count": len(targets),
                "targets": [target.to_dict() for target in targets],
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    return str(root_path), targets


def load_gold(root: Path | str) -> dict[str, Any]:
    """从语料根读取 gold.json（供判分/抽检/审计）。"""
    payload = json.loads(gold_path_for(root).read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise TypeError("gold.json 格式错误：顶层应为对象")
    return payload


__all__ = [
    "GOLD_SCHEMA_VERSION",
    "GoldTarget",
    "build_synthetic_corpus",
    "gold_path_for",
    "load_gold",
]
