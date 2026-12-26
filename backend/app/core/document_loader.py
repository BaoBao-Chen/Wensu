"""文档解析器 - 支持 PDF / DOCX / Markdown / TXT / HTML

解析结果不再只是"一整段字符串",而是**按阅读顺序排列的块序列**（段落 / 标题 /
表格），并保留每个块的页码（PDF）与段序号，供后续章节树与切片锚点使用。

- PDF：pdfplumber 逐页提取字符 → 按 y 坐标聚合成行 → 用字号中位数识别标题 →
  单独提取表格；并做页眉页脚/页码清洗。
- DOCX：按 body 子元素顺序遍历（段落与表格交替出现时保持原顺序），用样式名与
  中文标题正则识别 Heading。
- Markdown：按 `#` 标题切块。
- TXT / HTML：按空行切段（无标题信息）。
- 无真实分页的格式（DOCX / Markdown / TXT / HTML）：按 `PAGE_CHARS_PER_PAGE`
  （约 1200 字/页）**估算**页码回填到每个块，并标记 `page_count_estimated`，
  使前端溯源对 PDF 与非 PDF 文档表现一致。

同时保留 `LoadedDocument.content`（规范化全文），使既有调用方与测试无需改动。
"""
from __future__ import annotations

import math
import hashlib
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from app.utils.logger import logger

# 无真实分页文档的估算口径：每页约 1200 个正文字符（阶段1 已确定的规则）
PAGE_CHARS_PER_PAGE = 1200

# ---- 清洗与标题识别规则 ----

# 页内明显是页码的行（要丢弃）
_PAGE_NUMBER_RE = re.compile(
    r"^\s*(?:[-—–]\s*)?\d{1,4}(?:\s*[-—–])?\s*$"
    r"|^\s*第\s*\d{1,4}\s*页(?:\s*[/／]\s*共?\s*\d{1,4}\s*页)?\s*$"
    r"|^\s*\d{1,4}\s*[/／]\s*\d{1,4}\s*$"
)

# 中文/英文论文常见标题形态
_CHAPTER_RE = re.compile(r"^第\s*[一二三四五六七八九十百零\d]+\s*[章篇部](?!分)\s*[、.:：]?\s*\S*")
_CHAPTER_NUM_RE = re.compile(r"^第\s*[一二三四五六七八九十百零\d]+\s*[章篇部](?!分)")
# Chapter I / Chapter Ⅱ / Chapter IV（半角 + 全角罗马数字）
_CHAPTER_EN_RE = re.compile(
    r"^Chapter\s+[IVXLCDMⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩⅰⅱⅲⅳⅴⅵⅶⅷⅸⅹ]+\b\s*\S*",
    re.IGNORECASE,
)
# 1.1 / 1.1.1 / 1.1.1.1（兼容 §2.1 写法）
_SECTION_NUM_RE = re.compile(r"^§?\s*(\d{1,2}(?:\.\d{1,2}){1,3})[\s、.．]+(\S.*)")
# 顶级编号：1 绪论 / 2 大学生…（不带点）
_TOP_NUM_RE = re.compile(r"^(\d{1,2})[\s、.．]+(\S.*)")
_CN_ENUM_RE = re.compile(r"^[一二三四五六七八九十]+[、.]\s*\S+")
_SPECIAL_SECTION_RE = re.compile(
    r"^(?:摘\s*要|Abstract|ABSTRACT|关\s*键\s*词|Key\s*words|KEY\s*WORDS|"
    r"目\s*录|参考文献|References|REFERENCES|致\s*谢|Acknowledg\w*|"
    r"附\s*录|Appendix|攻读[\s\S]{0,12}(?:论文|成果|研究成果))",
    re.IGNORECASE,
)
_MD_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*\S)\s*$")

# ---- 目录 / 噪声清洗规则（实测验证口径，见二次选型实测报告 §2/§3）----
# 目录引导线（点线 / 中点 / 省略号 / 划线）
_TOC_LEADER_RE = re.compile(r"[.．·‥•…—\-]{3,}")
# 目录条目行：引导线 + 行尾页码
_TOC_ENTRY_RE = re.compile(r"[.．·‥•…—\-]{3,}.*\d+\s*$")
# Unicode 私有区缺字字形
_PUA_RE = re.compile(r"[\ue000-\uf8ff]")
# 只剩标点 / 空白 / 下划线的纯噪声行
_JUST_NOISE_RE = re.compile(r"^[\s\W_]+$")
# 前置版面提示词（目录 / Contents / 图表目录）
_FRONT_MATTER_HINTS = {
    "目录", "contents", "list of figures", "list of tables", "插图目录", "附表目录",
}

# 解析后必须整页排除的版面（封面 / 声明 / 目录）
_SKIP_REGIONS = {"cover", "declaration", "toc"}


def normalize_text(text: str) -> str:
    """统一空白与不可见字符，去掉首尾空白"""
    if not text:
        return ""
    # 全角空格、不间断空格 → 普通空格
    text = text.replace("\u3000", " ").replace("\xa0", " ")
    # 去零宽字符与控制字符
    text = "".join(
        ch for ch in text if ch in "\n\t" or not unicodedata.category(ch).startswith("C")
    )
    # 行内多空格压缩，逐行去尾空白
    lines = [re.sub(r"[ \t]{2,}", " ", ln).rstrip() for ln in text.splitlines()]
    # 连续空行压缩为一个
    out: List[str] = []
    blank = 0
    for ln in lines:
        if ln.strip():
            blank = 0
            out.append(ln.strip() if not ln.startswith(" ") else ln.strip())
        else:
            blank += 1
            if blank <= 1:
                out.append("")
    return "\n".join(out).strip()


def is_page_noise(line: str) -> bool:
    """是否为页码之类需要丢弃的行"""
    return bool(_PAGE_NUMBER_RE.match(line.strip()))


# 全文抽取字符数 ≤ 该阈值即判定为纯图扫描件（实测口径，见实测报告 §0）
SCANNED_CHAR_THRESHOLD = 5


def _classify_page(text: str, n_lines: int, pno: int) -> str:
    """版面分流：封面 / 声明 / 中英文摘要 / 目录 / 参考文献 / 致谢 / 附录 / 正文。

    规则口径来自实测报告 §2.1；返回版面标识，供目录/前置页排除与章节树归属使用。
    """
    t = text.strip()
    low = t.lower()
    low_lines = [s.strip().lower() for s in t.splitlines() if s.strip()]

    def _is_front_matter() -> bool:
        for s in low_lines:
            for hint in _FRONT_MATTER_HINTS:
                if s == hint or (s.startswith(hint) and len(s) <= 40):
                    return True
        return False

    if pno == 1 and len(t) < 120:
        return "cover"
    signature_hit = re.search(
        r"独创性|承诺书|毕业设计\(论文\)|声明|签名|指导教师|指导老师|研究生|"
        r"申请人|推荐人|学科专业|申请学位级别|专业名称|论文提交日期|答辩日期|"
        r"分类号|单位代码|学号|UDC|密级|评阅人|答辩委员会|学位授予日期",
        t,
    )
    full_stops = len(re.findall(r"[。！？]", t))
    if signature_hit and (n_lines <= 20 or pno <= 3) and full_stops <= 2:
        return "declaration"
    # 目录先于摘要判定：目录条目里会罗列“摘要/Abstract/关键词”，避免把目录页误判为摘要页
    entry_count = sum(1 for ln in t.splitlines() if _TOC_ENTRY_RE.search(ln))
    if _is_front_matter() or entry_count >= 3:
        return "toc"
    if re.search(r"摘\s*要|关\s*键\s*词", t) and "abstract" not in low:
        return "abstract_cn"
    if re.search(r"abstract|key\s*words", low):
        return "abstract_en"
    if re.search(r"参考文献|references|REFERENCES", t):
        return "refs"
    if re.search(r"致\s*谢|acknowledg", low):
        return "ack"
    if re.search(r"攻读[\s\S]{0,12}(?:论文|成果|研究成果)|附\s*录|appendix", low):
        return "appendix"
    return "body"


def _toc_page_numbers(
    regions: Dict[int, str], pages: Dict[int, dict]
) -> List[int]:
    """目录页集合：toc 版面或 ≥2 条目录条目为强页；区间内的单条目溢出页一并吸收。"""
    strong: Dict[int, int] = {}
    weak: Dict[int, int] = {}
    for pno, info in pages.items():
        entries = [ln for ln in info["text"].splitlines() if _TOC_ENTRY_RE.search(ln)]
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


# 摘要页里需要剔除的标题/署名/页眉短行
_SUMMARY_LABEL_RE = re.compile(
    r"^(摘\s*要|关\s*键\s*词|Key\s*words|Abstract|ABSTRACT)\s*[:：]?\s*",
    re.IGNORECASE,
)


def extract_summary_one_line(
    page_lines: Dict[int, List[str]],
    regions: Dict[int, str],
    noise: Optional[set] = None,
) -> Optional[str]:
    """从中文摘要页抽取首句作为一句话摘要（真实抽取，不调用 LLM）。

    剔除跨页重复页眉/页脚、“摘要/关键词”标题与署名短行；优先取第一个带句读句号
    的句子；没有完整句末标点时回退到第一个够长的非空行。
    """
    noise = noise or set()
    for pno, region in regions.items():
        if region != "abstract_cn":
            continue
        raw = [ln.strip() for ln in page_lines.get(pno, []) if ln.strip()]
        # 定位“摘要/关键词”标签行：标签之前的题目/署名/页眉行不计入摘要正文
        label_idx = next(
            (i for i, ln in enumerate(raw) if _SUMMARY_LABEL_RE.search(ln)), None
        )
        if label_idx is None:
            continue
        body_parts: List[str] = []
        for i, ln in enumerate(raw):
            if i < label_idx:
                continue
            cleaned = _SUMMARY_LABEL_RE.sub("", ln).strip()
            if not cleaned or cleaned in noise:
                continue
            body_parts.append(cleaned)
        if not body_parts:
            continue
        # 折行还原成段落，取第一个句读句号收尾的首句
        para = "".join(body_parts)
        m = re.split(r"(?<=[。！？；;])", para, maxsplit=1)
        first = (m[0].strip() if m and m[0].strip() else para)
        return first[:160]
    return None


def count_words(text: str) -> int:
    """词条数口径：中文字符 + 英文单词数（空白分隔的拉丁字母串按 1 个词计）。"""
    if not text:
        return 0
    cjk = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
    latin_words = len(re.findall(r"[A-Za-z0-9]+(?:[-'][A-Za-z0-9]+)*", text))
    return cjk + latin_words


def estimate_page_count(char_length: int) -> int:
    """按 ``PAGE_CHARS_PER_PAGE`` 估算页数（向上取整，空文档为 0）"""
    if char_length <= 0:
        return 0
    return max(1, math.ceil(char_length / PAGE_CHARS_PER_PAGE))


def assign_estimated_pages(blocks: Sequence["Block"], content_length: int) -> int:
    """给没有真实页码的块回填**估算页码**（就地修改），返回估算总页数

    规则：``page = 1 + char_start // PAGE_CHARS_PER_PAGE``，并截断到总页数，
    因此任意块的页码都落在 ``1..page_count`` 内，不会出现
    ``page_start > page_count``。
    """
    total = estimate_page_count(content_length)
    if not total:
        return 0
    for blk in blocks:
        if blk.page is None:
            blk.page = min(total, 1 + blk.char_start // PAGE_CHARS_PER_PAGE)
            blk.page_estimated = True
    return total


def detect_heading_level(text: str) -> Optional[int]:
    """根据文本形态推断标题层级；不是标题返回 None（无字号上下文的纯文本口径）。"""
    return _heading_level(text)


def _heading_level(
    text: str, size: float = 0.0, body_size: float = 0.0
) -> Optional[int]:
    """标题层级识别（实测规则口径，见实测报告 §4.1）。

    - ``size`` / ``body_size``：当前行字号与正文中位字号；顶级编号标题需字号明显
      大于正文，以排除正文中的编号列表项（"1. 系统要求" 之类）。
    """
    t = text.strip()
    if not t or len(t) > 80:
        return None

    if _MD_HEADING_RE.match(t):
        return len(_MD_HEADING_RE.match(t).group(1))  # type: ignore[union-attr]

    if _CHAPTER_RE.match(t) or _CHAPTER_EN_RE.match(t):
        # "第4章给出系统设计；第5章说明系统实现…"这类是正文句子而非章节标题：
        # 章节号之后必须是短标题，不能带分句标点
        m_ch = _CHAPTER_NUM_RE.match(t)
        rest = t[m_ch.end() :].strip(" \t、.:：") if m_ch else t
        if rest and any(p in rest for p in "。；，;,"):
            return None
        return 1

    # "关键词：xxx"这类其实是正文行，不能被当作章节标题
    if _SPECIAL_SECTION_RE.match(t):
        if len(t) > 12 or "：" in t or ":" in t:
            return None
        return 1

    m = _SECTION_NUM_RE.match(t)
    if m:
        number, title = m.group(1), m.group(2)
        depth = number.count(".") + 1
        has_cjk = any("\u4e00" <= ch <= "\u9fff" for ch in title)
        has_latin = bool(re.search(r"[A-Za-z]", title))
        # 至少带一个点（1.1），编号后是中文/英文标题，长度受控，才认为是小节标题，
        # 避免把 "1.8 seconds." 这类英文正文误判为标题（标题不以句点收尾）
        if (
            depth >= 2
            and len(t) <= 60
            and (has_cjk or has_latin)
            and not title.rstrip().endswith(".")
        ):
            return min(depth, 3)

    m_top = _TOP_NUM_RE.match(t)
    if m_top and len(t) <= 50:
        title = m_top.group(2)
        if t.endswith(("。", "；", "，", ",", ".")):
            return None
        # 顶级编号标题：字号需明显大于正文（排除正文列表项）
        if body_size and size and size < body_size * 1.2:
            return None
        if len(t) <= 40:
            return 1

    if _CN_ENUM_RE.match(t) and len(t) <= 40:
        return 2
    return None


def _clean_heading_text(text: str) -> str:
    """标题去装饰字符与 markdown 井号"""
    t = text.strip()
    m = _MD_HEADING_RE.match(t)
    if m:
        t = m.group(2)
    return t.strip(" #*　\t")


@dataclass
class Block:
    """文档中的一个内容块（按阅读顺序）"""

    text: str
    kind: str = "paragraph"  # paragraph | heading | table | list
    page: Optional[int] = None  # 1-based 页码；PDF 为真实页码，其余格式为估算页码
    paragraph: int = 0  # 1-based 块序号（全文连续）
    level: Optional[int] = None  # 标题层级（仅 heading）
    style: str = ""  # 原始样式名（DOCX）
    page_estimated: bool = False  # 页码是否来自估算（无真实分页的格式）
    char_start: int = 0  # 在 LoadedDocument.content 中的起始偏移
    char_end: int = 0  # 结束偏移（不含）

    @property
    def is_heading(self) -> bool:
        return self.kind == "heading"

    @property
    def title(self) -> str:
        return _clean_heading_text(self.text)


@dataclass
class LoadedDocument:
    """解析后的文档对象"""

    source: str  # 原始文件路径或 URL
    filename: str
    content: str  # 规范化全文（块按阅读顺序以空行拼接）
    metadata: Dict[str, str] = field(default_factory=dict)
    blocks: List[Block] = field(default_factory=list)

    def __len__(self) -> int:
        return len(self.content)

    @property
    def has_structure(self) -> bool:
        """是否解析出可用结构（有块即认为有结构）"""
        return bool(self.blocks)

    @property
    def page_count(self) -> int:
        pages = [b.page for b in self.blocks if b.page]
        return max(pages) if pages else 0

    @property
    def estimated_page_count(self) -> int:
        """页数：有真实分页用真实页数，否则按每页约 1200 字估算

        估算口径与 :func:`assign_estimated_pages` 的逐块回填严格一致
        （向上取整），保证任意块的 ``page_start`` 不会大于 ``page_count``。
        """
        real = self.page_count
        if real:
            return real
        return estimate_page_count(len(self.content))

    @property
    def has_real_pages(self) -> bool:
        """是否有真实分页（PDF）；估算页码不算真实分页"""
        return any(b.page and not b.page_estimated for b in self.blocks)

    @property
    def has_headings(self) -> bool:
        return any(b.is_heading for b in self.blocks)


class DocumentLoader:
    """统一文档加载入口（输出块序列 + 全文）"""

    SUPPORTED_EXTENSIONS = {".pdf", ".docx", ".md", ".markdown", ".txt", ".html", ".htm"}

    # 判定页眉页脚：在多页重复出现且较短的文本行
    HEADER_FOOTER_MIN_RATIO = 0.6

    def __init__(self, drop_header_footer: bool = True):
        self.drop_header_footer = drop_header_footer
        # 最近一次 PDF 解析的版面元数据（页码 / 扫描件标记 / 摘要首句 / 词条数 / 目录页）
        self.last_pdf_meta: Dict[str, Any] = {}

    def load(self, file_path: str | Path) -> LoadedDocument:
        """加载单个文档,自动按扩展名分发解析器"""
        path = Path(file_path)
        if not path.exists():
            raise FileNotFoundError(f"文件不存在: {file_path}")

        ext = path.suffix.lower()
        if ext not in self.SUPPORTED_EXTENSIONS:
            raise ValueError(
                f"不支持的文件类型: {ext}。"
                f"支持的格式: {', '.join(sorted(self.SUPPORTED_EXTENSIONS))}"
            )

        logger.info(f"开始解析文档: {path.name} ({ext})")

        pdf_meta: Dict[str, Any] = {}
        if ext == ".pdf":
            blocks = self._load_pdf(path)
            pdf_meta = dict(self.last_pdf_meta or {})
        elif ext == ".docx":
            blocks = self._load_docx(path)
        elif ext in {".md", ".markdown"}:
            blocks = self._load_markdown(path)
        elif ext == ".txt":
            blocks = self._load_text(path)
        elif ext in {".html", ".htm"}:
            blocks = self._load_html(path)
        else:  # pragma: no cover
            raise ValueError(f"未实现的解析器: {ext}")

        content = self._assemble(blocks)

        # 无真实分页的格式（DOCX / MD / TXT / HTML）按 1200 字/页估算页码，
        # 保证前端溯源对各类文档表现一致，且 page_start 永远 <= page_count
        has_real_pages = any(b.page for b in blocks)
        estimated_total = 0
        if not has_real_pages:
            estimated_total = assign_estimated_pages(blocks, len(content))

        pdf_page_count = int(pdf_meta.get("page_count") or 0)
        real_page_count = max([b.page for b in blocks if b.page], default=0)
        doc = LoadedDocument(
            source=str(path.absolute()),
            filename=path.name,
            content=content,
            metadata={
                "extension": ext,
                "size_bytes": str(path.stat().st_size),
                "block_count": str(len(blocks)),
                "page_count": str(pdf_page_count or real_page_count),
                "heading_count": str(sum(1 for b in blocks if b.is_heading)),
                "needs_ocr": "true" if pdf_meta.get("needs_ocr") else "false",
                "word_count": str(pdf_meta.get("word_count") or count_words(content)),
                "summary_one_line": pdf_meta.get("summary_one_line") or "",
                "toc_pages": ",".join(str(p) for p in pdf_meta.get("toc_pages") or []),
            },
            blocks=blocks,
        )
        if not has_real_pages:
            doc.metadata["page_count_estimated"] = "true"
            doc.metadata["estimated_page_count"] = str(estimated_total)
        # OCR 分支的解析元数据（ocr_source / ocr_pages / ocr_tables ...）随文档透传，
        # 供切块元数据、统计脚本与接口排查用；非字符串值（regions 等）不透传。
        for key, value in pdf_meta.items():
            if isinstance(value, str) and key not in doc.metadata:
                doc.metadata[key] = value
        logger.info(
            f"文档解析完成: {path.name} "
            f"({len(content)} 字符, {len(blocks)} 块, "
            f"{doc.metadata['heading_count']} 个标题)"
        )
        return doc

    def load_batch(self, paths: Sequence[str | Path]) -> List[LoadedDocument]:
        """批量加载文档,失败的跳过并记录日志"""
        results: List[LoadedDocument] = []
        for p in paths:
            try:
                results.append(self.load(p))
            except Exception as exc:
                logger.warning(f"跳过文档 {p}: {exc}")
        return results

    # ---- 组装 ----

    @staticmethod
    def _assemble(blocks: List[Block]) -> str:
        """把块按顺序拼成全文，并回填每个块的 char_start / char_end 与段序号"""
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
        # 去掉被跳过的空块
        blocks[:] = [b for b in blocks if b.text.strip()]
        return "".join(parts)

    # ---- PDF ----

    def _load_pdf(self, path: Path) -> List[Block]:
        """逐页解析 PDF；返回块序列，版面元数据写入 ``self.last_pdf_meta``。

        纯图扫描件（全文字符 ≤ 阈值）：标记 ``needs_ocr`` 并返回空块序列，
        不做 OCR、不回退整页文本、不伪造 chunk。
        """
        import pdfplumber

        pages_lines: List[List[Tuple[str, float, float]]] = []  # (text, size, top)
        page_items: Dict[int, List[Tuple[float, str, str, float]]] = {}
        page_texts: Dict[int, str] = {}
        page_lines_raw: Dict[int, List[str]] = {}
        total_chars = 0

        with pdfplumber.open(str(path)) as pdf:
            page_count = len(pdf.pages)
            for pno, page in enumerate(pdf.pages, start=1):
                try:
                    lines = self._pdf_lines(page)
                except Exception as exc:  # pragma: no cover - 个别损坏页
                    logger.warning(f"解析 PDF 第 {pno} 页失败: {exc}")
                    lines = []
                try:
                    tables = self._pdf_tables(page)
                except Exception as exc:  # pragma: no cover
                    logger.warning(f"提取 PDF 第 {pno} 页表格失败: {exc}")
                    tables = []

                # 表格区域内的行文本会被单元格文本重复覆盖 → 丢弃这些行
                if tables:
                    spans = [(t, b) for _, t, b in tables]
                    lines = [
                        ln
                        for ln in lines
                        if not any(t - 2 <= ln[2] <= b + 2 for t, b in spans)
                    ]

                page_text = "\n".join(text for text, *_ in lines)
                page_texts[pno] = page_text
                page_lines_raw[pno] = [text for text, *_ in lines]
                total_chars += len(page_text.strip())
                pages_lines.append(lines)
                items: List[Tuple[float, str, str, float]] = [
                    (top, "line", text, size) for text, size, top in lines
                ] + [(top, "table", text, 0.0) for text, top, _ in tables]
                items.sort(key=lambda x: x[0])
                page_items[pno] = items

        self.last_pdf_meta = {"page_count": page_count}

        # 0 页（/Kids [] / Count 0）或结构损坏：不是扫描件，走失败隔离，不能误判 needs_ocr
        if page_count <= 0:
            raise ValueError("PDF 无有效页面（0 页）或文件已损坏，无法解析")

        # 扫描件判定：全文几乎无字符层 → 走离线 OCR 产物（若已落盘），否则标记 needs_ocr
        if total_chars <= SCANNED_CHAR_THRESHOLD:
            ocr_result = self._load_ocr_blocks(path)
            if ocr_result is not None:
                ocr_blocks, ocr_meta = ocr_result
                self.last_pdf_meta.update(ocr_meta)
                self.last_pdf_meta.update(
                    {"needs_ocr": False, "summary_one_line": None, "toc_pages": [], "regions": {}}
                )
                return ocr_blocks
            logger.warning(f"纯图扫描件且无本地 OCR 产物，标记 needs_ocr 并跳过切块: {path.name}")
            self.last_pdf_meta.update(
                {"needs_ocr": True, "summary_one_line": None, "word_count": 0,
                 "toc_pages": [], "regions": {}}
            )
            return []

        # 期刊分支：页数少 + 有摘要/关键词 + 无"第X章" → 双栏重排 + 期刊标题 + 参考文献整段排除
        from app.core.journal_layout import build_journal_blocks, looks_like_journal

        if looks_like_journal(page_count, "\n".join(page_texts.values())):
            j_blocks, j_stats = build_journal_blocks(str(path))
            if j_blocks:
                self.last_pdf_meta.update(j_stats.as_metadata())
                self.last_pdf_meta.update(
                    {
                        "needs_ocr": False,
                        "toc_pages": [],
                        "regions": {},
                        "word_count": count_words("\n".join(b.text for b in j_blocks)),
                        "summary_one_line": self._journal_summary(j_blocks),
                    }
                )
                return j_blocks
            logger.warning(f"期刊分支未产出块，回退通用 PDF 分支: {path.name}")

        # 版面分流 + 目录页识别（实测口径）
        regions = {
            pno: _classify_page(page_texts[pno], len(page_lines_raw[pno]), pno)
            for pno in page_texts
        }
        toc_pages = set(
            _toc_page_numbers(
                regions,
                {p: {"text": page_texts[p], "n_lines": len(page_lines_raw[p])} for p in page_texts},
            )
        )
        self.last_pdf_meta.update(
            {"regions": regions, "toc_pages": sorted(toc_pages), "needs_ocr": False}
        )

        noise = self._detect_header_footer(pages_lines)

        # 正文字号中位数（长度 >15 的行），供顶级编号标题字号门控
        sizes = sorted(
            size for lines in pages_lines for _, size, _ in lines if size > 0
        )
        body_size = sizes[len(sizes) // 2] if sizes else 0.0

        blocks: List[Block] = []
        for pno, lines in enumerate(pages_lines, start=1):
            # 封面 / 声明 / 目录页整页排除；目录区间内的溢出页一并排除
            if regions[pno] in _SKIP_REGIONS or pno in toc_pages:
                logger.debug(f"跳过 {regions[pno]} 版面: 第 {pno} 页")
                continue
            page_blocks = self._items_to_blocks(page_items[pno], pno, body_size, noise)
            blocks.extend(page_blocks)

        blocks = self._merge_wrapped_headings(blocks)
        # 题名行兜底：与文档标题高度相似的首个无编号一级标题降级为正文，
        # 避免 ``1.4`` 这类子节挂到"论文题名"这个假一级标题下（实测微信思政篇）
        self._demote_title_heading(blocks, path)

        # 防御性兜底：字符级解析意外为空但确有文本层时，退回整页文本
        if not blocks:
            logger.warning(f"PDF 未解析出字符级内容,回退整页文本: {path.name}")
            with pdfplumber.open(str(path)) as pdf:
                for pno, page in enumerate(pdf.pages, start=1):
                    text = normalize_text(page.extract_text() or "")
                    if text:
                        blocks.append(Block(text=text, kind="paragraph", page=pno))

        self.last_pdf_meta["summary_one_line"] = extract_summary_one_line(
            page_lines_raw, regions, noise
        )
        self.last_pdf_meta["word_count"] = count_words(
            "\n".join(b.text for b in blocks)
        )
        return blocks

    # ---- 扫描件：离线 OCR 产物（PaddleOCR-VL per-page Markdown）----

    def _load_ocr_blocks(
        self, path: Path
    ) -> Optional[Tuple[List[Block], Dict[str, Any]]]:
        """尝试从 ``<ocr_dir>/<doc_id>/page_XXXX.md`` 组装块序列。

        OCR 是一次性离线数据准备：产物落本地 markdown，在线服务只读文件，
        不进在线链路、断网也能跑。没有产物时返回 None，由调用方退回 needs_ocr。
        """
        try:
            from app.config import get_settings
            from app.core.ocr_markdown import build_ocr_document
        except Exception as exc:  # pragma: no cover - 配置不可用时按无产物处理
            logger.warning(f"OCR 分支不可用（{exc}），退回 needs_ocr")
            return None

        doc_id = hashlib.md5(str(path.absolute()).encode("utf-8")).hexdigest()[:12]
        ocr_root = get_settings().ocr_dir
        ocr_doc = build_ocr_document(
            path, doc_id=doc_id, ocr_root=ocr_root, title_hint=path.stem.split("_")[0]
        )
        if ocr_doc is None:
            return None
        return ocr_doc.blocks, dict(ocr_doc.metadata)

    @staticmethod
    def _demote_title_heading(blocks: List[Block], path: Path) -> None:
        """把「论文题名」这个假一级标题降级为正文段落（原地修改）。

        扫描件题名常被字号兜底提升成标题；文本层 PDF 的封面题名页虽已整页排除，
        但正文首页重复题名的情况仍存在（实测微信思政篇 ``1.4`` 挂在题名行下）。
        判据：首个标题、无编号、层级为 1、与文件名标题部分相似度 ≥0.6。
        """
        from app.core.ocr_markdown import _level_from_numbering, _title_similarity

        hint = path.stem.split("_")[0]
        if not hint:
            return
        for blk in blocks:
            if not blk.is_heading:
                continue
            if (blk.level or 1) != 1 or _level_from_numbering(blk.text) is not None:
                return  # 首个标题不是"无编号一级标题"，不动
            if _title_similarity(blk.text, hint) >= 0.6:
                logger.debug(f"题名行降级为正文: {blk.text[:30]}")
                blk.kind = "paragraph"
                blk.level = None
            return

    @staticmethod
    def _journal_summary(blocks: Sequence[Block]) -> str:
        """期刊"一句话摘要"：取「摘要」标题后的第一段前 60 字。"""
        for i, blk in enumerate(blocks):
            if blk.is_heading and re.match(r"^(摘\s*要|Abstract)", blk.title, re.IGNORECASE):
                for nxt in blocks[i + 1 : i + 4]:
                    if not nxt.is_heading and len(nxt.text.strip()) > 10:
                        return nxt.text.strip()[:60]
        for blk in blocks:
            if not blk.is_heading and len(blk.text.strip()) > 20:
                return blk.text.strip()[:60]
        return ""

    @staticmethod
    def _pdf_lines(page) -> List[Tuple[str, float, float]]:
        """按 y 坐标把字符聚合成行，返回 [(行文本, 该行最大字号, 行顶 y)]"""
        chars = page.chars or []
        if not chars:
            text = page.extract_text() or ""
            return [(ln, 0.0, 0.0) for ln in text.splitlines() if ln.strip()]

        # 按 doctop 聚类（容差 3pt 视为同一行）
        rows: List[List[dict]] = []
        for ch in sorted(chars, key=lambda c: (round(c.get("doctop", 0), 1), c.get("x0", 0))):
            top = float(ch.get("doctop", ch.get("top", 0)))
            if rows and abs(float(rows[-1][0].get("doctop", rows[-1][0].get("top", 0))) - top) <= 3:
                rows[-1].append(ch)
            else:
                rows.append([ch])

        lines: List[Tuple[str, float, float]] = []
        for row in rows:
            row.sort(key=lambda c: c.get("x0", 0))
            text = "".join(c.get("text", "") for c in row)
            size = max((float(c.get("size", 0.0)) for c in row), default=0.0)
            top = min(float(c.get("doctop", c.get("top", 0))) for c in row)
            if text.strip():
                lines.append((text, size, top))
        return lines

    @staticmethod
    def _pdf_tables(page) -> List[Tuple[str, float, float]]:
        """提取表格，返回 [(扁平化文本, 表格上沿, 表格下沿)]

        坐标统一换算成 doctop（与行坐标同一坐标系），便于按阅读顺序与正文行交错。
        """
        out: List[Tuple[str, float, float]] = []
        # 表格 bbox 用页内 top，正文行用文档级 doctop，差值为该页偏移
        offset = 0.0
        if page.chars:
            ch = page.chars[0]
            offset = float(ch.get("doctop", 0)) - float(ch.get("top", 0))
        for table in page.find_tables() or []:
            rows: List[str] = []
            for row in table.extract() or []:
                cells = [normalize_text(c or "") for c in row]
                if any(cells):
                    rows.append(" | ".join(cells))
            if not rows:
                continue
            top = float(table.bbox[1]) + offset
            bottom = float(table.bbox[3]) + offset
            out.append(("\n".join(rows), top, bottom))
        return out

    @staticmethod
    def _median_size(lines: List[Tuple[str, float, float]]) -> float:
        sizes = [s for _, s, _ in lines if s > 0]
        if not sizes:
            return 0.0
        sizes.sort()
        return sizes[len(sizes) // 2]

    # 段落结束标点：出现即视为段落结束，不再与下一行合并
    # 注意不含 "；" "：" —— 它们在中文里是段内分句，折行后仍属同一段
    PARAGRAPH_END = tuple("。！？!?…")
    CLOSING_MARKS = tuple("\"”’）)》」』】")

    @classmethod
    def _ends_sentence(cls, text: str) -> bool:
        t = text.rstrip()
        while t and t[-1] in cls.CLOSING_MARKS:
            t = t[:-1].rstrip()
        return bool(t) and t.endswith(cls.PARAGRAPH_END)

    @staticmethod
    def _join_lines(left: str, right: str) -> str:
        """拼接被 PDF 折行打断的同一段文本（中文直接相连，西文补空格）"""
        if not left:
            return right
        if not right:
            return left
        if left[-1].isascii() and left[-1].isalnum() and right[0].isascii() and right[0].isalnum():
            return f"{left} {right}"
        return left + right

    @staticmethod
    def _line_pitch(lines: List[Tuple[str, float, float]], body_size: float) -> float:
        """估计页内正文行距（相邻正文行的 top 差值中位数）

        Word 导出的 PDF 行距常是字号的 1.9 倍以上，用固定倍数判断会把同一段
        的折行误拆开；这里用本页实际行距作基准，段间距（通常再大 20%+）自然被排除。
        """
        gaps: List[float] = []
        prev_top: Optional[float] = None
        for _, size, top in lines:
            if body_size and size and abs(size - body_size) <= body_size * 0.15:
                if prev_top is not None and top > prev_top:
                    gaps.append(top - prev_top)
                prev_top = top
            else:
                prev_top = None
        if not gaps:
            return 0.0
        gaps.sort()
        return gaps[len(gaps) // 2]

    def _lines_to_blocks(
        self,
        lines: List[Tuple[str, float, float]],
        pno: int,
        body_size: float,
        noise: set,
    ) -> List[Block]:
        """行 → 块（无表格时的便捷入口）"""
        items = [(top, "line", text, size) for text, size, top in lines]
        return self._items_to_blocks(items, pno, body_size, noise)

    def _items_to_blocks(
        self,
        items: List[Tuple[float, str, str, float]],
        pno: int,
        body_size: float,
        noise: set,
    ) -> List[Block]:
        """按阅读顺序把行/表格转为块：先判标题，再把断行还原成完整段落

        items 为 [(top, kind, text, size)]，kind ∈ {"line", "table"}，已按 top 排序。
        """
        blocks: List[Block] = []
        buf: Optional[Block] = None
        prev_top = 0.0
        prev_size = 0.0
        lines = [
            (text, size, top) for top, kind, text, size in items if kind == "line"
        ]
        pitch = self._line_pitch(lines, body_size)

        def flush():
            nonlocal buf
            if buf is not None:
                blocks.append(buf)
                buf = None

        for top, kind, text, size in items:
            if kind == "table":
                flush()
                blocks.append(Block(text=text, kind="table", page=pno))
                prev_top, prev_size = 0.0, 0.0
                continue

            clean = normalize_text(_PUA_RE.sub("", text))
            if (
                not clean
                or _JUST_NOISE_RE.match(clean)
                or is_page_noise(clean)
                or clean in noise
            ):
                continue

            level = _heading_level(clean, size, body_size)
            # 字号显著大于正文且不太长 → 兜底视为一级标题（与实测 1.2 倍门控对齐）；
            # 纯英文 / 无编号的放大行多为题名或残片，不兜底成标题，避免误挂子节
            if (
                level is None
                and body_size
                and size >= body_size * 1.2
                and len(clean) <= 60
                and (
                    any("\u4e00" <= ch <= "\u9fff" for ch in clean)
                    or any(ch.isdigit() for ch in clean)
                )
            ):
                level = 1

            if level is not None:
                flush()
                blocks.append(
                    Block(
                        text=clean,
                        kind="heading",
                        page=pno,
                        level=min(level, 4),
                        style=f"pdf-size-{size:.1f}",
                    )
                )
                prev_top, prev_size = top, size
                continue

            # 行距正常（未明显拉开）且上一行没有段落结束标点 → 同一段落的折行
            gap = top - prev_top if prev_top > 0 else float("inf")
            normal_pitch = pitch * 1.15 if pitch > 0 else prev_size * 1.5
            gap_ok = gap <= max(normal_pitch, prev_size * 1.2)
            if buf is not None and gap_ok and not self._ends_sentence(buf.text):
                buf.text = self._join_lines(buf.text, clean)
            else:
                flush()
                buf = Block(text=clean, kind="paragraph", page=pno)
            prev_top, prev_size = top, size

        flush()
        return blocks

    @staticmethod
    def _is_toc_page(page_blocks: List[Block]) -> bool:
        """目录页判定：全部是标题行、没有正文行，且标题行数量 >= 5"""
        if len(page_blocks) < 5:
            return False
        headings = sum(1 for b in page_blocks if b.is_heading)
        return headings >= 5 and headings == len(page_blocks)

    @staticmethod
    def _strip_toc(blocks: List[Block]) -> List[Block]:
        """去掉目录区（目录标题 + 只有标题行、没有正文的一段）

        DOCX 的目录常被渲染成一串 Normal 样式段落（"1.1 研究背景"…），会被标题
        正则误判为章节；这里把"从目录标题到第一段正文之间"的条目丢弃，只保留其中
        最后一个"第 X 章"起始的连续片段（那通常是真实章节的起点）。
        """
        idx = None
        for i, b in enumerate(blocks):
            if b.is_heading and b.title.replace(" ", "") in {"目录", "contents"}:
                idx = i
                break
        if idx is None:
            return blocks

        first_para = None
        for j in range(idx + 1, len(blocks)):
            if not blocks[j].is_heading:
                first_para = j
                break
        if first_para is None:
            return blocks

        region = blocks[idx + 1 : first_para]
        keep_from = None
        for k, b in enumerate(region):
            if b.is_heading and _CHAPTER_RE.match(b.text):
                keep_from = k
        if keep_from is None:
            keep_from = len(region)
        keep = region[keep_from:]
        logger.debug(f"跳过目录条目 {len(region) - len(keep)} 条")
        return blocks[:idx] + keep + blocks[first_para:]

    @staticmethod
    def _merge_wrapped_headings(blocks: List[Block]) -> List[Block]:
        """合并被换行拆断的同级标题（如封面大标题被排成两行）

        只合并"第二行不是独立标题形态（无编号/章节字样）"且同页同字号同层级的
        相邻标题块，避免把 "1.1 研究背景" 与 "1.2 研究意义" 错误合并。
        """
        merged: List[Block] = []
        for blk in blocks:
            if (
                merged
                and merged[-1].is_heading
                and blk.is_heading
                and merged[-1].level == blk.level
                and merged[-1].page == blk.page
                and merged[-1].style == blk.style
                and detect_heading_level(blk.text) is None
                and len(merged[-1].text) + len(blk.text) <= 60
                and not merged[-1].text.endswith(("。", "；", "：", "，", ".", ";", ":", ","))
            ):
                merged[-1].text = merged[-1].text + blk.text
                continue
            merged.append(blk)
        return merged

    def _detect_header_footer(self, pages_lines: List[List[Tuple[str, float, float]]]) -> set:
        """识别跨页重复出现的短行（页眉/页脚/页边标题）"""
        if not self.drop_header_footer or len(pages_lines) < 3:
            return set()

        counts: Dict[str, int] = {}
        for lines in pages_lines:
            seen = {normalize_text(t) for t, *_ in lines}
            for text in seen:
                if text and len(text) <= 40:
                    counts[text] = counts.get(text, 0) + 1

        threshold = max(3, int(len(pages_lines) * self.HEADER_FOOTER_MIN_RATIO))
        noise = {t for t, c in counts.items() if c >= threshold}
        if noise:
            logger.debug(f"过滤跨页重复行 {len(noise)} 条（页眉/页脚）")
        return noise

    # ---- DOCX ----

    def _load_docx(self, path: Path) -> List[Block]:
        from docx import Document
        from docx.table import Table
        from docx.text.paragraph import Paragraph

        doc = Document(str(path))
        blocks: List[Block] = []

        # 按 body 子元素顺序遍历，保证段落与表格的原始出现顺序
        for element in self._iter_docx_body(doc):
            if isinstance(element, Paragraph):
                text = normalize_text(element.text)
                if not text:
                    continue
                style_name = ""
                try:
                    style_name = element.style.name or ""
                except Exception:  # pragma: no cover
                    style_name = ""

                level = self._docx_heading_level(style_name, text)
                if level is not None:
                    blocks.append(
                        Block(
                            text=text,
                            kind="heading",
                            level=min(level, 4),
                            style=style_name,
                        )
                    )
                else:
                    kind = "list" if style_name.lower().startswith("list") else "paragraph"
                    blocks.append(Block(text=text, kind=kind, style=style_name))

            elif isinstance(element, Table):
                rows: List[str] = []
                for row in element.rows:
                    cells = [normalize_text(c.text or "") for c in row.cells]
                    if any(cells):
                        rows.append(" | ".join(cells))
                if rows:
                    blocks.append(Block(text="\n".join(rows), kind="table", style="table"))
        return self._strip_toc(blocks)

    @staticmethod
    def _iter_docx_body(doc):
        """按阅读顺序产出 Paragraph / Table 对象"""
        from docx.table import Table
        from docx.text.paragraph import Paragraph

        body = doc.element.body
        for child in body.iterchildren():
            tag = child.tag.split("}")[-1]
            if tag == "p":
                yield Paragraph(child, doc)
            elif tag == "tbl":
                yield Table(child, doc)

    @staticmethod
    def _docx_heading_level(style_name: str, text: str) -> Optional[int]:
        """样式名优先，文本正则兜底"""
        name = (style_name or "").strip()
        m = re.match(r"^(?:Heading|标题)\s*(\d)$", name, re.IGNORECASE)
        if m:
            return int(m.group(1))
        if name.lower() in {"title", "标题"}:
            return 1
        return detect_heading_level(text)

    # ---- 其它格式 ----

    def _load_markdown(self, path: Path) -> List[Block]:
        raw = path.read_text(encoding="utf-8", errors="replace")
        blocks: List[Block] = []
        buffer: List[str] = []

        def flush():
            if buffer:
                text = normalize_text("\n".join(buffer))
                if text:
                    blocks.append(Block(text=text, kind="paragraph"))
                buffer.clear()

        for line in raw.splitlines():
            m = _MD_HEADING_RE.match(line.strip())
            if m:
                flush()
                blocks.append(
                    Block(
                        text=_clean_heading_text(line),
                        kind="heading",
                        level=len(m.group(1)),
                        style="markdown",
                    )
                )
            elif not line.strip():
                flush()
            else:
                buffer.append(line)
        flush()
        if not blocks:  # 空文件兜底
            text = normalize_text(raw)
            if text:
                blocks.append(Block(text=text, kind="paragraph"))
        return blocks

    def _load_text(self, path: Path) -> List[Block]:
        raw = path.read_text(encoding="utf-8", errors="replace")
        blocks: List[Block] = []
        for chunk in re.split(r"\n\s*\n", raw):
            text = normalize_text(chunk)
            if not text:
                continue
            level = detect_heading_level(text)
            blocks.append(
                Block(text=text, kind="heading" if level else "paragraph", level=level)
            )
        if not blocks:
            text = normalize_text(raw)
            if text:
                blocks.append(Block(text=text, kind="paragraph"))
        return blocks

    def _load_html(self, path: Path) -> List[Block]:
        from bs4 import BeautifulSoup

        html = path.read_text(encoding="utf-8", errors="replace")
        soup = BeautifulSoup(html, "html.parser")
        for tag in soup(["script", "style"]):
            tag.decompose()

        blocks: List[Block] = []
        for el in soup.find_all(["h1", "h2", "h3", "h4", "h5", "h6", "p", "li", "table"]):
            text = normalize_text(el.get_text(separator="\n"))
            if not text:
                continue
            if el.name and el.name.startswith("h"):
                blocks.append(Block(text=text, kind="heading", level=int(el.name[1])))
            elif el.name == "table":
                blocks.append(Block(text=text, kind="table"))
            else:
                blocks.append(Block(text=text, kind="paragraph"))

        if not blocks:  # 无结构化标签时退化为纯文本
            text = normalize_text(soup.get_text(separator="\n"))
            if text:
                blocks.append(Block(text=text, kind="paragraph"))
        return blocks