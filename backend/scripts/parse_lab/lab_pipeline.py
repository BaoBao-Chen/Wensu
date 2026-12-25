"""共享管线：fitz 行级抽取 → 噪声清洗 → 版面分流 → 标题识别。

被 04/05/06/07 脚本复用；只做实测，不接业务库。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import fitz

from lab_common import (
    CHAPTER_NUM_RE,
    CHAPTER_RE,
    PAGE_NO_RE,
    SEC_NUM_RE,
    SPECIAL_RE,
    TOP_NUM_RE,
    normalize,
)

# 罗马数字 Chapter I / Chapter Ⅱ / Ⅳ
CHAPTER_EN_RE = re.compile(
    r"^Chapter\s+[IVXLCDMⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩⅰⅱⅲⅳⅴⅵⅶⅷⅸⅹ]+\b\s*\S*", re.IGNORECASE
)
# 私有区/乱码字形（PDF 缺字常落到私有区）
PUA_RE = re.compile(r"[\ue000-\uf8ff]")
# 目录引导线（点线/划线/省略号点；正文句中省略号不会带行尾页码）
LEADER_RE = re.compile(r"[.．·‥•…—\-]{3,}")
# 目录条目行：引导线 + 行尾页码
TOC_ENTRY_RE = re.compile(r"[.．·‥•…—\-]{3,}.*\d+\s*$")
# 纯噪声行（只剩标点/空白/私有区）
JUST_NOISE_RE = re.compile(r"^[\s\W_]+$")

FRONT_MATTER_HINTS = {"目录", "contents", "list of figures", "list of tables", "插图目录", "附表目录"}


@dataclass
class Line:
    page: int
    text: str
    size: float
    top: float
    raw: str = ""


@dataclass
class CleanStats:
    before_chars: int = 0
    after_chars: int = 0
    removed: List[dict] = field(default_factory=list)
    header_lines: List[str] = field(default_factory=list)


def extract_lines(path: Path) -> Tuple[List[Line], Dict[int, dict]]:
    """逐页抽行，返回全部行 + 每页原始文本（供版面判定）。"""
    lines: List[Line] = []
    pages: Dict[int, dict] = {}
    with fitz.open(str(path)) as doc:
        for pno, page in enumerate(doc, start=1):
            raw = page.get_text("dict")
            rows: List[Tuple[float, float, str]] = []
            for block in raw.get("blocks", []):
                for ln in block.get("lines", []) or []:
                    spans = ln.get("spans", []) or []
                    if not spans:
                        continue
                    text = "".join(s.get("text", "") for s in spans).strip()
                    if not text:
                        continue
                    size = max(float(s.get("size", 0)) for s in spans)
                    top = float(ln.get("bbox", [0, 0, 0, 0])[1])
                    rows.append((top, size, text))
            rows.sort(key=lambda r: r[0])
            page_text = "\n".join(t for _, _, t in rows)
            pages[pno] = {"text": page_text, "n_lines": len(rows)}
            for top, size, text in rows:
                lines.append(Line(page=pno, text=text, size=size, top=top, raw=text))
    return lines, pages


def detect_header_footer(lines: List[Line], total_pages: int, ratio: float = 0.6) -> set:
    """跨页重复出现的短行 → 页眉/页脚/运行标题。"""
    counts: Dict[str, set] = {}
    for ln in lines:
        t = normalize(ln.text)
        if t and len(t) <= 40:
            counts.setdefault(t, set()).add(ln.page)
    threshold = max(3, int(total_pages * ratio))
    return {t for t, pages in counts.items() if len(pages) >= threshold}


def clean_lines(
    lines: List[Line], total_pages: int, drop_header: bool = True
) -> Tuple[List[Line], CleanStats]:
    """清洗：页眉/页脚/页码/私有区乱码/纯噪声行。返回保留行与统计。"""
    stats = CleanStats()
    header_set = detect_header_footer(lines, total_pages) if drop_header else set()
    stats.header_lines = sorted(header_set)

    kept: List[Line] = []
    for ln in lines:
        raw = ln.text
        text = normalize(PUA_RE.sub("", raw))
        stats.before_chars += len(normalize(raw))
        reason: Optional[str] = None
        if not text or JUST_NOISE_RE.match(text):
            reason = "纯噪声/缺字行"
        elif PAGE_NO_RE.match(text):
            reason = "页码行"
        elif text in header_set:
            reason = "跨页重复页眉/页脚"
        if reason:
            stats.removed.append({"page": ln.page, "text": raw[:60], "reason": reason})
            stats.after_chars += 0
            continue
        ln.text = text
        kept.append(ln)
        stats.after_chars += len(text)
    return kept, stats


# ---------- 版面分流 ----------

def classify_page(text: str, n_lines: int, pno: int) -> str:
    t = text.strip()
    low_lines = [s.strip().lower() for s in t.splitlines() if s.strip()]
    low = t.lower()

    def _is_front_matter() -> bool:
        for s in low_lines:
            for h in FRONT_MATTER_HINTS:
                if s == h or (s.startswith(h) and len(s) <= 40):
                    return True
        return False

    if pno == 1 and len(t) < 120:
        return "cover"
    if re.search(r"独创性|承诺书|毕业设计(论文)|声明|签名|指导教师|研究生", t) and n_lines <= 12:
        return "declaration"
    if re.search(r"摘\s*要|关\s*键\s*词", t) and "abstract" not in low:
        return "abstract_cn"
    if re.search(r"abstract|key\s*words", low):
        return "abstract_en"
    if _is_front_matter() or len(TOC_ENTRY_RE.findall(t)) >= 3:
        return "toc"
    if re.search(r"参考文献|references|REFERENCES", t):
        return "refs"
    if re.search(r"致\s*谢|acknowledg", low):
        return "ack"
    if re.search(r"攻读[\s\S]{0,12}(?:论文|成果|研究成果)|附\s*录|appendix", low):
        return "appendix"
    return "body"


def mark_regions(pages: Dict[int, dict]) -> Dict[int, str]:
    regions: Dict[int, str] = {}
    for pno, info in pages.items():
        regions[pno] = classify_page(info["text"], info["n_lines"], pno)
    # 摘要/Abstract 顺序校正：含中文摘要字样归 abstract_cn，其余 abstract_en
    return regions


def toc_page_numbers(regions: Dict[int, str], pages: Dict[int, dict]) -> List[int]:
    """目录页：toc 类或 ≥2 条目页；区间内的单条目溢出页一并吸收。"""
    strong: Dict[int, int] = {}
    weak: Dict[int, int] = {}
    for pno, info in pages.items():
        entries = [ln for ln in info["text"].splitlines() if TOC_ENTRY_RE.search(ln)]
        if not entries:
            continue
        if regions[pno] == "toc" or len(entries) >= 2:
            strong[pno] = len(entries)
        else:
            weak[pno] = len(entries)
    if not strong:
        return sorted(weak)
    lo, hi = min(strong), max(strong)
    out = set(strong)
    out.update(p for p in weak if lo <= p <= hi)
    return sorted(out)


# ---------- 标题识别 ----------

def heading_level(text: str, size: float = 0.0, body_size: float = 0.0) -> Optional[int]:
    """返回标题层级 1/2/3；非标题返回 None。

    size/body_size：当前行字号与正文median字号；顶级编号标题需字号明显大于正文，
    以排除正文中的编号列表项（"1. 系统要求" 之类）。
    """
    t = normalize(text)
    if not t or len(t) > 80:
        return None
    if CHAPTER_RE.match(t) or CHAPTER_EN_RE.match(t):
        m = CHAPTER_NUM_RE.match(t)
        rest = t[m.end():].strip(" \t、.:：") if m else t
        # 排除正文叙述句（带句读标点）；英文标题允许较长
        if rest and any(p in rest for p in "。；，;,"):
            return None
        return 1
    if SPECIAL_RE.match(t):
        if len(t) > 12 or "：" in t or ":" in t:
            return None
        return 1
    m = SEC_NUM_RE.match(t)
    if m:
        depth = m.group(1).count(".") + 1
        title = m.group(2)
        has_cjk = any("\u4e00" <= ch <= "\u9fff" for ch in title)
        if depth >= 2 and len(t) <= 60:
            if has_cjk or re.search(r"[A-Za-z]", title):
                return min(depth, 3)
        return None
    m = TOP_NUM_RE.match(t)
    if m and len(t) <= 50:
        title = m.group(2)
        if t.endswith(("。", "；", "，", ",")):
            return None
        # 顶级编号标题：字号需明显大于正文（排除正文列表项）
        if body_size and size and size < body_size * 1.2:
            return None
        if len(t) <= 40:
            return 1
    return None
