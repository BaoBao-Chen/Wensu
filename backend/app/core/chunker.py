"""文本切片器 - 递归字符切片,保持中文语义完整性"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from app.utils.logger import logger


@dataclass
class TextChunk:
    """切片后的文本块"""

    text: str
    chunk_id: str  # 全局唯一 ID
    source: str = ""  # 来源文件
    chunk_index: int = 0  # 在原文档中的顺序
    metadata: Dict[str, str] = field(default_factory=dict)

    def __len__(self) -> int:
        return len(self.text)


class RecursiveTextChunker:
    """递归字符文本切片器

    策略 (按优先级递归切分):
    1. 双换行 (段落)
    2. 单换行
    3. 中文句号 / 问号 / 感叹号
    4. 英文句号
    5. 逗号 / 分号
    6. 字符级硬切

    保持指定的 chunk_size 与 chunk_overlap,避免破坏语义边界。
    """

    DEFAULT_SEPARATORS = [
        "\n\n",
        "\n",
        "。",
        "！",
        "？",
        ". ",
        "! ",
        "? ",
        "；",
        "; ",
        "，",
        ", ",
        " ",
        "",
    ]

    def __init__(
        self,
        chunk_size: int = 500,
        chunk_overlap: int = 50,
        separators: Optional[List[str]] = None,
    ):
        if chunk_overlap >= chunk_size:
            raise ValueError(
                f"chunk_overlap ({chunk_overlap}) 必须小于 chunk_size ({chunk_size})"
            )
        self.chunk_size = chunk_size
        self.chunk_overlap = chunk_overlap
        self.separators = separators or self.DEFAULT_SEPARATORS

    def split(
        self,
        text: str,
        source: str = "",
        metadata: Optional[Dict[str, str]] = None,
    ) -> List[TextChunk]:
        """对长文本切片

        Args:
            text: 待切分文本
            source: 来源标识 (用于追溯)
            metadata: 附加元数据 (会注入到每个 chunk)

        Returns:
            切片列表
        """
        if not text or not text.strip():
            return []

        metadata = metadata or {}
        raw_chunks = self._recursive_split(text, self.separators)
        merged = self._merge_chunks(raw_chunks)

        chunks: List[TextChunk] = []
        for idx, chunk_text in enumerate(merged):
            chunk_id = self._make_chunk_id(source, idx)
            chunks.append(
                TextChunk(
                    text=chunk_text.strip(),
                    chunk_id=chunk_id,
                    source=source,
                    chunk_index=idx,
                    metadata=dict(metadata),
                )
            )
        logger.debug(f"切片完成: {source} -> {len(chunks)} 块")
        return chunks

    # ---- 内部实现 ----

    def _recursive_split(self, text: str, separators: List[str]) -> List[str]:
        """递归切分,直到所有片段都 <= chunk_size"""
        if len(text) <= self.chunk_size:
            return [text]
        if not separators:
            # 字符级硬切兜底
            return self._hard_split(text)

        sep = separators[0]
        rest = separators[1:]
        if sep == "":
            return self._hard_split(text)

        # 用分隔符切分,保留分隔符
        parts = self._split_with_sep(text, sep)
        results: List[str] = []
        for part in parts:
            if len(part) <= self.chunk_size:
                results.append(part)
            else:
                # 当前分隔符不够细,递归用更细的分隔符
                results.extend(self._recursive_split(part, rest))
        return results

    @staticmethod
    def _split_with_sep(text: str, sep: str) -> List[str]:
        """按分隔符切分但保留分隔符在前一个片段尾部"""
        if sep not in text:
            return [text]
        # 用 re.split 保留分隔符
        pattern = f"({re.escape(sep)})"
        tokens = re.split(pattern, text)
        # 重新组合: 分隔符跟在前一个 token 后面
        merged: List[str] = []
        i = 0
        while i < len(tokens):
            if i + 1 < len(tokens) and tokens[i + 1] == sep:
                merged.append(tokens[i] + sep)
                i += 2
            else:
                if tokens[i]:
                    merged.append(tokens[i])
                i += 1
        return merged

    def _hard_split(self, text: str) -> List[str]:
        """字符级硬切 (兜底)"""
        result: List[str] = []
        for i in range(0, len(text), self.chunk_size):
            result.append(text[i : i + self.chunk_size])
        return result

    def _merge_chunks(self, parts: List[str]) -> List[str]:
        """将小片段合并到尽量接近 chunk_size 的块,加入 overlap"""
        if not parts:
            return []
        merged: List[str] = []
        current = ""
        for part in parts:
            if len(current) + len(part) <= self.chunk_size:
                current += part
            else:
                if current:
                    merged.append(current)
                # overlap: 取上一块尾部作为新块开头
                if self.chunk_overlap > 0 and current:
                    overlap = current[-self.chunk_overlap :]
                    current = overlap + part
                else:
                    current = part
                # 如果 part 本身超过 chunk_size,继续硬切
                while len(current) > self.chunk_size:
                    merged.append(current[: self.chunk_size])
                    if self.chunk_overlap > 0:
                        overlap = current[
                            self.chunk_size - self.chunk_overlap : self.chunk_size
                        ]
                        current = overlap + current[self.chunk_size :]
                    else:
                        current = current[self.chunk_size :]
        if current:
            merged.append(current)
        return [m for m in merged if m.strip()]

    @staticmethod
    def _make_chunk_id(source: str, index: int) -> str:
        import hashlib

        base = f"{source}::{index}"
        return hashlib.md5(base.encode("utf-8")).hexdigest()[:16]
