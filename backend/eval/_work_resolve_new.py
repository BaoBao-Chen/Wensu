# -*- coding: utf-8 -*-
"""离线解析新增题 gold：定位 chunk、校验关键词命中、答案/片段长度，输出报告。

不调用检索；检索自校验在 _work_retrieval_check.py。
"""
from __future__ import annotations
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.core.vector_store import ChromaVectorStore  # noqa: E402
from eval.new_qa_spec import NEW_QA, DOCS, TYPE_CN  # noqa: E402

COLLECTION = "thesis_v2_bge_m3"
HERE = Path(__file__).resolve().parent


def norm(s: str) -> str:
    return re.sub(r"\s+", "", s or "")


def main() -> int:
    store = ChromaVectorStore()
    col = store.get_or_create_collection(COLLECTION)
    got = col.get(include=["documents", "metadatas"])
    by_doc: dict[str, list[dict]] = {}
    cid_map: dict[str, dict] = {}
    for cid, text, meta in zip(got["ids"], got["documents"], got["metadatas"]):
        m = dict(meta or {})
        did = str(m.get("doc_id") or "")
        rec = {
            "chunk_id": cid,
            "doc_id": did,
            "text": (text or "").strip(),
            "page": m.get("page") or m.get("page_start"),
            "section_id": str(m.get("section_id") or "") or "root",
            "section_title": str(m.get("section_title") or ""),
            "section_path": str(m.get("section_path") or ""),
        }
        by_doc.setdefault(did, []).append(rec)
        cid_map[cid] = rec

    report = []
    problems = []
    for q in NEW_QA:
        entry = {"id": q["id"], "type": q["type"], "question": q["question"],
                 "answerable": q["answerable"], "ok": True, "issues": []}
        if not q["answerable"]:
            entry["gold"] = []
            report.append(entry)
            continue
        if len(q["answer"]) > 60:
            entry["ok"] = False
            entry["issues"].append(f"answer 超 60 字({len(q['answer'])})")
        gold = []
        for g in q["gold"]:
            did = g["doc_id"]
            rec = None
            if g.get("chunk_id"):
                rec = cid_map.get(g["chunk_id"])
                if rec is None:
                    entry["ok"] = False
                    entry["issues"].append(f"chunk {g['chunk_id']} 不存在")
            elif g.get("find_kw"):
                kws = g["find_kw"]
                for r in by_doc.get(did, []):
                    if all(k in norm(r["text"]) for k in kws):
                        rec = r
                        break
                if rec is None:
                    entry["ok"] = False
                    entry["issues"].append(f"find_kw {kws} 在 {did} 未命中")
            elif g.get("find_section"):
                kws = g["find_section"]
                for r in by_doc.get(did, []):
                    if all(k in norm(r["section_path"] + r["section_title"]) for k in kws):
                        rec = r
                        break
                if rec is None:
                    entry["ok"] = False
                    entry["issues"].append(f"find_section {kws} 在 {did} 未命中")
            if rec is not None:
                # 关键词命中校验：对比题按 side_kw 分侧校验，其余题用全量 keywords
                if q["type"] == "chapter_locate":
                    hay = norm(rec["section_path"] + rec["section_title"])
                else:
                    hay = norm(rec["text"])
                side_kw = g.get("side_kw") or q["keywords"]
                miss = [k for k in side_kw if k not in hay]
                if miss:
                    entry["ok"] = False
                    entry["issues"].append(f"关键词未命中 {miss} @ {rec['chunk_id']}")
                gold.append(rec)
                entry.setdefault("resolved", []).append({
                    "doc_id": did, "chunk_id": rec["chunk_id"],
                    "section_title": rec["section_title"], "section_path": rec["section_path"],
                    "text_head": rec["text"][:60],
                })
        # 对比题双侧检查
        if q["type"] == "cross_doc_compare":
            docs_in_gold = {r["doc_id"] for r in gold}
            if set(q["docs"]) - docs_in_gold:
                entry["ok"] = False
                entry["issues"].append(f"对比题缺侧 {set(q['docs']) - docs_in_gold}")
        entry["gold"] = gold
        report.append(entry)
        if not entry["ok"]:
            problems.append(entry)

    # 落盘解析结果（供构建脚本使用）
    out = []
    for q, e in zip(NEW_QA, report):
        out.append({**q, "resolved": e.get("resolved", []), "ok": e["ok"], "issues": e["issues"]})
    (HERE / "_work_newqa_resolved.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")

    n_ok = sum(1 for e in report if e["ok"])
    print(f"总数={len(report)}  通过={n_ok}  问题={len(problems)}")
    for e in problems:
        print(f"[{e['id']}] {e['issues']}")
        print(f"    Q: {e['question']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
