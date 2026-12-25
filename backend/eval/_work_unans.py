# -*- coding: utf-8 -*-
import json, pathlib
rows = [json.loads(l) for l in pathlib.Path(r"F:\project\Wensu\backend\eval\results\recalibration_12\per_question.jsonl").read_text(encoding="utf-8").splitlines()]
u = [q for q in rows if not q["answerable"]]
print("unanswerable:", len(u))
for q in u:
    tops = [(round(c["score"],3), c["doc_id"][:8], c["section_title"][:18]) for c in q["ranked"][:3]]
    print(q["id"], "max=", q["max_score"], "tops=", tops)
