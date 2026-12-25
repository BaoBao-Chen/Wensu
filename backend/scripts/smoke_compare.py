"""跨文档对比冒烟脚本（打真实后端）

用法:
    python scripts/smoke_compare.py --docs doc_03 doc_04 \
        --dims 研究目标 关键技术 评价指标 --collection thesis_bge_m3

按矩阵形式打印结果：每行一个维度，每列一篇文档；每格标注 found 状态与
citations 数量，便于人工核对引用是否落在对应文档（防张冠李戴）。
"""
from __future__ import annotations

import argparse
import json
import sys
from typing import Any, Dict, List

import requests


def _post_compare(
    base_url: str,
    doc_ids: List[str],
    dimensions: List[str],
    collection: str,
    question: str | None,
    timeout: int = 300,
) -> Dict[str, Any]:
    resp = requests.post(
        f"{base_url}/api/compare",
        json={
            "doc_ids": doc_ids,
            "dimensions": dimensions,
            "collection": collection,
            "question": question,
        },
        timeout=timeout,
    )
    if resp.status_code != 200:
        raise SystemExit(f"对比接口返回 HTTP {resp.status_code}: {resp.text[:300]}")
    return resp.json()


def _print_matrix(data: Dict[str, Any]) -> None:
    matrix = data.get("matrix") or []
    if not matrix:
        print("（矩阵为空）")
        return

    docs: List[str] = []
    for row in matrix:
        for cell in row.get("cells", []):
            if cell.get("doc_id") not in docs:
                docs.append(cell["doc_id"])

    # 表头
    header = "维度".ljust(12) + " | " + " | ".join(d.ljust(28) for d in docs)
    print(header)
    print("-" * len(header))

    for row in matrix:
        dim = row.get("dimension", "")
        cells_by_doc = {c.get("doc_id"): c for c in row.get("cells", [])}
        col_texts = []
        for doc in docs:
            cell = cells_by_doc.get(doc) or {}
            found = "✓" if cell.get("found") else "✗"
            n_cites = len(cell.get("citations") or [])
            note = cell.get("note") or ""
            snippet = (cell.get("text") or "").replace("\n", " ")
            if len(snippet) > 24:
                snippet = snippet[:24] + "…"
            col_texts.append(
                f"[{found}] cites={n_cites} {note} {snippet}".ljust(28)
            )
        print(dim.ljust(12) + " | " + " | ".join(col_texts))

    print("\n=== 总体结论 ===")
    print(data.get("conclusion") or "（无）")
    differences = data.get("differences") or []
    if differences:
        print("\n=== 主要差异 ===")
        for i, diff in enumerate(differences, start=1):
            print(f"{i}. {diff}")


def main() -> int:
    parser = argparse.ArgumentParser(description="跨文档对比冒烟脚本")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--docs", nargs="+", required=True, help="参与对比的文档 id")
    parser.add_argument(
        "--dims",
        nargs="*",
        default=[],
        help="对比维度；留空由后端使用默认维度",
    )
    parser.add_argument("--collection", default="thesis_bge_m3")
    parser.add_argument("--question", default=None, help="补充对比问题（可选）")
    parser.add_argument("--json-out", default=None, help="把原始响应写到 JSON 文件")
    args = parser.parse_args()

    data = _post_compare(
        base_url=args.base_url,
        doc_ids=args.docs,
        dimensions=args.dims or None,
        collection=args.collection,
        question=args.question,
    )

    print(f"comparison_id: {data.get('comparison_id')}")
    print(f"文档: {', '.join(args.docs)}  知识库: {args.collection}\n")
    _print_matrix(data)

    if args.json_out:
        with open(args.json_out, "w", encoding="utf-8") as fp:
            json.dump(data, fp, ensure_ascii=False, indent=2)
        print(f"\n明细已写入 {args.json_out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
