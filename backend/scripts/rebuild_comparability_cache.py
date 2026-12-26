"""重建 / 刷新可比性持久化缓存（profile + pair_matrix）。

三种模式（互斥）：

- ``--doc <doc_id>``：只重建该文档的 profile，以及它与其余已知文档的 O(n) 条对；
  **绝不重算旧对**（已在 pair_matrix 的命中复用分量）。
- ``--all``：为全部已知文档补 profile，并把尚未落库的无序对补齐；已落库的对不重算。
- ``--recompute-derived``：不重跑请求、不重算向量，仅按**当前阈值/权重**从已存分量
  重算 ``score`` / ``feasible`` / ``reason``（派生值）；阈值或权重调整后用此模式刷新。

不调用 LLM 打标：标签来自既有 artifact 缓存与离线种子 ``pairs.jsonl``，缺失记
``discipline=null`` 走降级权重。

用法（后端根目录）::

    python scripts/rebuild_comparability_cache.py --doc c4f7e47255b5
    python scripts/rebuild_comparability_cache.py --all
    python scripts/rebuild_comparability_cache.py --recompute-derived
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

# 确保可直接 `python scripts/xxx.py` 运行
_BACKEND_ROOT = Path(__file__).resolve().parent.parent
if str(_BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(_BACKEND_ROOT))

from app.db import session  # noqa: E402
from app.services.comparability_cache import get_cache  # noqa: E402
from app.services.comparability_orchestrator import (  # noqa: E402
    ensure_profile,
    compare_pair,
    warm_up,
)
from app.services.feasibility_service import get_feasibility_service  # noqa: E402


def _known_doc_ids() -> list[str]:
    service = get_feasibility_service()
    return sorted(service._index_paths().keys())  # noqa: SLF001


def rebuild_doc(doc_id: str) -> int:
    service = get_feasibility_service()
    cache = get_cache()
    ensure_profile(cache, service, doc_id)
    count = 0
    for other in _known_doc_ids():
        if other == doc_id:
            continue
        compare_pair(doc_id, other, service=service, cache=cache)
        count += 1
    return count


def rebuild_all() -> dict[str, int]:
    service = get_feasibility_service()
    cache = get_cache()
    docs = _known_doc_ids()
    for doc_id in docs:
        ensure_profile(cache, service, doc_id)
    pairs = 0
    for i, a in enumerate(docs):
        for b in docs[i + 1:]:
            compare_pair(a, b, service=service, cache=cache)
            pairs += 1
    return {"profiles": len(docs), "pairs": pairs}


def refresh_matrix() -> dict[str, int]:
    """清掉旧对与 rule/null profile，按当前口径全量重建矩阵 + 质心 + 快照。

    用于质心口径 / 规则标签修正后，消除历史分量漂移；llm 种子标签保留。
    """
    cache = get_cache()
    with session() as conn:
        conn.execute("DELETE FROM pair_matrix")
        conn.execute("DELETE FROM doc_profile WHERE discipline_source != 'llm'")
    cache._hot.clear()  # type: ignore[attr-defined]
    return warm_up()


def recompute_derived() -> int:
    """按当前阈值/权重重算派生值；分量原样保留。"""
    from app.services.feasibility_service import build_reason, compose_score

    service = get_feasibility_service()
    cache = get_cache()
    threshold = service._load_threshold()  # noqa: SLF001
    n = 0
    for row in cache.list_pairs():
        cos = row["cos_theme"]
        disc = row["discipline_agree"]
        overlap = row["term_jaccard"]
        signals = {"topic_cosine": cos, "discipline_match": disc, "term_overlap": overlap}
        score, _, missing = compose_score(signals)
        degraded = "discipline_match" in missing
        feasible = score >= threshold
        prof_a = cache.get_profile(row["doc_a"])
        prof_b = cache.get_profile(row["doc_b"])
        reason = build_reason(
            feasible=feasible, cos=cos, disc_score=disc, overlap=overlap,
            tag_a=(prof_a or {}).get("discipline"),
            tag_b=(prof_b or {}).get("discipline"), degraded=degraded,
        )
        # 复用 upsert 仅刷新派生值；分量以库内为准
        cache.upsert_pair(
            row["doc_a"], row["doc_b"],
            hash_left=row["hash_a"], hash_right=row["hash_b"],
            cos_theme=cos, discipline_agree=disc, term_jaccard=overlap,
            score=score, feasible=feasible, reason=reason,
            weight_version=row["weight_version"], algo_version=row["algo_version"],
        )
        n += 1
    return n


def main() -> None:
    parser = argparse.ArgumentParser(description="重建可比性持久化缓存")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--doc", metavar="DOC_ID", help="只重建指定文档及其与其余文档的对")
    mode.add_argument("--all", action="store_true", help="补齐全部 profile 与无序对")
    mode.add_argument("--recompute-derived", action="store_true", help="仅按当前阈值重算派生值")
    mode.add_argument("--refresh-matrix", action="store_true", help="清旧对/规则 profile，全量重建矩阵")
    args = parser.parse_args()

    if args.doc:
        n = rebuild_doc(args.doc)
        print(f"[--doc {args.doc}] 已补 profile 与 {n} 条对")
    elif args.all:
        result = rebuild_all()
        print(f"[--all] profiles={result['profiles']} pairs={result['pairs']}")
    elif args.refresh_matrix:
        result = refresh_matrix()
        print(f"[--refresh-matrix] {result}")
    else:
        n = recompute_derived()
        print(f"[--recompute-derived] 重算派生值 {n} 条")

    cache = get_cache()
    snap = cache.export_snapshot()
    print(f"快照已导出: {snap}")
    print("统计:", cache.stats())


if __name__ == "__main__":
    main()
