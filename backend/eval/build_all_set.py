# -*- coding: utf-8 -*-
"""合并产出统一全量题集与 gold，并生成 meta。

输入（均为已就绪 / 已自校验产物）：
- datasets/eval_qa.jsonl + gold_chunks_remapped.jsonl（旧常规 104 题，gold 已重映射到当前索引）
- datasets/eval_qa_scanned.jsonl + gold_chunks_scanned.jsonl（扫描件 32 题）
- eval/new_qa_spec.py（新增题规格 + DROPPED）
- eval/_work_newqa_resolved.json（离线解析结果）
- eval/_work_retrieval_report.json（top-20 检索自校验结果）

输出：
- datasets/eval_qa_all.jsonl
- datasets/gold_chunks_all.jsonl
- datasets/dataset_meta_all.json
"""
from __future__ import annotations
import json
import re
import sys
from collections import Counter, OrderedDict
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.core.vector_store import ChromaVectorStore  # noqa: E402
from eval.new_qa_spec import NEW_QA, DROPPED, DOCS, TYPE_CN  # noqa: E402

COLLECTION = "thesis_v2_bge_m3"
EVAL = Path(__file__).resolve().parent
DATA = EVAL / "datasets"
SOURCE_TAG = "authored_new_cluster"


def load_jsonl(name: str) -> list[dict]:
    p = DATA / name
    if not p.exists():
        return []
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]


def norm_ws(s: str) -> str:
    return re.sub(r"\s+", " ", s or "").strip()


def snippet60(text: str) -> str:
    t = norm_ws(text)
    return t[:60]


def main() -> int:
    qa_old = load_jsonl("eval_qa.jsonl")
    gold_old = load_jsonl("gold_chunks_remapped.jsonl")
    qa_scan = load_jsonl("eval_qa_scanned.jsonl")
    gold_scan = load_jsonl("gold_chunks_scanned.jsonl")

    resolved = {q["id"]: q for q in json.loads(
        (EVAL / "_work_newqa_resolved.json").read_text(encoding="utf-8"))}
    report = {r["id"]: r for r in json.loads(
        (EVAL / "_work_retrieval_report.json").read_text(encoding="utf-8"))}
    dropped_ids = {d["id"] for d in DROPPED}

    # 当前索引元数据：chunk_id -> meta
    store = ChromaVectorStore()
    col = store.get_or_create_collection(COLLECTION)
    got = col.get(include=["documents", "metadatas"])
    meta: dict[str, dict] = {}
    for cid, text, m in zip(got["ids"], got["documents"], got["metadatas"]):
        m = dict(m or {})
        meta[cid] = {
            "text": (text or "").strip(),
            "doc_id": str(m.get("doc_id") or ""),
            "section_id": str(m.get("section_id") or "") or "root",
            "section_title": str(m.get("section_title") or ""),
            "section_path": str(m.get("section_path") or ""),
            "page": m.get("page") or m.get("page_start"),
        }

    # ---------- 1) 组装全量 QA ----------
    qa_all: list[dict] = []
    gold_all: list[dict] = []

    def attach_old(qa_rows: list[dict], gold_rows: list[dict]) -> None:
        gmap = {g["id"]: g for g in gold_rows}
        for q in qa_rows:
            g = gmap[q["id"]]
            row = dict(q)
            # QA 内嵌 evidence 对齐到当前索引的 gold（remapped / scanned）
            row["gold_evidence"] = g.get("gold_evidence", [])
            row["gold_doc_ids"] = g.get("gold_doc_ids", [])
            row["gold_sections"] = g.get("gold_sections", [])
            qa_all.append(row)
            gold_all.append(dict(g))

    attach_old(qa_old, gold_old)
    attach_old(qa_scan, gold_scan)

    # ---------- 2) 新增题（仅保留检索自校验通过者） ----------
    accepted_new: list[dict] = []
    rejected_new: list[dict] = [dict(d) for d in DROPPED]
    for spec in NEW_QA:
        nid = spec["id"]
        if nid in dropped_ids:
            rejected_new.append({"id": nid, "type": spec["type"], "reason": next(
                d["reason"] for d in DROPPED if d["id"] == nid)})
            continue
        rep = report.get(nid)
        if rep is None or not rep["pass"]:
            rejected_new.append({"id": nid, "type": spec["type"],
                                 "reason": f"检索自校验未通过：{(rep or {}).get('detail', '无报告')}"})
            continue

        if not spec["answerable"]:
            qa_all.append({
                "id": nid, "type": spec["type"], "type_cn": TYPE_CN[spec["type"]],
                "answerable": False, "question": spec["question"],
                "gold_answer": "", "gold_answer_keywords": [],
                "gold_doc_ids": [], "gold_sections": [], "gold_evidence": [],
                "source": SOURCE_TAG,
            })
            gold_all.append({
                "id": nid, "type": spec["type"], "answerable": False,
                "question": spec["question"],
                "gold_doc_ids": [], "gold_sections": [], "gold_section_ids": [],
                "gold_section_keys": [], "gold_chunk_ids": [], "gold_evidence": [],
                "gold_answer": "", "gold_answer_keywords": [],
                "method": "direct_chunk_id_from_real_collection",
                "remap": {"section": None, "chunk": None},
            })
            accepted_new.append(spec)
            continue

        # 可答题：按解析结果组装 gold
        resolved_q = resolved[nid]
        ev, chunk_ids, sec_ids, sec_keys, sec_titles, doc_ids = [], [], [], [], [], []
        for r in resolved_q["resolved"]:
            cid = r["chunk_id"]
            mm = meta.get(cid)
            if mm is None:
                raise SystemExit(f"新增题 {nid} gold chunk {cid} 不在当前索引")
            ev.append({
                "doc_id": mm["doc_id"], "chunk_id": cid, "page": mm["page"],
                "section_id": mm["section_id"], "section_title": mm["section_title"],
                "section_path": mm["section_path"], "snippet": snippet60(mm["text"]),
            })
            chunk_ids.append(cid)
            sec_ids.append(mm["section_id"])
            sec_keys.append(f"{mm['doc_id']}::{mm['section_id']}")
            sec_titles.append(mm["section_title"])
            doc_ids.append(mm["doc_id"])
        doc_ids = list(OrderedDict.fromkeys(doc_ids))
        sec_titles = list(OrderedDict.fromkeys(sec_titles))

        qa_all.append({
            "id": nid, "type": spec["type"], "type_cn": TYPE_CN[spec["type"]],
            "answerable": True, "question": spec["question"],
            "gold_answer": spec["answer"], "gold_answer_keywords": spec["keywords"],
            "gold_doc_ids": doc_ids, "gold_sections": sec_titles,
            "gold_evidence": ev, "source": SOURCE_TAG,
        })
        gold_all.append({
            "id": nid, "type": spec["type"], "answerable": True,
            "question": spec["question"],
            "gold_doc_ids": doc_ids, "gold_sections": sec_titles,
            "gold_section_ids": sec_ids, "gold_section_keys": sec_keys,
            "gold_chunk_ids": chunk_ids, "gold_evidence": ev,
            "gold_answer": spec["answer"], "gold_answer_keywords": spec["keywords"],
            "method": "direct_chunk_id_from_real_collection",
            "remap": {"section": None, "chunk": None},
        })
        accepted_new.append(spec)

    # ---------- 3) 落盘 ----------
    qa_all.sort(key=lambda r: r["id"])
    gold_all.sort(key=lambda r: r["id"])

    with open(DATA / "eval_qa_all.jsonl", "w", encoding="utf-8") as fp:
        for r in qa_all:
            fp.write(json.dumps(r, ensure_ascii=False) + "\n")
    with open(DATA / "gold_chunks_all.jsonl", "w", encoding="utf-8") as fp:
        for r in gold_all:
            fp.write(json.dumps(r, ensure_ascii=False) + "\n")

    # ---------- 4) 统计 meta ----------
    type_dist = Counter(r["type"] for r in qa_all)
    typecn_dist = Counter(r["type_cn"] for r in qa_all)
    new_type_dist = Counter(r["type"] for r in accepted_new)
    covered_docs = sorted({d for g in gold_all for d in (g.get("gold_doc_ids") or [])})
    # 文档名映射
    doc_names = {}
    for cid, text, m in zip(got["ids"], got["documents"], got["metadatas"]):
        m = dict(m or {})
        doc_names[str(m.get("doc_id") or "")] = str(m.get("filename") or "")

    THESIS_DOCS = {"ce4fba161a56", "2faa674a3db9", "3627f17e9432", "2f968d22167d",
                   "677f42042981", "62b976e8f6ae", "c4f7e47255b5"}
    OTHER_DOCS = {"b83c968d73eb"}
    new_cluster = {
        "心理学期刊单文档事实题": [q["id"] for q in accepted_new
                              if q["docs"] and q["type"] == "single_doc_factual"
                              and q["docs"][0] not in THESIS_DOCS and q["docs"][0] not in OTHER_DOCS],
        "学位论文题（事实+定位）": [q["id"] for q in accepted_new
                            if q["docs"] and q["docs"][0] in THESIS_DOCS
                            and q["type"] in ("single_doc_factual", "chapter_locate")],
        "其他缺口补充题（机械工程）": [q["id"] for q in accepted_new
                              if q["docs"] and q["docs"][0] in OTHER_DOCS],
        "同簇对比题": [q["id"] for q in accepted_new if q["type"] == "cross_doc_compare"],
        "跨学科负样本题": [q["id"] for q in accepted_new if q["type"] == "unanswerable"],
    }

    meta = {
        "built_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "collection": COLLECTION,
        "collection_stats": {"documents": len(doc_names), "chunks": len(got["ids"])},
        "counts": {
            "旧常规题_eval_qa.jsonl": len(qa_old),
            "旧扫描件_eval_qa_scanned.jsonl": len(qa_scan),
            "新增题_accepted": len(accepted_new),
            "全量合计": len(qa_all),
            "新增题_rejected": len(rejected_new),
        },
        "type_distribution_total": dict(type_dist),
        "type_cn_distribution_total": dict(typecn_dist),
        "type_distribution_new": dict(new_type_dist),
        "covered_doc_count": len(covered_docs),
        "covered_doc_ids": covered_docs,
        "covered_doc_names": {d: doc_names.get(d, "") for d in covered_docs},
        "new_cluster": new_cluster,
        "rejected_new": rejected_new,
        "gold_length_policy": {
            "answer_cap": "新增题 gold_answer 文本 ≤60 字（可缩写，不得编造数字）",
            "evidence_snippet_cap": "新增题 gold_evidence.snippet 截取 chunk 正文前 60 字",
            "note": "旧题保留原有 evidence 长度；长度上限约束仅作用于本次新增题。",
        },
        "schema_note": "新增题在既有字段外增加 source 字段，取值为 " + SOURCE_TAG + "；其余字段与既有 eval_qa.jsonl / gold 文件一致。",
    }
    (DATA / "dataset_meta_all.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")

    # ---------- 5) 控制台小结 ----------
    print(f"全量 QA={len(qa_all)}  gold={len(gold_all)}  新增 accepted={len(accepted_new)}  rejected={len(rejected_new)}")
    print("题型分布(全量):", dict(type_dist))
    print("题型分布(新增):", dict(new_type_dist))
    print("覆盖文档数:", len(covered_docs))
    for r in rejected_new:
        print("丢弃:", r["id"], r["type"], r["reason"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
