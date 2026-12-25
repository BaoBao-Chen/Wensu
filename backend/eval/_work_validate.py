# -*- coding: utf-8 -*-
import json, pathlib, sys
ROOT = pathlib.Path(r"F:\project\Wensu\backend\eval\datasets")
qa = [json.loads(l) for l in (ROOT / "eval_qa_scanned.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
gold = [json.loads(l) for l in (ROOT / "gold_chunks_scanned.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
dump = {j["chunk_id"]: j for j in (json.loads(l) for l in pathlib.Path(r"F:\project\Wensu\backend\eval\results\scanned_chunks_dump.jsonl").read_text(encoding="utf-8").splitlines() if l.strip())}
print("qa=", len(qa), "gold=", len(gold))
errs = []
for q, g in zip(qa, gold):
    assert q["id"] == g["id"]
    if q["answerable"]:
        if not g["gold_chunk_ids"]:
            errs.append(q["id"] + " no gold chunk")
        for cid in g["gold_chunk_ids"]:
            if cid not in dump:
                errs.append(q["id"] + " chunk missing in dump: " + cid)
            else:
                d = dump[cid]
                if d["doc_id"] != q["gold_doc_ids"][0]:
                    errs.append(q["id"] + " doc mismatch")
                if d["section_id"] not in g["gold_section_ids"]:
                    errs.append(q["id"] + " section missing: " + d["section_id"])
    else:
        if g["gold_chunk_ids"] or g["gold_evidence"]:
            errs.append(q["id"] + " unanswerable should have empty gold")
print("errors:", errs if errs else "none")
from collections import Counter
print(Counter(q["type"] for q in qa))
print("answerable:", sum(q["answerable"] for q in qa), "unanswerable:", sum(not q["answerable"] for q in qa))
# existing dataset untouched
old = (ROOT / "eval_qa.jsonl").read_text(encoding="utf-8").splitlines()
print("existing eval_qa.jsonl lines:", len(old))
