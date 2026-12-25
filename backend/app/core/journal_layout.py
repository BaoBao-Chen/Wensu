"""期刊论文（CNKI 导出的单篇期刊文章）解析分支

学位论文那套规则（第X章 / 1.1 / 字号中位数门控 / 目录页排除 / 页眉重复率）在期刊上
全部失效：期刊没有"第X章"，标题形态是 ``一、``/``1 引言``/``1.1``，正文是**双栏排版**，
页眉是"刊名 + 年卷期 + 页码"这种带变量的行，页脚还混着收稿日期、基金项目、作者简介、
中图分类号、CNKI 水印行。

实测（11 篇心理学期刊，3–13 页）踩到的三个坑：

1. minipdfplumber 默认抽文本会把双栏**逐行交错**（左右栏同一水平高度的字被拼成一行）；
2. 按 doctop 聚行时，左右栏的字本来就在同一行高上，必须在**行内切"栏缝"**才能分开；
   但居中标题自带字间距，按"任意大于 6pt 的间隙"切会把标题拆散 —— 只能切**跨中线的那个缝**；
3. 页眉字号比正文小（实测 6.9–8.8 vs 正文 10.3），且 doctop 是**全文档累计**的，
   不能拿它跟 page.height 比 —— 判"是否页眉"用字号与跨页重复，不用绝对 y。

本模块四件事：

1. **双栏重排**：行内按跨中线栏缝切片段 → 片段归「通栏 / 左栏 / 右栏」→ 通栏作界，块内先左后右；
2. **噪声清洗**：字号小于正文的页眉页脚、刊名年卷期、页码（含 `-164-` 嵌在页眉里）、
   CNKI 水印、DOI/中图分类号/文献标识码/文章编号/收稿日期/基金项目/作者简介、作者与单位行；
3. **期刊标题识别**：``一、``→1 级；``（一）``→2 级；``1 引言``→1 级；``1.1``→2 级；
   ``1.1.1``→3 级；摘要/关键词/引言/结论 等短标题兜底；无编号但**字号大于正文**的短行按 1 级；
4. **参考文献整段排除**：从「参考文献 / References / 注释」起丢弃到文末（含后置英文摘要）。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import List, Optional, Sequence, Tuple

from app.utils.logger import logger

# 期刊判定：页数少 + 有"摘要/关键词" + 没有"第X章"
_CHAPTER_RE = re.compile(r"第\s*[一二三四五六七八九十百零〇\d]{1,3}\s*章")
_ABS_RE = re.compile(r"摘\s*要|Abstract\b|关\s*键\s*词", re.IGNORECASE)

# 行内栏缝：中文正文正常字距 < 3pt，栏缝实测 10–20pt，取 6pt 作切分线
_COL_GAP = 6.0

# 噪声行（页眉页脚 / 出版信息 / CNKI 水印 / 作者信息）
_NOISE_RES = [
    re.compile(r"^[-－—\s]*\d{1,4}[-－—\s]*$"),  # 单独页码 -706- / ·66·
    re.compile(r"\bVol\.?\s*\d+\s*,?\s*No\.?\s*\d+", re.IGNORECASE),
    re.compile(r"cnki|中国知网|网络出版(时间|地址|服务)", re.IGNORECASE),
    re.compile(r"^(DOI|doi)\s*[:：]"),
    re.compile(r"^(中图分类号|文献标识码|文章编号|收稿日期|修回日期|网络出版日期|分类号)"),
    re.compile(r"^(基金项目|作者简介|通讯作者|通信作者)\s*[:：]?"),
    re.compile(r"^(Advances\s*in|Journal\s*of)\s+\w", re.IGNORECASE),
    re.compile(r"^[\(（]?\s*\d{4,8}\s*[\)）]?$"),  # 页脚邮编/编号
]

# 刊名 + 年卷期页眉：只认期刊专有标记（第X卷 / Vol. / No. / YYYY年第X期 / YYYY(N)），
# 且要求出现在行首附近，避免把正文里带年份的句子当页眉删掉
_RUNNING_HEAD_RE = re.compile(
    r"(第\s*\d+\s*卷|\bVol\.?\s*\d+|\bNo\.?\s*\d+|\d{4}\s*年\s*第\s*\d+\s*期|"
    r"\d{4}\s*[（(]\s*\d+\s*[）)])",
    re.IGNORECASE,
)
_PAGE_MARK_RE = re.compile(
    r"^[-－—·\s]*\d{1,4}[-－—·\s]*(?=[\u4e00-\u9fff])|[-－—·\s]*\d{1,4}[-－—·\s]*$"
)

# 作者行 / 单位行（页首题名下那两行）
_AUTHOR_LINE_RE = re.compile(
    r"^[○●•·\s]*[\u4e00-\u9fff]{2,4}\d?([，,、][\u4e00-\u9fff]{2,4}\d?)+\s*$"
)
# 单位行：必须真的像单位（6 位邮编，或以括号/编号开头），否则"…中心含义(1)…"这类
# 正文句子会被误删（实测叶浩生摘要首句就被"中心"坑掉过）
_AFFIL_RE = re.compile(r"(大学|学院|研究所|研究院|出版社|学报)")
_ZIP_RE = re.compile(r"\d{6}")
_DIGIT_RE = re.compile(r"\d")

# 参考文献与后置内容：从这里开始整段不要（"［参考文献］"这种全角括号写法很常见）
_REF_HEAD_RE = re.compile(
    r"^[\[［【(（]?\s*(参\s*考\s*文\s*献|References?|注\s*释|附\s*录)\s*[\]］】)）]?\s*[:：]?",
    re.IGNORECASE,
)

# 期刊标题形态（编号与标题之间可能没有空格，实测「1.1定量的研究方法」）
_H_CN_LEVEL1 = re.compile(r"^[一二三四五六七八九十]{1,3}\s*、\s*\S")
_H_CN_LEVEL2 = re.compile(r"^[（(]\s*[一二三四五六七八九十]{1,3}\s*[）)]\s*\S")
_H_NUM3 = re.compile(r"^\d{1,2}\.\d{1,2}\.\d{1,2}(?![\d.])\s*\S")
_H_NUM2 = re.compile(r"^\d{1,2}\.\d{1,2}(?![\d.])\s*\S")
_H_NUM1 = re.compile(r"^\d{1,2}(?![\d.、])\s*\S")
_H_KEYWORD = re.compile(
    r"^(摘\s*要|Abstract|ABSTRACT|关\s*键\s*词|Key\s*words|引\s*言|前\s*言|绪\s*论|"
    r"结\s*论|讨\s*论|小\s*结|问题提出|研究方法|研究结果|结果与分析|研究结论)\s*[:：]?\s*$",
    re.IGNORECASE,
)

_EN_JOURNAL_RE = re.compile(
    r"^(advancesin|journalof|studiesin|psychologicalscience|frontiersin|proceedingsof)",
    re.IGNORECASE,
)
_CN_JOURNAL_TAIL_RE = re.compile(r"(学报|学刊|科学进展|研究进展|评论|科学)$")

_SENT_END = "。；！？;.!?"
_TITLE_TAIL_BAD = "，,。；;：:！!？?"


@dataclass
class JLine:
    text: str
    x0: float
    x1: float
    top: float
    size: float = 0.0


@dataclass
class JournalStats:
    pages: int = 0
    two_column_pages: int = 0
    noise_lines: int = 0
    refs_dropped_chars: int = 0
    headings: int = 0
    body_size: float = 0.0
    notes: List[str] = field(default_factory=list)

    def as_metadata(self) -> dict:
        return {
            "journal_branch": "journal_v1",
            "journal_pages": str(self.pages),
            "journal_two_column_pages": str(self.two_column_pages),
            "journal_noise_lines": str(self.noise_lines),
            "journal_refs_dropped_chars": str(self.refs_dropped_chars),
            "journal_headings": str(self.headings),
            "journal_body_size": f"{self.body_size:.1f}",
        }


def looks_like_journal(page_count: int, full_text: str) -> bool:
    """期刊判定：页数 ≤ 20 + 有摘要/关键词 + 无"第X章"。"""
    if page_count > 20:
        return False
    if _CHAPTER_RE.search(full_text):
        return False
    return bool(_ABS_RE.search(full_text))


def _mk_frag(seg: Sequence[dict]) -> JLine:
    sizes = [float(c.get("size", 0) or 0) for c in seg]
    return JLine(
        text="".join(c.get("text", "") for c in seg).strip(),
        x0=min(float(c.get("x0", 0)) for c in seg),
        x1=max(float(c.get("x1", 0)) for c in seg),
        top=min(float(c.get("doctop", c.get("top", 0))) for c in seg),
        size=max(sizes) if sizes else 0.0,
    )


def _page_fragments(page) -> Tuple[List[JLine], float]:
    """按 doctop 聚行，再在**跨中线的栏缝**处把行切成左右两半。"""
    chars = [c for c in (page.chars or []) if c.get("text", "").strip()]
    width = float(page.width or 0)
    if not chars:
        return [], width
    mid = width / 2.0

    rows: List[List[dict]] = []
    for ch in sorted(
        chars, key=lambda c: (round(float(c.get("doctop", 0)), 1), float(c.get("x0", 0)))
    ):
        top = float(ch.get("doctop", ch.get("top", 0)))
        if rows and abs(
            float(rows[-1][0].get("doctop", rows[-1][0].get("top", 0))) - top
        ) <= 3:
            rows[-1].append(ch)
        else:
            rows.append([ch])

    frags: List[JLine] = []
    for row in rows:
        row.sort(key=lambda c: float(c.get("x0", 0)))
        cut: Optional[int] = None
        for i in range(1, len(row)):
            prev_x1 = float(row[i - 1].get("x1", 0))
            cur_x0 = float(row[i].get("x0", 0))
            if cur_x0 - prev_x1 > _COL_GAP and prev_x1 < mid < cur_x0:
                cut = i
                break
        if cut is None:
            frags.append(_mk_frag(row))
        else:
            frags.append(_mk_frag(row[:cut]))
            frags.append(_mk_frag(row[cut:]))

    frags = [f for f in frags if f.text]
    frags.sort(key=lambda f: (f.top, f.x0))
    return frags, width


def _order_lines(frags: Sequence[JLine], width: float) -> Tuple[List[JLine], bool]:
    """双栏重排：通栏片段作界，块内先左栏后右栏。返回 (片段序列, 是否双栏)。"""
    if not frags or width <= 0:
        return list(frags), False
    mid = width / 2.0
    left = [f for f in frags if f.x1 <= mid + 4]
    right = [f for f in frags if f.x0 >= mid - 4]
    two_col = (
        len(left) >= 5
        and len(right) >= 5
        and len(left) + len(right) >= max(12, int(0.5 * len(frags)))
    )
    if not two_col:
        return list(frags), False

    out: List[JLine] = []
    buf_l: List[JLine] = []
    buf_r: List[JLine] = []

    def flush() -> None:
        nonlocal buf_l, buf_r
        out.extend(buf_l)
        out.extend(buf_r)
        buf_l, buf_r = [], []

    for f in frags:
        is_full = f.x0 < mid - 10 and f.x1 > mid + 10
        if is_full:
            flush()
            out.append(f)
        elif f.x1 <= mid + 10:
            buf_l.append(f)
        elif f.x0 >= mid - 10:
            buf_r.append(f)
        else:
            flush()
            out.append(f)
    flush()
    return out, True


def _mixed_script(text: str) -> bool:
    """中英文字母交错（CNKI 页眉里中文刊名与英文刊名压在同一行、逐字交替）。

    正文里中英混排通常是"中文句子 + 英文术语 + 括号"，不会出现 >4 次来回跳变。
    """
    kinds = []
    for ch in text:
        if "\u4e00" <= ch <= "\u9fff":
            kinds.append("c")
        elif ch.isascii() and ch.isalpha():
            kinds.append("e")
    if kinds.count("c") < 6 or kinds.count("e") < 6:
        return False
    transitions = sum(1 for a, b in zip(kinds, kinds[1:]) if a != b)
    return transitions > 4


def _symbol_ratio(text: str) -> float:
    """公式行的特征：Symbol 字体抽出来是私用区字符（U+E000–U+F8FF），夹杂少量字母。

    这类行留着只会污染 chunk（实测郑昊敏篇一页能产出十几"标题"，
    内容全是 ``d(yy)(2)`` 这种抽坏的公式）。
    """
    if not text:
        return 0.0
    bad = sum(1 for ch in text if 0xE000 <= ord(ch) <= 0xF8FF or ord(ch) < 32)
    return bad / len(text)


def clean_line(text: str) -> Optional[str]:
    """去掉页码标记并判定噪声；噪声返回 None，否则返回清洗后的行。"""
    t = text.strip()
    if not t:
        return None
    if _symbol_ratio(t) >= 0.15:
        return None
    if len(t) <= 2 and not any("\u4e00" <= ch <= "\u9fff" for ch in t):
        return None
    for pat in _NOISE_RES:
        if pat.search(t):
            return None
    stripped = _PAGE_MARK_RE.sub("", t).strip() if _PAGE_MARK_RE else t
    if not stripped:
        return None
    # 刊名 + 年卷期页眉：带上"第X卷 / Vol. / No. / YYYY年第X期"这些期刊专有标记才删，
    # 正文里几乎不会出现"第24卷第4期"这种连写
    if len(stripped) <= 120:
        m = _RUNNING_HEAD_RE.search(stripped)
        if m and m.start() <= 20:
            return None
    compact = re.sub(r"\s+", "", stripped)
    if len(compact) <= 60 and _EN_JOURNAL_RE.match(compact):
        return None
    if (
        len(stripped) <= 30
        and ("学报" in stripped or _CN_JOURNAL_TAIL_RE.search(stripped))
        and not re.search(r"[。，；：,.;:]", stripped)
    ):
        return None
    if _AUTHOR_LINE_RE.match(stripped):
        return None
    # 单位行：短 + 含院校/研究所字样 + 有 6 位邮编或括号编号开头
    if len(stripped) <= 90 and _AFFIL_RE.search(stripped):
        if _ZIP_RE.search(stripped) or re.match(r"^[\(（]\s*\d", stripped):
            return None
    if _DIGIT_RE.search(stripped) and re.match(r"^[\(（]\s*\d", stripped) and len(stripped) <= 90:
        return None
    if _mixed_script(stripped):
        return None
    return stripped


def _norm_line(text: str) -> str:
    return re.sub(r"[\d\s\W_]", "", text)


def _detect_running_headers(page_lines: Sequence[Sequence[str]]) -> set:
    """跨页重复的短行 = 页眉 / 页脚。只看每页前 4 行与后 3 行，需 ≥2 页重复。"""
    seen: dict = {}
    for lines in page_lines:
        if not lines:
            continue
        for line in list(lines[:4]) + list(lines[-3:]):
            if len(line) > 44:
                continue
            key = _norm_line(line)
            if len(key) < 2:
                continue
            seen[key] = seen.get(key, 0) + 1
    return {k for k, n in seen.items() if n >= 2}


def detect_journal_heading(text: str) -> Optional[int]:
    """期刊标题层级（按编号/关键词形态）；不是标题返回 None。"""
    t = text.strip()
    if not t or len(t) > 60 or "。" in t:
        return None
    if re.search(r"[,，%％]|分别为|解释率", t):
        return None
    if _symbol_ratio(t) >= 0.15:
        return None
    if not any("\u4e00" <= ch <= "\u9fff" for ch in t):
        return None
    if _REF_HEAD_RE.match(t):
        return 1
    if _H_KEYWORD.match(t):
        return 1
    if t.endswith(tuple(_TITLE_TAIL_BAD)):
        return None
    if _H_CN_LEVEL2.match(t) and len(t) <= 30:
        return 2
    if _H_CN_LEVEL1.match(t) and len(t) <= 30:
        return 1
    if _H_NUM3.match(t) and len(t) <= 40:
        return 3
    if _H_NUM2.match(t) and len(t) <= 40:
        return 2
    if _H_NUM1.match(t) and len(t) <= 30:
        return 1
    return None


def _join_wrapped(lines: List[str]) -> List[str]:
    """把被折断的行拼回段落；标题行以 \\x00H\\x00 前缀单独成段。"""
    paras: List[str] = []
    buf = ""
    for raw in lines:
        line = raw.strip()
        if not line:
            if buf:
                paras.append(buf)
                buf = ""
            continue
        if line.startswith("\x00H\x00"):
            if buf:
                paras.append(buf)
                buf = ""
            paras.append(line)
            continue
        if buf and (buf[-1] in _SENT_END or len(buf) > 900):
            paras.append(buf)
            buf = line
        elif buf and re.search(r"[A-Za-z0-9]$", buf) and re.match(r"[A-Za-z0-9]", line):
            buf += " " + line  # 两侧都是拉丁字母才补空格
        else:
            buf += line
    if buf:
        paras.append(buf)
    return paras


def _body_size(all_frags: Sequence[JLine]) -> float:
    """正文基准字号：按片段文本长度加权的中位数（标题短、切不掉权重）。"""
    pairs = sorted((f.size, len(f.text)) for f in all_frags if f.size > 0)
    if not pairs:
        return 0.0
    total = sum(n for _, n in pairs)
    acc = 0
    for size, n in pairs:
        acc += n
        if acc >= total / 2:
            return size
    return pairs[-1][0]


def _trim_title_zone(
    kept: List[Tuple[str, float]], stats: "JournalStats"
) -> Tuple[Optional[str], List[Tuple[str, float]]]:
    """首页题名区：题名下、第一个「摘要/Abstract/关键词」之前只留题名本身。

    这里混着作者名（"周明洁1, 张建新"会因上标被切成两段）、单位、"○"符号、
    收稿日期；留最长的那一段作题名，其余短碎片丢弃。返回 (题名, 剩余行)。
    """
    idx = None
    for i, (text, _) in enumerate(kept):
        if re.match(r"^[\s　]*(\[?摘\s*要|Abstract|ABSTRACT|关\s*键\s*词|\[?关键词)", text):
            idx = i
            break
    if not idx:
        return None, kept
    zone = kept[:idx]
    if not zone:
        return None, kept
    title = re.sub(r"[\*＊○●\s]+$", "", max(zone, key=lambda kv: (kv[1], len(kv[0])))[0]).strip()
    dropped = len(zone) - 1
    if dropped:
        stats.noise_lines += dropped
    return (title or None), kept[idx:]


def build_journal_blocks(pdf_path: str) -> Tuple[List[object], JournalStats]:
    """解析期刊 PDF，返回 (Block 列表, 统计)。Block 由 document_loader 注入。"""
    import pdfplumber

    from app.core.document_loader import Block  # 延迟导入，避免循环引用

    stats = JournalStats()
    blocks: List[object] = []
    refs_cut = False
    dropped_chars = 0

    per_page: List[Tuple[int, List[JLine]]] = []
    all_frags: List[JLine] = []
    with pdfplumber.open(str(pdf_path)) as pdf:
        stats.pages = len(pdf.pages)
        for pno, page in enumerate(pdf.pages, start=1):
            frags, width = _page_fragments(page)
            ordered, two_col = _order_lines(frags, width)
            if two_col:
                stats.two_column_pages += 1
            per_page.append((pno, ordered))
            all_frags.extend(frags)

    stats.body_size = _body_size(all_frags)
    # 只删"明显小一号"的页眉页脚（实测期刊页眉 6.9–8.8 / 正文 9.0–10.5，
    # 但有的刊物摘要用 8.8 而正文 10.3，所以阈值取正文 85% 而不是"减 0.4"）
    small = stats.body_size * 0.85 if stats.body_size else 0.0

    # 页眉页脚：字号明显小于正文，或跨页重复
    running = _detect_running_headers(
        [
            [f.text for f in ordered if f.size >= small]
            for _, ordered in per_page
        ]
    )

    cleaned_pages: List[Tuple[int, List[Tuple[str, float]]]] = []
    for pno, ordered in per_page:
        kept: List[Tuple[str, float]] = []
        for frag in ordered:
            if frag.size and frag.size < small:
                stats.noise_lines += 1  # 页眉页脚/脚注小字
                continue
            cleaned = clean_line(frag.text)
            if cleaned is None:
                stats.noise_lines += 1
                continue
            if _norm_line(cleaned) in running:
                stats.noise_lines += 1
                continue
            kept.append((cleaned, frag.size))
        if pno == 1:
            title, kept = _trim_title_zone(kept, stats)
            if title:
                stats.headings += 1
                blocks.append(Block(text=title, kind="heading", page=1, level=1))
        cleaned_pages.append((pno, kept))

    for pno, kept in cleaned_pages:
        if refs_cut:
            dropped_chars += sum(len(t) for t, _ in kept)
            continue
        marked: List[str] = []
        for text, size in kept:
            level = detect_journal_heading(text)
            if level is None and _is_big_heading(text, size, stats.body_size):
                level = 1
            marked.append(("\x00H\x00" if level else "") + text)
        for para in _join_wrapped(marked):
            if para.startswith("\x00H\x00"):
                title = para[3:].strip()
                if _REF_HEAD_RE.match(title):
                    # 参考文献起整段丢弃：后面全是 [1] 作者. 题名[J]... 条目
                    refs_cut = True
                    dropped_chars += sum(len(t) for t, _ in kept)
                    break
                stats.headings += 1
                level = detect_journal_heading(title) or 1
                blocks.append(Block(text=title, kind="heading", page=pno, level=level))
            else:
                body = para.strip()
                if _REF_HEAD_RE.match(body):
                    # "参考文献［1］……" 常与第一条文献并成一段，段落级也要拦
                    refs_cut = True
                    dropped_chars += sum(len(t) for t, _ in kept)
                    break
                if len(body) <= 2:
                    continue
                blocks.append(Block(text=body, kind="paragraph", page=pno))

    stats.refs_dropped_chars = dropped_chars
    if refs_cut:
        stats.notes.append("references_dropped")
    logger.info(
        f"期刊分支解析完成: {pdf_path} "
        f"({stats.pages} 页, 双栏页 {stats.two_column_pages}, 噪声行 {stats.noise_lines}, "
        f"{len(blocks)} 块, 标题 {stats.headings}, 正文号 {stats.body_size:.1f}, "
        f"参考文献已排除={refs_cut})"
    )
    return blocks, stats


def _is_big_heading(text: str, size: float, body_size: float) -> bool:
    """无编号标题兜底：字号大于正文 1pt 以上、且短、且不带句读。"""
    if not body_size or not size or size < body_size + 1.0:
        return False
    t = text.strip()
    if not t or len(t) > 26:
        return False
    if any(ch in t for ch in "。，；：,;:"):
        return False
    if t.endswith(("的", "了", "是", "在", "和", "与")):
        return False
    return True