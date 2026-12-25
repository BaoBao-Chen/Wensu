# -*- coding: utf-8 -*-
import json, pathlib
old = {r["id"]: r for r in (json.loads(l) for l in pathlib.Path(r"F:\project\Wensu\backend\eval\datasets\gold_chunks.jsonl").read_text(encoding="utf-8").splitlines())}
for qid in ["Q011", "Q012", "Q013", "Q014", "Q069"]:
    r = old[qid]
    print("="*70)
    print(qid, r["type"], r["question"][:70])
    for ev in r["gold_evidence"]:
        print("  doc:", ev["doc_id"], "| title:", ev["section_title"], "| path:", ev["section_path"])
        print("  snippet:", ev["snippet"][:100])
