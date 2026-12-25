# -*- coding: utf-8 -*-
import json, pathlib
p = pathlib.Path(r"F:\project\Wensu\backend\eval\results\scanned_chunks_dump.jsonl")
rows = [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()]
for d in ["b9f6984397e5", "4556c3ac35cb", "dcc566739fc2", "fa6512869e40"]:
    print("====", d)
    for j in rows:
        if j["doc_id"] == d:
            t = j["text"].replace("\n", " ")[:55]
            print(f"{j['page_start']:>3} | {j['chunk_id'][:13]} | {j['section_title'][:20]:20} | {t}")
