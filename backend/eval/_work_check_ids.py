# -*- coding: utf-8 -*-
import json, pathlib, sys
sys.path.insert(0, r"F:\project\Wensu\backend")
from eval.gold import load_chunks
from app.core.vector_store import ChromaVectorStore

store = ChromaVectorStore()
chunks = load_chunks(store, "thesis_v2_bge_m3")
cur = [c for c in chunks if c["metadata"]["doc_id"] == "89d7aec50e42"]
print("current chunks in doc:", len(cur))
secs = {}
for c in cur:
    secs.setdefault(c["metadata"]["section_id"], c["metadata"]["section_title"])
for sid, title in list(secs.items())[:25]:
    print(sid, title)

gold = [json.loads(l) for l in pathlib.Path(r"F:\project\Wensu\backend\eval\datasets\gold_chunks.jsonl").read_text(encoding="utf-8").splitlines()]
g0 = next(g for g in gold if g["id"] == "Q005")
print("\nold gold Q005:", g0["gold_chunk_ids"], g0["gold_section_keys"], g0["gold_sections"])
old_ids = set(g0["gold_chunk_ids"])
cur_ids = {c["chunk_id"] for c in cur}
print("old gold chunk still in current collection:", old_ids & cur_ids)
# section title match
title = g0["gold_sections"][0]
for sid, t in secs.items():
    if t and title in t:
        print("current section matching title:", sid, t)
