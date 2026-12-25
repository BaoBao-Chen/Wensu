"""模型探测脚本（Gate 1-1）：确认嵌入模型可用、维度与配置一致

只探测嵌入；重排（rerank）在后续阶段接入，这里不调用。

用法:
    python scripts/check_models.py
    python scripts/check_models.py --text "自定义探测文本"
"""
from __future__ import annotations

import argparse
import json
import math
import sys
import time
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

from app.config import get_settings  # noqa: E402
from app.core.embedder import build_embedder  # noqa: E402

DEFAULT_TEXT = "检索增强生成把外部知识库与生成模型结合，降低大模型的事实性错误。"


def _norm(vec: list[float]) -> float:
    return math.sqrt(sum(x * x for x in vec))


def main() -> int:
    parser = argparse.ArgumentParser(description="嵌入模型探测")
    parser.add_argument("--text", default=DEFAULT_TEXT)
    parser.add_argument("--batch", type=int, default=3, help="批量探测条数")
    args = parser.parse_args()

    settings = get_settings()
    embedder = build_embedder()

    print(
        json.dumps(
            {
                "config": {
                    "provider": settings.embedding_provider,
                    "model": settings.embedding_model,
                    "dimension": settings.embedding_dimension,
                    "base_url": settings.embedding_base_url,
                }
            },
            ensure_ascii=False,
        )
    )

    t0 = time.perf_counter()
    single = embedder.embed([args.text])[0]
    single_ms = (time.perf_counter() - t0) * 1000

    batch_texts = [f"{args.text}（第 {i + 1} 条）" for i in range(max(1, args.batch))]
    t0 = time.perf_counter()
    batch = embedder.embed(batch_texts)
    batch_ms = (time.perf_counter() - t0) * 1000

    q0 = time.perf_counter()
    query_vec = embedder.embed_query(args.text)
    query_ms = (time.perf_counter() - q0) * 1000

    report = {
        "single": {
            "dimension": len(single),
            "l2_norm": round(_norm(single), 4),
            "latency_ms": round(single_ms, 1),
        },
        "batch": {
            "count": len(batch),
            "dimension": len(batch[0]),
            "l2_norms": [round(_norm(v), 4) for v in batch],
            "latency_ms": round(batch_ms, 1),
        },
        "query": {
            "dimension": len(query_vec),
            "l2_norm": round(_norm(query_vec), 4),
            "latency_ms": round(query_ms, 1),
        },
        "dimension_matches_config": len(single) == settings.embedding_dimension,
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))

    ok = report["dimension_matches_config"] and all(
        abs(n - 1.0) < 0.05 for n in [report["single"]["l2_norm"], *report["batch"]["l2_norms"]]
    )
    print("探测结论:", "通过" if ok else "不通过（维度或归一化异常）")
    return 0 if ok else 2


if __name__ == "__main__":
    raise SystemExit(main())