# -*- coding: utf-8 -*-
import sys, json
sys.path.insert(0, r"F:\project\Wensu\backend")
from app.core.vector_store import ChromaVectorStore
store = ChromaVectorStore()
col = store.get_or_create_collection("thesis_v2_bge_m3")
got = col.get(include=["metadatas"])
seen = {}
for cid, m in zip(got["ids"], got["metadatas"]):
    m = dict(m or {})
    if m.get("doc_id") in ("096ba8011944", "ac8fc396c78f"):
        seen.setdefault((m["doc_id"], m.get("section_id"), m.get("section_title")), m.get("section_path"))
for k, v in seen.items():
    print(k[0], "|", k[1], "|", k[2], "|", v)
