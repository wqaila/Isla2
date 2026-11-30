"""记忆质量评测集必须达标（CI 门槛）。

评测集在 ``eval/memory_cases.jsonl``，运行器是 ``tools/memory_eval.py``。
这里把「阈值」变成测试断言：任何人改检索/提取导致指标下降，CI 会红。

注意：这套用例是手写的、规模小（48 条），不追求统计显著性；
它防的是「改动把已有能力弄坏」，不是「证明系统足够聪明」。
"""

from __future__ import annotations

from pathlib import Path

from tools.memory_eval import THRESHOLDS, run_eval

DATASET = Path(__file__).resolve().parent.parent / "eval" / "memory_cases.jsonl"


def test_memory_eval_dataset_exists() -> None:
    assert DATASET.is_file(), f"评测集不存在: {DATASET}"
    lines = [line for line in DATASET.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(lines) >= THRESHOLDS["min_cases"]


def test_memory_eval_meets_thresholds() -> None:
    result = run_eval(DATASET)
    assert result.extract_precision >= THRESHOLDS["extract_precision"], (
        f"提取 Precision {result.extract_precision:.1%} 低于阈值；"
        f"失败用例: {[f.case_id + ': ' + f.detail for f in result.failures]}"
    )
    assert result.extract_recall >= THRESHOLDS["extract_recall"], (
        f"提取 Recall {result.extract_recall:.1%} 低于阈值；"
        f"失败用例: {[f.case_id + ': ' + f.detail for f in result.failures]}"
    )
    assert result.recall_at_3 >= THRESHOLDS["recall_at_3"], (
        f"Recall@3 {result.recall_at_3:.1%} 低于阈值；"
        f"失败用例: {[f.case_id + ': ' + f.detail for f in result.failures]}"
    )
    assert result.negative_accuracy >= THRESHOLDS["negative_accuracy"], (
        f"拒答准确率 {result.negative_accuracy:.1%} 低于阈值"
    )
    assert result.passed, result.failures_threshold


def test_memory_eval_reports_counts() -> None:
    result = run_eval(DATASET)
    assert result.total >= 40
    assert result.extract_cases >= 20
    assert result.retrieve_cases >= 15
