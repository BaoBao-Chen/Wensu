# -*- coding: utf-8 -*-
"""把旧 gold_chunks.jsonl 按重建后的 collection 重映射到当前 chunk_id / section_id。

重建语料后旧 chunk_id / section_id 全部失效（内容哈希重算）。本脚本不改写
``eval_qa.jsonl`` / ``gold_chunks.jsonl``，只产出评测用映射文件：

- ``eval/datasets/gold_chunks_remapped.jsonl``：旧 104 题 → 当前 collection 定位

匹配口径：
- 章节：doc_id + section_title 精确一致（失败再按 section_path 末段后缀）；
- chunk：在命中章节内，按旧 snippet 的字符 6-gram 覆盖率 + 旧关键词命中选最优；
  章节内找不到可靠 chunk 时，chunk gold 置空（保留章节 gold，章节级指标不受影响）。
"""
from __future__ import annotations

import json
import re
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, List, Tuple

ROOT = Path(__file__).resolve().parents[1]
DATASET_DIR = ROOT / "eval" / "datasets"
OLD_GOLD = DATASET_DIR / "gold_chunks.jsonl"
OUT = DATASET_DIR / "gold_chunks_remapped.jsonl"
COLLECTION = "thesis_v2_bge_m3"


def _norm(text: str) -> str:
    return re.sub(r"\s+", "", str(text or "").lower())


def _ngrams(text: str, n: int = 6) -> set[str]:
    t = _norm(text)
    return {t[i:i + n] for i in range(max(0, len(t) - n + 1))}


def load_current() -> Dict[str, Dict[str, Any]]:
    from app.core.vector_store import ChromaVectorStore

    store = ChromaVectorStore()
    col = store.get_or_create_collection(COLLECTION)
    got = col.get(include=["documents", "metadatas"])
    chunks: Dict[str, Dict[str, Any]] = {}
    for cid, text, meta in zip(got["ids"], got["documents"], got["metadatas"]):
        m = dict(meta or {})
        chunks[cid] = {"text": text or "", "meta": m}
    return chunks


def main() -> int:
    current = load_current()
    by_doc: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    sec_by_doc_title: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for cid, c in current.items():
        m = c["meta"]
        doc = str(m.get("doc_id") or "")
        title = str(m.get("section_title") or "")
        by_doc[doc].append({"chunk_id": cid, **c, "meta": m})
        sec_by_doc_title.setdefault((doc, title), {"section_id": m.get("section_id"),
                                                    "section_path": m.get("section_path")})

    old_rows = [json.loads(l) for l in OLD_GOLD.read_text(encoding="utf-8").splitlines() if l.strip()]
    out_rows: List[Dict[str, Any]] = []
    stats = {"rows": 0, "answerable": 0, "section_matched": 0, "chunk_matched": 0,
             "section_unmatched": [], "chunk_unmatched": []}

    for row in old_rows:
        new: Dict[str, Any] = dict(row)
        new["gold_section_ids"] = []
        new["gold_section_keys"] = []
        new["gold_chunk_ids"] = []
        new["gold_evidence"] = []
        new["remap"] = {"section": None, "chunk": None}

        if not row.get("answerable", True):
            out_rows.append(new)
            continue

        stats["rows"] += 1
        stats["answerable"] += 1
        evidence = row.get("gold_evidence") or []
        for ev in evidence:
            doc = str(ev.get("doc_id") or "")
            old_title = str(ev.get("section_title") or "")
            old_path = str(ev.get("section_path") or "")
            old_snippet = str(ev.get("snippet") or "")
            kws = ev.get("keywords") or []

            sec = sec_by_doc_title.get((doc, old_title))
            if sec is None:
                # 退而按 section_path 末段匹配
                tail = old_path.split(">")[-1].strip()
                for (d, t), s in sec_by_doc_title.items():
                    if d == doc and tail and tail in t:
                        sec, old_title = s, t
                        break

            # chunk 匹配：先在候选章节内，再退到全文档按 snippet 6-gram 覆盖率
            old_grams = _ngrams(old_snippet)

            def _score(c: Dict[str, Any]) -> float:
                cur_text = _norm(c["text"])
                kw_hit = sum(1 for k in kws if _norm(k) in cur_text)
                gram_cov = len(old_grams & _ngrams(c["text"])) / len(old_grams) if old_grams else 0.0
                return gram_cov + 0.25 * kw_hit

            pool = by_doc[doc]
            if sec is not None:
                pool = [c for c in pool if c["meta"].get("section_id") == sec["section_id"]]
            best: Tuple[float, str, Dict[str, Any]] = (-1.0, "", {})
            for c in pool:
                score = _score(c)
                if score > best[0]:
                    best = (score, c["chunk_id"], c)

            if sec is None:
                # 章节标题匹配不上：若 chunk 能在全文档命中，沿用其章节；否则记 unmatched
                if best[1] and best[0] >= 0.15:
                    sec = {"section_id": best[2]["meta"].get("section_id"),
                           "section_path": best[2]["meta"].get("section_path")}
                else:
                    stats["section_unmatched"].append(row["id"])
                    new["remap"]["section"] = "unmatched"
                    continue

            cur_sec_id = sec["section_id"]
            if cur_sec_id and f"{doc}::{cur_sec_id}" not in new["gold_section_keys"]:
                new["gold_section_ids"].append(cur_sec_id)
                new["gold_section_keys"].append(f"{doc}::{cur_sec_id}")
            stats["section_matched"] += 1

            if best[1] and best[0] >= 0.15:
                cm = best[2]["meta"]
                new["gold_chunk_ids"].append(best[1])
                new["gold_evidence"].append({
                    "doc_id": doc,
                    "chunk_id": best[1],
                    "page": cm.get("page") or cm.get("page_start"),
                    "section_id": cm.get("section_id"),
                    "section_title": cm.get("section_title"),
                    "section_path": cm.get("section_path"),
                    "snippet": re.sub(r"\s+", " ", best[2]["text"].strip())[:160],
                    "keywords": kws,
                })
                stats["chunk_matched"] += 1
                new["remap"]["chunk"] = "matched"
            else:
                # 章节保留，chunk gold 置空；evidence 用章节代表 chunk 留痕
                if candidates:
                    c = candidates[0]
                    new["gold_evidence"].append({
                        "doc_id": doc, "chunk_id": None,
                        "page": c["meta"].get("page") or c["meta"].get("page_start"),
                        "section_id": c["meta"].get("section_id"),
                        "section_title": c["meta"].get("section_title"),
                        "section_path": c["meta"].get("section_path"),
                        "snippet": re.sub(r"\s+", " ", c["text"].strip())[:160],
                        "keywords": kws,
                    })
                stats["chunk_unmatched"].append(row["id"])
                new["remap"]["chunk"] = "section_only"
        out_rows.append(new)

    OUT.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in out_rows) + "\n", encoding="utf-8")
    print("[remap] 写出", OUT)
    print(json.dumps({k: v for k, v in stats.items() if not isinstance(v, list)}, ensure_ascii=False))
    print("section_unmatched:", sorted(set(stats["section_unmatched"])))
    print("chunk_unmatched:", sorted(set(stats["chunk_unmatched"])))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
