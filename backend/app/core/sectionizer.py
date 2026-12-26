"""章节树与章节内滑动窗口切片

本模块把 :class:`~app.core.document_loader.LoadedDocument` 的块序列转成

1. **章节树**：以标题块为界，按层级（第1章 / 1.1 / 1.1.1）建立父子关系；
2. **章节内滑动窗口切片**：每个章节内部独立切分（窗口 500 字 / 重叠 50 字），
   不跨章节；
3. **完整锚点**：每个 chunk 记录
   ``doc_id / section_id / section_path / paragraph_start..end /
   char_start..end / page_start..end``，可以精确定位回原文的页码、章节与段落。
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence

from app.config import get_settings
from app.core.chunker import TextChunk
from app.core.document_loader import (
    Block,
    LoadedDocument,
    assign_estimated_pages,
)
from app.utils.logger import logger

# 切块策略标识（与 /api/health 及每个 chunk 元数据保持一致）
CHUNK_STRATEGY_V2 = "section_tree_v2"  # 章节树贪心打包（默认）
CHUNK_STRATEGY_V1 = "section_window_v1"  # 旧章节内滑动窗口（回退开关）
CHUNK_STRATEGY = CHUNK_STRATEGY_V2
CHUNKER_VERSION = "2.0"

ROOT_SECTION_TITLE = "(正文)"

# 伪一级板块：论文前置 / 后置版面板块，只做平级标注，不参与父子挂载。
# 摘要 / Abstract / 关键词 / 目录 / 参考文献 / 致谢 / 附录 / 攻读成果等都在此列。
_PSEUDO_SECTION_RE = re.compile(
    r"^(?:摘\s*要|Abstract|ABSTRACT|关\s*键\s*词|Key\s*words|KEY\s*WORDS|"
    r"目\s*录|Contents|CONTENTS|参考文献|References|REFERENCES|致\s*谢|"
    r"Acknowledg\w*|附\s*录|Appendix|攻读[\s\S]{0,12}(?:论文|成果|研究成果)|"
    # 封面 / 声明页的载体性标题（扫描件 OCR 会把它们做成 # 标题）
    r"[硕士博士学士]学位论文|原创性声明|独创性声明|学位论文使用授权|"
    r"关于学位论文使用权的?说明|作者签名|导师签名|学位论文版权使用授权书)",
    re.IGNORECASE,
)


def _is_pseudo_section(title: str) -> bool:
    """判断标题是否为「不参与父子挂载」的板块 / 噪声标题。

    - 伪一级板块（摘要 / Abstract / 目录 / 参考文献 / 致谢 / 附录 等）是前置或后置
      版面，只做平级标注；level≥2 的子节不得挂到它们下面。
    - 解析残片（零散假名 / 字母，无中文、无编号且长度 ≤2）不是真实章节，同样不能
      作为后续子节的父节点。
    """
    t = title.strip()
    if not t:
        return True
    if _PSEUDO_SECTION_RE.match(t):
        return True
    has_cjk = any("\u4e00" <= ch <= "\u9fff" for ch in t)
    has_digit = any(ch.isdigit() for ch in t)
    if not has_cjk and not has_digit and len(t) <= 2:
        return True
    return False


@dataclass
class Section:
    """章节节点"""

    section_id: str
    title: str
    level: int
    path: str
    parent_id: Optional[str] = None
    child_ids: List[str] = field(default_factory=list)
    block_indexes: List[int] = field(default_factory=list)  # 仅属于本节的块（不含子节）
    page_start: Optional[int] = None
    page_end: Optional[int] = None
    paragraph_start: Optional[int] = None
    paragraph_end: Optional[int] = None
    heading_block_index: Optional[int] = None  # 标题块下标（根节为 None）

    @property
    def is_leaf(self) -> bool:
        return not self.child_ids


@dataclass
class SectionTree:
    """章节树"""

    sections: Dict[str, Section] = field(default_factory=dict)
    order: List[str] = field(default_factory=list)

    @property
    def root(self) -> Optional[Section]:
        for sid in self.order:
            sec = self.sections[sid]
            if sec.parent_id is None:
                return sec
        return None

    def get(self, section_id: str) -> Optional[Section]:
        return self.sections.get(section_id)

    def to_dict(self) -> Dict[str, dict]:
        """导出为可序列化结构（供接口/调试）"""
        return {
            sid: {
                "section_id": sec.section_id,
                "title": sec.title,
                "level": sec.level,
                "path": sec.path,
                "parent_id": sec.parent_id,
                "child_ids": list(sec.child_ids),
                "page_start": sec.page_start,
                "page_end": sec.page_end,
                "paragraph_start": sec.paragraph_start,
                "paragraph_end": sec.paragraph_end,
            }
            for sid, sec in self.sections.items()
        }


def _make_section_id(doc_id: str, order_index: int) -> str:
    return hashlib.md5(f"{doc_id}|sec|{order_index}".encode("utf-8")).hexdigest()[:12]


def build_section_tree(
    blocks: Sequence[Block],
    doc_id: str = "",
) -> SectionTree:
    """按标题块建立章节树

    - 第一个标题之前的块归入根节 ``(正文)``（level 0）
    - 标题层级跳级（如从 1 直接到 3）时，挂到最近的较低层级祖先下
    - 伪一级板块（摘要 / Abstract / 目录 / 参考文献 / 致谢 / 附录 等）与解析残片
      只做平级标注，不入挂载栈：后续真实章节挂到最近的真实一级章节，前面没有真实
      章节时作为顶层节点，``section_path`` 不会出现 ``Abstract > 1.4`` 这类串挂
    """
    tree = SectionTree()
    root = Section(
        section_id="root",
        title=ROOT_SECTION_TITLE,
        level=0,
        path=ROOT_SECTION_TITLE,
        parent_id=None,
    )
    tree.sections[root.section_id] = root
    tree.order.append(root.section_id)

    current = root
    # 可挂载祖先栈：只含 root 与真实章节；伪一级板块不入栈
    mount_stack: List[Section] = [root]

    for idx, blk in enumerate(blocks):
        if blk.is_heading:
            level = max(1, blk.level or 1)
            title = blk.title
            sec_id = _make_section_id(doc_id, len(tree.order))

            if _is_pseudo_section(title):
                # 伪板块 / 噪声残片：平级标注，路径只保留自身标题，不承接后续子节
                section = Section(
                    section_id=sec_id,
                    title=title,
                    level=level,
                    path=title,
                    parent_id=root.section_id,
                    heading_block_index=idx,
                )
                tree.sections[sec_id] = section
                tree.order.append(sec_id)
                root.child_ids.append(sec_id)
                current = section
                continue

            # 真实章节：在真实祖先栈上回退到合适层级
            while mount_stack and mount_stack[-1].level >= level:
                mount_stack.pop()
            parent = mount_stack[-1] if mount_stack else root
            path = f"{parent.path} > {title}" if parent.level > 0 else title
            section = Section(
                section_id=sec_id,
                title=title,
                level=level,
                path=path,
                parent_id=parent.section_id,
                heading_block_index=idx,
            )
            tree.sections[sec_id] = section
            tree.order.append(sec_id)
            parent.child_ids.append(sec_id)
            mount_stack.append(section)
            current = section
        else:
            current.block_indexes.append(idx)

    _fill_ranges(tree, blocks)
    return tree


def _fill_ranges(tree: SectionTree, blocks: Sequence[Block]) -> None:
    """自底向上填充段落范围与页码范围（含子节）"""
    for sid in reversed(tree.order):
        sec = tree.sections[sid]
        own = [blocks[i] for i in sec.block_indexes]
        if sec.heading_block_index is not None:
            own = [blocks[sec.heading_block_index]] + own

        child_blocks: List[Block] = []
        for cid in sec.child_ids:
            child = tree.sections[cid]
            if child.paragraph_start:
                # 子节段落范围已知（逆序遍历保证顺序），转为块列表统计页码
                child_blocks.extend(
                    b
                    for b in blocks
                    if child.paragraph_start <= b.paragraph <= (child.paragraph_end or 0)
                )

        all_blocks = own + child_blocks
        paragraphs = [b.paragraph for b in all_blocks if b.paragraph]
        pages = [b.page for b in all_blocks if b.page]
        sec.paragraph_start = min(paragraphs) if paragraphs else None
        sec.paragraph_end = max(paragraphs) if paragraphs else None
        sec.page_start = min(pages) if pages else None
        sec.page_end = max(pages) if pages else None


def _chunk_id(
    doc_id: str, section_id: str, char_start: int, char_end: int, seq: int
) -> str:
    """确定性 chunk_id：同一文档重跑切片顺序固定，seq 保证重叠块/超长块不撞 ID。"""
    return hashlib.md5(
        f"{doc_id}|{section_id}|{char_start}|{char_end}|{seq}".encode("utf-8")
    ).hexdigest()[:16]


def _page_range(blocks: Sequence[Block]) -> tuple[Optional[int], Optional[int]]:
    pages = [b.page for b in blocks if b.page]
    if not pages:
        return None, None
    return min(pages), max(pages)


def chunk_document(
    doc: LoadedDocument,
    doc_id: str = "",
    window: int = 500,
    overlap: int = 50,
    extra_metadata: Optional[Dict[str, str]] = None,
) -> List[TextChunk]:
    """把文档切成带完整锚点的 chunk 列表（章节内滑动窗口）

    Args:
        doc: 已解析文档（需含 blocks）
        doc_id: 文档标识（用于生成稳定的 chunk_id）
        window: 窗口大小（字符）
        overlap: 窗口重叠（字符），必须小于 window
        extra_metadata: 附加到每个 chunk 的元数据（如 doc_code、collection）

    Returns:
        TextChunk 列表（按阅读顺序）
    """
    if overlap >= window:
        raise ValueError(f"overlap ({overlap}) 必须小于 window ({window})")

    blocks = doc.blocks
    if not blocks:
        return []

    doc_id = doc_id or hashlib.md5(doc.source.encode("utf-8")).hexdigest()[:12]
    # 无真实分页的文档：按统一口径回填估算页码，保证锚点始终带 page_start/page_end
    has_real_pages = doc.has_real_pages
    if not has_real_pages:
        assign_estimated_pages(blocks, len(doc.content))
    tree = build_section_tree(blocks, doc_id=doc_id)
    extra = {k: str(v) for k, v in (extra_metadata or {}).items() if v is not None}

    settings = get_settings()
    strategy = settings.chunk_strategy
    if strategy not in (CHUNK_STRATEGY_V1, CHUNK_STRATEGY_V2):
        strategy = CHUNK_STRATEGY_V2
    packer = _greedy_pack if strategy == CHUNK_STRATEGY_V2 else _slide_window

    base_meta = {
        "filename": doc.filename,
        "doc_id": doc_id,
        "chunk_strategy": strategy,
        "chunker_version": CHUNKER_VERSION,
        "window_size": window,
        "chunk_overlap": overlap,
        "page_count": doc.page_count,
    }
    if not has_real_pages:
        base_meta["page_count_estimated"] = "true"
        base_meta["page_start_estimated"] = "true"
    for key, value in doc.metadata.items():
        base_meta.setdefault(key, value)
    base_meta.update(extra)

    chunks: List[TextChunk] = []
    global_index = 0

    for sid in tree.order:
        sec = tree.sections[sid]
        body = [blocks[i] for i in sec.block_indexes if not blocks[i].is_heading]
        if not body:
            continue

        produced = packer(body, window=window, overlap=overlap)
        for in_sec_index, piece in enumerate(produced):
            piece_blocks, text, char_start, char_end = piece
            page_start, page_end = _page_range(piece_blocks)
            para_start = piece_blocks[0].paragraph
            para_end = piece_blocks[-1].paragraph
            meta = dict(base_meta)
            meta.update(
                {
                    "section_id": sec.section_id,
                    "section_title": sec.title,
                    "section_path": sec.path,
                    "section_parent_id": sec.parent_id,
                    "section_level": sec.level,
                    "chunk_index_in_section": in_sec_index,
                    "paragraph_start": para_start,
                    "paragraph_end": para_end,
                    # 任务要求的四类锚点元数据：page / section_id / section_path / para_index
                    "page": page_start if page_start is not None else para_start,
                    "para_index": para_start,
                    "char_start": char_start,
                    "char_end": char_end,
                    "char_length": len(text),
                }
            )
            if page_start is not None:
                meta["page_start"] = page_start
                meta["page_end"] = page_end

            chunks.append(
                TextChunk(
                    text=text,
                    chunk_id=_chunk_id(doc_id, sec.section_id, char_start, char_end, global_index),
                    source=doc.source,
                    chunk_index=global_index,
                    metadata=meta,
                )
            )
            global_index += 1

    logger.debug(
        f"章节内滑动窗口切片完成: {doc.filename} -> {len(chunks)} chunks "
        f"(sections={len(tree.order)}, window={window}, overlap={overlap})"
    )
    return chunks


def _slide_window(
    body: Sequence[Block],
    window: int,
    overlap: int,
) -> List[tuple[List[Block], str, int, int]]:
    """在单个章节内部做滑动窗口切分

    Returns:
        [(参与本块的块列表, 文本, char_start, char_end), ...]
        ``char_start/char_end`` 是相对整篇文档 ``content`` 的偏移，重叠部分会
        向前回退 ``overlap`` 个字符，因此可以直接回查原文。
    """
    result: List[tuple[List[Block], str, int, int]] = []

    cur_blocks: List[Block] = []
    cur_text = ""
    carry_text = ""  # 上一块尾部重叠内容
    carry_start: Optional[int] = None

    def flush() -> None:
        nonlocal cur_blocks, cur_text, carry_text, carry_start
        if not cur_text.strip():
            cur_blocks, cur_text = [], ""
            return
        text = f"{carry_text}\n\n{cur_text}" if carry_text else cur_text
        start = carry_start if carry_start is not None else cur_blocks[0].char_start
        result.append((list(cur_blocks), text, start, cur_blocks[-1].char_end))
        tail = text[-overlap:] if overlap > 0 else ""
        carry_text = tail
        carry_start = max(0, cur_blocks[-1].char_end - len(tail)) if tail else None
        cur_blocks, cur_text = [], ""

    for blk in body:
        text = blk.text
        # 单块超长：先结算当前块，再把超长块按窗口硬切
        if len(text) > window:
            flush()
            offset = 0
            step = max(1, window - overlap)
            while offset < len(text):
                piece = text[offset : offset + window]
                p_start = blk.char_start + offset
                result.append(([blk], piece, p_start, p_start + len(piece)))
                offset += step
            carry_text, carry_start = "", None
            continue

        addition = len(text) + (2 if cur_text else 0)
        if cur_text and len(cur_text) + addition > window:
            flush()

        if cur_text:
            cur_text += "\n\n" + text
        else:
            cur_text = text
        cur_blocks.append(blk)

    flush()
    return result


# 句子切分：中文句读 / 英文句点（后接空格 + 大写字母或引号）
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[。！？!?…])|(?<=[.])(?=\s+[A-Z(\"'])")


def _split_sentences(text: str) -> List[str]:
    parts = _SENTENCE_SPLIT_RE.split(text)
    return [p for p in parts if p and p.strip()]


def _greedy_pack(
    body: Sequence[Block], window: int, overlap: int
) -> List[tuple[List[Block], str, int, int]]:
    """v2 章节树贪心打包：段内贪心并入窗口，超长段先按句切、句内再硬切。

    与 :func:`_slide_window` 保持相同的返回结构与锚点口径，便于元数据一致落库。
    """
    result: List[tuple[List[Block], str, int, int]] = []

    cur_blocks: List[Block] = []
    cur_text = ""
    carry_text = ""
    carry_start: Optional[int] = None

    def flush() -> None:
        nonlocal cur_blocks, cur_text, carry_text, carry_start
        if not cur_text.strip():
            cur_blocks, cur_text = [], ""
            return
        text = f"{carry_text}\n\n{cur_text}" if carry_text else cur_text
        start = carry_start if carry_start is not None else cur_blocks[0].char_start
        result.append((list(cur_blocks), text, start, cur_blocks[-1].char_end))
        tail = text[-overlap:] if overlap > 0 else ""
        carry_text = tail
        carry_start = max(0, cur_blocks[-1].char_end - len(tail)) if tail else None
        cur_blocks, cur_text = [], ""

    for blk in body:
        text = blk.text
        if len(text) > window:
            flush()
            # 超长段落：先按句切分，句内仍超长再按窗口硬切
            for sentence in _split_sentences(text):
                if len(sentence) > window:
                    offset = 0
                    step = max(1, window - overlap)
                    while offset < len(sentence):
                        seg = sentence[offset : offset + window]
                        p_start = blk.char_start + offset
                        result.append(([blk], seg, p_start, p_start + len(seg)))
                        offset += step
                    continue
                if cur_text and len(cur_text) + len(sentence) + 2 > window:
                    flush()
                if cur_text:
                    cur_text += "\n\n" + sentence
                else:
                    cur_text = sentence
                cur_blocks.append(blk)
            carry_text, carry_start = "", None
            continue

        addition = len(text) + (2 if cur_text else 0)
        if cur_text and len(cur_text) + addition > window:
            flush()

        if cur_text:
            cur_text += "\n\n" + text
        else:
            cur_text = text
        cur_blocks.append(blk)

    flush()
    return result