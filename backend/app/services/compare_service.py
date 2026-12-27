"""跨文档对比服务

核心约束（答辩重点：防止张冠李戴）：
- 每篇文档 × 每个维度**独立**向量检索，``where={"doc_id": doc}`` 强制过滤，
  严禁跨文档混检；检索 / 重排是 N×M 次独立调用，允许线程池并发；
- 证据按文档分段送入模型；模型返回的每个 citation 的 ``chunk_id`` 必须落在
  **该列文档、该维度**的候选片段内，否则丢弃；全部非法则该格降级为未提及；
- 某格无候选 chunk（或向量相似度全部低于 ``compare_vector_min_score``）
  → 不调模型，直接 ``found=false``、``note="no_evidence"``；
- 结构化 JSON 输出解析失败按 ``compare_max_retries`` 重试，仍失败抛出可诊断
  异常（携带原始片段前 200 字）；
- 结果写入 ``comparisons`` 表（表结构由 ``app/db.py`` 建好，本服务不建表）。
"""
from __future__ import annotations

import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

from app import db
from app.config import get_settings
from app.core import compare_alignment, compare_pipeline
from app.core.prompt_manager import PromptManager
from app.models.compare import MAX_QUESTION_LENGTH
from app.utils.doc_label import doc_name_from_metadata
from app.utils.logger import logger

_PROMPTS_DIR = Path(__file__).resolve().parent.parent.parent / "prompts"

NO_EVIDENCE_TEXT = "该文档未提及相关内容"

# 每格送进 LLM 的候选片段上限（控制上下文长度；内部常量，不进配置项）
MAX_CANDIDATES_PER_CELL = 3

# 模型可能用「来源 3」「[来源 3]」等写法回填引用
_REF_TEXT_RE = re.compile(r"来源\s*(\d+)")

# 展示文案里不应出现 chunk 哈希（16 位十六进制）
_HEX_TOKEN_RE = re.compile(r"[0-9a-f]{8,}")
_EMPTY_BRACKET_RE = re.compile(r"[（(]\s*[、，,;；\s]*\s*[)）]")

# 依赖未注入的哨兵：构造期不触网，调用时才按默认链路懒加载
_UNSET = object()


# ============================================================
# 异常
# ============================================================


class CompareError(Exception):
    """对比服务基础异常；status_code 由路由映射为 HTTP 状态码"""

    status_code = 500

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


class CompareValidationError(CompareError):
    """入参不合法（400）"""

    status_code = 400


class CompareUpstreamError(CompareError):
    """向量/模型等外部依赖不可用（503），避免直接抛 500 裸错误"""

    status_code = 503


class DocumentNotFoundError(CompareError):
    """文档不存在（404）"""

    status_code = 404


class ComparisonNotFoundError(CompareError):
    """历史对比记录不存在（404）"""

    status_code = 404


class CompareLLMOutputError(CompareError):
    """结构化输出解析失败且重试耗尽（502），携带原始片段便于诊断"""

    status_code = 502

    def __init__(self, message: str, raw_snippet: str = ""):
        super().__init__(message)
        self.raw_snippet = (raw_snippet or "")[:200]


class InfeasibleComparisonError(CompareError):
    """文档组合不具备可比性（409）；detail 生成/落库前的可行性闸门拦截"""

    status_code = 409


def _validate_question(question: Optional[str]) -> None:
    """服务层题面防御：空题面 / 超长题面拒绝。

    与 models.compare 的 pydantic 校验同一口径；非空题面保持字面字符串，
    不做 HTML 转义或额外清洗。
    """
    if question is None:
        return
    text = str(question)
    if text.strip() == "":
        raise CompareValidationError("对比题面不能为空（空串、纯空格、全角空格均不允许）")
    if len(text) > MAX_QUESTION_LENGTH:
        raise CompareValidationError(
            f"对比题面不能超过 {MAX_QUESTION_LENGTH} 字符（当前 {len(text)}）"
        )


# ============================================================
# 候选片段
# ============================================================


def _to_int(value: Any) -> Optional[int]:
    if value in (None, "", "None"):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _as_list(value: Any) -> List[Any]:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    return [value]


@dataclass
class Candidate:
    """单篇文档在某个维度下通过门槛的证据片段"""

    chunk_id: str
    text: str
    score: float
    vector_score: float
    doc_id: str
    metadata: Dict[str, Any] = field(default_factory=dict)
    ref: int = 0  # 送模型时使用的「来源 N」序号（每次对比内全局唯一）

    @property
    def section_path(self) -> str:
        return str(
            self.metadata.get("section_path") or self.metadata.get("section_title") or ""
        )

    @property
    def section_title(self) -> str:
        """可读章节名：优先 section_title，回退 section_path 末段，再回退空串"""
        title = str(self.metadata.get("section_title") or "").strip()
        if title:
            return title
        path = str(self.metadata.get("section_path") or "").strip()
        return path.split(" > ")[-1] if path else ""

    @property
    def doc_name(self) -> str:
        """可读文档名：filename > 标题类字段 > source 的 basename > doc_code/doc_id

        与问答 citation、章节总结 citation 共用 ``doc_name_from_metadata``，
        保证同一 chunk 在三处显示同一个文件名（不暴露 chunk 哈希）。
        """
        return doc_name_from_metadata(self.metadata, fallback=self.doc_id)

    def citation(self) -> Dict[str, Any]:
        snippet = self.text[:200] + ("..." if len(self.text) > 200 else "")
        return {
            "ref": self.ref,
            "chunk_id": self.chunk_id,  # 仅供回溯，不进展示文案
            "doc_id": self.doc_id,
            "doc_name": self.doc_name,
            "source": self.metadata.get("source") or self.doc_name,
            "section_title": self.section_title,
            "section_path": str(self.metadata.get("section_path") or ""),
            "page_start": _to_int(self.metadata.get("page_start")),
            "page_end": _to_int(self.metadata.get("page_end")),
            "score": round(self.score, 4),
            "vector_score": round(self.vector_score, 4),
            "text_snippet": snippet,
        }

    def evidence(self) -> Dict[str, Any]:
        """对比详情视图用的证据片段：保留较完整正文（截断 400 字），带定位信息与相似度"""
        text = self.text.strip()
        body = text[:400] + ("..." if len(text) > 400 else "")
        return {
            "chunk_id": self.chunk_id,
            "doc_id": self.doc_id,
            "doc_name": self.doc_name,
            "source": self.metadata.get("source") or self.doc_name,
            "section_title": self.section_title,
            "section_path": str(self.metadata.get("section_path") or ""),
            "page_start": _to_int(self.metadata.get("page_start")),
            "page_end": _to_int(self.metadata.get("page_end")),
            "score": round(self.score, 4),
            "vector_score": round(self.vector_score, 4),
            "ref": getattr(self, "ref", None),
            "text": body,
            "text_snippet": text[:200] + ("..." if len(text) > 200 else ""),
        }


# ============================================================
# JSON 解析
# ============================================================

_FENCE_RE = re.compile(r"^```(?:json)?\s*(.*?)\s*```$", re.DOTALL)


def _resolve_citation_ref(
    item: Any,
    cands: List[Candidate],
    cand_by_id: Dict[str, Candidate],
    ref_index: Optional[Dict[int, Candidate]],
) -> Optional[Candidate]:
    """把模型给出的引用解析成候选片段。

    兼容三种写法（按优先级）：
    - 整数或 "3" / "来源 3" / "[来源 3]"，按本次对比的「来源 N」序号解析；
    - ``{"ref": 3}`` / ``{"source_no": 3}``；
    - 旧格式 ``{"chunk_id": "..."}`` 或裸 chunk_id 字符串（向后兼容历史数据与旧用例）。
    """
    ref_candidates: List[int] = []
    cid = ""

    if isinstance(item, dict):
        for key in ("ref", "source_no", "source_index"):
            if item.get(key) is not None:
                try:
                    ref_candidates.append(int(item[key]))
                except (TypeError, ValueError):
                    pass
        cid = str(item.get("chunk_id") or "").strip()
    elif isinstance(item, bool):
        return None
    elif isinstance(item, int):
        ref_candidates.append(item)
    else:
        raw = str(item or "").strip()
        if raw.isdigit():
            ref_candidates.append(int(raw))
        else:
            match = _REF_TEXT_RE.search(raw)
            if match:
                ref_candidates.append(int(match.group(1)))
            else:
                cid = raw

    for ref in ref_candidates:
        cand = (ref_index or {}).get(ref)
        if cand is not None:
            return cand

    if cid:
        cand = cand_by_id.get(cid)
        if cand is not None:
            return cand
    return None


def _scrub_hash_tokens(text: str) -> str:
    """清掉展示文案里的裸哈希（chunk_id 形如 16 位十六进制），并收拾残留标点"""
    if not text:
        return text
    out = _HEX_TOKEN_RE.sub("", str(text))
    out = _EMPTY_BRACKET_RE.sub("", out)
    out = re.sub(r"[，、；]\s*(?=[）)])", "", out)
    out = re.sub(r"\s{2,}", " ", out)
    return out.strip()


def _parse_compare_json(raw: str) -> Dict[str, Any]:
    """从模型返回文本中提取并校验对比 JSON；失败抛 ValueError（带诊断信息）"""
    if not raw or not str(raw).strip():
        raise ValueError("模型返回为空")
    text = str(raw).strip()

    fence = _FENCE_RE.match(text)
    if fence:
        text = fence.group(1).strip()

    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("返回内容中未找到 JSON 对象")
    try:
        data = json.loads(text[start : end + 1])
    except json.JSONDecodeError as exc:
        raise ValueError(f"JSON 解析失败: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError("顶层 JSON 不是对象")
    return data


# ============================================================
# 服务
# ============================================================


class CompareService:
    """跨文档对比编排：独立检索 → 证据分段 → LLM 结构化对比 → 引用校验 → 落库"""

    def __init__(
        self,
        embedder: Any = _UNSET,
        vector_store: Any = _UNSET,
        reranker: Any = _UNSET,
        llm: Any = _UNSET,
        prompt_manager: Optional[PromptManager] = None,
        db_path: Optional[str] = None,
        feasibility_checker: Optional[Callable[[List[str]], None]] = None,
    ):
        self._embedder = embedder
        self._vector_store = vector_store
        self._reranker = reranker
        self._llm = llm
        self._prompt_manager = prompt_manager
        self._db_path = db_path
        self._feasibility_checker = feasibility_checker
        # 最近一次详情三阶段策略的内部调试信息（不进 HTTP 响应契约）
        self._last_detail_debug: Optional[Dict[str, Any]] = None

    # ---- 延迟构建依赖（测试可注入替身；默认链路不在构造期触网）----

    def _get_embedder(self):
        if self._embedder is _UNSET:
            from app.core.embedder import build_embedder

            self._embedder = build_embedder()
        return self._embedder

    def _get_store(self):
        if self._vector_store is _UNSET:
            from app.core.vector_store import ChromaVectorStore

            self._vector_store = ChromaVectorStore()
        return self._vector_store

    def _get_reranker(self) -> Optional[Any]:
        # 显式传 None 表示禁用重排；缺省才调用 build_reranker()（可能返回 None 降级）
        if self._reranker is _UNSET:
            from app.core.reranker import build_reranker

            self._reranker = build_reranker()
        return self._reranker

    def _get_llm(self):
        if self._llm is _UNSET:
            from app.core.langchain_chain import RagChain

            self._llm = RagChain().llm
        return self._llm

    def _get_prompt_manager(self) -> PromptManager:
        if self._prompt_manager is None:
            self._prompt_manager = PromptManager(prompts_dir=str(_PROMPTS_DIR))
        return self._prompt_manager

    # ============================================================
    # 主入口
    # ============================================================

    def compare(
        self,
        doc_ids: List[str],
        dimensions: Optional[List[str]] = None,
        collection: Optional[str] = None,
        question: Optional[str] = None,
    ) -> Dict[str, Any]:
        settings = get_settings()
        collection = collection or settings.default_collection
        _validate_question(question)

        # 1) 入参校验：去重、去空；数量 2 ~ compare_max_docs
        docs = [d.strip() for d in dict.fromkeys(doc_ids) if d and str(d).strip()]
        if len(docs) < 2:
            raise CompareValidationError("至少需要对比 2 篇文档")
        if len(docs) > settings.compare_max_docs:
            raise CompareValidationError(
                f"一次最多对比 {settings.compare_max_docs} 篇文档"
            )

        # 维度缺省填充：配置默认维度按逗号切分
        dims = [d.strip() for d in (dimensions or []) if d and str(d).strip()]
        if not dims:
            dims = [
                x.strip()
                for x in settings.compare_default_dimensions.split(",")
                if x.strip()
            ]

        # 文档存在性校验（404）
        known = self._known_doc_ids(collection)
        missing = [d for d in docs if d not in known]
        if missing:
            raise DocumentNotFoundError(f"文档不存在: {', '.join(missing)}")

        # 2) 每篇文档 × 每个维度独立检索（N×M，线程池并发，结果按 (doc, dim) 归位）
        candidates: Dict[Tuple[str, str], List[Candidate]] = {}
        tasks: List[Tuple[str, str]] = [(doc, dim) for doc in docs for dim in dims]
        with ThreadPoolExecutor(max_workers=min(max(len(tasks), 1), 8)) as pool:
            retrieved = list(
                pool.map(lambda t: self._retrieve_one(t[0], t[1], collection, question), tasks)
            )
        for (doc, dim), cands in zip(tasks, retrieved):
            candidates[(doc, dim)] = cands

        # 给每个候选分配「来源 N」序号（按 文档 → 维度 → 顺序，全局唯一），
        # 送模型与回填引用都用这个序号，不向模型暴露 chunk 哈希
        ref_index: Dict[int, Candidate] = {}
        ref_no = 0
        for doc in docs:
            for dim in dims:
                for cand in candidates[(doc, dim)]:
                    ref_no += 1
                    cand.ref = ref_no
                    ref_index[ref_no] = cand

        # 3) 组装证据 → LLM 结构化输出 → 引用归属校验 / 降级
        # 所有格子都没有有效证据时，不调模型，直接全部 no_evidence
        if any(bool(v) for v in candidates.values()):
            result = self._analyze(docs, dims, candidates, question, ref_index)
        else:
            result = self._empty_result(docs, dims)

        # 4) 落库并返回 comparison_id
        comparison_id = self._save(result, docs, dims, collection, question)
        return {"comparison_id": comparison_id, **result}

    # ============================================================
    # 对比详情（题面 × 多文档：逐文档证据 + 摘要 + 差异点）
    # ============================================================

    # 详情视图每篇文档最多保留的证据片段数（独立于矩阵每格候选数）
    DETAIL_EVIDENCES_PER_DOC = 5

    def compare_detail(
        self,
        doc_ids: List[str],
        question: Optional[str] = None,
        collection: Optional[str] = None,
        dimensions: Optional[List[str]] = None,
        force: bool = False,
        bypass_feasibility: bool = False,
    ) -> Dict[str, Any]:
        """逐文档返回本题下的证据片段列表、回答摘要与跨文档差异点。

        与 :meth:`compare` 的隔离口径一致：每篇文档独立向量检索（``where=doc_id``），
        证据按向量相似度门槛过滤；无证据的文档 ``found=false`` 并给明确空态摘要。

        Q-14 可复现：``force=False``（默认）时，若库里已有「文档集合 + 维度 + 题面」完全
        相同的对比，直接回读那条记录，保证同一输入两次对比的对齐度/差异数一字不差；
        ``force=True`` 才重跑（会重新调模型，结果可能不同）。
        """
        settings = get_settings()
        collection = collection or settings.default_collection
        _validate_question(question)

        docs = [d.strip() for d in dict.fromkeys(doc_ids) if d and str(d).strip()]
        if len(docs) < 2:
            raise CompareValidationError("至少需要对比 2 篇文档")
        if len(docs) > settings.compare_max_docs:
            raise CompareValidationError(
                f"一次最多对比 {settings.compare_max_docs} 篇文档"
            )

        dims = self._normalize_dimensions(dimensions)

        known = self._known_doc_ids(collection)
        missing = [d for d in docs if d not in known]
        if missing:
            raise DocumentNotFoundError(f"文档不存在: {', '.join(missing)}")

        # Q-14：同输入直接复用上次结果（可复现），除非显式 force=True
        if not force:
            reused = self._find_reusable(docs, dims, question)
            if reused is not None:
                logger.info(f"对比复用历史结果: {reused.get('id')}")
                reused["reused"] = True
                return reused

        # 可行性闸门：与预检 /api/compare/feasibility 同一套 judge 口径。
        # 历史结果命中可直接回读；新生成的不可比组合在此拒绝，不写 comparisons 表。
        # 用户显式点击「强制查看对比详情」（bypass_feasibility=True）时放行作为参考。
        if self._feasibility_checker is not None and not bypass_feasibility:
            self._feasibility_checker(docs)

        retrieve_errors: List[str] = []

        def _safe_retrieve(d: str) -> List[Candidate]:
            try:
                return self._retrieve_detail_one(d, question, collection)
            except Exception as exc:  # noqa: BLE001 - 嵌入/检索外部异常统一捕获，不裸抛 500
                logger.warning(f"[对比详情] 文档 {d} 检索失败: {exc}")
                retrieve_errors.append(str(exc))
                return []

        with ThreadPoolExecutor(max_workers=min(max(len(docs), 1), 8)) as pool:
            retrieved = list(pool.map(_safe_retrieve, docs))
        candidates: Dict[str, List[Candidate]] = dict(zip(docs, retrieved))
        # 全部文档都因外部依赖异常失败（而非真的无相关片段）时，明确报 503 而不是产出假空结果
        if retrieve_errors and len(retrieve_errors) == len(docs):
            raise CompareUpstreamError(
                "向量检索服务当前无响应（嵌入接口请求超时或异常），对比暂时无法生成。"
                "请稍后重试，或检查 SiliconFlow 向量服务/账号状态。"
            )

        t_conc = time.perf_counter()
        if any(candidates.values()):
            conclusion = self._generate_conclusion_only(docs, candidates, question, dims)
        else:
            conclusion = "所选文档在当前题面下均未检索到足够的相关证据，无法形成可靠的对比结论。请调整对比题面或更换文档后重试。"
        self._last_detail_debug = {
            "stages": {"conclusion_only_ms": int((time.perf_counter() - t_conc) * 1000)},
            "degraded_docs": [],
        }

        docs_out: List[Dict[str, Any]] = []
        for doc in docs:
            cands = candidates[doc]
            docs_out.append(
                {
                    "doc_id": doc,
                    "doc_name": cands[0].doc_name if cands else doc,
                    "found": bool(cands),
                    "evidence_count": len(cands),
                    "summary": cands[0].text[:120] if cands else NO_EVIDENCE_TEXT,
                    "evidences": [c.evidence() for c in cands],
                }
            )

        result: Dict[str, Any] = {
            "question": question or "",
            "collection": collection,
            "docs": docs_out,
            "conclusion": conclusion,
            "differences": [],
            "matrix": [],
            "difference_cards": [],
            "alignment": None,
            "dimensions": dims,
            "comparison_id": None,
        }

        # 落库失败不得把主返回变 500：best-effort 写入
        try:
            comparison_id = self._save(result, docs, dims, collection, question)
            result["comparison_id"] = comparison_id
        except Exception as exc:  # noqa: BLE001 - 落库降级
            logger.warning(f"对比结果落库失败（不影响本次返回）: {exc}")
        return result

    @staticmethod
    def _normalize_dimensions(dimensions: Optional[List[str]]) -> List[str]:
        """清洗维度：去空去重；缺省回退配置默认维度；未知维度剔除而非报错。"""
        settings = get_settings()
        defaults = [x.strip() for x in settings.compare_default_dimensions.split(",") if x.strip()]
        # 前端固定六选项 + 配置默认名，共同构成已知维度集合（同义别名不做强制归并）
        standard = {"研究问题", "核心方法", "数据集", "评价指标", "主要结论", "局限"}
        known = set(defaults) | standard
        raw = [str(d).strip() for d in (dimensions or []) if str(d).strip()]
        if not raw:
            return defaults
        cleaned: List[str] = []
        seen: set[str] = set()
        for item in raw:
            if known and item not in known:
                continue
            if item not in seen:
                seen.add(item)
                cleaned.append(item)
        return cleaned or defaults

    # 阶段 2 自由文本维度 → 前端六选项桶（顺序即优先级，先命中先归桶）
    _DIM_BUCKETS: List[Tuple[str, Tuple[str, ...]]] = [
        ("研究问题", ("研究问题", "研究目标", "研究目的", "研究对象", "选题")),
        ("核心方法", ("核心方法", "方法", "关键技术", "技术路线", "技术方案", "研究框架", "方案")),
        ("数据集", ("数据集", "数据来源", "样本", "问卷", "数据采集")),
        ("评价指标", ("评价指标", "指标", "评价方式", "度量", "评测", "指标口径")),
        ("主要结论", ("主要结论", "主要结果", "结论", "研究结果", "研究发现", "成效")),
        ("局限", ("局限性", "局限", "不足", "研究局限")),
    ]

    @classmethod
    def _bucket_dimension(cls, dim_name: str) -> Optional[str]:
        name = str(dim_name or "")
        for bucket, keywords in cls._DIM_BUCKETS:
            if any(k in name for k in keywords):
                return bucket
        return None

    def _filter_matrix_by_dims(
        self,
        matrix: List[Dict[str, Any]],
        dims: List[str],
    ) -> List[Dict[str, Any]]:
        """按选中维度过滤对齐表行：先把自由文本维度归到六选项桶，再按勾选保留。"""
        if not dims:
            return matrix
        selected = set(dims)
        kept: List[Dict[str, Any]] = []
        for row in matrix:
            bucket = self._bucket_dimension(str(row.get("dimension") or ""))
            # 归不进已知桶的行：未勾选「研究问题」等锚点时保守保留，避免静默丢行
            if bucket is None or bucket in selected:
                kept.append(row)
        return kept

    def _retrieve_detail_one(
        self, doc_id: str, question: Optional[str], collection: str
    ) -> List[Candidate]:
        """单文档详情检索：以题面为探针，强制 doc_id 过滤，向量相似度门槛过滤。"""
        settings = get_settings()
        query = question or "这篇文档的研究内容、方法、主要结果与局限性是什么？"

        embedder = self._get_embedder()
        store = self._get_store()
        embedding = embedder.embed_query(query)
        results = store.search(
            collection_name=collection,
            query_embedding=embedding,
            top_k=settings.compare_top_k_per_doc,
            where={"doc_id": doc_id},
        )
        if not results:
            return []

        kept = [
            self._to_candidate(r, doc_id)
            for r in results
            if float(r.score) >= settings.compare_vector_min_score
        ]
        if not kept:
            return []

        reranker = self._get_reranker()
        if reranker is not None:
            try:
                texts = [c.text for c in kept]
                outcome = reranker.rerank(query, texts, top_n=len(texts))
                order_idx = {idx for idx, _ in outcome.order}
                reranked: List[Candidate] = []
                for idx, score in outcome.order:
                    if idx < len(kept):
                        cand = kept[idx]
                        cand.score = float(score)
                        reranked.append(cand)
                rest = [c for i, c in enumerate(kept) if i not in order_idx]
                kept = reranked + rest
            except Exception as exc:  # 重排失败降级向量序，不报错
                logger.warning(f"详情重排失败，降级使用向量序: {exc}")
                kept.sort(key=lambda c: c.vector_score, reverse=True)
        else:
            kept.sort(key=lambda c: c.vector_score, reverse=True)

        return kept[: self.DETAIL_EVIDENCES_PER_DOC]

    def _analyze_detail(
        self,
        docs: List[str],
        candidates: Dict[str, List[Candidate]],
        question: Optional[str],
        dims: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """详情生成编排：优先三阶段策略（逐篇抽取 → 对齐合并 → 汇总成稿）；

        任一步失败 / 解析耗尽，整体回退到旧的单 prompt 策略；旧策略再遇
        模型侧错误（含 402 / 网络异常）时降级为证据摘要，保证不 500。
        """
        try:
            return self._analyze_detail_staged(docs, candidates, question)
        except Exception as exc:  # noqa: BLE001 - 降级口径：旧策略兜底，不抛 500
            logger.warning(f"[对比策略] 三阶段策略失败，回退单 prompt 策略: {exc}")
        try:
            return self._analyze_detail_legacy(docs, candidates, question)
        except Exception as exc:  # noqa: BLE001 - 模型侧错误降级证据摘要，不抛 500
            logger.warning(f"[对比策略] 单 prompt 策略亦失败，降级为证据摘要: {exc}")
            return self._degraded_detail(docs, candidates)

    def _generate_conclusion_only(
        self,
        docs: List[str],
        candidates: Dict[str, List[Candidate]],
        question: Optional[str],
        dims: Optional[List[str]] = None,
    ) -> str:
        """只生成一段完整、可读的对比结论（Markdown，含 [来源 n] 引用），不产矩阵/差异卡/对齐度。"""
        context_blocks: List[str] = []
        ref_no = 0
        for doc in docs:
            cands = candidates.get(doc, [])
            doc_title = cands[0].doc_name if cands else doc
            lines = [f"《{doc_title}》（doc_id={doc}）"]
            for c in cands:
                ref_no += 1
                c.ref = ref_no
                page = c.metadata.get("page_start") or c.metadata.get("page_end")
                loc = f"第{page}页" if page else (c.section_title or "")
                lines.append(f"[来源 {ref_no}]（{loc}）{c.text}")
            context_blocks.append("\n".join(lines))
        context = "\n\n".join(context_blocks)
        focus = "、".join(dims or []) or "研究问题、方法与主要结论"
        prompt = (
            "你是严谨的文献综述助手，正在帮本科生撰写论文的第二章文献对比分析。\n"
            "请只输出一篇连贯、条理清晰的【对比结论】Markdown 正文，不要解释、不要 JSON、不要代码块围栏、绝对不要 Markdown 表格。\n"
            "写作要求：\n"
            f"1. 重点围绕以下方面展开：{focus}；如果用户给了题面，优先回应题面。\n"
            "2. 结构：第一段用 2~3 句话给出总体判断（共同关注与总体关系）；随后用 2~4 个加粗小标题（形如 **一、核心共识**）分段论述共识与最关键的分歧（写清谁主张什么、和谁有何不同，不要罗列指标）；最后用 1 段简短给出对后续研究/写作的启示。\n"
            "3. 引用标注：关键论断句末用 [来源 N] 标注依据（N 取证据里的编号），同一处可连标如 [来源 1][来源 3]。\n"
            "4. 语言自然流畅，总长控制在 500~800 字，直接输出正文。\n\n"
            f"【用户题面】{question or '（未指定，按常规跨文献对比综述）'}\n\n"
            f"【证据资料】\n{context}"
        )
        messages = [
            SystemMessage("你是严谨的文献综述助手，只依据给定证据写作，不编造数据。"),
            HumanMessage(prompt),
        ]
        for attempt in range(2):
            try:
                raw = self._get_llm().invoke(messages)
                text = str(getattr(raw, "content", raw) or "").strip()
                if text.startswith("```"):
                    body = text.strip("`").lstrip()
                    nl = body.find("\n")
                    if nl != -1 and body[:nl].strip().lower() in ("markdown", "md", ""):
                        body = body[nl + 1:]
                    text = body.strip()
                if text.startswith("{") or text.startswith("["):
                    # 模型违规输出 JSON：若含 conclusion 字段则抽取，否则视为失败重试
                    try:
                        parsed = json.loads(text)
                    except ValueError:
                        parsed = None
                    if isinstance(parsed, dict) and isinstance(parsed.get("conclusion"), str):
                        text = parsed["conclusion"].strip()
                    else:
                        logger.warning(f"[对比结论] 模型返回 JSON 而非正文（第 {attempt + 1} 次）")
                        messages.append(AIMessage(content=str(getattr(raw, "content", raw) or "")))
                        messages.append(HumanMessage("不要输出 JSON 或代码块，请直接输出纯 Markdown 对比结论正文。"))
                        continue
                if text and len(text) >= 20:
                    return text
            except Exception as exc:  # noqa: BLE001 - LLM 异常走证据兜底，不 500
                logger.warning(f"[对比结论] 模型生成异常（第 {attempt + 1} 次）: {exc}")
                break

        # 兜底结论：用各篇首条证据拼出可读概览，保证结论不为空
        parts = ["综合检索到的原文证据，所选文献在本题下的核心观点如下："]
        for doc in docs:
            cands = candidates.get(doc, [])
            if cands:
                first = cands[0]
                ref = first.ref or 1
                doc_title = re.sub(r"\.[A-Za-z0-9]+$", "", first.doc_name or doc)
                parts.append(f"**《{doc_title}》**：{first.text[:160]}… [来源 {ref}]")
        return "\n\n".join(parts)

    def _degraded_detail(
        self,
        docs: List[str],
        candidates: Dict[str, List[Candidate]],
    ) -> Dict[str, Any]:
        """模型不可用（402 / 网络等）时的兜底：摘要取首条证据，结论/差异留空。"""
        summaries = {
            doc: (cands[0].text[:120] if cands else NO_EVIDENCE_TEXT)
            for doc, cands in candidates.items()
        }
        for doc in docs:
            summaries.setdefault(doc, NO_EVIDENCE_TEXT)
        return {
            "summaries": summaries,
            "conclusion": "",
            "differences": [],
            "matrix": [],
            "difference_cards": [],
        }

    def _serialize_detail_matrix(
        self,
        aligned: compare_pipeline.AlignedResult,
        docs: List[str],
        ref_index: Dict[int, Candidate],
    ) -> List[Dict[str, Any]]:
        """把阶段 2 的 AlignedRow 序列化成详情对齐表（引用按 ref_index 归位防张冠李戴）。"""
        rows_out: List[Dict[str, Any]] = []
        for row in aligned.rows:
            cells_out: List[Dict[str, Any]] = []
            for doc in docs:
                text = str(row.per_doc.get(doc) or "").strip()
                found = bool(text)
                valid_citations: List[Dict[str, Any]] = []
                seen: set[str] = set()
                for ref in row.citations.get(doc, []):
                    cand = ref_index.get(ref)
                    if cand is None or cand.doc_id != doc or cand.chunk_id in seen:
                        continue
                    seen.add(cand.chunk_id)
                    valid_citations.append(cand.citation())
                cells_out.append(
                    {
                        "doc_id": doc,
                        "dimension": row.dimension,
                        "found": found,
                        "text": text or NO_EVIDENCE_TEXT,
                        "citations": valid_citations,
                        # found=false 不算冲突；只有双方都有事实且显式标注冲突才标橙
                        "conflict": bool(row.conflict and found),
                        "note": row.note or None,
                    }
                )
            rows_out.append({"dimension": row.dimension, "cells": cells_out})
        return rows_out

    def _validate_detail_cards(
        self,
        raw_cards: List[Dict[str, Any]],
        docs: List[str],
        ref_index: Dict[int, Candidate],
    ) -> List[Dict[str, Any]]:
        """差异卡引用归位：越界 / 跨文档引用丢弃；无有效引用的卡片保留但角标为空。"""
        valid_docs = set(docs)
        cards: List[Dict[str, Any]] = []
        for card in raw_cards:
            citations: List[Dict[str, Any]] = []
            seen: set[str] = set()
            for ref in card.get("citations") or []:
                cand = ref_index.get(ref)
                if cand is None or cand.doc_id not in valid_docs or cand.chunk_id in seen:
                    continue
                seen.add(cand.chunk_id)
                citations.append(
                    {
                        "doc_id": cand.doc_id,
                        "section_title": cand.section_title,
                        "section_path": cand.section_path,
                        "page_start": _to_int(cand.metadata.get("page_start")),
                        "page_end": _to_int(cand.metadata.get("page_end")),
                    }
                )
            doc_ids = [d for d in card.get("doc_ids") or [] if d in valid_docs]
            cards.append(
                {
                    "category": card.get("category"),
                    "title": card.get("title"),
                    "detail": card.get("detail"),
                    "doc_ids": doc_ids,
                    "citations": citations,
                }
            )
        return cards

    def _assign_detail_refs(self, candidates: Dict[str, List[Candidate]]) -> Dict[int, Candidate]:
        """给详情候选片段分配全局「来源 N」序号，返回 ref 索引。"""
        ref_index: Dict[int, Candidate] = {}
        ref_no = 0
        for cands in candidates.values():
            for cand in cands:
                ref_no += 1
                cand.ref = ref_no
                ref_index[ref_no] = cand
        return ref_index

    def _analyze_detail_staged(
        self,
        docs: List[str],
        candidates: Dict[str, List[Candidate]],
        question: Optional[str],
    ) -> Dict[str, Any]:
        """三阶段策略：逐篇要点抽取 → 对齐合并（冲突标注）→ 汇总成稿。"""
        import time as _time

        ref_index = self._assign_detail_refs(candidates)
        llm = self._get_llm()
        debug: Dict[str, Any] = {"stages": {}}

        # 文档展示名（缺失回退 doc_id），透传到各阶段 prompt，避免成稿丢主语
        doc_names: Dict[str, str] = {
            d: (cands[0].doc_name if cands else d) for d, cands in candidates.items()
        }

        # 阶段 1：每篇文档独立抽取要点，互不干扰；单篇失败不影响其他篇
        t1 = _time.perf_counter()
        extract_metas: List[Dict[str, Any]] = [{} for _ in docs]

        def _stage1(d: str, idx: int) -> Any:
            return compare_pipeline.extract_doc_points(
                llm, d, candidates.get(d, []), question,
                doc_name=doc_names.get(d, ""), meta=extract_metas[idx],
            )

        with ThreadPoolExecutor(max_workers=min(max(len(docs), 1), 8)) as pool:
            extractions = list(
                pool.map(lambda ix: _stage1(ix[1], ix[0]), enumerate(docs))
            )
        debug["stages"]["extract_ms"] = round((_time.perf_counter() - t1) * 1000, 1)

        # 阶段 2：对齐合并，冲突显式标注
        t2 = _time.perf_counter()
        align_meta: Dict[str, Any] = {}
        aligned = compare_pipeline.align_points(
            llm, extractions, docs, question, doc_names=doc_names, meta=align_meta,
        )
        debug["stages"]["align_ms"] = round((_time.perf_counter() - t2) * 1000, 1)

        # 阶段 3：基于对齐结果汇总成稿
        t3 = _time.perf_counter()
        compose_meta: Dict[str, Any] = {}
        composed = compare_pipeline.compose_detail(
            llm, aligned, extractions, docs, question,
            doc_names=doc_names, meta=compose_meta,
        )
        debug["stages"]["compose_ms"] = round((_time.perf_counter() - t3) * 1000, 1)

        debug["generation_meta"] = {
            "extract": [
                {**m, "doc_id": d} for m, d in zip(extract_metas, docs)
            ],
            "align": align_meta,
            "compose": compose_meta,
        }

        debug["conflicts"] = aligned.conflicts
        debug["degraded_docs"] = [
            ex.doc_id for ex in extractions if ex.degraded
        ]
        self._last_detail_debug = debug

        summaries = composed["summaries"]
        for doc in docs:
            if not summaries.get(doc):
                summaries[doc] = (
                    candidates[doc][0].text[:120]
                    if candidates.get(doc)
                    else NO_EVIDENCE_TEXT
                )
        matrix = self._serialize_detail_matrix(aligned, docs, ref_index)
        difference_cards = self._validate_detail_cards(
            composed.get("difference_cards") or [], docs, ref_index
        )
        return {
            "summaries": summaries,
            "conclusion": composed["conclusion"],
            "differences": composed["differences"],
            "matrix": matrix,
            "difference_cards": difference_cards,
        }

    def _analyze_detail_legacy(
        self,
        docs: List[str],
        candidates: Dict[str, List[Candidate]],
        question: Optional[str],
    ) -> Dict[str, Any]:
        """旧单 prompt 策略：所有篇目证据混入一个上下文，一次 LLM 调用出摘要 / 结论。

        作为三阶段策略的降级兜底保留；LLM 解析失败降级为证据摘要，不抛错。
        """
        context_blocks: List[str] = []
        ref_index: Dict[int, Candidate] = {}
        ref_no = 0
        for doc in docs:
            cands = candidates.get(doc, [])
            header = f"【文档 {doc}】"
            parts = [header]
            for c in cands:
                ref_no += 1
                c.ref = ref_no
                ref_index[ref_no] = c
                anchor = "｜".join(
                    bit
                    for bit in [
                        f"章节: {c.section_title}" if c.section_title else "",
                        f"页码: {c.metadata.get('page_start')}"
                        if c.metadata.get("page_start")
                        else "",
                    ]
                    if bit
                )
                parts.append(f"[来源 {c.ref}] {anchor}\n{c.text}")
            context_blocks.append("\n".join(parts))
        context = "\n\n".join(context_blocks)

        prompt = (
            "你是严谨的跨文档对比分析助手，只能依据给定证据作答。\n"
            f"【补充问题】{question or '（无）'}\n\n"
            f"【证据资料】\n{context}\n\n"
            "请为每篇文档概括其在本题下的回答/结论摘要，并给出跨文档总体结论与差异点。"
            "严格只输出 JSON 对象，不要解释文字、不要 markdown 代码块：\n"
            '{\n'
            '  "docs": [{"doc_id": "文档 id", "summary": "该文档的结论摘要，无证据时写“该文档未提及相关内容”"}],\n'
            '  "conclusion": "跨文档总体结论",\n'
            '  "differences": ["差异点1", "差异点2"]\n'
            "}"
        )
        messages = [
            SystemMessage("你是严谨的跨文档对比分析助手，只依据给定证据作答。"),
            HumanMessage(prompt),
        ]

        parsed: Optional[Dict[str, Any]] = None
        for attempt in range(get_settings().compare_max_retries + 1):
            raw = self._get_llm().invoke(messages)
            raw_text = str(getattr(raw, "content", raw) or "")
            try:
                parsed = _parse_compare_json(raw_text)
                break
            except ValueError as exc:
                logger.warning(f"详情 JSON 解析失败（第 {attempt + 1} 次）: {exc}")
                messages.append(AIMessage(content=raw_text))
                messages.append(
                    HumanMessage(
                        f"上次输出解析失败：{exc}。请严格只输出合法 JSON 对象。"
                    )
                )

        if parsed is None:
            # 解析失败降级：摘要取首条证据片段，结论/差异留空
            summaries = {
                doc: (cands[0].text[:120] if cands else NO_EVIDENCE_TEXT)
                for doc, cands in candidates.items()
            }
            return {
                "summaries": summaries,
                "conclusion": "",
                "differences": [],
                "matrix": [],
                "difference_cards": [],
            }

        parsed_docs = {
            str(item.get("doc_id")): item
            for item in _as_list(parsed.get("docs"))
            if isinstance(item, dict)
        }
        summaries: Dict[str, str] = {}
        for doc in docs:
            item = parsed_docs.get(doc) or {}
            summary = _scrub_hash_tokens(str(item.get("summary") or "").strip())
            summaries[doc] = summary or NO_EVIDENCE_TEXT

        conclusion = _scrub_hash_tokens(str(parsed.get("conclusion") or "").strip())
        differences = [
            _scrub_hash_tokens(str(x).strip())
            for x in _as_list(parsed.get("differences"))
            if str(x).strip()
        ]
        raw_cards: List[Dict[str, Any]] = []
        for item in _as_list(parsed.get("difference_cards")):
            if not isinstance(item, dict):
                continue
            title = _scrub_hash_tokens(str(item.get("title") or "").strip())
            detail = _scrub_hash_tokens(str(item.get("detail") or "").strip())
            if not title or not detail:
                continue
            category = str(item.get("category") or "method").strip()
            if category not in ("method", "metric", "reusable"):
                category = "method"
            refs: List[int] = []
            for ref in _as_list(item.get("citations")):
                try:
                    refs.append(int(ref))
                except (TypeError, ValueError):
                    continue
            raw_cards.append(
                {
                    "category": category,
                    "title": title,
                    "detail": detail,
                    "doc_ids": [str(d) for d in _as_list(item.get("doc_ids"))],
                    "citations": refs,
                }
            )
        difference_cards = self._validate_detail_cards(raw_cards, docs, ref_index)
        return {
            "summaries": summaries,
            "conclusion": conclusion,
            "differences": [d for d in differences if d],
            "matrix": [],
            "difference_cards": difference_cards,
        }

    # ============================================================
    # 独立检索
    # ============================================================

    def _retrieve_one(
        self, doc_id: str, dimension: str, collection: str, question: Optional[str]
    ) -> List[Candidate]:
        """对单个 (文档, 维度) 独立检索：强制 doc_id 过滤。

        门槛口径（对比场景）：
        - query 用问句式，便于嵌入与重排；
        - 证据门槛按**向量相似度** ``vector_score`` 过滤（compare_vector_min_score），
          重排分只用于排序、不再卡门槛——单维度探针下重排分整体偏低，
          0.35 的问答门槛不可直接套用；
        - 重排失败降级为向量序且不报错；每格最多保留 MAX_CANDIDATES_PER_CELL 条。
        """
        settings = get_settings()
        query = f"这篇文档在「{dimension}」方面的内容是什么？"
        if question:
            query = f"{query}补充问题：{question}"

        embedder = self._get_embedder()
        store = self._get_store()
        embedding = embedder.embed_query(query)
        results = store.search(
            collection_name=collection,
            query_embedding=embedding,
            top_k=settings.compare_top_k_per_doc,
            where={"doc_id": doc_id},
        )
        if not results:
            return []

        # 向量相似度门槛：低于 compare_vector_min_score 的片段不送模型
        kept = [
            self._to_candidate(r, doc_id)
            for r in results
            if float(r.score) >= settings.compare_vector_min_score
        ]
        if not kept:
            return []

        reranker = self._get_reranker()
        if reranker is not None:
            try:
                texts = [c.text for c in kept]
                outcome = reranker.rerank(query, texts, top_n=len(texts))
                order_idx = {idx for idx, _ in outcome.order}
                reranked: List[Candidate] = []
                for idx, score in outcome.order:
                    if idx < len(kept):
                        cand = kept[idx]
                        cand.score = float(score)  # 重排分仅展示用，不参与门槛
                        reranked.append(cand)
                rest = [c for i, c in enumerate(kept) if i not in order_idx]
                kept = reranked + rest
            except Exception as exc:  # 重排失败不得报错，降级为向量序
                logger.warning(f"对比重排失败，降级使用向量序: {exc}")
                kept.sort(key=lambda c: c.vector_score, reverse=True)
        else:
            kept.sort(key=lambda c: c.vector_score, reverse=True)

        return kept[:MAX_CANDIDATES_PER_CELL]

    @staticmethod
    def _to_candidate(result: Any, doc_id: str) -> Candidate:
        meta = dict(getattr(result, "metadata", None) or {})
        # 防御性归位：候选片段的归属文档一律记为当前列文档
        meta.setdefault("doc_id", doc_id)
        meta.setdefault("source", getattr(result, "source", ""))
        return Candidate(
            chunk_id=str(result.chunk_id),
            text=result.text,
            score=float(result.score),
            vector_score=float(result.score),
            doc_id=doc_id,
            metadata=meta,
        )

    def _known_doc_ids(self, collection: str) -> set[str]:
        """读取 collection 内全部 doc_id；读取失败返回空集（由上层判 404）"""
        try:
            col = self._get_store().get_or_create_collection(collection)
            got = col.get(include=["metadatas"])
            metas = got.get("metadatas") or []
            return {
                str((m or {}).get("doc_id") or (m or {}).get("doc_code") or "")
                for m in metas
            } - {""}
        except Exception as exc:
            logger.warning(f"读取 collection 文档清单失败: {exc}")
            return set()

    # ============================================================
    # 证据分段与 LLM 对比
    # ============================================================

    def _build_context(
        self,
        docs: List[str],
        dims: List[str],
        candidates: Dict[Tuple[str, str], List[Candidate]],
    ) -> str:
        blocks: List[str] = []
        letters = "ABCDEFGH"
        for di, doc in enumerate(docs):
            sample_meta = next(
                (c.metadata for c in candidates.get((doc, dims[0]), [])), {}
            )
            filename = sample_meta.get("filename") or sample_meta.get("source") or ""
            header = f"【文档{letters[di]}={doc}"
            if filename:
                header += f"（{filename}）"
            header += "】"
            parts = [header]
            for dim in dims:
                cands = candidates.get((doc, dim), [])
                if not cands:
                    parts.append(f"■ 维度：{dim}\n（该文档在本维度无有效证据片段）")
                    continue
                parts.append(f"■ 维度：{dim}")
                for c in cands:
                    anchor = "｜".join(
                        bit
                        for bit in [
                            f"章节: {c.section_title}" if c.section_title else "",
                            f"页码: {c.metadata.get('page_start')}"
                            if c.metadata.get("page_start")
                            else "",
                        ]
                        if bit
                    )
                    parts.append(
                        f"[来源 {c.ref}] 文档: {c.doc_id}"
                        + (f"｜{anchor}" if anchor else "")
                        + f"\n{c.text}"
                    )
            blocks.append("\n".join(parts))
        return "\n\n".join(blocks)

    def _analyze(
        self,
        docs: List[str],
        dims: List[str],
        candidates: Dict[Tuple[str, str], List[Candidate]],
        question: Optional[str],
        ref_index: Optional[Dict[int, Candidate]] = None,
    ) -> Dict[str, Any]:
        settings = get_settings()
        context = self._build_context(docs, dims, candidates)
        prompt = self._get_prompt_manager().get(
            "compare",
            dimensions="、".join(dims),
            question=question or "（无补充问题）",
            context=context,
        )

        messages = [
            SystemMessage("你是严谨的跨文档对比分析助手，只依据给定证据作答。"),
            HumanMessage(prompt),
        ]

        parsed: Optional[Dict[str, Any]] = None
        raw_text = ""
        for attempt in range(settings.compare_max_retries + 1):
            raw = self._get_llm().invoke(messages)
            raw_text = getattr(raw, "content", raw)
            raw_text = str(raw_text) if raw_text is not None else ""
            try:
                parsed = _parse_compare_json(raw_text)
                break
            except ValueError as exc:
                logger.warning(f"对比 JSON 解析失败（第 {attempt + 1} 次）: {exc}")
                messages.append(AIMessage(content=raw_text))
                messages.append(
                    HumanMessage(
                        f"上次输出解析失败：{exc}。请严格只输出符合要求的 JSON 对象，"
                        "不要输出解释文字，也不要使用 markdown 代码块包裹。"
                    )
                )

        if parsed is None:
            raise CompareLLMOutputError(
                "结构化对比结果解析失败，已达到最大重试次数",
                raw_snippet=raw_text,
            )

        return self._validate_and_fill(parsed, docs, dims, candidates, ref_index)

    @staticmethod
    def _empty_result(docs: List[str], dims: List[str]) -> Dict[str, Any]:
        """无任何有效证据时的兜底矩阵：全部 no_evidence，不调模型"""
        matrix_out = [
            {
                "dimension": dim,
                "cells": [
                    {
                        "doc_id": doc,
                        "dimension": dim,
                        "found": False,
                        "text": NO_EVIDENCE_TEXT,
                        "citations": [],
                        "note": "no_evidence",
                    }
                    for doc in docs
                ],
            }
            for dim in dims
        ]
        return {"matrix": matrix_out, "conclusion": "", "differences": []}

    # ============================================================
    # 引用归属校验 / 降级
    # ============================================================

    def _validate_and_fill(
        self,
        parsed: Dict[str, Any],
        docs: List[str],
        dims: List[str],
        candidates: Dict[Tuple[str, str], List[Candidate]],
        ref_index: Optional[Dict[int, Candidate]] = None,
    ) -> Dict[str, Any]:
        parsed_rows = {
            str(row.get("dimension")): row
            for row in _as_list(parsed.get("matrix"))
            if isinstance(row, dict)
        }

        matrix_out: List[Dict[str, Any]] = []
        for dim in dims:
            row = parsed_rows.get(dim) or {}
            parsed_cells = {
                str(c.get("doc_id")): c
                for c in _as_list(row.get("cells"))
                if isinstance(c, dict)
            }
            cells_out: List[Dict[str, Any]] = []

            for doc in docs:
                base = {"doc_id": doc, "dimension": dim}
                cands = candidates.get((doc, dim), [])

                # 无候选 chunk（或全部低于门槛）→ 不采信模型输出，直接 no_evidence
                if not cands:
                    cells_out.append(
                        {
                            **base,
                            "found": False,
                            "text": NO_EVIDENCE_TEXT,
                            "citations": [],
                            "note": "no_evidence",
                        }
                    )
                    continue

                cell = parsed_cells.get(doc) or {}
                cand_by_id = {c.chunk_id: c for c in cands}

                valid_citations: List[Dict[str, Any]] = []
                seen: set[str] = set()
                for item in _as_list(cell.get("citations")):
                    cand = _resolve_citation_ref(item, cands, cand_by_id, ref_index)
                    # 只有"属于该列文档"的候选才算合法引用（防张冠李戴）
                    if cand is None or cand.doc_id != doc or cand.chunk_id in seen:
                        continue
                    seen.add(cand.chunk_id)
                    valid_citations.append(cand.citation())

                # 全部引用非法（含跨文档引用）→ 降级，标记 citation_doc_mismatch
                if not valid_citations:
                    cells_out.append(
                        {
                            **base,
                            "found": False,
                            "text": NO_EVIDENCE_TEXT,
                            "citations": [],
                            "note": "citation_doc_mismatch",
                        }
                    )
                    continue

                model_text = _scrub_hash_tokens(str(cell.get("text") or "").strip())
                cells_out.append(
                    {
                        **base,
                        "found": True,
                        "text": model_text or NO_EVIDENCE_TEXT,
                        "citations": valid_citations,
                        "note": cell.get("note") or None,
                    }
                )

            matrix_out.append({"dimension": dim, "cells": cells_out})

        conclusion = _scrub_hash_tokens(str(parsed.get("conclusion") or "").strip())
        differences = [
            _scrub_hash_tokens(str(x).strip())
            for x in _as_list(parsed.get("differences"))
            if str(x).strip()
        ]
        differences = [d for d in differences if d]
        return {"matrix": matrix_out, "conclusion": conclusion, "differences": differences}

    # ============================================================
    # 持久化（comparisons 表，由 app/db.py 建表）
    # ============================================================

    def _find_reusable(
        self,
        docs: List[str],
        dims: List[str],
        question: Optional[str],
    ) -> Optional[Dict[str, Any]]:
        """Q-14：找「同文档集合 + 同维度集合 + 同题面」的最近一次对比结果。

        集合按无序比较（勾选顺序不同也算同一次输入），题面按去空白后全等比较。
        命中则返回详情结构（与 ``get_comparison`` 一致），调用方直接回读，保证
        同一输入两次对比的对齐度与差异数完全一致。
        """
        db.init_db(self._db_path)
        target_docs = sorted(set(docs))
        target_dims = sorted(set(dims))
        norm_q = (question or "").strip()
        try:
            with db.session(self._db_path) as conn:
                rows = conn.execute(
                    "SELECT id, doc_ids_json, dimensions_json, question FROM comparisons "
                    "ORDER BY created_at DESC LIMIT 200"
                ).fetchall()
        except Exception as exc:  # pragma: no cover - 缓存不可用不影响主流程
            logger.warning(f"对比复用查询失败: {exc}")
            return None
        for row in rows:
            try:
                row_docs = sorted(set(json.loads(row["doc_ids_json"] or "[]")))
                row_dims = sorted(set(json.loads(row["dimensions_json"] or "[]")))
            except Exception:  # pragma: no cover - 脏数据跳过
                continue
            if row_docs != target_docs or row_dims != target_dims:
                continue
            if (row["question"] or "").strip() != norm_q:
                continue
            try:
                return self.get_comparison(row["id"])
            except Exception:  # pragma: no cover - 该条读取失败则继续找下一条
                continue
        return None

    def _save(
        self,
        result: Dict[str, Any],
        docs: List[str],
        dims: List[str],
        collection: str,
        question: Optional[str],
    ) -> str:
        settings = get_settings()
        db.init_db(self._db_path)
        llm = self._get_llm()
        model_name = (
            getattr(llm, "model_name", "")
            or getattr(llm, "model", "")
            or settings.llm_model
        )
        comparison_id = db.new_id("cmp")
        payload = {
            "id": comparison_id,
            "collection": collection,
            "doc_ids_json": json.dumps(docs, ensure_ascii=False),
            "dimensions_json": json.dumps(dims, ensure_ascii=False),
            "question": question,
            "result_json": json.dumps(result, ensure_ascii=False),
            "model": str(model_name),
            "created_at": db.utc_now(),
        }
        with db.session(self._db_path) as conn:
            conn.execute(
                "INSERT INTO comparisons "
                "(id, collection, doc_ids_json, dimensions_json, question, result_json, model, created_at) "
                "VALUES (:id, :collection, :doc_ids_json, :dimensions_json, :question, "
                ":result_json, :model, :created_at)",
                payload,
            )
        logger.info(f"对比结果已落库: {comparison_id}（{len(docs)} 篇 × {len(dims)} 维）")
        return comparison_id

    def get_comparison(self, comparison_id: str) -> Dict[str, Any]:
        db.init_db(self._db_path)
        with db.session(self._db_path) as conn:
            row = conn.execute(
                "SELECT * FROM comparisons WHERE id = ?", (comparison_id,)
            ).fetchone()
        if row is None:
            raise ComparisonNotFoundError(f"对比记录不存在: {comparison_id}")
        data = _row_to_dict(row)
        result = data.get("result") or {}
        doc_names = self._doc_name_map()
        data["doc_names"] = [
            doc_names.get(d, d) for d in data.get("doc_ids") or []
        ]
        # 扁平还原详情视图所需字段；legacy 老记录缺 matrix/卡片时空态降级
        data["matrix"] = result.get("matrix") or []
        data["conclusion"] = result.get("conclusion") or ""
        data["differences"] = result.get("differences") or []
        data["difference_cards"] = result.get("difference_cards") or []
        data["alignment"] = result.get("alignment")
        data["dimensions"] = result.get("dimensions") or data.get("dimensions") or []
        data["docs"] = result.get("docs") or []
        data["comparison_id"] = data["id"]
        return data

    def list_recent(self, limit: int = 20) -> List[Dict[str, Any]]:
        settings = get_settings()
        limit = max(1, min(int(limit), settings.history_max_page_size))
        db.init_db(self._db_path)
        doc_names = self._doc_name_map()
        with db.session(self._db_path) as conn:
            rows = conn.execute(
                "SELECT id, doc_ids_json, dimensions_json, question, created_at, result_json "
                "FROM comparisons ORDER BY created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        items: List[Dict[str, Any]] = []
        for row in rows:
            summary = _row_to_summary(row)
            result = {}
            try:
                result = json.loads(dict(row).get("result_json") or "{}")
            except (TypeError, ValueError):
                result = {}
            summary["doc_names"] = [
                doc_names.get(d, d) for d in summary["doc_ids"]
            ]
            alignment = result.get("alignment") or {}
            summary["alignment_score"] = alignment.get("overall")
            items.append(summary)
        return items

    def _doc_name_map(self) -> Dict[str, str]:
        """documents 表 doc_id → doc_name 映射；表缺失/读取失败返回空映射。"""
        try:
            with db.session(self._db_path) as conn:
                rows = conn.execute("SELECT doc_id, doc_name FROM documents").fetchall()
            return {str(r["doc_id"]): str(r["doc_name"] or "") for r in rows}
        except Exception as exc:  # noqa: BLE001 - 映射缺失不阻断列表
            logger.warning(f"读取文档名映射失败: {exc}")
            return {}


# ============================================================
# 行 → 字典
# ============================================================


def _row_to_dict(row: Any) -> Dict[str, Any]:
    data = dict(row)
    data["doc_ids"] = json.loads(data.pop("doc_ids_json") or "[]")
    data["dimensions"] = json.loads(data.pop("dimensions_json") or "[]")
    data["result"] = json.loads(data.pop("result_json") or "{}")
    return data


def _row_to_summary(row: Any) -> Dict[str, Any]:
    data = dict(row)
    return {
        "id": data["id"],
        "doc_ids": json.loads(data.pop("doc_ids_json") or "[]"),
        "dimensions": json.loads(data.pop("dimensions_json") or "[]"),
        "question": data.get("question"),
        "created_at": data["created_at"],
    }


@lru_cache(maxsize=1)
def build_default_feasibility_checker() -> Callable[[List[str]], None]:
    """默认可行性闸门适配器：复用预检 FeasibilityService.judge 的同一套口径。

    与前端预检一致：以首篇为基准，逐篇判断与其余文档是否可比；任一对不可比
    即抛 :class:`InfeasibleComparisonError`（携带中文不可比原因）。
    """

    def _checker(doc_ids: List[str]) -> None:
        from app.services.feasibility_service import (
            FeasibilityNotFoundError,
            FeasibilityValidationError,
            get_feasibility_service,
        )

        service = get_feasibility_service()
        base = doc_ids[0]
        for other in doc_ids[1:]:
            try:
                verdict = service.judge(base, other)
            except FeasibilityNotFoundError as exc:
                raise DocumentNotFoundError(exc.message) from exc
            except FeasibilityValidationError as exc:
                raise CompareValidationError(exc.message) from exc
            if not verdict.get("feasible"):
                reason = str(
                    verdict.get("reason") or "所选文档不具备可比性，请更换对比组合"
                )
                raise InfeasibleComparisonError(reason)

    return _checker


@lru_cache(maxsize=1)
def get_compare_service() -> CompareService:
    """全局唯一对比服务实例（FastAPI 依赖注入用）"""
    return CompareService(feasibility_checker=build_default_feasibility_checker())
