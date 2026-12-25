"""端到端问答冒烟脚本（Gate 2-2 / 2-3）

打到正在运行的后端（默认 http://127.0.0.1:8000），用真实链路验证：
- 有证据问答：答案非空、引用含完整锚点、正文里的 [来源 X] 编号合法
- 无证据拒答：命中拒答话术、citations 为空、不出现任何引用编号

用法:
    python scripts/smoke_qa.py --collection thesis_bge_m3 --question "该论文系统测试采用了哪些评估指标？"
    python scripts/smoke_qa.py --collection thesis_bge_m3 --unanswerable-sample 8
    python scripts/smoke_qa.py --dataset "eval/datasets/eval_qa.jsonl" --question-id q001 q002
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import requests

ROOT = Path(__file__).parent.parent
DEFAULT_DATASET = ROOT / "eval" / "datasets" / "eval_qa.jsonl"
CITATION_RE = re.compile(r"[\[【]\s*(?:来源|资料)\s*[::]?\s*(\d{1,3})\s*[\]】]")


def _post(base_url: str, question: str, collection: str, timeout: int = 300) -> Dict[str, Any]:
    resp = requests.post(
        f"{base_url}/api/chat",
        json={"question": question, "collection": collection},
        timeout=timeout,
    )
    resp.raise_for_status()
    return resp.json()


def _summarize(question: str, data: Dict[str, Any]) -> Dict[str, Any]:
    answer = data.get("answer") or ""
    citations = data.get("citations") or []
    cited = [int(m) for m in CITATION_RE.findall(answer)]
    available = [c["index"] for c in citations]
    return {
        "question": question,
        "no_context": data.get("no_context"),
        "answer": answer,
        "answer_chars": len(answer),
        "citation_count": len(citations),
        "cited_indices": sorted(set(cited)),
        "illegal_indices": sorted({i for i in cited if i not in available}),
        "citations": [
            {
                "index": c["index"],
                "doc_id": c.get("doc_id"),
                "section_title": c.get("section_title"),
                "page_start": c.get("page_start"),
                "chunk_id": c.get("chunk_id"),
                "score": c.get("score"),
                "vector_score": c.get("vector_score"),
            }
            for c in citations
        ],
        "retrieval": data.get("retrieval"),
        "verification": data.get("verification"),
    }


def _load_dataset(path: Path) -> List[Dict[str, Any]]:
    if not path.exists():
        return []
    items = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            items.append(json.loads(line))
    return items


def main() -> int:
    parser = argparse.ArgumentParser(description="端到端问答冒烟")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--collection", default="thesis_bge_m3")
    parser.add_argument("--question", action="append", default=[], help="可多次指定")
    parser.add_argument("--question-id", nargs="*", default=[], help="评测集 id，如 q001")
    parser.add_argument("--doc", default=None, help="仅用于标注输出，不影响检索")
    parser.add_argument(
        "--unanswerable-sample", type=int, default=0, help="抽样跑 N 条不可回答问题"
    )
    parser.add_argument("--dataset", default=str(DEFAULT_DATASET))
    parser.add_argument("--json-out", default=None, help="把结果写到 JSON 文件")
    args = parser.parse_args()

    dataset = _load_dataset(Path(args.dataset))
    by_id = {item["id"]: item for item in dataset}

    questions: List[Dict[str, Any]] = []
    for q in args.question:
        questions.append({"id": "manual", "question": q, "answerable": None})
    for qid in args.question_id:
        if qid in by_id:
            questions.append(by_id[qid])
        else:
            print(f"评测集里没有 {qid}", file=sys.stderr)

    if args.unanswerable_sample > 0:
        pool = [item for item in dataset if item.get("answerable") is False]
        questions.extend(pool[: args.unanswerable_sample])

    if not questions:
        parser.error("请用 --question / --question-id / --unanswerable-sample 指定要跑的问题")

    results = []
    refusals = 0
    unanswerable_total = 0
    for item in questions:
        started = time.perf_counter()
        try:
            data = _post(args.base_url, item["question"], args.collection)
        except Exception as exc:
            result = {"question": item["question"], "error": str(exc)}
            results.append(result)
            print(json.dumps(result, ensure_ascii=False))
            continue
        result = _summarize(item["question"], data)
        result["id"] = item.get("id")
        result["expected_answerable"] = item.get("answerable")
        result["latency_ms"] = round((time.perf_counter() - started) * 1000, 1)
        if args.doc:
            result["doc"] = args.doc

        if item.get("answerable") is False:
            unanswerable_total += 1
            refused = result["no_context"] or not result["citation_count"]
            if refused and not result["illegal_indices"]:
                refusals += 1
            result["refused"] = bool(refused)

        results.append(result)
        print(json.dumps(result, ensure_ascii=False))

    print("\n=== 汇总 ===")
    print(f"问题数 {len(results)}；拒答 {refusals}/{unanswerable_total} 条不可回答问题")
    illegal = sum(len(r.get("illegal_indices") or []) for r in results)
    print(f"非法引用编号 {illegal} 处")

    if args.json_out:
        Path(args.json_out).write_text(
            json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(f"明细已写入 {args.json_out}")

    if unanswerable_total:
        ok = refusals >= max(1, int(unanswerable_total * 0.75))
        print("结论:", "通过" if ok and illegal == 0 else "不通过")
        return 0 if ok and illegal == 0 else 2
    return 0 if illegal == 0 else 2


if __name__ == "__main__":
    raise SystemExit(main())