"""稳定性复核：S16 / S32 在答案层是否稳定被判为拒答（默认 temperature=0.3）。

只打真实 /api/chat，不花额外评测费以外的钱（2 题 × 3 次 = 6 次调用）。
"""

import json
import time

import httpx

QS = [
    ("S16", "本文采用水热法制备 TiO2 时使用的水热反应釜型号是哪一款？"),
    ("S32", "选择外资或三资企业的大学生，其平均期望月薪是多少？"),
]

REFUSAL_MARK = ("无法回答", "未提供", "没有提供", "无法确定", "资料中没有")

with httpx.Client(timeout=180.0) as client:
    for qid, q in QS:
        for i in range(3):
            t0 = time.perf_counter()
            r = client.post("http://127.0.0.1:8000/api/chat", json={"question": q})
            ms = (time.perf_counter() - t0) * 1000
            body = r.json()
            ans = body.get("answer") or ""
            head = ans[:60].replace("\n", " ")
            refused = any(m in ans[:40] for m in REFUSAL_MARK) if ans else None
            print(
                f"{qid} run{i+1} http={r.status_code} {ms:.0f}ms "
                f"refused_text={refused} refused_by={body.get('refused_by')} :: {head}"
            )
            time.sleep(1.0)