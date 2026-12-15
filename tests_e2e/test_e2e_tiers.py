"""Suite-level opaque-box integrity and tier-coverage checks for tests_e2e/."""

from __future__ import annotations

import ast
from itertools import combinations
from pathlib import Path

TESTS_E2E_DIR = Path(__file__).resolve().parent
FORBIDDEN_IMPORTS = {"astra_subagent", "pydantic", "mcp"}


def test_e2e_suite_has_no_init_py() -> None:
    assert not (TESTS_E2E_DIR / "__init__.py").exists()


def test_e2e_suite_imports_only_stdlib_and_pytest() -> None:
    for py_file in sorted(TESTS_E2E_DIR.glob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".")[0]
                    assert top not in FORBIDDEN_IMPORTS, (
                        f"Forbidden non-opaque import {alias.name!r} in {py_file.name}"
                    )
            elif isinstance(node, ast.ImportFrom) and node.module:
                top = node.module.split(".")[0]
                assert top not in FORBIDDEN_IMPORTS, (
                    f"Forbidden non-opaque import {node.module!r} in {py_file.name}"
                )


def test_e2e_tier3_covers_all_28_feature_pairs() -> None:
    p = TESTS_E2E_DIR / "test_tier3_pairwise.py"
    tree = ast.parse(p.read_text(encoding="utf-8"), filename=str(p))
    pairwise_spec: dict[str, set[str]] | None = None
    for node in tree.body:
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            if node.target.id == "PAIRWISE_SPEC" and node.value is not None:
                pairwise_spec = ast.literal_eval(node.value)
        elif isinstance(node, ast.Assign):
            for tgt in node.targets:
                if isinstance(tgt, ast.Name) and tgt.id == "PAIRWISE_SPEC":
                    pairwise_spec = ast.literal_eval(node.value)

    assert isinstance(pairwise_spec, dict) and len(pairwise_spec) == 12
    covered_pairs: set[tuple[str, str]] = set()
    for feats in pairwise_spec.values():
        for a, b in combinations(sorted(feats), 2):
            covered_pairs.add((a, b))
    all_features = [f"F{i}" for i in range(1, 9)]
    expected_pairs = set(combinations(all_features, 2))
    assert covered_pairs == expected_pairs, (
        f"Missing pairs: {expected_pairs - covered_pairs}"
    )


def test_e2e_tier_test_counts_meet_contract() -> None:
    def _count_tests(filename: str) -> int:
        tree = ast.parse(
            (TESTS_E2E_DIR / filename).read_text(encoding="utf-8"),
            filename=filename,
        )
        return sum(
            1
            for node in tree.body
            if isinstance(node, ast.FunctionDef) and node.name.startswith("test_")
        )

    assert _count_tests("test_tier1_functional.py") == 48
    assert _count_tests("test_tier2_adversarial.py") == 48
    assert _count_tests("test_tier3_pairwise.py") == 12
    assert _count_tests("test_tier4_scenarios.py") == 6
