"""导出"章节定位类"人工裁决表（CSV，UTF-8 BOM，Excel 直接打开不乱码）。

数据来源（全部已落盘，不重新调用模型）：
- 判定与答案：backend/eval/results/dual_full193/dual_full193.jsonl
- 文档名与页码范围：Chroma collection 元数据（filename / page_start / page_end）

输出：C:/Users/21372/Desktop/珲/人工裁决/章节定位_人工裁决表.csv
"""

from __future__ import annotations

import csv
import json
from pathlib import Path

BASE = Path(__file__).resolve().parent
DUAL = BASE / "results" / "dual_full193" / "dual_full193.jsonl"
OUT_DIR = Path("C:/Users/21372/Desktop/珲/人工裁决")
OUT_CSV = OUT_DIR / "章节定位_人工裁决表.csv"
OUT_XLSX = OUT_DIR / "章节定位_人工裁决表.xlsx"

TARGET_BUCKET = "章节定位"
ANSWER_MAX = 200
SNIPPET_MAX = 60


def load_page_index() -> dict[tuple[str, str], tuple[str, int, int]]:
    """(doc_id, section_path) -> (filename, page_start, page_end)"""
    import chromadb

    client = chromadb.PersistentClient(path=str((BASE.parent / "data" / "chroma_db").resolve()))
    col = client.get_or_create_collection("thesis_v2_bge_m3")
    got = col.get(include=["metadatas"])
    idx: dict[tuple[str, str], tuple[str, int, int]] = {}
    for md in got["metadatas"]:
        key = (str(md.get("doc_id")), str(md.get("section_path") or md.get("section_title") or ""))
        if key in idx:
            continue
        try:
            ps = int(md.get("page_start") or md.get("page") or 0)
            pe = int(md.get("page_end") or ps)
        except (TypeError, ValueError):
            ps = pe = 0
        idx[key] = (str(md.get("filename") or ""), ps, pe)
    return idx


def trim(text: str, n: int) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= n else text[: n - 1] + "…"


def main() -> None:
    idx = load_page_index()
    rows = []
    for line in DUAL.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        if row.get("bucket") != TARGET_BUCKET:
            continue
        main_v = (row.get("main") or {}).get("verdicts") or []
        sec_v = (row.get("secondary") or {}).get("verdicts") or []
        evidence = []
        for cit in (row.get("citations") or [])[:2]:
            doc_id = str(cit.get("doc_id") or "")
            path = str(cit.get("section_path") or cit.get("section_title") or "")
            filename, ps, pe = idx.get((doc_id, path), (str(cit.get("doc_id") or ""), 0, 0))
            page = f"p.{ps}" if ps == pe else f"p.{ps}–{pe}"
            evidence.append(
                {
                    "doc": filename.replace(".pdf", "").replace(".docx", ""),
                    "page": page,
                    "snippet": trim(str(cit.get("text_snippet") or ""), SNIPPET_MAX),
                }
            )
        while len(evidence) < 2:
            evidence.append({"doc": "", "page": "", "snippet": ""})
        rows.append(
            {
                "题号": row.get("id"),
                "题型": TARGET_BUCKET,
                "问题": trim(str(row.get("question") or ""), 120),
                "模型答案(截200字)": trim(str(row.get("answer") or ""), ANSWER_MAX),
                "证据1_文档名": evidence[0]["doc"],
                "证据1_页码": evidence[0]["page"],
                "证据1_摘录(60字)": evidence[0]["snippet"],
                "证据2_文档名": evidence[1]["doc"],
                "证据2_页码": evidence[1]["page"],
                "证据2_摘录(60字)": evidence[1]["snippet"],
                "主评判定": main_v[0] if main_v else "",
                "副评判定": sec_v[0] if sec_v else "",
                "主副评是否一致": "一致" if (main_v and sec_v and main_v[0] == sec_v[0]) else "不一致",
                "人工判定(请填)": "",
                "备注": "",
            }
        )

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    header_lines = [
        "# 章节定位类人工裁决表：共 %d 题，预计 10–15 分钟标完。" % len(rows),
        "# 只填最后两列（人工判定 / 备注），其余列不要改动。人工判定只允许三种值：correct、partial、incorrect。",
        "# correct = 章节号与标题都对，且没有冲突性错述；partial = 核心标题对但缺层级信息，或答案含糊；incorrect = 答错章节、答非所问。",
        "# 判据补充：答案里多带了上级章节名或页码，只要核心章节正确，仍判 correct，可在备注写“多余细节”。",
        "# 主评（deepseek-flash）与副评（qwen4-max）是自动判定，仅作参考，不要被它左右；两列不一致的题正是最需要你判断的。",
        "# 证据列格式：文档名 | 页码 | 原文摘录（已截断到 60 字）。若证据与答案对不上，请在备注写明。",
        "# 留空表示“无法判断”，但请尽量给出结论；如有争议请在备注写一句理由。",
    ]
    fields = list(rows[0].keys())
    with OUT_CSV.open("w", encoding="utf-8-sig", newline="") as f:
        for line in header_lines:
            f.write(line + "\r\n")
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)

    # 附带一份带下拉校验的 xlsx（若 openpyxl 可用），方便不想手打的人
    try:
        from openpyxl import Workbook
        from openpyxl.styles import Font, PatternFill
        from openpyxl.worksheet.datavalidation import DataValidation

        wb = Workbook()
        ws = wb.active
        ws.title = "章节定位人工裁决"
        ws.append(["标注说明"] + header_lines)
        ws["A1"].font = Font(bold=True)
        ws.append([])
        ws.append(fields)
        head_row = ws.max_row
        for c in ws[head_row]:
            c.font = Font(bold=True)
            c.fill = PatternFill("solid", fgColor="EEE8DA")
        for r in rows:
            ws.append([r[k] for k in fields])
        dv = DataValidation(type="list", formula1='"correct,partial,incorrect"', allow_blank=True)
        ws.add_data_validation(dv)
        col_manual = fields.index("人工判定(请填)") + 1
        letter = ws.cell(row=head_row, column=col_manual).column_letter
        dv.add(f"{letter}{head_row+1}:{letter}{head_row+len(rows)}")
        widths = {
            "题号": 8, "题型": 10, "问题": 40, "模型答案(截200字)": 50,
            "证据1_文档名": 26, "证据1_页码": 8, "证据1_摘录(60字)": 34,
            "证据2_文档名": 26, "证据2_页码": 8, "证据2_摘录(60字)": 34,
            "主评判定": 10, "副评判定": 10, "主副评是否一致": 12,
            "人工判定(请填)": 14, "备注": 24,
        }
        for i, k in enumerate(fields, start=1):
            ws.column_dimensions[ws.cell(row=head_row, column=i).column_letter].width = widths.get(k, 14)
        ws.freeze_panes = ws.cell(row=head_row + 1, column=1)
        wb.save(OUT_XLSX)
        print(f"xlsx: {OUT_XLSX}")
    except ImportError:
        print("openpyxl 不可用，只输出 CSV")

    print(f"csv: {OUT_CSV}")
    print(f"rows: {len(rows)}")
    from collections import Counter

    print("主评分布:", dict(Counter(r["主评判定"] for r in rows)))
    print("副评分布:", dict(Counter(r["副评判定"] for r in rows)))
    print("不一致条数:", sum(1 for r in rows if r["主副评是否一致"] == "不一致"))


if __name__ == "__main__":
    main()