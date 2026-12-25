"""章节 / 全文摘要服务（阶段3：章节总结线）

设计要点：
- **数据来源**：复用现有 Chroma collection，按 ``doc_id`` 取 chunk，不重新解析文档；
  chunk 按 metadata 的 ``section_id / section_path / chunk_index_in_section`` 分组排序。
- **map-reduce 两级结构**：
  - 章级：单章内容超过单次输入上限时分批 map，再 reduce 合并；
  - 全文级：先按章各自 reduce，再对章节摘要做二级汇总，不把全文一次性塞给模型。
- **缓存**：``chapter_summaries`` 表按 ``source_hash = sha256(按序拼接的 chunk 文本
  + chunker_version + model + prompt_version)`` 判失效；``force_refresh=true`` 强制重算
  并 upsert。本表由 ``app/db.py`` 建好，服务内不建表。
- **引用**：每条要点/结论对应真实 chunk；模型输出里越界的 ``[来源 X]`` 编号一律剥离。
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from app.config import get_settings
from app.core.prompt_manager import PromptManager
from app.core.sectionizer import CHUNKER_VERSION
from app.core.vector_store import ChromaVectorStore
from app.db import session, utc_now
from app.utils.doc_label import doc_name_from_metadata
from app.utils.logger import logger

# (collection, doc_id) → 可读文件名；只用于给历史缓存记录回填 doc_name
_DOC_LABEL_CACHE: Dict[tuple, str] = {}

# [来源 1] / 【资料 2】 / [ref 3] 都接受，只取编号
CITATION_RE = re.compile(
    r"[\[【]\s*(?:来源|资料|reference|ref)\s*[::]?\s*(\d{1,3})\s*[\]】]", re.I
)

PROMPT_NAME = "chapter_summary"
SNIPPET_LIMIT = 200


class SummaryError(Exception):
    """摘要服务基础异常"""


class SummaryBadRequest(SummaryError):
    """请求参数错误（HTTP 400）"""


class SummaryNotFound(SummaryError):
    """文档 / 章节不存在（HTTP 404）"""


@dataclass
class Chunk:
    """从 Chroma 取出的单个 chunk（index 为本次上下文内 1 起编号）"""

    index: int
    chunk_id: str
    text: str
    metadata: Dict[str, Any]


def _chapter_title(chunks: Sequence[Chunk], fallback: str) -> str:
    """章标题：命中多个子节时取 section_path 首段，否则取该节的 section_title"""
    if not chunks:
        return fallback
    first_meta = chunks[0].metadata
    section_ids = {c.metadata.get("section_id") for c in chunks}
    path = str(first_meta.get("section_path") or "")
    if len(section_ids) > 1 and " > " in path:
        return path.split(" > ")[0]
    return str(first_meta.get("section_title") or fallback)


class SummaryService:
    """章节 / 全文摘要服务

    Args:
        llm: 可注入的聊天模型（测试用 FakeListChatModel）；缺省走
            ``RagChain().llm``（现有 DeepSeek 配置）。
        prompt_manager: 提示词管理器；缺省从 ``prompts/`` 目录读取。
        db_path: SQLite 库路径；缺省走配置 ``app_db_path``（测试可传临时文件）。
        vector_store: 可注入的向量库替身；缺省构造 ``ChromaVectorStore``。
    """

    def __init__(
        self,
        llm: Optional[Any] = None,
        prompt_manager: Optional[PromptManager] = None,
        db_path: Optional[str] = None,
        vector_store: Optional[Any] = None,
    ):
        self.settings = get_settings()
        self._llm = llm
        self.prompt_manager = prompt_manager or PromptManager(prompts_dir="prompts")
        self.db_path = db_path
        self._vector_store = vector_store

    # ------------------------------------------------------------------ 向量库

    def _store(self) -> ChromaVectorStore:
        if self._vector_store is None:
            self._vector_store = ChromaVectorStore()
        return self._vector_store

    def load_chunks(self, doc_id: str, collection: str) -> List[Chunk]:
        """按 doc_id 取 chunk，并按章节路径 + 节内序号排序"""
        col = self._store().get_or_create_collection(collection)
        got = col.get(where={"doc_id": doc_id}, include=["documents", "metadatas"])
        ids = got.get("ids") or []
        documents = got.get("documents") or []
        metadatas = got.get("metadatas") or []

        rows: List[Any] = []
        for cid, doc, meta in zip(ids, documents, metadatas):
            rows.append((meta or {}, cid, doc or ""))

        def _key(row: Any):
            meta, _, _ = row
            try:
                in_sec = int(meta.get("chunk_index_in_section", 0))
            except (TypeError, ValueError):
                in_sec = 0
            return (str(meta.get("section_path", "")), in_sec)

        rows.sort(key=_key)
        return [
            Chunk(index=i + 1, chunk_id=cid, text=text, metadata=meta)
            for i, (meta, cid, text) in enumerate(rows)
        ]

    @staticmethod
    def select_chapter(chunks: Sequence[Chunk], section_id: str) -> List[Chunk]:
        """章级筛选：先按 metadata.section_id 精确匹配，再按标题/路径前缀匹配"""
        exact = [c for c in chunks if str(c.metadata.get("section_id", "")) == section_id]
        if exact:
            return exact
        prefix = section_id.strip()
        if not prefix:
            return []

        def _hit(c: Chunk) -> bool:
            title = str(c.metadata.get("section_title", ""))
            path = str(c.metadata.get("section_path", ""))
            return title.startswith(prefix) or path.startswith(prefix)

        return [c for c in chunks if _hit(c)]

    @staticmethod
    def _renumber(chunks: Sequence[Chunk]) -> List[Chunk]:
        """本次上下文内重新编号 1..K（保持顺序），供提示词与引用校验对齐"""
        return [
            Chunk(index=i + 1, chunk_id=c.chunk_id, text=c.text, metadata=c.metadata)
            for i, c in enumerate(chunks)
        ]

    # ------------------------------------------------------------------ LLM 调用

    def _model_name(self) -> str:
        llm = self._llm
        name = getattr(llm, "model_name", None) or getattr(llm, "model", None)
        return str(name) if name else self.settings.llm_model

    def _invoke(self, prompt: str) -> str:
        llm = self._llm
        if llm is None:
            from app.core.langchain_chain import RagChain

            llm = RagChain().llm
        from langchain_core.messages import HumanMessage

        resp = llm.invoke([HumanMessage(content=prompt)])
        return getattr(resp, "content", None) or str(resp)

    def _render_prompt(self, content: str, title: str, scope: str) -> str:
        return self.prompt_manager.get(
            PROMPT_NAME,
            content=content,
            title=title,
            scope=scope,
            min_points=self.settings.summary_key_points_min,
        )

    @staticmethod
    def _parse_summary(raw: str) -> Dict[str, Any]:
        """宽松解析模型 JSON 输出；失败时整段作为 summary、要点为空"""
        text = (raw or "").strip()
        fence = re.search(r"```(?:json)?\s*(.*?)\s*```", text, re.S)
        if fence:
            text = fence.group(1).strip()
        start, end = text.find("{"), text.rfind("}")
        if start != -1 and end != -1 and end > start:
            try:
                data = json.loads(text[start : end + 1])
                if isinstance(data, dict):
                    return data
            except json.JSONDecodeError:
                pass
        return {"summary": text, "key_points": []}

    # ------------------------------------------------------------------ 引用校验

    @staticmethod
    def _validate_text(text: str, available: set) -> tuple[str, List[int]]:
        """剥离越界引用编号，返回 (清洗后文本, 合法编号升序去重)"""
        refs: List[int] = []

        def _rep(m: re.Match) -> str:
            idx = int(m.group(1))
            if idx in available:
                refs.append(idx)
                return m.group(0)
            return ""

        cleaned = CITATION_RE.sub(_rep, text or "")
        cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
        cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
        return cleaned, sorted(set(refs))

    def _citation(self, chunk: Chunk) -> Dict[str, Any]:
        meta = chunk.metadata

        def _int(v: Any) -> Optional[int]:
            try:
                return int(v)
            except (TypeError, ValueError):
                return None

        return {
            "index": chunk.index,
            "chunk_id": chunk.chunk_id,
            "doc_id": str(meta.get("doc_id") or ""),
            "doc_name": doc_name_from_metadata(
                meta, fallback=str(meta.get("doc_id") or "")
            ),
            "section_title": str(meta.get("section_title", "")),
            "section_path": str(meta.get("section_path", "")),
            "page_start": _int(meta.get("page_start")),
            "page_end": _int(meta.get("page_end")),
            "text_snippet": chunk.text[:SNIPPET_LIMIT],
        }

    def _anchor_line(self, chunk: Chunk) -> str:
        """reduce 阶段给模型看的紧凑锚点行（编号对应全局 chunk）"""
        meta = chunk.metadata
        bits = [f"[{chunk.index}]"]
        if meta.get("section_path"):
            bits.append(str(meta["section_path"]))
        if meta.get("page_start"):
            bits.append(f"第 {meta['page_start']} 页")
        snippet = chunk.text[:60].replace("\n", " ")
        bits.append(snippet)
        return "｜".join(bits)

    def _context_block(self, chunks: Sequence[Chunk]) -> str:
        parts: List[str] = []
        for c in chunks:
            anchors = []
            if c.metadata.get("section_path"):
                anchors.append(f"章节: {c.metadata['section_path']}")
            if c.metadata.get("page_start"):
                anchors.append(f"第 {c.metadata['page_start']} 页")
            header = "｜".join(anchors)
            parts.append(f"[资料 {c.index}]" + (f" {header}" if header else "") + f"\n{c.text}")
        return "\n\n".join(parts)

    # ------------------------------------------------------------------ map-reduce

    @staticmethod
    def _batch(chunks: Sequence[Chunk], max_chars: int) -> List[List[Chunk]]:
        """按字符数贪心分批（保持顺序）"""
        batches: List[List[Chunk]] = []
        cur: List[Chunk] = []
        cur_len = 0
        for c in chunks:
            if cur and cur_len + len(c.text) > max_chars:
                batches.append(cur)
                cur, cur_len = [], 0
            cur.append(c)
            cur_len += len(c.text)
        if cur:
            batches.append(cur)
        return batches

    def _summarize_chunk_set(
        self, chunks: Sequence[Chunk], title: str, scope_label: str
    ) -> Dict[str, Any]:
        """单次 map：一组 chunk → 摘要 + 要点 + 引用"""
        block = self._context_block(chunks)
        prompt = self._render_prompt(block, title, scope_label)
        data = self._parse_summary(self._invoke(prompt))

        available = {c.index for c in chunks}
        summary_clean, summary_refs = self._validate_text(
            str(data.get("summary", "")), available
        )

        key_points: List[Dict[str, Any]] = []
        all_refs = set(summary_refs)
        for item in data.get("key_points") or []:
            if isinstance(item, dict):
                content = str(item.get("content", ""))
            else:
                content = str(item)
            clean, refs = self._validate_text(content, available)
            all_refs |= set(refs)
            key_points.append({"content": clean, "refs": refs})

        citations = [self._citation(c) for c in chunks if c.index in all_refs]
        return {
            "title": title,
            "summary": summary_clean,
            "key_points": key_points,
            "citations": citations,
            "chunks": list(chunks),
        }

    def _reduce_partials(
        self,
        partials: Sequence[Dict[str, Any]],
        chunks: Sequence[Chunk],
        title: str,
        scope_label: str,
    ) -> Dict[str, Any]:
        """章级 reduce：合并各分批摘要，引用编号对齐全局 chunk"""
        lines: List[str] = []
        for i, p in enumerate(partials):
            lines.append(f"【分批摘要 {i + 1}】")
            lines.append(f"摘要：{p['summary']}")
            for kp in p["key_points"]:
                lines.append(f"- {kp['content']}")
            lines.append("对应资料：" + "；".join(self._anchor_line(c) for c in p["chunks"]))
        content = "\n".join(lines)

        prompt = self._render_prompt(
            content, title, f"{scope_label} · 汇总各分批摘要"
        )
        data = self._parse_summary(self._invoke(prompt))

        available = {c.index for c in chunks}
        summary_clean, summary_refs = self._validate_text(
            str(data.get("summary", "")), available
        )
        key_points: List[Dict[str, Any]] = []
        all_refs = set(summary_refs)
        for item in data.get("key_points") or []:
            content = str(item.get("content", "")) if isinstance(item, dict) else str(item)
            clean, refs = self._validate_text(content, available)
            all_refs |= set(refs)
            key_points.append({"content": clean, "refs": refs})

        citations = [self._citation(c) for c in chunks if c.index in all_refs]
        return {
            "title": title,
            "summary": summary_clean,
            "key_points": key_points,
            "citations": citations,
            "chunks": list(chunks),
        }

    def _summarize_chapter(
        self,
        chunks: Sequence[Chunk],
        title: str,
        scope_label: str,
    ) -> Dict[str, Any]:
        """章级 map-reduce：超长分批 map，再 reduce 合并。

        分批阈值：
        - 章内总字符 ≤ ``summary_max_input_chars`` 且 ≤ ``summary_max_chapter_chars``
          → 单次直出；
        - 否则分批 map + reduce，单批不超过
          ``min(summary_max_input_chars, summary_max_chapter_chars)``
          （把 ``summary_max_chapter_chars`` 调小即可强制更细的分批）。
        """
        total_chars = sum(len(c.text) for c in chunks)
        input_limit = self.settings.summary_max_input_chars
        chapter_limit = self.settings.summary_max_chapter_chars

        if total_chars <= input_limit and total_chars <= chapter_limit:
            return self._summarize_chunk_set(chunks, title, scope_label)

        batch_size = max(1, min(input_limit, chapter_limit))
        batches = self._batch(chunks, batch_size)
        if len(batches) <= 1:
            return self._summarize_chunk_set(chunks, title, scope_label)
        partials = [
            self._summarize_chunk_set(b, title, f"{scope_label} · 分批 {i + 1}/{len(batches)}")
            for i, b in enumerate(batches)
        ]
        return self._reduce_partials(partials, chunks, title, scope_label)

    def _summarize_document(
        self,
        chunks: Sequence[Chunk],
        doc_label: str,
        on_event: Optional[Callable[[str, Dict[str, Any]], None]] = None,
    ) -> Dict[str, Any]:
        """全文两级 map-reduce：先按章 reduce（可并发），再对章节摘要二级汇总

        Args:
            on_event: 进度回调 ``(event_name, payload)``，用于流式接口发
                ``chapter_started`` / ``chapter_done``；失败不影响摘要生成。
        """
        section_ids: List[str] = []
        for c in chunks:
            sid = str(c.metadata.get("section_id", ""))
            if sid not in section_ids:
                section_ids.append(sid)

        def _emit(kind: str, payload: Dict[str, Any]) -> None:
            if on_event is None:
                return
            try:
                on_event(kind, payload)
            except Exception as exc:  # pragma: no cover - 回调异常不影响生成
                logger.warning(f"摘要进度回调失败（忽略）: {exc}")

        def _work(item: Tuple[int, str]) -> Tuple[int, str, Dict[str, Any], int]:
            order_i, sid = item
            sec = [c for c in chunks if str(c.metadata.get("section_id", "")) == sid]
            title = _chapter_title(sec, sid)
            started = time.perf_counter()
            _emit(
                "chapter_started",
                {
                    "index": order_i + 1,
                    "total": len(section_ids),
                    "section_id": sid,
                    "title": title,
                },
            )
            result = self._summarize_chapter(sec, title, "章节摘要")
            elapsed = int((time.perf_counter() - started) * 1000)
            _emit(
                "chapter_done",
                {
                    "index": order_i + 1,
                    "total": len(section_ids),
                    "section_id": sid,
                    "title": title,
                    "elapsed_ms": elapsed,
                    "key_points": len(result.get("key_points") or []),
                },
            )
            return order_i, sid, result, elapsed

        tasks = list(enumerate(section_ids))
        workers = max(1, min(int(self.settings.summary_concurrency or 1), len(tasks) or 1))
        if workers == 1 or len(tasks) <= 1:
            done = [_work(t) for t in tasks]
        else:
            with ThreadPoolExecutor(max_workers=workers) as pool:
                done = list(pool.map(_work, tasks))
        done.sort(key=lambda x: x[0])
        chapter_results = [d[2] for d in done]

        lines: List[str] = []
        for i, ch in enumerate(chapter_results):
            lines.append(f"【章节 {i + 1}】{ch['title']}")
            lines.append(f"摘要：{ch['summary']}")
            for kp in ch["key_points"]:
                lines.append(f"- {kp['content']}")
            lines.append("对应资料：" + "；".join(self._anchor_line(c) for c in ch["chunks"]))
        content = "\n".join(lines)

        prompt = self._render_prompt(content, doc_label, "全文汇总")
        data = self._parse_summary(self._invoke(prompt))

        available = {c.index for c in chunks}
        summary_clean, summary_refs = self._validate_text(
            str(data.get("summary", "")), available
        )
        key_points: List[Dict[str, Any]] = []
        all_refs = set(summary_refs)
        for item in data.get("key_points") or []:
            content = str(item.get("content", "")) if isinstance(item, dict) else str(item)
            clean, refs = self._validate_text(content, available)
            all_refs |= set(refs)
            key_points.append({"content": clean, "refs": refs})

        citations = [self._citation(c) for c in chunks if c.index in all_refs]
        return {
            "title": doc_label,
            "summary": summary_clean,
            "key_points": key_points,
            "citations": citations,
            "chunks": list(chunks),
        }

    # ------------------------------------------------------------------ 缓存

    def _source_hash(self, chunks: Sequence[Chunk]) -> str:
        h = hashlib.sha256()
        for c in chunks:
            h.update(c.text.encode("utf-8"))
        chunker_version = CHUNKER_VERSION
        if chunks:
            chunker_version = str(chunks[0].metadata.get("chunker_version") or CHUNKER_VERSION)
        h.update(chunker_version.encode("utf-8"))
        h.update(self._model_name().encode("utf-8"))
        h.update(self.settings.summary_prompt_version.encode("utf-8"))
        return h.hexdigest()

    def _lookup(
        self,
        doc_id: str,
        section_id: str,
        summary_type: str,
        collection: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        collection = collection or self.settings.default_collection
        with session(self.db_path) as conn:
            row = conn.execute(
                """SELECT * FROM chapter_summaries
                   WHERE doc_id=? AND section_id=? AND summary_type=?
                     AND prompt_version=? AND model=? AND collection=?""",
                (
                    doc_id,
                    section_id,
                    summary_type,
                    self.settings.summary_prompt_version,
                    self._model_name(),
                    collection or "",
                ),
            ).fetchone()
            return dict(row) if row else None

    def _upsert(
        self,
        doc_id: str,
        section_id: str,
        summary_type: str,
        title: str,
        result: Dict[str, Any],
        source_hash: str,
        collection: Optional[str] = None,
    ) -> Dict[str, Any]:
        now = utc_now()
        model = self._model_name()
        pv = self.settings.summary_prompt_version
        collection = collection or self.settings.default_collection
        citation_by_index = {c["index"]: c for c in result["citations"]}
        key_points = [
            {
                "content": kp["content"],
                "citations": [
                    citation_by_index[i]
                    for i in kp.get("refs", [])
                    if i in citation_by_index
                ],
            }
            for kp in result["key_points"]
        ]
        with session(self.db_path) as conn:
            conn.execute(
                """INSERT INTO chapter_summaries
                   (doc_id, section_id, summary_type, collection, title, summary,
                    key_points_json, citations_json, model, prompt_version,
                    source_hash, created_at, updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(doc_id, section_id, summary_type, prompt_version, model, collection)
                   DO UPDATE SET
                     title=excluded.title,
                     summary=excluded.summary,
                     key_points_json=excluded.key_points_json,
                     citations_json=excluded.citations_json,
                     source_hash=excluded.source_hash,
                     updated_at=excluded.updated_at""",
                (
                    doc_id,
                    section_id,
                    summary_type,
                    collection,
                    title,
                    result["summary"],
                    json.dumps(key_points, ensure_ascii=False),
                    json.dumps(result["citations"], ensure_ascii=False),
                    model,
                    pv,
                    source_hash,
                    now,
                    now,
                ),
            )
            row = conn.execute(
                """SELECT * FROM chapter_summaries
                   WHERE doc_id=? AND section_id=? AND summary_type=?
                     AND prompt_version=? AND model=? AND collection=?""",
                (doc_id, section_id, summary_type, pv, model, collection),
            ).fetchone()
        return dict(row)

    def _doc_label(self, collection: str, doc_id: str) -> str:
        """doc_id → 可读文件名（读向量库 metadata，进程内缓存）

        只给"老缓存记录"回填用：新生成的引用本身已带 doc_name。
        读不到就退回 doc_id，保证非空、不会显示空白。
        """
        key = (collection or "", doc_id or "")
        if key in _DOC_LABEL_CACHE:
            return _DOC_LABEL_CACHE[key]
        name = doc_id
        try:
            col = self._store().get_or_create_collection(
                collection or self.settings.default_collection
            )
            got = col.get(where={"doc_id": doc_id}, limit=1, include=["metadatas"])
            metas = got.get("metadatas") or []
            if metas:
                name = doc_name_from_metadata(metas[0], fallback=doc_id)
        except Exception as exc:  # noqa: BLE001 - 展示层兜底，不因向量库异常报错
            logger.warning(f"解析文档名失败（doc_id={doc_id}）: {exc}")
        _DOC_LABEL_CACHE[key] = name
        return name

    def _row_to_out(self, row: Dict[str, Any], cached: bool) -> Dict[str, Any]:
        key_points_raw = json.loads(row.get("key_points_json") or "[]")
        citations = json.loads(row.get("citations_json") or "[]")
        doc_id = str(row.get("doc_id") or "")
        label = str(row.get("doc_name") or "") or self._doc_label(
            str(row.get("collection") or ""), doc_id
        )
        # 老缓存里的引用没有 doc_id / doc_name（阶段1 遗留），回填成非空值，
        # 否则前端溯源卡片会显示空白文件名。
        for cite in citations:
            if not cite.get("doc_id"):
                cite["doc_id"] = doc_id
            if not cite.get("doc_name"):
                cite["doc_name"] = label
        key_points = [
            {
                "content": kp.get("content", ""),
                "citations": [
                    {
                        **c,
                        "doc_id": c.get("doc_id") or doc_id,
                        "doc_name": c.get("doc_name") or label,
                    }
                    for c in (kp.get("citations") or [])
                ],
            }
            for kp in key_points_raw
        ]
        return {
            "doc_id": doc_id,
            "scope": row["summary_type"],
            "section_id": row["section_id"] or None,
            "title": row["title"] or "",
            "summary": row["summary"],
            "key_points": key_points,
            "citations": citations,
            "model": row["model"] or "",
            "prompt_version": row["prompt_version"],
            "cached": cached,
            "created_at": row["created_at"],
        }

    # ------------------------------------------------------------------ 入口

    def summarize(
        self,
        doc_id: str,
        scope: str,
        section_id: Optional[str] = None,
        collection: Optional[str] = None,
        force_refresh: bool = False,
        on_event: Optional[Callable[[str, Dict[str, Any]], None]] = None,
    ) -> Dict[str, Any]:
        """生成（或命中缓存返回）章级 / 全文摘要

        Args:
            on_event: 进度回调 ``(event_name, payload)``；全文模式按章发
                ``chapter_started`` / ``chapter_done``，命中缓存发 ``cache_hit``。

        Raises:
            SummaryBadRequest: 章级缺少 section_id
            SummaryNotFound: 文档不存在 / 章节不存在
        """
        collection = collection or self.settings.default_collection
        chunks = self.load_chunks(doc_id, collection)
        if not chunks:
            raise SummaryNotFound(
                f"文档 {doc_id} 不存在，或在 collection {collection} 中没有 chunk"
            )

        if scope == "chapter":
            if not section_id or not str(section_id).strip():
                raise SummaryBadRequest("章级总结必须提供 section_id（章节 id 或标题前缀）")
            section_key = str(section_id).strip()
            target = self.select_chapter(chunks, section_key)
            if not target:
                raise SummaryNotFound(f"文档 {doc_id} 下未找到章节：{section_key}")
            selected = target
            # 标题取"本章"层级：命中多个子节（如按"第6章"前缀匹配）时用 section_path 首段，
            # 否则用该节的 section_title，避免章级摘要显示成第一个子节的名字
            title = _chapter_title(target, section_key)
            summary_type = "chapter"
        elif scope == "document":
            selected = chunks
            title = str(
                chunks[0].metadata.get("filename")
                or chunks[0].metadata.get("title")
                or doc_id
            )
            summary_type = "document"
            section_key = ""
        else:
            raise SummaryBadRequest(f"未知 scope：{scope}（应为 chapter 或 document）")

        source_hash = self._source_hash(selected)
        selected = self._renumber(selected)
        if not force_refresh:
            row = self._lookup(doc_id, section_key, summary_type, collection)
            if row and row["source_hash"] == source_hash:
                if on_event is not None:
                    try:
                        on_event("cache_hit", {"doc_id": doc_id, "scope": summary_type})
                    except Exception:  # pragma: no cover
                        pass
                return self._row_to_out(row, cached=True)

        if summary_type == "chapter":
            result = self._summarize_chapter(selected, title, "章节摘要")
        else:
            result = self._summarize_document(selected, title, on_event=on_event)

        record = self._upsert(
            doc_id, section_key, summary_type, title, result, source_hash, collection
        )
        return self._row_to_out(record, cached=False)

    def list_summaries(
        self,
        doc_id: str,
        scope: Optional[str] = None,
        collection: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """读取已缓存的摘要列表（按 collection + doc_id 过滤，多知识库互不串台）"""
        sql = "SELECT * FROM chapter_summaries WHERE doc_id=? AND collection=?"
        params: List[Any] = [doc_id, collection or self.settings.default_collection]
        if scope:
            sql += " AND summary_type=?"
            params.append(scope)
        sql += " ORDER BY updated_at DESC"
        with session(self.db_path) as conn:
            rows = conn.execute(sql, params).fetchall()
        return [self._row_to_out(dict(r), cached=True) for r in rows]
