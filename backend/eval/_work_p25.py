# -*- coding: utf-8 -*-
import json, pathlib
p = pathlib.Path(r"F:\project\Wensu\backend\eval\results\scanned_chunks_dump.jsonl")
for l in p.read_text(encoding="utf-8").splitlines():
    j = json.loads(l)
    if j["doc_id"] == "fa6512869e40" and j["page_start"] in (24, 25, 42, 43):
        print(j["chunk_id"], j["page_start"], j["section_title"], "|", j["text"][:80].replace("\n", " "))
