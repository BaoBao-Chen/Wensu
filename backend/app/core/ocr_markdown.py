"""OCR Markdown → 块序列适配器（扫描件分支）

扫描件没有文本层，pdfplumber 抽不出行/字符几何，因此 :mod:`app.core.document_loader`
里那套「字号中位数门控 + 页眉重复率」的标题判定**用不上**。本模块把云端
PaddleOCR-VL 产出的 **per-page Markdown**（``<ocr_dir>/<doc_id>/page_XXXX.md``，
1-based 物理页）转成与文本层分支完全同构的 :class:`~app.core.document_loader.Block`
序列，从而**复用**同一套章节树（``build_section_tree``）、同一套切块（``chunk_document``）
与同一套锚点元数据（``page / section_id / section_path / para_index``）。

与文本层分支的差异（全部在标题判定上）：

1. **标题来源**：OCR 直接给出 ``#``/``##``/``###``/``####``；但实测层级不可靠
   （同一篇里 ``1 绪论`` 可能出现在 ``##`` 也可能是 ``###``），所以**编号优先**：
   ``1`` → 1 级、``1.2`` → 2 级、``1.2.3`` → 3 级，``第N章`` → 1 级。
2. **列表项误判为标题**：``(2) 纳米TiO2的掺杂和改性``、``①硬件构成``、
   以及"重复出现的章号"（如 ``1. 电动助力转向系统工作原理`` 出现在 ``1.3`` 之后）
   一律降级为正文段落。
3. **页眉 / 论文题名**：OCR 会把封面题名、``硕士学位论文`` 等做成 ``#`` 标题，
   且在多页重复 → 重复 ≥3 页的标题视为页眉直接丢弃；与文档标题高度相似的
   首个无编号一级标题降级为正文（避免子节挂到题名行下）。
4. **目录页**：按"点导引 + 页码"行密度识别整页排除（复用文本层同一口径，只是没有几何信息）。
5. **表格**：OCR 给的是 HTML ``<table>``（实测 26 个，GFM 管道表 0 个），
   统一转成 Markdown 管道表，既便于阅读也便于检索文本包含表头。
6. **图片**：``<img src="imgs/...">`` 是占位路径（二进制未导出），丢弃标签，
   但保留紧邻的图注段落（``图 3-1 ...`` / ``表 2.1 ...``）。
"""
from __future__ import annotations

import html as html_lib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

from app.core.document_loader import Block, LoadedDocument, count_words
from app.utils.logger import logger

PAGE_FILE_RE = re.compile(r"^page_(\d+)\.md$")

_MD_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*\S)\s*$")

# 编号：1 / 1.2 / 1.2.3（允许尾部句点）；第N章
_NUM_DOTTED_RE = re.compile(r"^(\d{1,2}(?:\.\d{1,2})*)\.?\s+(\S.*)$")
_NUM_CHAPTER_RE = re.compile(r"^第\s*[一二三四五六七八九十百零〇\d]+\s*章\s*[、.．:：]?\s*(\S.*)$")

# 明显是列表项而非章节标题的形式
_LIST_PAREN_RE = re.compile(r"^[（(]\s*\d{1,2}\s*[)）]")
_LIST_CIRCLED_RE = re.compile(r"^[①②③④⑤⑥⑦⑧⑨⑩⑪⑫]")
_LIST_BULLET_RE = re.compile(r"^[•·●○◆■□▪‣]\s*")

_TOC_LEADER_RE = re.compile(r"[.．·…]{3,}\s*\d{1,4}\s*$")
_TABLE_RE = re.compile(r"<table\b.*?</table>", re.IGNORECASE | re.DOTALL)
_ROW_RE = re.compile(r"<tr\b[^>]*>(.*?)</tr>", re.IGNORECASE | re.DOTALL)
_CELL_RE = re.compile(r"<t[dh]\b[^>]*>(.*?)</t[dh]>", re.IGNORECASE | re.DOTALL)
_IMG_RE = re.compile(r"<img\b[^>]*/?>", re.IGNORECASE)
_DIV_TAG_RE = re.compile(r"</?div\b[^>]*>", re.IGNORECASE)
_BR_RE = re.compile(r"<br\s*/?>", re.IGNORECASE)
_ANY_TAG_RE = re.compile(r"<[^>]+>")


# ---------------------------------------------------------------- 目录发现


def find_ocr_dir(ocr_root: str | Path, doc_id: str) -> Optional[Path]:
    """返回 ``<ocr_root>/<doc_id>`` 且确实含 page_*.md 时返回路径，否则 None。"""
    root = Path(ocr_root)
    if not doc_id:
        return None
    candidate = root / doc_id
    if candidate.is_dir() and any(candidate.glob("page_*.md")):
        return candidate
    return None


def load_pages(ocr_doc_dir: str | Path) -> List[Tuple[int, str]]:
    """读取 ``page_XXXX.md``，返回 [(物理页号 1-based, markdown)] 并按页号升序。"""
    pages: List[Tuple[int, str]] = []
    for f in Path(ocr_doc_dir).glob("page_*.md"):
        m = PAGE_FILE_RE.match(f.name)
        if not m:
            continue
        pages.append((int(m.group(1)), f.read_text(encoding="utf-8", errors="replace")))
    pages.sort(key=lambda x: x[0])
    return pages


# ---------------------------------------------------------------- 表格转换


def _strip_inline(text: str) -> str:
    t = _BR_RE.sub(" ", text)
    t = _ANY_TAG_RE.sub("", t)
    t = html_lib.unescape(t)
    t = re.sub(r"\s+", " ", t)
    return t.strip()


def html_table_to_markdown(table_html: str) -> str:
    """把 OCR 的 HTML 表格转成 Markdown 管道表；单元格不足时补空、超出的截断对齐。"""
    rows_html = _ROW_RE.findall(table_html)
    rows: List[List[str]] = []
    for row_html in rows_html:
        cells = [_strip_inline(c).replace("|", "\\|") for c in _CELL_RE.findall(row_html)]
        if any(cells):
            rows.append(cells)
    if not rows:
        return ""
    width = max(len(r) for r in rows)
    norm = [r + [""] * (width - len(r)) for r in rows]
    header, body = norm[0], norm[1:]
    lines = ["| " + " | ".join(header) + " |", "| " + " | ".join(["---"] * width) + " |"]
    lines += ["| " + " | ".join(r) + " |" for r in body]
    return "\n".join(lines)


def _replace_tables(text: str) -> Tuple[str, int]:
    count = 0

    def _sub(m: re.Match) -> str:
        nonlocal count
        md = html_table_to_markdown(m.group(0))
        if md:
            count += 1
        return "\n\n" + md + "\n\n"

    return _TABLE_RE.sub(_sub, text), count


# ---------------------------------------------------------------- 标题判定


def normalize_title(raw: str) -> str:
    """归一化标题用于重复度统计与相似度比较（去空白 / 去 Markdown 强调符号）。"""
    t = raw.replace("$", "")
    t = re.sub(r"[\s\u3000]+", "", t)
    t = t.strip("#*_`　.")
    return t


def _level_from_numbering(title: str) -> Optional[int]:
    """按编号推断层级：1→1，1.2→2，1.2.3→3（更深截到 4）；第N章→1。"""
    t = title.strip()
    if _NUM_CHAPTER_RE.match(t):
        return 1
    m = _NUM_DOTTED_RE.match(t)
    if m:
        return min(4, m.group(1).count(".") + 1)
    return None


def _is_list_like(title: str) -> bool:
    t = title.strip()
    return bool(
        _LIST_PAREN_RE.match(t) or _LIST_CIRCLED_RE.match(t) or _LIST_BULLET_RE.match(t)
    )


def _chapter_no(title: str) -> Optional[int]:
    m = _NUM_DOTTED_RE.match(title.strip())
    if not m:
        return None
    head = m.group(1)
    if "." in head:
        return None
    return int(head)


def _title_similarity(a: str, b: str) -> float:
    """粗粒度相似度：字符 bigram 覆盖率，够用即可（避免引入额外依赖）。"""
    a, b = normalize_title(a), normalize_title(b)
    if not a or not b:
        return 0.0
    if a in b or b in a:
        return 1.0
    grams_a = {a[i : i + 2] for i in range(len(a) - 1)} or {a}
    grams_b = {b[i : i + 2] for i in range(len(b) - 1)} or {b}
    inter = len(grams_a & grams_b)
    return inter / max(1, min(len(grams_a), len(grams_b)))


def _is_toc_page(raw: str) -> bool:
    """目录页判定：点导引 + 页码的行 ≥5，或页面以"目录/Contents"开头且短行多。

    扫描件没有几何信息，只能看行形态；实测四篇论文的目录页（含跨页续页）
    都能被点导引规则命中。
    """
    lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
    if not lines:
        return False
    leader = sum(1 for ln in lines if _TOC_LEADER_RE.search(ln))
    if leader >= 5:
        return True
    head = normalize_title(lines[0].lstrip("# "))
    if head in {"目录", "目次", "CONTENTS", "Contents"} and leader >= 2:
        return True
    return False


@dataclass
class PageLine:
    page: int
    kind: str  # heading | paragraph | table | formula
    text: str
    level: Optional[int] = None


_FRONT_END_RE = re.compile(r"^(?:摘\s*要|Abstract|ABSTRACT)", re.IGNORECASE)
_FIRST_CHAPTER_RE = re.compile(
    r"^(?:第\s*[一1]\s*章|1\s+\S|1\.\s+\S|1\s*绪\s*论|绪\s*论|引\s*言|前\s*言)"
)


def _front_matter_end(pages: Sequence[Tuple[int, str]]) -> int:
    """返回正文起始页号（1-based，含）：封面 / 声明页等前置页整页排除。

    判据：第一个出现"摘要 / Abstract"标题的页；没有则取第一个出现第 1 章的页；
    都没有则从第 1 页开始（不排除任何页）。
    """
    fallback = None
    for page_no, raw in pages:
        for line in raw.splitlines():
            m = _MD_HEADING_RE.match(line.strip())
            if not m:
                continue
            title = m.group(2).strip()
            if _FRONT_END_RE.match(title):
                return page_no
            if fallback is None and _FIRST_CHAPTER_RE.match(title):
                fallback = page_no
    return fallback if fallback is not None else (pages[0][0] if pages else 1)


def parse_pages(pages: Sequence[Tuple[int, str]]) -> Tuple[List[PageLine], Dict[str, int]]:
    """把 per-page markdown 展平成带页码的行序列，并返回统计信息。"""
    stats = {
        "pages": len(pages),
        "front_pages_skipped": 0,
        "toc_pages": 0,
        "tables": 0,
        "images_dropped": 0,
        "headings_raw": 0,
        "list_like_demoted": 0,
    }
    out: List[PageLine] = []
    front_end = _front_matter_end(pages)

    for page_no, raw in pages:
        if page_no < front_end:
            stats["front_pages_skipped"] += 1
            continue
        if _is_toc_page(raw):
            stats["toc_pages"] += 1
            continue

        stats["images_dropped"] += len(_IMG_RE.findall(raw))
        raw = _IMG_RE.sub("", raw)
        raw = _DIV_TAG_RE.sub("", raw)
        raw, n_tables = _replace_tables(raw)
        stats["tables"] += n_tables

        buffer: List[str] = []

        def flush() -> None:
            nonlocal buffer
            if not buffer:
                return
            text = " ".join(buffer).strip()
            buffer = []
            if not text:
                return
            # 单个字符/纯符号碎片（图片 OCR 噪声）直接丢弃
            if len(text) <= 2 and not re.search(r"[\u4e00-\u9fff]{2}", text):
                return
            kind = "formula" if text.startswith("$$") else "paragraph"
            out.append(PageLine(page=page_no, kind=kind, text=text))

        for line in raw.splitlines():
            s = line.strip()
            if not s:
                flush()
                continue
            m = _MD_HEADING_RE.match(s)
            if m:
                flush()
                stats["headings_raw"] += 1
                title = m.group(2).strip()
                out.append(
                    PageLine(
                        page=page_no,
                        kind="heading",
                        text=title,
                        level=len(m.group(1)),
                    )
                )
                continue
            if s.startswith("|") and s.endswith("|"):
                # 已转换好的表格行：自己成块，不与正文合并
                flush()
                out.append(PageLine(page=page_no, kind="table", text=s))
                continue
            if s.startswith("$$") and s.endswith("$$") and len(s) > 4:
                flush()
                out.append(PageLine(page=page_no, kind="formula", text=s))
                continue
            buffer.append(s)
        flush()

    return out, stats


# ---------------------------------------------------------------- 组装块


def _demote_title_like(
    items: List[PageLine], title_hint: str, header_titles: set
) -> List[PageLine]:
    """把页眉重复标题、与题名高度相似的首个无编号一级标题降级为正文。"""
    result: List[PageLine] = []
    title_seen = False
    for it in items:
        if it.kind == "heading":
            norm = normalize_title(it.text)
            if norm in header_titles and (it.level or 1) >= 1:
                continue  # 页眉 / 反复出现的题名 → 丢弃
            if not title_seen and _level_from_numbering(it.text) is None:
                if title_hint and _title_similarity(it.text, title_hint) >= 0.6:
                    result.append(PageLine(page=it.page, kind="paragraph", text=it.text))
                    title_seen = True
                    continue
        result.append(it)
    return result


def build_ocr_document(
    pdf_path: str | Path,
    doc_id: str,
    ocr_root: str | Path,
    title_hint: str = "",
) -> Optional[LoadedDocument]:
    """把 OCR markdown 目录组装成 :class:`LoadedDocument`（失败返回 None）。

    ``LoadedDocument.blocks`` 的 ``page`` 是**真实物理页号**（1-based），
    与 PDF ``#page=N`` 严格一一对应，因此整条溯源链路（citation → 角标 → 跳页）
    与文本层分支完全同构。
    """
    ocr_doc_dir = find_ocr_dir(ocr_root, doc_id)
    if ocr_doc_dir is None:
        return None

    pages = load_pages(ocr_doc_dir)
    if not pages:
        return None

    items, stats = parse_pages(pages)

    # 1) 页内重复标题（≥3 页）视为页眉
    freq: Dict[str, int] = {}
    for it in items:
        if it.kind == "heading":
            freq[normalize_title(it.text)] = freq.get(normalize_title(it.text), 0) + 1
    header_titles = {t for t, c in freq.items() if c >= 3 and len(t) >= 2}

    # 2) 题名行降级
    items = _demote_title_like(items, title_hint, header_titles)

    # 3) 标题层级归一 + 列表项降级 + 章号去重
    seen_chapters: set[int] = set()
    blocks: List[Block] = []
    demoted = 0
    for it in items:
        if it.kind != "heading":
            blocks.append(
                Block(
                    text=it.text,
                    kind="table" if it.kind == "table" else "paragraph",
                    page=it.page,
                )
            )
            continue

        title = it.text.strip()
        if _is_list_like(title):
            demoted += 1
            blocks.append(Block(text=title, kind="paragraph", page=it.page))
            continue

        level = _level_from_numbering(title)
        chap = _chapter_no(title)
        if level == 1 and chap is not None:
            if chap in seen_chapters:
                demoted += 1  # 章号重复 → 正文里的"1. xxx"列表项
                blocks.append(Block(text=title, kind="paragraph", page=it.page))
                continue
            seen_chapters.add(chap)

        if level is None:
            level = min(4, max(1, it.level or 1))

        blocks.append(Block(text=title, kind="heading", page=it.page, level=level))

    if not blocks:
        return None

    content = _assemble_blocks(blocks)

    meta = {
        "extension": ".pdf",
        "size_bytes": str(Path(pdf_path).stat().st_size) if Path(pdf_path).exists() else "0",
        "block_count": str(len(blocks)),
        "page_count": str(max(p for p, _ in pages)),
        "heading_count": str(sum(1 for b in blocks if b.is_heading)),
        "needs_ocr": "false",
        "ocr_source": "paddleocr-vl",
        "ocr_pages": str(len(pages)),
        "ocr_front_pages_skipped": str(stats["front_pages_skipped"]),
        "ocr_toc_pages_skipped": str(stats["toc_pages"]),
        "ocr_tables": str(stats["tables"]),
        "ocr_images_dropped": str(stats["images_dropped"]),
        "ocr_headings_raw": str(stats["headings_raw"]),
        "ocr_headings_demoted": str(demoted),
        "word_count": str(count_words(content)),
    }

    logger.info(
        f"OCR markdown 解析完成: {Path(pdf_path).name} "
        f"({len(pages)} 页, {len(blocks)} 块, "
        f"{meta['heading_count']} 标题, 跳过目录页 {stats['toc_pages']}, "
        f"表格 {stats['tables']})"
    )
    return LoadedDocument(
        source=str(Path(pdf_path).absolute()),
        filename=Path(pdf_path).name,
        content=content,
        metadata=meta,
        blocks=blocks,
    )


def _assemble_blocks(blocks: List[Block]) -> str:
    """与 ``DocumentLoader._assemble`` 同口径：块按阅读顺序以空行拼接并回填偏移。

    单独实现一份是为了避免循环导入（document_loader 会 import 本模块）。
    """
    parts: List[str] = []
    cursor = 0
    paragraph_no = 0
    for blk in blocks:
        if not blk.text.strip():
            continue
        if parts:
            parts.append("\n\n")
            cursor += 2
        paragraph_no += 1
        blk.paragraph = paragraph_no
        blk.char_start = cursor
        parts.append(blk.text)
        cursor += len(blk.text)
        blk.char_end = cursor
    blocks[:] = [b for b in blocks if b.text.strip()]
    return "".join(parts)
