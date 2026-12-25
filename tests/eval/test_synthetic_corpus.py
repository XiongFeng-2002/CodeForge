"""合成语料生成器：gold 注入、语法可解析、确定性。"""

from __future__ import annotations

import ast
import json
import py_compile
from pathlib import Path

import pytest

from backend.evaluation.corpora import build_corpus as build_corpus_bridge
from backend.evaluation.synthetic.corpus import (
    build_synthetic_corpus,
    gold_path_for,
    load_gold,
)


def _list_py_files(root: Path) -> list[Path]:
    return [path for path in root.rglob("*.py") if "__pycache__" not in path.parts]


def test_build_injects_gold_with_real_lines(tmp_path) -> None:
    root, targets = build_synthetic_corpus("shop", tmp_path / "corpus")

    assert [target.id for target in targets] == [
        "syn_shop_apply_discount",
        "syn_shop_create_order",
        "syn_shop_pay_order",
    ]
    for target in targets:
        source_path = Path(root) / target.rel_path
        assert source_path.is_file()
        tree = ast.parse(source_path.read_text(encoding="utf-8"))
        definitions = {
            node.name: node.lineno
            for node in ast.walk(tree)
            if isinstance(node, ast.FunctionDef)
        }
        assert definitions.get(target.function) == target.line

    # 干扰函数存在但不进 gold
    pricing = (Path(root) / "shop/pricing.py").read_text(encoding="utf-8")
    assert "def apply_tax" in pricing
    assert all("apply_tax" != target.function for target in targets)


def test_generated_sources_compile(tmp_path) -> None:
    root, _ = build_synthetic_corpus("shop", tmp_path / "corpus")
    py_files = _list_py_files(Path(root))
    # shop 域 3 个文件 + 公共噪声 2 个文件
    assert len(py_files) == 5
    for source in py_files:
        py_compile.compile(str(source), doraise=True)
        ast.parse(source.read_text(encoding="utf-8"))
    assert (Path(root) / "README.md").is_file()
    assert (Path(root) / "shop/pricing.py").is_file()
    assert (Path(root) / "common/string_utils.py").is_file()


def test_gold_json_persisted_and_loadable(tmp_path) -> None:
    root, targets = build_synthetic_corpus("shop", tmp_path / "corpus")
    manifest = load_gold(root)
    assert manifest["spec"] == "shop"
    assert manifest["schema_version"] == 1
    assert manifest["count"] == len(targets)
    assert len(manifest["targets"]) == 3
    # gold 在语料目录之外（sidecar），避免元数据被索引泄漏
    assert gold_path_for(root).is_file()
    assert not (Path(root) / "gold.json").exists()
    json.loads(gold_path_for(root).read_text(encoding="utf-8"))


def test_multi_domain_gold_and_noise_isolation(tmp_path) -> None:
    for spec_name in ("shop", "resilience", "observability"):
        root, targets = build_synthetic_corpus(
            spec_name, tmp_path / spec_name
        )
        assert len(targets) == 3
        assert {target.id.split("_", 2)[1] for target in targets} == {spec_name}
        for target in targets:
            assert (Path(root) / target.rel_path).is_file()
        # 公共噪声文件存在但不产生 gold
        assert (Path(root) / "common/string_utils.py").is_file()
        assert all("common/" not in target.rel_path for target in targets)
        # 全部源码可解析
        for source in _list_py_files(Path(root)):
            ast.parse(source.read_text(encoding="utf-8"))


def test_same_seed_is_reproducible(tmp_path) -> None:
    root_a, targets_a = build_synthetic_corpus(
        "shop", tmp_path / "a", seed=42
    )
    root_b, targets_b = build_synthetic_corpus(
        "shop", tmp_path / "b", seed=42
    )

    assert [t.to_dict() for t in targets_a] == [t.to_dict() for t in targets_b]
    files_a = sorted(path.relative_to(root_a) for path in _list_py_files(Path(root_a)))
    files_b = sorted(path.relative_to(root_b) for path in _list_py_files(Path(root_b)))
    assert files_a == files_b
    for relative in files_a:
        content_a = (Path(root_a) / relative).read_bytes()
        content_b = (Path(root_b) / relative).read_bytes()
        assert content_a == content_b


def test_unknown_spec_rejected(tmp_path) -> None:
    with pytest.raises(KeyError, match="未知合成语料"):
        build_synthetic_corpus("ghost", tmp_path / "corpus")


def test_corpora_bridge_builds_synthetic_corpus(tmp_path) -> None:
    root = build_corpus_bridge("synthetic:shop:5", tmp_path / "corpus")
    assert (Path(root) / "shop/pricing.py").is_file()
    assert (Path(root) / "common/string_utils.py").is_file()
    manifest = load_gold(root)
    assert manifest["spec"] == "shop"
    assert manifest["seed"] == 5
