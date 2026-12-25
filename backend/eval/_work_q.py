# -*- coding: utf-8 -*-
import json, pathlib
qa = {r["id"]: r for r in (json.loads(l) for l in pathlib.Path(r"F:\project\Wensu\backend\eval\datasets\eval_qa.jsonl").read_text(encoding="utf-8").splitlines())}
for qid in ["Q089", "Q090", "Q091", "Q092", "Q098", "Q088"]:
    r = qa[qid]
    print(qid, "|", r["question"])
