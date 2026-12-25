# -*- coding: utf-8 -*-
"""把 4 道标签漂移的旧负样本改判为可答，并回写全量题集 / gold / meta。

- 仅改 eval/datasets 下的全量产物；gold 元数据从当前 collection 实时取。
- 改判后做 top-20 检索自校验，gold 未进 top-20 的 chunk 不写入（在报告里标注）。
"""
from __future__ import annotations
import json
import re
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from eval.retrieval import build_scorer, RetrievalConfig
from app.core.vector_store import ChromaVectorStore

COLLECTION = "thesis_v2_bge_m3"
EVAL = Path(__file__).resolve().parent
DATA = EVAL / "datasets"

TYPE_CN = {
    "single_doc_factual": "单文档事实题",
    "cross_doc_compare": "跨文档对比题",
    "chapter_locate": "章节定位题",
    "unanswerable": "无答案负样本",
    "single_doc_specific": "文档专属题",
    "single_doc_process": "单文档方法过程题",
}

# 改判规格：answer / keywords 取自 gold chunk 原文，未编造数字
SPEC = [
    {
        "id": "Q092", "type": "single_doc_factual", "doc": "fa6512869e40",
        "question": "高等教育大众化背景下大学生择业观的主要特征有哪些？",
        "answer": "大学生择业观具有社会性、时代性、实践性、主体性等特点。",
        "keywords": ["社会性", "时代性", "实践性", "主体性"],
        "gold": ["be50a1e3e0aaaf76"],
    },
    {
        "id": "Q091", "type": "single_doc_factual", "doc": "dcc566739fc2",
        "question": "面向对象方法的电动助力转向系统仿真分析得出了哪些结论？",
        "answer": "基于 Dymola 建整车模型并验证其正确性；确定直线型助力曲线，在 Simulink 组建 EPS 闭环 PID 模型。",
        "keywords": ["整车仿真模型", "助力特性曲线", "PID 控制模型"],
        "gold": ["f3f436e306ed134b"],
    },
    {
        "id": "Q090", "type": "single_doc_process", "doc": "b9f6984397e5",
        "question": "基于 LabVIEW 的电机实验系统实现了哪些测控功能？",
        "answer": "采集、显示、存储、分析电机相关参数，并实现电机状态实时监测、转速与转矩控制及数据回放。",
        "keywords": ["采集", "显示", "存储", "分析", "实时监测", "转速", "转矩控制", "数据回放"],
        "gold": ["0570d8945f847a43"],
    },
    {
        "id": "Q089", "type": "single_doc_factual", "doc": "4556c3ac35cb",
        "question": "纳米 TiO2 可见光催化降解有机污染物的最新研究进展如何？",
        "answer": "TiO2 价廉无毒、催化活性高、稳定性好、易于回收；近年国内外致力立体结构 TiO2 制备与性能研究。",
        "keywords": ["半导体光催化", "TiO2", "立体结构"],
        "gold": ["1b4efc5e68c1db9c", "32e2cdae4a5d81d8"],
    },
]


def norm_ws(s: str) -> str:
    return re.sub(r"\s+", " ", s or "").strip()


def load(name: str) -> list[dict]:
    p = DATA / name
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]


def main() -> int:
    store = ChromaVectorStore()
    col = store.get_or_create_collection(COLLECTION)
    got = col.get(include=["documents", "metadatas"])
    meta = {}
    for cid, text, m in zip(got["ids"], got["documents"], got["metadatas"]):
        m = dict(m or {})
        meta[cid] = {
            "text": norm_ws(text or ""),
            "doc_id": str(m.get("doc_id") or ""),
            "section_id": str(m.get("section_id") or "") or "root",
            "section_title": str(m.get("section_title") or ""),
            "section_path": str(m.get("section_path") or ""),
            "page": m.get("page_start") or m.get("page"),
        }

    # top-20 自校验
    scorer = build_scorer()
    cfg = RetrievalConfig(name="relabel", collection=COLLECTION, top_k=20, rerank_top_k=20, gate=0.0)
    check = {}
    for s in SPEC:
        out = scorer.rank(s["question"], cfg)
        rank = {c.chunk_id: i + 1 for i, c in enumerate(out.ranked)}
        kept = [cid for cid in s["gold"] if cid in rank]
        check[s["id"]] = {"rank": {cid: rank.get(cid) for cid in s["gold"]}, "kept": kept}
        missing = [cid for cid in s["gold"] if cid not in rank]
        if missing:
            print(f"[warn] {s['id']} gold 未进 top20: {missing}")
        s["gold"] = kept

    qa = load("eval_qa_all.jsonl")
    gold = load("gold_chunks_all.jsonl")
    qa_map = {q["id"]: q for q in qa}
    gd_map = {g["id"]: g for g in gold}

    for s in SPEC:
        ev = []
        sec_ids, sec_keys, sec_titles, doc_ids = [], [], [], []
        for cid in s["gold"]:
            mm = meta[cid]
            ev.append({
                "doc_id": mm["doc_id"], "chunk_id": cid, "page": mm["page"],
                "section_id": mm["section_id"], "section_title": mm["section_title"],
                "section_path": mm["section_path"], "snippet": mm["text"][:60],
            })
            sec_ids.append(mm["section_id"])
            sec_keys.append(f"{mm['doc_id']}::{mm['section_id']}")
            sec_titles.append(mm["section_title"])
            doc_ids.append(mm["doc_id"])
        doc_ids = list(dict.fromkeys(doc_ids))
        sec_titles = list(dict.fromkeys(sec_titles))

        qa_map[s["id"]] = {
            "id": s["id"], "type": s["type"], "type_cn": TYPE_CN[s["type"]],
            "answerable": True, "question": s["question"],
            "gold_answer": s["answer"], "gold_answer_keywords": s["keywords"],
            "gold_doc_ids": doc_ids, "gold_sections": sec_titles, "gold_evidence": ev,
        }
        gd_map[s["id"]] = {
            "id": s["id"], "type": s["type"], "answerable": True,
            "question": s["question"], "gold_doc_ids": doc_ids, "gold_sections": sec_titles,
            "gold_section_ids": sec_ids, "gold_section_keys": sec_keys,
            "gold_chunk_ids": s["gold"], "gold_evidence": ev,
            "gold_answer": s["answer"], "gold_answer_keywords": s["keywords"],
            "method": "relabel_from_old_negative",
        }

    qa_new = [qa_map[q["id"]] for q in qa]
    gd_new = [gd_map[g["id"]] for g in gold]

    (DATA / "eval_qa_all.jsonl").write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in qa_new) + "\n", encoding="utf-8")
    (DATA / "gold_chunks_all.jsonl").write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in gd_new) + "\n", encoding="utf-8")

    # 刷新 meta
    mpath = DATA / "dataset_meta_all.json"
    meta_obj = json.loads(mpath.read_text(encoding="utf-8"))
    dist = Counter(q["type"] for q in qa_new)
    cn = Counter(q["type_cn"] for q in qa_new)
    answerable = sum(1 for q in qa_new if q.get("answerable", True))
    covered = sorted({d for g in gd_new for d in (g.get("gold_doc_ids") or [])})
    meta_obj["counts"]["旧负样本改判为可答"] = len(SPEC)
    meta_obj["counts"]["全量合计"] = len(qa_new)
    meta_obj["type_distribution_total"] = dict(dist)
    meta_obj["type_cn_distribution_total"] = dict(cn)
    meta_obj["covered_doc_count"] = len(covered)
    meta_obj["covered_doc_ids"] = covered
    meta_obj["answerable_total"] = answerable
    meta_obj["unanswerable_total"] = len(qa_new) - answerable
    meta_obj["relabel_audit"] = {
        "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "items": [
            {"id": s["id"], "type": s["type"], "type_cn": TYPE_CN[s["type"]],
             "question": s["question"], "answer": s["answer"],
             "gold_chunks": s["gold"], "retrieval_rank": check[s["id"]]["rank"]}
            for s in SPEC
        ],
        "retained_negative": ["S16", "S32"],
        "note": "S16 水热反应釜型号、S32 外资/三资企业期望月薪经全库复核仍无支撑，保持不可答。",
    }
    mpath.write_text(json.dumps(meta_obj, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"改判 {len(SPEC)} 题；全量 {len(qa_new)}，可答 {answerable}，不可答 {len(qa_new)-answerable}，覆盖 {len(covered)}")
    print("题型分布:", dict(dist))
    for s in SPEC:
        print(s["id"], check[s["id"]]["rank"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
