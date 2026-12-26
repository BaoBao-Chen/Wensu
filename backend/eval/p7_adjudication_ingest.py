"""把章节定位类人工裁决结果并入评测产物。

输入：人工裁决表 xlsx（含 `人工判定(请填)` 列）+ dual_full193.jsonl（含主评/副评）
输出：eval/manual_adjudication_27.json

约束：
- 只落 `{qid, bucket, main, secondary, human}`，不含题面、答案、证据摘录（摘录涉版权，不入库）
- xlsx / 含摘录的 csv 仅保留在工作区，不进公开仓

用法：
    python -m eval.p7_adjudication_ingest
"""
from __future__ import annotations

import json
from collections import Counter
from itertools import product
from pathlib import Path

import openpyxl

BACKEND = Path(__file__).resolve().parents[1]
XLSX = Path(r"C:\Users\21372\Desktop\珲\人工裁决\章节定位_人工裁决表.xlsx")
DUAL = BACKEND / "eval" / "results" / "dual_full193" / "dual_full193.jsonl"
OUT = BACKEND / "eval" / "manual_adjudication_27.json"

LABELS = ["correct", "partial", "incorrect"]


def norm(v) -> str:
    s = str(v or "").strip().lower()
    if s in {"correct", "partial", "incorrect"}:
        return s
    # 容忍中英文混写
    if s.startswith("corr") or s in {"正确", "对"}:
        return "correct"
    if s.startswith("part") or s in {"部分", "部分正确"}:
        return "partial"
    if s.startswith("incorr") or s in {"错误", "错"}:
        return "incorrect"
    return ""


def read_human() -> dict[str, str]:
    ws = openpyxl.load_workbook(XLSX).active
    header_row = None
    for idx, row in enumerate(ws.iter_rows(values_only=True), start=1):
        if row and str(row[0] or "").strip() == "题号":
            header_row = idx
            header = [str(c or "").strip() for c in row]
            break
    if header_row is None:
        raise SystemExit("未找到表头行（首列应为『题号』）")
    col_q = header.index("题号")
    col_h = next(i for i, h in enumerate(header) if h.startswith("人工判定"))
    out: dict[str, str] = {}
    for row in ws.iter_rows(min_row=header_row + 1, values_only=True):
        if not row:
            continue
        qid = str(row[col_q] or "").strip()
        if not qid:
            continue
        lab = norm(row[col_h])
        if lab:
            out[qid] = lab
    return out


def crosstab(pairs: list[tuple[str, str]]) -> dict:
    table = {a: {b: 0 for b in LABELS} for a in LABELS}
    for a, b in pairs:
        table[a][b] += 1
    return table


def main() -> None:
    human = read_human()
    rows = [json.loads(l) for l in DUAL.read_text(encoding="utf-8").splitlines() if l.strip()]
    bucket_rows = {r["id"]: r for r in rows if r.get("bucket") == "章节定位"}
    missing = sorted(set(bucket_rows) - set(human))
    extra = sorted(set(human) - set(bucket_rows))
    print(f"人工已填 {len(human)} 题；章节定位 bucket {len(bucket_rows)} 题")
    if missing:
        print(f"[warn] 未填人工判定：{missing}")
    if extra:
        print(f"[warn] 人工表里多出非章节定位题：{extra}")

    def label(block: dict) -> str:
        """取 pass1 判定为主标签；两 pass 不一致时记 pass1（与导出裁决表口径一致）。"""
        verdicts = block.get("verdicts") or []
        if not verdicts:
            return ""
        return norm(verdicts[0])

    items = []
    for qid in sorted(human):
        r = bucket_rows[qid]
        items.append(
            {
                "qid": qid,
                "bucket": r["bucket"],
                "main": label(r["main"]),
                "secondary": label(r["secondary"]),
                "human": human[qid],
                # 双 pass 自洽标记，便于追溯（pass1 == pass2）
                "main_self_consistent": r["main"].get("self_consistent"),
                "secondary_self_consistent": r["secondary"].get("self_consistent"),
            }
        )
    OUT.write_text(json.dumps(items, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    n = len(items)
    dist = Counter(i["human"] for i in items)
    print(f"\n人工判定分布：{dict(dist)}   n={n}")
    print(f"人工 strict correct = {dist['correct']}/{n} = {dist['correct']/n:.4f}")
    print(f"人工 宽松(非 incorrect) = {(n - dist['incorrect'])}/{n} = {(n-dist['incorrect'])/n:.4f}")

    for role in ("main", "secondary"):
        agree = sum(1 for i in items if i[role] == i["human"])
        tp = sum(1 for i in items if i[role] == "correct" and i["human"] == "correct")
        pred_pos = sum(1 for i in items if i[role] == "correct")
        gold_pos = dist["correct"]
        prec = tp / pred_pos if pred_pos else 0.0
        rec = tp / gold_pos if gold_pos else 0.0
        print(
            f"\n[{role}] 与人工一致 {agree}/{n} = {agree/n:.4f}；"
            f"判 correct 精确率 {prec:.4f}（{tp}/{pred_pos}）；召回 {rec:.4f}（{tp}/{gold_pos}）"
        )
        tab = crosstab([(i[role], i["human"]) for i in items])
        print("      human→   " + "  ".join(f"{b:>9}" for b in LABELS))
        for a in LABELS:
            print(f"  {a:>9} " + "  ".join(f"{tab[a][b]:>9}" for b in LABELS))
        strict = sum(1 for i in items if i[role] == "correct" and i["human"] == "partial")
        loose = sum(1 for i in items if i[role] == "partial" and i["human"] == "correct")
        print(f"      correct→partial {strict} 条；partial→correct {loose} 条")

    print(f"\n写出 {OUT}")


if __name__ == "__main__":
    main()