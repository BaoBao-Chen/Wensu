"""07 章节切块：按章节树切块（非纯滑动窗口），元数据含 页码 + 章节路径 + 段落序号。

切块口径：
- 输入：清洗后的行，跳过目录页/封面/声明；摘要/Abstract/参考文献/致谢作为伪一级章节保留。
- 段落：折行还原成完整段落；标题独立成块。
- 章节内贪心打包到 chunk_size；超长段落按句切；chunk_overlap 取上一块尾部。
- 表格/公式行：原样保留为段落块；图/表题注（图 x.x / Fig. / Table）归属当前章节。

输出：_out/chunking.json（含每篇 chunk 与汇总统计）
"""
from __future__ import annotations

import json
import pathlib
import re
from typing import List, Optional

import fitz

from lab_common import list_pdfs, normalize, percentile
from lab_pipeline import clean_lines, extract_lines, heading_level, mark_regions, toc_page_numbers

OUT = pathlib.Path(__file__).parent / "_out"
OUT.mkdir(parents=True, exist_ok=True)

CHUNK_SIZE = 500
CHUNK_OVERLAP = 50
MAX_LONG = 800  # 超长块阈值（字）

SENT_END = tuple("。！？!?…")
CLOSING = tuple("”’）)》」』】")
CAPTION_RE = re.compile(r"^(图|表|Fig\.|Figure|Table|Tabel)\s*\d", re.IGNORECASE)
SKIP_REGIONS = {"cover", "declaration", "toc"}


def ends_sentence(s: str) -> bool:
    t = s.rstrip()
    while t and t[-1] in CLOSING:
        t = t[:-1].rstrip()
    return bool(t) and t.endswith(SENT_END)


REF_ENTRY_RE = re.compile(r"^\[\d+\]")


def assemble_paragraphs(lines, body_size: float) -> List[dict]:
    """行 → 段落（标题 + 正文段落），带页码/字号/章节候选。"""
    paras: List[dict] = []
    buf: Optional[dict] = None
    for ln in lines:
        lvl = heading_level(ln.text, ln.size, body_size)
        if lvl:
            if buf:
                paras.append(buf)
                buf = None
            paras.append({"page": ln.page, "kind": "heading", "level": lvl,
                          "text": normalize(ln.text), "size": ln.size})
            continue
        text = normalize(ln.text)
        if not text:
            continue
        # 参考文献条目 [n] 另起段落
        new_ref = REF_ENTRY_RE.match(text)
        if buf is None:
            buf = {"page": ln.page, "kind": "paragraph", "text": text, "size": ln.size}
        elif new_ref:
            paras.append(buf)
            buf = {"page": ln.page, "kind": "paragraph", "text": text, "size": ln.size}
        elif not ends_sentence(buf["text"]):
            join = " " if buf["text"][-1].isascii() and text[0].isascii() and buf["text"][-1].isalnum() and text[0].isalnum() else ""
            buf["text"] = buf["text"] + join + text
        else:
            paras.append(buf)
            buf = {"page": ln.page, "kind": "paragraph", "text": text, "size": ln.size}
    if buf:
        paras.append(buf)
    return paras


def split_sentences(text: str) -> List[str]:
    # 中文句读 / 英文句点（后接空格+大写字母或引号）
    parts = re.split(r"(?<=[。！？!?…])|(?<=[.])(?=\s+[A-Z(\"'])", text)
    return [p for p in parts if p.strip()]


def chunk_paragraphs(paras: List[dict], section: dict, para_offset: int) -> List[dict]:
    """章节内贪心打包，返回 chunk 列表（带元数据）。"""
    chunks: List[dict] = []
    cur = ""
    cur_pages: List[int] = []
    cur_paras: List[int] = []
    hard_cut = 0

    def flush():
        nonlocal cur, cur_pages, cur_paras, hard_cut
        if not cur.strip():
            return
        chunks.append({
            "text": cur.strip(),
            "page": cur_pages[0],
            "pages": sorted(set(cur_pages)),
            "section_id": section["section_id"],
            "section_path": section["path"],
            "para_index_start": cur_paras[0] + para_offset,
            "para_index_end": cur_paras[-1] + para_offset,
        })
        if not ends_sentence(cur):
            hard_cut += 1
        cur, cur_pages, cur_paras = "", [], []

    for p in paras:
        if p["kind"] == "heading":
            flush()
            continue
        text = p["text"]
        if len(cur) + len(text) <= CHUNK_SIZE:
            cur = cur + ("" if not cur else "") + text
            cur_pages.append(p["page"])
            cur_paras.append(p["para_index"])
        else:
            if cur:
                flush()
            # 超长段落按句切
            if len(text) <= CHUNK_SIZE:
                cur, cur_pages, cur_paras = text, [p["page"]], [p["para_index"]]
            else:
                for sent in split_sentences(text):
                    if len(cur) + len(sent) <= CHUNK_SIZE:
                        cur += sent
                        cur_pages.append(p["page"])
                        cur_paras.append(p["para_index"])
                    else:
                        flush()
                        cur, cur_pages, cur_paras = sent, [p["page"]], [p["para_index"]]
    flush()
    # overlap：给非首块补上前一块尾部
    for i, ch in enumerate(chunks):
        ch["chunk_index"] = i
        if i > 0 and CHUNK_OVERLAP > 0:
            tail = chunks[i - 1]["text"][-CHUNK_OVERLAP:]
            ch["text"] = tail + ch["text"]
            ch["overlap_chars"] = CHUNK_OVERLAP
    return chunks, hard_cut


def analyze(path: pathlib.Path) -> dict:
    lines, pages = extract_lines(path)
    regions = mark_regions(pages)
    toc_pages = set(toc_page_numbers(regions, pages))
    kept, _ = clean_lines(lines, len(pages))

    sizes = sorted(ln.size for ln in kept if len(ln.text) > 15 and ln.size > 0)
    body_size = sizes[len(sizes) // 2] if sizes else 0.0

    # 跳过前置/目录页
    usable = [ln for ln in kept if ln.page not in toc_pages and regions[ln.page] not in SKIP_REGIONS]
    paras = assemble_paragraphs(usable, body_size)

    # 章节归属
    sections: List[dict] = []
    current: Optional[dict] = None
    para_no = 0
    for p in paras:
        para_no += 1
        p["para_index"] = para_no
        if p["kind"] == "heading":
            sid = f"s{len(sections)+1}"
            current = {"section_id": sid, "title": p["text"], "level": p["level"],
                       "path": p["text"], "paras": [], "page": p["page"]}
            sections.append(current)
        else:
            if current is None:
                current = {"section_id": "s0", "title": "(正文)", "level": 1,
                           "path": "(正文)", "paras": [], "page": p["page"]}
                sections.append(current)
            current["paras"].append(p)

    all_chunks: List[dict] = []
    hard_cut_total = 0
    para_split = 0
    for sec in sections:
        if not sec["paras"]:
            continue
        sec["path"] = sec["title"]
        chunks, hc = chunk_paragraphs(sec["paras"], sec, 0)
        hard_cut_total += hc
        # 统计被切开的段落
        para_split += sum(1 for c in chunks for _ in [0] if c["para_index_start"] != c["para_index_end"])
        for c in chunks:
            c["source"] = path.name
            all_chunks.append(c)

    # 校验：chunk 不得落在目录页；必备元数据不得缺失
    toc_leak = sorted({c["page"] for c in all_chunks if c["page"] in toc_pages})
    meta_required = ("page", "section_path", "section_id", "para_index_start", "para_index_end")
    meta_missing = [k for c in all_chunks for k in meta_required if k not in c]

    lengths = sorted(len(c["text"]) for c in all_chunks)
    n = len(lengths)
    rec = {
        "file": path.name,
        "pages": len(pages),
        "section_count": len([s for s in sections if s["paras"]]),
        "chunk_count": n,
        "para_count": para_no,
        "toc_pages": sorted(toc_pages),
        "toc_leak_pages": toc_leak,
        "toc_excluded_ok": not toc_leak,
        "metadata_missing": sorted(set(meta_missing)),
        "length": {
            "mean": round(sum(lengths) / n, 1) if n else 0,
            "p50": round(percentile(lengths, 50), 1),
            "p90": round(percentile(lengths, 90), 1),
            "max": lengths[-1] if lengths else 0,
        },
        "long_chunk_ratio": round(sum(1 for x in lengths if x > MAX_LONG) / n, 4) if n else 0,
        "hard_cut_chunks": hard_cut_total,
        "hard_cut_ratio": round(hard_cut_total / n, 4) if n else 0,
        "chunks": all_chunks,
    }
    return rec


def main() -> dict:
    docs = []
    for f in list_pdfs():
        with fitz.open(str(f)) as doc:
            total = sum(len(doc[i].get_text("text").strip()) for i in range(doc.page_count))
        if total <= 5:
            docs.append({"file": f.name, "scanned": True, "chunk_count": 0,
                         "note": "扫描件，切块待 OCR 后进行"})
            continue
        rec = analyze(f)
        docs.append(rec)
        print(f"{f.name[:34]} chunks={rec['chunk_count']} 中位={rec['length']['p50']} "
              f"P90={rec['length']['p90']} 最长={rec['length']['max']} 超长={rec['long_chunk_ratio']}")

    # 汇总
    all_lengths = sorted(len(c["text"]) for d in docs if not d.get("scanned") for c in d["chunks"])
    total_chunks = sum(d["chunk_count"] for d in docs)
    agg = {
        "chunk_size": CHUNK_SIZE,
        "chunk_overlap": CHUNK_OVERLAP,
        "total_chunks": total_chunks,
        "docs_with_text": sum(1 for d in docs if not d.get("scanned")),
        "length": {
            "mean": round(sum(all_lengths) / len(all_lengths), 1) if all_lengths else 0,
            "p50": round(percentile(all_lengths, 50), 1),
            "p90": round(percentile(all_lengths, 90), 1),
            "max": all_lengths[-1] if all_lengths else 0,
        },
        "long_chunk_ratio": round(sum(1 for x in all_lengths if x > MAX_LONG) / len(all_lengths), 4),
        "hard_cut_ratio": round(sum(d["hard_cut_chunks"] for d in docs if not d.get("scanned")) / total_chunks, 4),
    }
    result = {"docs": docs, "aggregate": agg}
    (OUT / "chunking.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"chunking": result}


if __name__ == "__main__":
    main()
