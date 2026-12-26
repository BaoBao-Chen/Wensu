"""文档可比性判断服务（三层信号合成打分）

在用户进入跨文档对比详情之前，先判断两篇文档是否「具备可比性」：
不可比时前端直接展示拒绝态，不再发起 ``/api/compare/detail``。

三层信号（分量均须给出，不许只给合成分）：

1. ``topic_cosine`` 主题质心余弦：每篇取最多 40 条 chunk（均匀采样）→
   嵌入 → 逐维求均值 → L2 归一化 → 两向量点积；负余弦记 0，钳到 [0,1]。
2. ``discipline_match`` 学科匹配：LLM 从「标题 + 中文摘要」打学科标签，
   输出结构化 JSON ``{"l1", "l2", "keywords"}``；l1 取自固定枚举。
   匹配分：l2 相同 1.0；l1 相同 0.7；相近大类 0.35；其余 0.0。
3. ``term_overlap`` 术语重合度：章节标题 + LLM 关键词的字符 2-gram Jaccard。

合成分：``score = 0.5*cos + 0.3*discipline + 0.2*overlap``；某信号不可用
（学科打标失败）时按剩余信号**重归一化权重**继续给结论，不直接 500。

质心与学科标签带磁盘缓存（``eval/results/feasibility/cache/``），按
``doc_id + 文件 mtime + 大小`` 失效，避免每次请求重算嵌入与 LLM 打标。
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from app.config import get_settings
from app.utils.logger import logger

# ============================================================
# 常量（权重 / 阈值 / 枚举，便于后续标定调整）
# ============================================================

SIGNALS_VERSION = "v1"

# 三信号默认权重；标定后若某信号无收益，在标定报告里说明并保留可配置
DEFAULT_WEIGHTS: Dict[str, float] = {
    "topic_cosine": 0.5,
    "discipline_match": 0.3,
    "term_overlap": 0.2,
}

# 兜底阈值；正式阈值以标定产物 sweep.json 的最优点为准（见 _load_threshold）
DEFAULT_THRESHOLD = 0.55

# 学科一级分类固定枚举（LLM 输出必须落到其中，越界记为「其他」）
DISCIPLINE_L1_ENUM: Tuple[str, ...] = (
    "心理学",
    "教育学",
    "机械工程",
    "材料科学",
    "控制与电气",
    "计算机",
    "经济管理",
    "医学",
    "其他",
)

# 相近大类（无序对）：命中给 0.35
_CLOSE_L1_PAIRS: Tuple[Tuple[str, str], ...] = (
    ("教育学", "心理学"),
    ("机械工程", "材料科学"),
    ("控制与电气", "计算机"),
)

# 参与质心计算的 chunk 上限（均匀采样）
MAX_CENTROID_CHUNKS = 40

# 哨兵：区分「未注入」与「显式 None」
class _Unset:
    pass


_UNSET = _Unset()

_BACKEND_ROOT = Path(__file__).resolve().parent.parent.parent
DEFAULT_CACHE_DIR = _BACKEND_ROOT / "eval" / "results" / "feasibility" / "cache"
DEFAULT_SWEEP_FILE = _BACKEND_ROOT / "eval" / "results" / "feasibility" / "sweep.json"

# 打标签允许的重试次数（解析失败再试一轮）
TAG_MAX_RETRIES = 1

# 2-gram 中剔除的字符：标点 / 空白 / 纯数字；保留中文与拉丁字母
_NGRAM_DROP_RE = re.compile(r"[\s\W_0-9]+", re.UNICODE)
_FENCE_RE = re.compile(r"^```(?:json)?\s*(.*?)\s*```$", re.DOTALL)


# ============================================================
# 异常
# ============================================================


class FeasibilityError(Exception):
    """可比性判断服务基础异常；status_code 由路由映射为 HTTP 状态码"""

    status_code = 500

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


class FeasibilityValidationError(FeasibilityError):
    """入参不合法（400）"""

    status_code = 400


class FeasibilityNotFoundError(FeasibilityError):
    """文档不存在（404）"""

    status_code = 404


# ============================================================
# 纯函数（单测直接打桩锁定）
# ============================================================


def _l2_normalize(vec: Sequence[float]) -> List[float]:
    """向量 L2 归一化；零向量原样返回。"""
    norm = math.sqrt(sum(v * v for v in vec))
    if norm <= 0:
        return list(vec)
    return [v / norm for v in vec]


def topic_cosine_score(left: Optional[Sequence[float]], right: Optional[Sequence[float]]) -> float:
    """主题质心余弦：点积，负值记 0，钳到 [0,1]。任一质心缺失记 0。"""
    if not left or not right or len(left) != len(right):
        return 0.0
    dot = sum(a * b for a, b in zip(left, right))
    if dot < 0:
        dot = 0.0
    return min(1.0, max(0.0, dot))


def discipline_score(tag_a: Optional[Dict[str, Any]], tag_b: Optional[Dict[str, Any]]) -> Optional[float]:
    """学科匹配分；任一标签缺失返回 None（信号不可用，参与权重重归一化）。

    口径：l2 相同 1.0；l1 相同 0.7；相近大类 0.35；其余 0.0。
    """
    if not tag_a or not tag_b:
        return None
    l1_a, l1_b = str(tag_a.get("l1") or "").strip(), str(tag_b.get("l1") or "").strip()
    l2_a, l2_b = str(tag_a.get("l2") or "").strip(), str(tag_b.get("l2") or "").strip()
    if l2_a and l2_a == l2_b:
        return 1.0
    if l1_a and l1_a == l1_b:
        return 0.7
    if {l1_a, l1_b} in (set(pair) for pair in _CLOSE_L1_PAIRS):
        return 0.35
    return 0.0


def _extract_ngrams(texts: Sequence[str]) -> set[str]:
    """从文本集合抽取字符 2-gram；去标点 / 空白 / 纯数字。"""
    grams: set[str] = set()
    for text in texts:
        cleaned = _NGRAM_DROP_RE.sub("", str(text or ""))
        if len(cleaned) < 2:
            continue
        for i in range(len(cleaned) - 1):
            grams.add(cleaned[i : i + 2])
    return grams


def term_overlap_score(texts_a: Sequence[str], texts_b: Sequence[str]) -> float:
    """字符 2-gram Jaccard 重合度，范围 [0,1]；任一集合为空记 0。"""
    grams_a, grams_b = _extract_ngrams(texts_a), _extract_ngrams(texts_b)
    if not grams_a or not grams_b:
        return 0.0
    inter = len(grams_a & grams_b)
    union = len(grams_a | grams_b)
    return round(inter / union, 4) if union else 0.0


def compose_score(
    signals: Dict[str, Optional[float]],
    weights: Optional[Dict[str, float]] = None,
) -> Tuple[float, Dict[str, float], List[str]]:
    """按可用信号重归一化权重合成合成分。

    Args:
        signals: 信号名 → 分值（[0,1]）；``None`` 表示该信号不可用。
        weights: 原始权重；缺省用 :data:`DEFAULT_WEIGHTS`。

    Returns:
        (合成得分 [0,1], 实际生效权重 {信号名: 归一化权重}, 不可用信号名列表)
    """
    base = dict(weights or DEFAULT_WEIGHTS)
    available: Dict[str, float] = {}
    missing: List[str] = []
    for name, value in signals.items():
        if value is None:
            missing.append(name)
            continue
        available[name] = float(value)
    if not available:
        return 0.0, {}, list(signals.keys())

    weight_sum = sum(base.get(name, 0.0) for name in available)
    if weight_sum <= 0:
        weight_sum = float(len(available))
    normalized = {name: base.get(name, 0.0) / weight_sum for name in available}
    score = sum(normalized[name] * available[name] for name in available)
    score = min(1.0, max(0.0, score))
    return round(score, 4), normalized, missing


def build_reason(
    feasible: bool,
    cos: float,
    disc_score: Optional[float],
    overlap: float,
    tag_a: Optional[Dict[str, Any]],
    tag_b: Optional[Dict[str, Any]],
    degraded: bool,
) -> str:
    """生成中文人话结论。

    学科头按 ``disc_score`` 四档：1.0 全同 / 0.7 同 l1 不同 l2 / 0.35 跨 l1 同 l2 / 0.0 跨 l1。
    不可比时主因据实：同学科簇归给主题 / 术语重合不足，跨学科才归给学科方向不同。
    """
    cos_s = f"主题重合度 {cos:.2f}"
    over_s = f"术语重合 {overlap:.2f}"

    if tag_a and tag_b and disc_score is not None:
        l1_a = str(tag_a.get("l1") or "未识别学科").strip() or "未识别学科"
        l1_b = str(tag_b.get("l1") or "未识别学科").strip() or "未识别学科"
        l2_a = str(tag_a.get("l2") or "").strip()
        l2_b = str(tag_b.get("l2") or "").strip()

        if disc_score == 1.0:
            head = f"两篇同属{l1_a}（{l2_a or l1_a}）"
        elif disc_score == 0.7:
            head = (
                f"两篇同属{l1_a}，但分属不同方向"
                f"（{l2_a or '未细分方向'} / {l2_b or '未细分方向'}）"
            )
        elif disc_score == 0.35:
            head = f"两篇分属{l1_a}与{l1_b}，方向相近（{l2_a or l1_a}）"
        else:
            head = f"两篇分别属于{l1_a}与{l1_b}"

        if feasible:
            body = f"{cos_s}、{over_s}"
            tail = "可以对比"
            reason = f"{head}，{body}，{tail}。"
        else:
            same_l1 = disc_score in (1.0, 0.7)
            if same_l1:
                tail = f"{cos_s}、{over_s}不足，不具备可比性"
            else:
                tail = f"学科方向不同，{cos_s}、{over_s}，不具备可比性"
            reason = f"{head}，{tail}。"
    else:
        body = f"{cos_s}、{over_s}"
        head = "两篇文档"
        tail = "可以对比" if feasible else "不具备可比性"
        reason = f"{head}，{body}，{tail}。"

    if degraded:
        reason += "（学科标签暂不可用，按主题与术语信号判断）"
    return reason


# ============================================================
# 服务
# ============================================================


class FeasibilityService:
    """可比性判断编排：文档解析 → 三信号 → 合成打分 → 阈值判定。"""

    def __init__(
        self,
        embedder: Any = _UNSET,
        llm: Any = None,
        cache_dir: Optional[Path] = None,
        threshold: Optional[float] = None,
        sweep_file: Optional[Path] = None,
    ):
        self._embedder = embedder
        self._llm = llm
        self._cache_dir = Path(cache_dir) if cache_dir else DEFAULT_CACHE_DIR
        self._threshold = threshold
        self._sweep_file = Path(sweep_file) if sweep_file else DEFAULT_SWEEP_FILE
        self._path_index: Optional[Dict[str, Path]] = None
        self._resolved_threshold: Optional[float] = None

    # ---- 延迟构建依赖（测试可注入替身；默认链路不在构造期触网）----

    def _get_embedder(self):
        if self._embedder is _UNSET:
            from app.core.embedder import build_embedder

            self._embedder = build_embedder()
        return self._embedder

    def _get_llm(self):
        if self._llm is None:
            from app.core.langchain_chain import RagChain

            self._llm = RagChain().llm
        return self._llm

    # ---- 文档定位 ----

    def _index_paths(self) -> Dict[str, Path]:
        """扫描语料目录 + 上传目录，建立 doc_id → 文件路径索引（内存缓存）。"""
        if self._path_index is not None:
            return self._path_index
        settings = get_settings()
        roots = [Path(settings.corpus_path).resolve(), Path(settings.upload_path).resolve()]
        index: Dict[str, Path] = {}
        exts = {".pdf", ".docx", ".md", ".markdown", ".txt", ".html", ".htm"}
        for root in roots:
            if not root.exists():
                continue
            for path in root.rglob("*"):
                if path.is_file() and path.suffix.lower() in exts:
                    doc_id = hashlib.md5(str(path.absolute()).encode("utf-8")).hexdigest()[:12]
                    index.setdefault(doc_id, path)
        self._path_index = index
        return index

    def _resolve_path(self, doc_id: str) -> Path:
        path = self._index_paths().get(doc_id)
        if path is None or not path.exists():
            raise FeasibilityNotFoundError(f"文档不存在: {doc_id}")
        return path

    # ---- 磁盘缓存 ----

    def _cache_file(self, doc_id: str) -> Path:
        return self._cache_dir / f"{doc_id}.json"

    def _load_cached(self, doc_id: str, path: Path) -> Optional[Dict[str, Any]]:
        cache_file = self._cache_file(doc_id)
        if not cache_file.exists():
            return None
        try:
            entry = json.loads(cache_file.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as exc:
            logger.warning(f"可比性缓存读取失败 {doc_id}: {exc}")
            return None
        try:
            stat = path.stat()
        except OSError:
            return None
        # 按 doc_id + mtime + 大小失效；任一变化即重算
        if (
            entry.get("mtime") != stat.st_mtime
            or entry.get("size") != stat.st_size
            or entry.get("doc_id") != doc_id
        ):
            return None
        return entry.get("artifact")

    def _save_cached(self, doc_id: str, path: Path, artifact: Dict[str, Any]) -> None:
        self._cache_dir.mkdir(parents=True, exist_ok=True)
        try:
            stat = path.stat()
            entry = {
                "doc_id": doc_id,
                "mtime": stat.st_mtime,
                "size": stat.st_size,
                "artifact": artifact,
            }
            self._cache_file(doc_id).write_text(
                json.dumps(entry, ensure_ascii=False), encoding="utf-8"
            )
        except OSError as exc:
            logger.warning(f"可比性缓存写入失败 {doc_id}: {exc}")

    # ---- 文档产物构建 ----

    def _prepare_artifact(self, doc_id: str, path: Path) -> Dict[str, Any]:
        """取文档产物（命中缓存直接返回；否则解析 → 质心 → 打标签）。

        缓存里学科标签为 ``None``（上次打标失败）时，复用已缓存的质心 / 章节，
        仅重试 LLM 打标；成功后回写缓存。
        """
        cached = self._load_cached(doc_id, path)
        if cached is not None:
            if cached.get("tags") is None:
                cached["tags"] = self._tag_document(cached.get("title", ""), cached.get("abstract", ""))
                if cached.get("tags") is not None:
                    self._save_cached(doc_id, path, cached)
            return cached

        artifact: Dict[str, Any] = {
            "doc_id": doc_id,
            "path": str(path),
            "title": "",
            "abstract": "",
            "centroid": None,
            "section_titles": [],
            "tags": None,
        }
        doc = None
        try:
            from app.core.document_loader import DocumentLoader

            doc = DocumentLoader().load(path)
        except Exception as exc:  # 解析失败降级为空产物，不阻断请求
            logger.warning(f"可比性判断：文档解析失败 {doc_id}: {exc}")

        title = path.stem
        if "_" in title:
            title = title.split("_")[0]
        artifact["title"] = title
        artifact["abstract"] = ""

        section_titles: List[str] = []
        if doc is not None:
            artifact["abstract"] = str(doc.metadata.get("summary_one_line") or "").strip()
            seen = set()
            for blk in doc.blocks:
                if blk.is_heading:
                    t = blk.title.strip()
                    if t and t not in seen:
                        seen.add(t)
                        section_titles.append(t)
            artifact["section_titles"] = section_titles

            artifact["centroid"] = self._build_centroid(doc, doc_id)
            artifact["tags"] = self._tag_document(title, artifact["abstract"])

        # 质心 / 章节落缓存；标签为 None 时下轮复用缓存并重试打标（见 _prepare_artifact）
        self._save_cached(doc_id, path, artifact)
        return artifact

    def _build_centroid(self, doc: Any, doc_id: str) -> Optional[List[float]]:
        """chunk 均匀采样 → 嵌入 → 均值质心 → L2 归一化。"""
        from app.core.sectionizer import chunk_document

        settings = get_settings()
        try:
            chunks = chunk_document(
                doc,
                doc_id=doc_id,
                window=settings.chunk_size,
                overlap=settings.chunk_overlap,
            )
        except Exception as exc:  # 切块失败降级为无质心
            logger.warning(f"可比性判断：切块失败 {doc_id}: {exc}")
            return None

        texts = [c.text for c in chunks if c.text and c.text.strip()]
        if not texts:
            return None

        if len(texts) > MAX_CENTROID_CHUNKS:
            n = len(texts)
            idxs = sorted({round(i * (n - 1) / (MAX_CENTROID_CHUNKS - 1)) for i in range(MAX_CENTROID_CHUNKS)})
            texts = [texts[i] for i in idxs]

        try:
            vectors = self._get_embedder().embed(texts)
        except Exception as exc:  # 嵌入失败降级为无质心
            logger.warning(f"可比性判断：嵌入失败 {doc_id}: {exc}")
            return None
        if not vectors:
            return None

        dim = len(vectors[0])
        centroid = [0.0] * dim
        for vec in vectors:
            for i in range(dim):
                centroid[i] += vec[i]
        centroid = [v / len(vectors) for v in centroid]
        return _l2_normalize(centroid)

    def _tag_document(self, title: str, abstract: str) -> Optional[Dict[str, Any]]:
        """LLM 打学科标签；失败返回 None（触发 degraded 与权重重归一化）。"""
        if not title and not abstract:
            return None

        system = "你是严谨的学科分类助手，只输出符合要求的 JSON 对象，不要输出任何解释文字。"
        human = (
            "请根据下面论文的标题与中文摘要，判定其所属学科。\n"
            f"一级学科必须取自以下枚举：{' / '.join(DISCIPLINE_L1_ENUM)}。\n"
            "二级学科填更具体的研究方向（短词，如“教育心理学”“认知心理学”“材料加工工程”）。\n"
            "keywords 填 3~5 个核心术语。\n\n"
            f"标题：{title}\n"
            f"中文摘要：{abstract or '（摘要缺失）'}\n\n"
            "严格只输出 JSON 对象：\n"
            '{"l1": "枚举内的一级学科", "l2": "二级学科", "keywords": ["术语1", "术语2"]}'
        )

        parsed: Optional[Dict[str, Any]] = None
        for attempt in range(TAG_MAX_RETRIES + 1):
            try:
                from langchain_core.messages import HumanMessage, SystemMessage

                raw = self._get_llm().invoke([SystemMessage(system), HumanMessage(human)])
                raw_text = str(getattr(raw, "content", raw) or "")
                parsed = _parse_json_object(raw_text)
                break
            except Exception as exc:  # LLM 调用 / 解析失败，记录后重试
                logger.warning(f"学科打标失败（第 {attempt + 1} 次）: {exc}")
                parsed = None

        if parsed is None:
            return None

        l1 = str(parsed.get("l1") or "").strip()
        if l1 not in DISCIPLINE_L1_ENUM:
            l1 = "其他"
        l2 = str(parsed.get("l2") or "").strip()
        raw_keywords = parsed.get("keywords") or []
        if isinstance(raw_keywords, str):
            raw_keywords = [raw_keywords]
        keywords = [str(k).strip() for k in raw_keywords if str(k).strip()]
        keywords = keywords[:8]
        return {"l1": l1, "l2": l2, "keywords": keywords}

    # ---- 阈值 ----

    def _load_threshold(self) -> float:
        """优先取标定产物 sweep.json 的 F1 最优点；文件缺失/损坏回退常量。"""
        if self._threshold is not None:
            return float(self._threshold)
        if self._resolved_threshold is not None:
            return self._resolved_threshold
        threshold = DEFAULT_THRESHOLD
        try:
            if self._sweep_file.exists():
                data = json.loads(self._sweep_file.read_text(encoding="utf-8"))
                best = data.get("best") or {}
                value = best.get("threshold")
                if value is not None:
                    threshold = float(value)
        except (json.JSONDecodeError, OSError, ValueError, TypeError) as exc:
            logger.warning(f"标定阈值读取失败，回退默认 {DEFAULT_THRESHOLD}: {exc}")
        self._resolved_threshold = threshold
        return threshold

    # ---- 主入口 ----

    def judge(self, left_doc_id: str, right_doc_id: str) -> Dict[str, Any]:
        """判断两篇文档是否可比，返回结论 dict。"""
        left = str(left_doc_id or "").strip()
        right = str(right_doc_id or "").strip()
        if not left or not right:
            raise FeasibilityValidationError("left_doc_id 与 right_doc_id 不能为空")
        if left == right:
            raise FeasibilityValidationError("两篇文档 id 相同，无需比较")

        left_path = self._resolve_path(left)
        right_path = self._resolve_path(right)

        left_art = self._prepare_artifact(left, left_path)
        right_art = self._prepare_artifact(right, right_path)

        cos = topic_cosine_score(left_art.get("centroid"), right_art.get("centroid"))
        disc = discipline_score(left_art.get("tags"), right_art.get("tags"))
        overlap = term_overlap_score(
            [*left_art.get("section_titles", []), *(left_art.get("tags") or {}).get("keywords", [])]
            or [left_art.get("title", ""), left_art.get("abstract", "")],
            [*right_art.get("section_titles", []), *(right_art.get("tags") or {}).get("keywords", [])]
            or [right_art.get("title", ""), right_art.get("abstract", "")],
        )

        signals = {"topic_cosine": cos, "discipline_match": disc, "term_overlap": overlap}
        score, effective_weights, missing = compose_score(signals)
        degraded = "discipline_match" in missing

        threshold = self._load_threshold()
        feasible = score >= threshold

        reason = build_reason(
            feasible=feasible,
            cos=cos,
            disc_score=disc,
            overlap=overlap,
            tag_a=left_art.get("tags"),
            tag_b=right_art.get("tags"),
            degraded=degraded,
        )

        return {
            "feasible": feasible,
            "score": score,
            "threshold": threshold,
            "reason": reason,
            "components": {
                "topic_cosine": round(cos, 4),
                "discipline_match": None if disc is None else round(disc, 4),
                "term_overlap": round(overlap, 4),
                "discipline": {
                    "left": left_art.get("tags"),
                    "right": right_art.get("tags"),
                },
                "effective_weights": {k: round(v, 4) for k, v in effective_weights.items()},
            },
            "signals_version": SIGNALS_VERSION,
            "degraded": degraded,
        }


@lru_cache(maxsize=1)
def get_feasibility_service() -> FeasibilityService:
    """全局唯一可比性判断服务实例（FastAPI 依赖注入用）"""
    return FeasibilityService()


# ============================================================
# JSON 提取（与对比模块同一套容错口径：去代码块 / 找首尾花括号）
# ============================================================


def _parse_json_object(raw: str) -> Dict[str, Any]:
    """从模型返回文本中提取并校验 JSON 对象；失败抛 ValueError。"""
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
    data = json.loads(text[start : end + 1])
    if not isinstance(data, dict):
        raise ValueError("顶层 JSON 不是对象")
    return data
