"""parse_lab 公共模块：路径、正则、文本归一化、PDF 行级抽取。

本目录全部脚本只做实测，不修改仓库既有业务代码。
解释器：F:\\project\\smartkb-rag\\.venv\\Scripts\\python.exe (Python 3.10, numpy 1.26.4)
"""
from __future__ import annotations

import re
import unicodedata
from pathlib import Path
from typing import Dict, List, Tuple

# ---- 路径 ----
CORPUS_DIR = Path(r"F:\project\Wensu\backend\data\corpus\theses")
LAB_DIR = Path(r"F:\project\Wensu\backend\scripts\parse_lab")
# 交付统计/报告目录（草稿，由编排方合并进正式选型文档）
DELIVER_DIR = Path(r"C:\Users\21372\Desktop\珲\二次选型\实测")

# ---- 正则 ----
# 第X章 / 第X篇（"部分" 不算章节）
CHAPTER_RE = re.compile(r"^第\s*[0-9一二三四五六七八九十百零]+\s*[章篇](?!分)\s*[、.:：]?\s*\S*")
CHAPTER_NUM_RE = re.compile(r"^第\s*[0-9一二三四五六七八九十百零]+\s*[章篇](?!分)")
# 1.1 / 1.1.1（兼容 §2.1）
SEC_NUM_RE = re.compile(r"^§?\s*(\d{1,2}(?:\.\d{1,2}){1,3})[\s、.．]+(\S.*)")
# 顶级编号：1 绪论 / 2 大学生…（不带点）
TOP_NUM_RE = re.compile(r"^(\d{1,2})[\s、.．]+(\S.*)")
# 特殊板块
SPECIAL_RE = re.compile(
    r"^(摘\s*要|Abstract|ABSTRACT|Key\s*words|KEY\s*WORDS|关\s*键\s*词|"
    r"目\s*录|参考文献|References|REFERENCES|致\s*谢|Acknowledg\w*|"
    r"附\s*录|Appendix|攻读[\s\S]{0,12}(?:论文|成果|研究成果))",
    re.IGNORECASE,
)
# 目录引导线（点线 / 虚线）
TOC_LEADER_RE = re.compile(r"[.．·…•·‥]{3,}|—{3,}|-{3,}")
# 页码行
PAGE_NO_RE = re.compile(
    r"^\s*(?:[-—–]\s*)?\d{1,4}(?:\s*[-—–])?\s*$"
    r"|^\s*第\s*\d{1,4}\s*页(?:\s*[/／]\s*共?\s*\d{1,4}\s*页)?\s*$"
    r"|^\s*\d{1,4}\s*[/／]\s*\d{1,4}\s*$"
)
# 常见页眉字样
HEADER_HINT_RE = re.compile(r"中北大学.*(学位论文|硕士|本科|毕业论文)")


def normalize(text: str) -> str:
    """全角/零宽/控制字符归一，行内多空格压缩，去首尾空白。"""
    if not text:
        return ""
    text = text.replace("\u3000", " ").replace("\xa0", " ")
    text = "".join(
        ch for ch in text if ch in "\n\t" or not unicodedata.category(ch).startswith("C")
    )
    lines = [re.sub(r"[ \t]{2,}", " ", ln).rstrip() for ln in text.splitlines()]
    out: List[str] = []
    blank = 0
    for ln in lines:
        if ln.strip():
            blank = 0
            out.append(ln.strip())
        else:
            blank += 1
            if blank <= 1:
                out.append("")
    return "\n".join(out).strip()


def list_pdfs() -> List[Path]:
    return sorted(CORPUS_DIR.glob("*.pdf"))


def fitz_page_text(doc, i: int) -> str:
    return doc[i].get_text("text")


def is_scanned_fitz(path: Path, sample_all: bool = True) -> Tuple[bool, int]:
    """用 fitz 抽全文字符数判定纯图 PDF；返回 (是否扫描件, 字符总数)。"""
    import fitz

    total = 0
    with fitz.open(str(path)) as doc:
        rng = range(doc.page_count) if sample_all else range(min(5, doc.page_count))
        for i in rng:
            total += len(doc[i].get_text("text").strip())
    return total <= 5, total


def lines_from_fitz(path: Path) -> List[Dict]:
    """逐页抽行：返回 [{page, text, size, top}]，字号/坐标取首个 block 行。"""
    import fitz

    pages: List[Dict] = []
    with fitz.open(str(path)) as doc:
        for pno, page in enumerate(doc, start=1):
            raw = page.get_text("dict")
            rows: List[Tuple[float, float, str]] = []
            for block in raw.get("blocks", []):
                for line in block.get("lines", []) or []:
                    spans = line.get("spans", []) or []
                    if not spans:
                        continue
                    text = "".join(s.get("text", "") for s in spans).strip()
                    if not text:
                        continue
                    size = max(float(s.get("size", 0)) for s in spans)
                    top = float(line.get("bbox", [0, 0, 0, 0])[1])
                    rows.append((top, size, text))
            rows.sort(key=lambda r: r[0])
            for top, size, text in rows:
                pages.append({"page": pno, "text": text, "size": round(size, 1), "top": round(top, 1)})
    return pages


def cjk_count(text: str) -> int:
    return sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")


def percentile(sorted_vals: List[float], p: float) -> float:
    """sorted_vals 已升序；p∈[0,100]。"""
    if not sorted_vals:
        return 0.0
    k = (len(sorted_vals) - 1) * p / 100.0
    f = int(k)
    c = min(f + 1, len(sorted_vals) - 1)
    if f == c:
        return float(sorted_vals[f])
    return sorted_vals[f] + (sorted_vals[c] - sorted_vals[f]) * (k - f)
