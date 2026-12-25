"""测试: 文本切片器"""
from __future__ import annotations

import pytest

from app.core.chunker import RecursiveTextChunker, TextChunk


class TestRecursiveTextChunker:
    def test_empty_text(self):
        chunker = RecursiveTextChunker(chunk_size=100, chunk_overlap=10)
        assert chunker.split("") == []
        assert chunker.split("   \n  ") == []

    def test_short_text_single_chunk(self):
        chunker = RecursiveTextChunker(chunk_size=500, chunk_overlap=50)
        text = "这是一段简短的文字。"
        chunks = chunker.split(text, source="test.md")
        assert len(chunks) == 1
        assert chunks[0].text == text
        assert chunks[0].source == "test.md"
        assert chunks[0].chunk_index == 0

    def test_long_text_multiple_chunks(self, sample_long_text):
        chunker = RecursiveTextChunker(chunk_size=200, chunk_overlap=30)
        chunks = chunker.split(sample_long_text, source="long.md")
        assert len(chunks) > 1
        # 每个 chunk 都应该 <= chunk_size + overlap
        for c in chunks:
            assert len(c.text) <= 200 + 30
        # chunk_id 唯一
        ids = {c.chunk_id for c in chunks}
        assert len(ids) == len(chunks)

    def test_overlap_must_be_smaller_than_size(self):
        with pytest.raises(ValueError):
            RecursiveTextChunker(chunk_size=100, chunk_overlap=100)

    def test_metadata_propagation(self):
        chunker = RecursiveTextChunker(chunk_size=200, chunk_overlap=20)
        chunks = chunker.split(
            "测试文本内容" * 50,
            source="test.txt",
            metadata={"author": "Li", "category": "demo"},
        )
        for c in chunks:
            assert c.metadata.get("author") == "Li"
            assert c.metadata.get("category") == "demo"

    def test_chunk_index_sequential(self):
        chunker = RecursiveTextChunker(chunk_size=100, chunk_overlap=10)
        chunks = chunker.split("段落内容。" * 80, source="seq.md")
        assert all(
            c.chunk_index == i for i, c in enumerate(chunks)
        ), "chunk_index 应顺序递增"

    def test_split_with_separator_preserves_punctuation(self):
        chunker = RecursiveTextChunker(chunk_size=50, chunk_overlap=5)
        text = "第一句话。第二句话!第三句话?第四句话。"
        chunks = chunker.split(text, source="punct.md")
        # 应保留中文标点
        joined = "".join(c.text for c in chunks)
        for ch in ["。", "!", "?"]:
            assert ch in joined, f"标点 {ch} 应被保留"

    def test_textchunk_len(self):
        c = TextChunk(text="hello world", chunk_id="x", source="s.md")
        assert len(c) == len("hello world")
