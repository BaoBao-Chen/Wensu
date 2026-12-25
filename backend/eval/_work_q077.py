# -*- coding: utf-8 -*-
import json, pathlib
old = {r["id"]: r for r in (json.loads(l) for l in pathlib.Path(r"F:\project\Wensu\backend\eval\datasets\gold_chunks.jsonl").read_text(encoding="utf-8").splitlines())}
remap = {r["id"]: r for r in (json.loads(l) for l in pathlib.Path(r"F:\project\Wensu\backend\eval\datasets\gold_chunks_remapped.jsonl").read_text(encoding="utf-8").splitlines())}
for qid in ["Q077", "Q071", "Q074"]:
    o, n = old[qid], remap[qid]
    print("="*70)
    print(qid, o["question"])
    print("OLD gold:", o["gold_doc_ids"], o["gold_sections"], o["gold_chunk_ids"])
    for e in o["gold_evidence"]:
        print("  old ev:", e["section_title"], "|", e["snippet"][:80])
    print("NEW gold:", n["gold_doc_ids"], n["gold_sections"], n["gold_chunk_ids"])
    for e in n["gold_evidence"]:
        print("  new ev:", e["section_title"], "|", e["snippet"][:80])
