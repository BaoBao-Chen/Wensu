# -*- coding: utf-8 -*-
import json, pathlib
bc = json.loads(pathlib.Path(r"F:\project\Wensu\backend\eval\results\scan_backcheck.json").read_text(encoding="utf-8"))
for qid in ["S02", "S09", "S14", "S21", "S27"]:
    b = next(x for x in bc if x["id"] == qid)
    print("="*70)
    print(qid, b["doc_id"], "status=", b["status"], "pages=", b["pages"])
    for e in b["evidences"]:
        print("  chunk:", e["chunk_id"], "page:", e["page"], "checked:", e["pages_checked"])
        print("  section:", e["section_path"])
        print("  tokens:", e["tokens"], "found_on:", e["token_page"])
