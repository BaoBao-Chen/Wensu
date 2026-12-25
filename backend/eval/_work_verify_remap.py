# -*- coding: utf-8 -*-
import sys, json, pathlib
sys.path.insert(0, r"F:\project\Wensu\backend")
from app.core.vector_store import ChromaVectorStore
store = ChromaVectorStore()
col = store.get_or_create_collection("thesis_v2_bge_m3")
got = col.get(include=["metadatas"])
cur = {cid: dict(m or {}) for cid, m in zip(got["ids"], got["metadatas"])}

remap = [json.loads(l) for l in pathlib.Path(r"F:\project\Wensu\backend\eval\datasets\gold_chunks_remapped.jsonl").read_text(encoding="utf-8").splitlines()]
bad = []
for r in remap:
    for cid in r["gold_chunk_ids"]:
        if cid not in cur:
            bad.append((r["id"], cid))
    for sk in r["gold_section_keys"]:
        doc, sid = sk.split("::", 1)
        if not any(m.get("section_id") == sid and m.get("doc_id") == doc for m in cur.values()):
            bad.append((r["id"], "section:" + sk))
print("remap rows:", len(remap), "bad refs:", bad[:10], "count:", len(bad))
# spot check Q005 Q011
for qid in ["Q005", "Q011", "Q014", "Q069"]:
    r = next(x for x in remap if x["id"] == qid)
    print(qid, r["gold_chunk_ids"][:2], r["gold_section_keys"][:2], r["remap"])
