# -*- coding: utf-8 -*-
import json, pathlib
p = pathlib.Path(r"F:\project\Wensu\backend\eval\results\recalibration_12\llm_side.json")
j = json.loads(p.read_text(encoding="utf-8"))
print("== metrics ==")
print(json.dumps(j["metrics"], ensure_ascii=False, indent=1))
rows = j["rows"]
print("rows:", len(rows))
# locate fields
if rows:
    print("keys:", list(rows[0].keys()))
una = [r for r in rows if not r.get("answerable")]
ans = [r for r in rows if r.get("answerable")]
print("\n== 不可答被答出（漏拒） ==")
for r in una:
    if r["refused_by"] == "none":
        print(" ", r["id"], "| type:", r["type"], "| refused_by:", r["refused_by"])
print("\n== 可答误拒 ==")
for r in ans:
    if r["refused_by"] != "none":
        print(" ", r["id"], "| by:", r["refused_by"], "| kw:", r["keyword_correct"])
print("\n== 可答关键词未命中（未拒） ==")
for r in ans:
    if not r["keyword_correct"] and r["refused_by"] == "none":
        print(" ", r["id"], "| type:", r["type"])
