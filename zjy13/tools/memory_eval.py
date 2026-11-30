"""记忆质量评测：提取 / 检索 / 拒答的离线评测集运行器。

## 为什么需要

记忆功能最怕「看起来能用」：提取错一条，会在后续每一轮被注入、被模型当真。
单元测试只锁行为，锁不住**质量**（准确率/召回率/拒答率）。
本工具用一份人工标注的小数据集（``eval/memory_cases.jsonl``）给出可比较的分数，
并支持阈值退出码，可直接挂 CI。

## 数据集格式（JSONL，每行一条）

```json
// 提取：从用户这句话里应提取到什么
{"id":"ext-001","kind":"extract","user":"我最喜欢猫了",
 "expect":[{"layer":"preference","content":"猫","dedupe_key":"preference:猫"}]}

// 检索：给定记忆库，期望命中的 id（0 起）或期望为空
{"id":"ret-001","kind":"retrieve","query":"猫咪","expect_ids":[0],
 "memories":[["preference","用户喜欢猫","preference:猫"], ...]}
```

## 指标

| 指标 | 定义 |
|---|---|
| 提取 Precision | 提取出的条目里，与标注匹配的比例 |
| 提取 Recall | 标注条目里，被提取出来的比例 |
| Recall@1 / @3 | 期望 id 出现在第 1 / 前 3 名的比例 |
| MRR | 期望 id 首次出现名次的倒数均值 |
| 拒答准确率 | 应召回为空的查询，实际为空的比例 |

## 用法

    .\\.venv\\Scripts\\python.exe -m tools.memory_eval
    .\\.venv\\Scripts\\python.exe -m tools.memory_eval --json logs/memory_eval.json
    # 退出码：0 达标 / 1 未达标 / 2 数据集错误
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except (AttributeError, ValueError):
        pass

from server.dialogue.memory_extract import extract_memories  # noqa: E402
from server.dialogue.memory_store import MemoryCandidate, MemoryStore  # noqa: E402

DEFAULT_DATASET = ROOT / "eval" / "memory_cases.jsonl"
DEFAULT_JSON = ROOT / "logs" / "memory_eval.json"

#: 阈值：低于任一值则退出码 1（可按实测调，但调高不调低）
THRESHOLDS = {
    "extract_precision": 0.85,
    "extract_recall": 0.85,
    "recall_at_3": 0.90,
    "negative_accuracy": 0.90,
    "min_cases": 40,
}


@dataclass(slots=True)
class CaseResult:
    case_id: str
    kind: str
    ok: bool
    detail: str = ""


@dataclass(slots=True)
class EvalResult:
    total: int = 0
    extract_cases: int = 0
    retrieve_cases: int = 0
    tp: int = 0
    fp: int = 0
    fn: int = 0
    recall_at_1: float = 0.0
    recall_at_3: float = 0.0
    mrr: float = 0.0
    negative_accuracy: float = 0.0
    failures: list[CaseResult] = field(default_factory=list)
    passed: bool = False
    failures_threshold: list[str] = field(default_factory=list)

    @property
    def extract_precision(self) -> float:
        return self.tp / (self.tp + self.fp) if (self.tp + self.fp) else 0.0

    @property
    def extract_recall(self) -> float:
        return self.tp / (self.tp + self.fn) if (self.tp + self.fn) else 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "total": self.total,
            "extract_cases": self.extract_cases,
            "retrieve_cases": self.retrieve_cases,
            "extract": {
                "tp": self.tp,
                "fp": self.fp,
                "fn": self.fn,
                "precision": round(self.extract_precision, 4),
                "recall": round(self.extract_recall, 4),
                "f1": round(
                    2
                    * self.extract_precision
                    * self.extract_recall
                    / (self.extract_precision + self.extract_recall)
                    if (self.extract_precision + self.extract_recall)
                    else 0.0,
                    4,
                ),
            },
            "retrieval": {
                "recall_at_1": round(self.recall_at_1, 4),
                "recall_at_3": round(self.recall_at_3, 4),
                "mrr": round(self.mrr, 4),
                "negative_accuracy": round(self.negative_accuracy, 4),
            },
            "thresholds": THRESHOLDS,
            "failures_threshold": self.failures_threshold,
            "passed": self.passed,
            "failures": [
                {"id": f.case_id, "kind": f.kind, "detail": f.detail}
                for f in self.failures
            ],
        }


def load_dataset(path: Path) -> list[dict[str, Any]]:
    cases: list[dict[str, Any]] = []
    for lineno, line in enumerate(
        path.read_text(encoding="utf-8").splitlines(), start=1
    ):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        try:
            case = json.loads(line)
        except json.JSONDecodeError as exc:
            raise SystemExit(f"数据集第 {lineno} 行 JSON 错误: {exc}") from exc
        if case.get("kind") not in {"extract", "retrieve"}:
            raise SystemExit(f"数据集第 {lineno} 行 kind 非法: {case.get('kind')}")
        cases.append(case)
    if not cases:
        raise SystemExit("数据集为空")
    return cases


def _match_extract(got: list, expect: dict[str, Any]) -> bool:
    layer = expect.get("layer")
    content = expect.get("content") or ""
    key = expect.get("dedupe_key")
    for item in got:
        if item.layer != layer:
            continue
        if content and content not in item.content:
            continue
        if key is not None and item.dedupe_key != key:
            continue
        return True
    return False


def _eval_extract(case: dict[str, Any], result: EvalResult) -> None:
    expect = case.get("expect") or []
    got = extract_memories(str(case.get("user") or ""), str(case.get("reply") or ""))
    used_got: set[int] = set()
    matched_expected = 0
    for expected in expect:
        found = None
        for got_index, item in enumerate(got):
            if got_index in used_got:
                continue
            if _match_extract([item], expected):
                found = got_index
                break
        if found is None:
            result.fn += 1
            result.failures.append(
                CaseResult(
                    case["id"],
                    "extract",
                    False,
                    f"漏提取 {expected.get('layer')}:{expected.get('content')} "
                    f"（实际 {[f'{g.layer}:{g.content}' for g in got]}）",
                )
            )
        else:
            used_got.add(found)
            matched_expected += 1
    for got_index, item in enumerate(got):
        if got_index not in used_got:
            result.fp += 1
            result.failures.append(
                CaseResult(
                    case["id"],
                    "extract",
                    False,
                    f"多提取 {item.layer}:{item.content}（期望 {expect}）",
                )
            )
    result.tp += matched_expected
    result.extract_cases += 1


def _eval_retrieve(
    case: dict[str, Any], result: EvalResult, workdir: Path
) -> None:
    store = MemoryStore(workdir / f"{case['id']}.db")
    memories = case.get("memories") or []
    for layer, content, key in memories:
        store.add("eval", MemoryCandidate(str(layer), str(content), str(key)))
    hits = store.search("eval", str(case["query"]), limit=3, max_chars=300)
    result.retrieve_cases += 1

    if case.get("expect_empty"):
        if hits:
            result.failures.append(
                CaseResult(
                    case["id"],
                    "retrieve",
                    False,
                    f"应拒答却召回 {[h.content for h in hits]}",
                )
            )
        else:
            result.negative_accuracy += 1
        return

    # 命中项 → 数据集里的下标（按 layer+content 映射，不依赖自增 id）
    index_of = {
        (str(layer), str(content)): idx
        for idx, (layer, content, _key) in enumerate(memories)
    }
    expect_ids = set(case.get("expect_ids") or [])
    positions = [
        pos
        for pos, hit in enumerate(hits)
        if index_of.get((hit.layer, hit.content)) in expect_ids
    ]
    if not positions:
        result.failures.append(
            CaseResult(
                case["id"],
                "retrieve",
                False,
                f"未召回期望 {sorted(expect_ids)}（实际 {[h.content for h in hits]}）",
            )
        )
        return
    rank = positions[0] + 1
    if rank == 1:
        result.recall_at_1 += 1
    if rank <= 3:
        result.recall_at_3 += 1
    result.mrr += 1.0 / rank


def run_eval(dataset: Path) -> EvalResult:
    cases = load_dataset(dataset)
    result = EvalResult(total=len(cases))
    with tempfile.TemporaryDirectory(prefix="memory_eval_") as tmp:
        workdir = Path(tmp)
        for case in cases:
            if case["kind"] == "extract":
                _eval_extract(case, result)
            else:
                _eval_retrieve(case, result, workdir)

    positives = [
        c for c in cases if c["kind"] == "retrieve" and not c.get("expect_empty")
    ]
    negatives = [
        c for c in cases if c["kind"] == "retrieve" and c.get("expect_empty")
    ]
    if positives:
        result.recall_at_1 /= len(positives)
        result.recall_at_3 /= len(positives)
        result.mrr /= len(positives)
    if negatives:
        result.negative_accuracy /= len(negatives)

    checks = [
        ("提取 Precision", result.extract_precision, THRESHOLDS["extract_precision"]),
        ("提取 Recall", result.extract_recall, THRESHOLDS["extract_recall"]),
        ("Recall@3", result.recall_at_3, THRESHOLDS["recall_at_3"]),
        (
            "拒答准确率",
            result.negative_accuracy,
            THRESHOLDS["negative_accuracy"],
        ),
    ]
    for name, value, threshold in checks:
        if value < threshold:
            result.failures_threshold.append(
                f"{name} {value:.1%} < 阈值 {threshold:.0%}"
            )
    if result.total < THRESHOLDS["min_cases"]:
        result.failures_threshold.append(
            f"用例数 {result.total} < 最少 {THRESHOLDS['min_cases']}"
        )
    result.passed = not result.failures_threshold
    return result


def print_report(result: EvalResult, *, verbose: bool = False) -> None:
    print("=" * 72)
    print(" 记忆质量评测")
    print("=" * 72)
    print(f" 用例           {result.total}（提取 {result.extract_cases} / 检索 {result.retrieve_cases}）")
    print(
        f" 提取           P {result.extract_precision:.1%} / "
        f"R {result.extract_recall:.1%} / TP {result.tp} FP {result.fp} FN {result.fn}"
    )
    print(
        f" 检索           Recall@1 {result.recall_at_1:.1%} / "
        f"Recall@3 {result.recall_at_3:.1%} / MRR {result.mrr:.3f}"
    )
    print(f" 拒答准确率     {result.negative_accuracy:.1%}")
    if verbose and result.failures:
        print("\n 失败用例：")
        for failure in result.failures:
            print(f"   [{failure.kind}] {failure.case_id}: {failure.detail}")
    print()
    if result.passed:
        print(" 判定：通过 ✅")
    else:
        print(" 判定：不通过 ❌")
        for reason in result.failures_threshold:
            print(f"   - {reason}")
    print("=" * 72)


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="记忆质量评测")
    ap.add_argument("--dataset", default=str(DEFAULT_DATASET))
    ap.add_argument("--json", default="", help="结果 JSON 路径（默认 logs/memory_eval.json）")
    ap.add_argument("--verbose", action="store_true", help="打印失败用例")
    return ap


def main() -> int:
    args = build_parser().parse_args()
    result = run_eval(Path(args.dataset))
    print_report(result, verbose=args.verbose)
    out = Path(args.json) if args.json else DEFAULT_JSON
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(
        json.dumps(result.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f" 结果 {out}")
    return 0 if result.passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
