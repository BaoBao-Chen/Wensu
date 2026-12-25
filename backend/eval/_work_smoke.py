# -*- coding: utf-8 -*-
import time
from eval.retrieval import RetrievalConfig, build_scorer
t0 = time.perf_counter()
scorer = build_scorer("semantic")
print("build scorer ms=", round((time.perf_counter()-t0)*1000, 1))
cfg = RetrievalConfig(name="smoke", collection="thesis_v2_bge_m3", top_k=20, rerank_top_k=6, gate=0.0)
t0 = time.perf_counter()
out = scorer.rank("三相异步电动机的额定功率是多少", cfg)
print("rank ms=", round((time.perf_counter()-t0)*1000, 1), "candidates=", out.candidates, "model=", out.rerank_model, "degraded=", out.degraded)
for c in out.ranked[:5]:
    print(round(c.score, 3), c.doc_id[:8], c.section_title[:18], c.chunk_id[:10])
