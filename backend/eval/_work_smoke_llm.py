# -*- coding: utf-8 -*-
import sys
sys.path.insert(0, r"F:\project\Wensu\backend")
from eval.runner import AnswerRunner
r = AnswerRunner()
ans = r.answer("三相异步电动机的额定功率是多少？", "thesis_v2_bge_m3")
print("no_context:", ans["no_context"], "refused_by:", ans["refused_by"], "latency:", ans["latency_ms"])
print("answer:", (ans["answer"] or "")[:300])
print("citations:", len(ans["citations"]))
