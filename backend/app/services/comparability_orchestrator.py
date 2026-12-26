"""可比性缓存编排：把 :class:`ComparabilityCache` 接到既有可比性判断链路。

- **读路径**：只取 pair 行缓存的三个分量，用当前阈值/权重重算派生值，不调 judge / LLM / embedding；
- **预热 / 未命中**：每篇文档的标签、术语集、质心只构造一次，对级别只做点积与 Jaccard，
  不调用 judge 的 LLM 打标路径；
- 学科标签只来自现成 artifact 缓存与离线种子 ``pairs.jsonl``，**不调 LLM**；缺失记
  ``discipline=null``，走既有降级权重逻辑，不编造标签。
"""
from __future__ import annotations

import hashlib
import itertools
import json
import math
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from app.services.comparability_cache import (
    ALGO_VERSION,
    ComparabilityCache,
    PROMPT_VERSION,
    TERM_TOP_N,
    get_cache,
    read_centroid_f32,
)
from app.services.feasibility_service import (
    DEFAULT_CACHE_DIR,
    DEFAULT_WEIGHTS,
    FeasibilityService,
    build_reason,
    compose_score,
    discipline_score,
    term_overlap_score,
    topic_cosine_score,
)
from app.utils.logger import logger

_WEIGHT_VERSION = "w" + "_".join(f"{k}{v}" for k, v in sorted(DEFAULT_WEIGHTS.items()))
_SEED_LOCK = threading.Lock()
_SEED_TAGS: Optional[Dict[str, Dict[str, Any]]] = None
_CHROMA_LOCK = threading.Lock()
_CHROMA_GROUPS: Optional[Dict[str, List[List[float]]]] = None
# 后台预热 / 补算进行中标记；/matrix 据此返回 refreshing=true，前端不把半成品当最终矩阵
_WARM_LOCK = threading.Lock()
_WARM_ACTIVE = False


def is_warming() -> bool:
    with _WARM_LOCK:
        return _WARM_ACTIVE


def _seed_path() -> Path:
    return DEFAULT_CACHE_DIR.parent / "pairs.jsonl"


def load_seed_tags() -> Dict[str, Dict[str, Any]]:
    """离线种子标签：doc_id → {l1, l2, keywords}。402 下作为唯一标签来源。"""
    global _SEED_TAGS
    if _SEED_TAGS is not None:
        return _SEED_TAGS
    with _SEED_LOCK:
        tags: Dict[str, Dict[str, Any]] = {}
        p = _seed_path()
        if p.exists():
            for line in p.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue
                for side in ("left", "right"):
                    doc_id = obj.get(f"{side}_doc_id")
                    t = (obj.get("tags") or {}).get(side)
                    if doc_id and t:
                        tags[doc_id] = t
        _SEED_TAGS = tags
        return tags


# ---- 规则打标（LLM 402 兜底）：学科词表 + 标题/摘要/关键词命中；不默认"其它" ----
# 结构: l1 → [(命中关键词, l2|None)]；命中数最多的大类胜出，basis 记录实际命中词。
_RULE_LEXICON: Dict[str, List[Tuple[str, Optional[str]]]] = {
    "教育学": [
        ("思想政治教育", "思想政治教育"), ("思想教育", "思想政治教育"), ("思政", "思想政治教育"),
        ("排球", "学校体育学"), ("足球", "学校体育学"), ("篮球", "学校体育学"),
        ("体育", "学校体育学"), ("课程", None), ("教学", None), ("高校", None),
        ("大学生", None), ("择业", None), ("就业", None), ("外语", "外语教学"),
        ("教育", None),
    ],
    "心理学": [
        ("心理学", None), ("规范焦点", "社会心理学"), ("社会规范", "社会心理学"),
        ("行为", "社会心理学"), ("认知", "认知心理学"), ("情绪", "应用心理学"),
        ("心理", None),
    ],
    "机械工程": [
        ("塑性", "塑性成形工艺与仿真"), ("成形", "塑性成形工艺与仿真"), ("机械", None),
    ],
    "计算机": [
        ("计算机", None), ("算法", None), ("软件", None), ("仿真", "计算机仿真"),
    ],
    "材料科学": [
        ("纳米", "纳米材料"), ("膜", "厚膜混合集成电路"), ("材料", None),
    ],
    "控制与电气": [
        ("电机", None), ("电气", None), ("电路", None), ("嵌入式", "嵌入式系统与信号处理"),
        ("信号", "嵌入式系统与信号处理"), ("LabVIEW", None), ("控制", None),
    ],
    "经济管理": [
        ("金融", "行为金融学"), ("投资", "行为金融学"), ("经济", None), ("管理", None),
    ],
    "数学": [
        ("稳定性分析", None), ("微分方程", None), ("动力学", None), ("方程", None),
    ],
}


def _rule_discipline(*texts: str) -> Tuple[Optional[Dict[str, Any]], str, List[str]]:
    """按词表规则匹配学科；无命中返回 ``(None, 'null', [])``，绝不兜底"其它"。"""
    blob = " ".join(str(t) for t in texts if t)
    if not blob.strip():
        return None, "null", []
    best_l1: Optional[str] = None
    best_hits = 0
    best_l2: Optional[str] = None
    best_basis: List[str] = []
    for l1, entries in _RULE_LEXICON.items():
        hits, basis, l2 = 0, [], None
        for kw, l2c in entries:
            if kw and kw in blob:
                hits += blob.count(kw)
                basis.append(kw)
                if l2c:
                    l2 = l2c
        if hits > best_hits:
            best_l1, best_hits, best_l2, best_basis = l1, hits, l2, basis
    if best_l1 is None:
        return None, "null", []
    return {"l1": best_l1, "l2": best_l2}, "rule", best_basis


def _chroma_groups() -> Dict[str, List[List[float]]]:
    """从向量库读取**已存** chunk 向量，按 doc_id 分组（不调嵌入 API）。"""
    global _CHROMA_GROUPS
    if _CHROMA_GROUPS is not None:
        return _CHROMA_GROUPS
    with _CHROMA_LOCK:
        if _CHROMA_GROUPS is not None:
            return _CHROMA_GROUPS
        groups: Dict[str, List[List[float]]] = {}
        try:
            from app.config import get_settings
            from app.core.vector_store import ChromaVectorStore

            settings = get_settings()
            vs = ChromaVectorStore()
            col = vs.get_or_create_collection(settings.default_collection)
            got = col.get(include=["embeddings", "metadatas"])
            embeddings = got.get("embeddings") or []
            metadatas = got.get("metadatas") or []
            for meta, vec in zip(metadatas, embeddings):
                if not meta or vec is None:
                    continue
                doc_id = str(meta.get("doc_id") or "").strip()
                if not doc_id:
                    continue
                groups.setdefault(doc_id, []).append([float(x) for x in vec])
        except Exception as exc:  # 向量库不可用 → 退回 artifact 质心
            logger.warning(f"读取 Chroma 已存向量失败，退回 artifact 质心: {exc}")
            groups = {}
        _CHROMA_GROUPS = groups
        return groups


def _mean_centroid(vecs: List[List[float]]) -> Optional[List[float]]:
    """全量 chunk 向量逐维均值，再 L2 归一化（与既有质心口径一致）。"""
    if not vecs:
        return None
    dim = len(vecs[0])
    mean = [sum(v[i] for v in vecs) / len(vecs) for i in range(dim)]
    norm = math.sqrt(sum(x * x for x in mean))
    if norm <= 0:
        return mean
    return [x / norm for x in mean]


def chroma_centroid(doc_id: str) -> Optional[List[float]]:
    """该文档在向量库中**全部 chunk** 向量的均值质心；缺失返回 None。"""
    return _mean_centroid(_chroma_groups().get(doc_id, []))


def _profile_centroid(cache: ComparabilityCache, doc_id: str) -> Optional[List[float]]:
    prof = cache.get_profile(doc_id)
    if not prof or not prof.get("centroid_path"):
        return None
    return read_centroid_f32(prof["centroid_path"])


def rebuild_centroids(cache: Optional[ComparabilityCache] = None) -> Dict[str, Any]:
    """自检全部质心 f32：缺失 / 维度 / 字节数不符 → 用 Chroma 全量均值重建；
    返回重建数、仍缺失清单，以及重建前后余弦漂移（库存 cos_theme vs 重算）。"""
    cache = cache or get_cache()
    rebuilt, missing, kept = 0, [], 0
    for p in cache.list_profiles():
        if read_centroid_f32(p["centroid_path"]) is not None:
            kept += 1
            continue
        try:
            vec = chroma_centroid(p["doc_id"])
        except Exception as exc:  # 向量库抖动：该篇记缺失，不中断自检
            logger.warning(f"质心重建失败 {p['doc_id']}，跳过: {exc}")
            missing.append(p["doc_id"])
            continue
        if vec is None:
            missing.append(p["doc_id"])
            continue
        cache.set_centroid(p["doc_id"], p["source_hash"], vec)
        rebuilt += 1

    centroids = {p["doc_id"]: _profile_centroid(cache, p["doc_id"]) for p in cache.list_profiles()}
    drift_max = 0.0
    drift_pairs = 0
    for pair in cache.list_pairs():
        ca, cb = centroids.get(pair["doc_a"]), centroids.get(pair["doc_b"])
        if not ca or not cb:
            continue
        recomputed = topic_cosine_score(ca, cb)
        drift = abs(recomputed - pair["cos_theme"])
        drift_max = max(drift_max, drift)
        drift_pairs += 1
    return {
        "kept": kept,
        "rebuilt": rebuilt,
        "missing": missing,
        "drift_pairs": drift_pairs,
        "drift_max_abs": round(drift_max, 5),
    }


def _registry_meta(doc_id: str) -> Dict[str, Any]:
    try:
        from app.services.registry_service import get_document

        doc = get_document(doc_id)
        if doc:
            return {
                "source_hash": doc.get("source_hash"),
                "words": doc.get("words"),
                "chapters": doc.get("chapters"),
                "abstract_first": doc.get("summary_one_line"),
                "filename": doc.get("filename"),
            }
    except Exception as exc:  # 注册表缺行不阻断
        logger.warning(f"注册表读取失败 {doc_id}: {exc}")
    return {}


def _artifact_from_disk(service: FeasibilityService, doc_id: str) -> Optional[Dict[str, Any]]:
    """只读既有 artifact 磁盘缓存（不触发解析 / 嵌入 / LLM）。"""
    f = service._cache_file(doc_id)  # noqa: SLF001 - 复用既有磁盘缓存
    if not f.exists():
        return None
    try:
        entry = json.loads(f.read_text(encoding="utf-8"))
        return entry.get("artifact")
    except (json.JSONDecodeError, OSError):
        return None


def _terms_from_artifact(art: Dict[str, Any]) -> List[str]:
    keywords = list((art.get("tags") or {}).get("keywords") or [])
    sections = list(art.get("section_titles") or [])
    merged = sorted({t.strip() for t in keywords + sections if str(t).strip()})
    return merged[:TERM_TOP_N]


def _doc_texts(service: FeasibilityService, doc_id: str) -> List[str]:
    """术语重合的文本来源：章节标题 + 关键词；缺失退回标题 / 摘要。"""
    art = _artifact_from_disk(service, doc_id)
    if art:
        return [*art.get("section_titles", []), *(art.get("tags") or {}).get("keywords", [])] or [
            art.get("title", ""),
            art.get("abstract", ""),
        ]
    seed = load_seed_tags().get(doc_id)
    return list((seed or {}).get("keywords", []))


def ensure_profile(cache: ComparabilityCache, service: FeasibilityService, doc_id: str) -> Dict[str, Any]:
    """幂等构建/取回 profile。不调 LLM，不触发嵌入。

    标签来源优先级：既有 artifact / 离线种子（``llm``）→ 词表规则（``rule``）→
    缺失（``null``，走降级权重，不编造）。已有 ``llm/rule`` 标签的 profile 不重算；
    仅 ``null`` 的会在此重跑规则匹配后覆盖。
    """
    existing = cache.get_profile(doc_id)
    # llm / rule 标签都视为已固化直接取回；仅 null 每次按最新文本重算（rule 刷新走 --refresh-matrix）
    if existing is not None and existing.get("discipline_source") in ("llm", "rule"):
        return existing

    try:
        return _build_profile(cache, service, doc_id)
    except Exception as exc:  # 402 / 解析 / 向量库异常：落 null 占位，留 pending 下轮重试，不向上抛
        logger.warning(f"profile 构建失败 {doc_id}，落 null 占位待重试: {exc}")
        meta = _registry_meta(doc_id)
        cache.upsert_profile(
            doc_id=doc_id,
            source_hash=meta.get("source_hash") or str(doc_id),
            discipline=None,
            discipline_conf=None,
            centroid=None,
            terms=[],
            abstract_first=meta.get("abstract_first"),
            words=meta.get("words"),
            chapters=meta.get("chapters"),
            discipline_source=None,
            rule_basis=None,
        )
        return cache.get_profile(doc_id)  # type: ignore[return-value]


def _build_profile(cache: ComparabilityCache, service: FeasibilityService, doc_id: str) -> Dict[str, Any]:
    """实际构建 profile（ensure_profile 的可抛主体，异常由外层兜住）。"""
    meta = _registry_meta(doc_id)
    art = _artifact_from_disk(service, doc_id)
    seed = load_seed_tags().get(doc_id)

    tags: Optional[Dict[str, Any]] = None
    source: Optional[str] = None
    rule_basis: Optional[List[str]] = None
    if art and art.get("tags"):
        tags, source = art["tags"], "llm"
    elif seed:
        tags, source = seed, "llm"
    else:
        # 规则只看文档级标题 / 摘要；章节标题与关键词已用于术语重合，不进学科匹配，避免噪声误判
        rule_texts = [
            meta.get("filename"), meta.get("abstract_first"),
            (art or {}).get("title"), (art or {}).get("abstract"),
        ]
        tags, source, rule_basis = _rule_discipline(*rule_texts)
    # 标签缺失 → discipline=null，走降级权重，不编造

    # 质心：优先 Chroma 全量 chunk 均值（库里已存向量，不调嵌入 API）；向量库缺失再退回 artifact
    centroid = chroma_centroid(doc_id)
    if centroid is None:
        centroid = art.get("centroid") if art else None
    terms = _terms_from_artifact(art) if art else []
    abstract_first = (art.get("abstract") if art else None) or meta.get("abstract_first")
    source_hash = meta.get("source_hash") or str(doc_id)

    cache.upsert_profile(
        doc_id=doc_id,
        source_hash=source_hash,
        discipline=tags,
        discipline_conf=None,
        centroid=centroid,
        terms=terms,
        abstract_first=abstract_first,
        words=meta.get("words"),
        chapters=meta.get("chapters"),
        prompt_version=PROMPT_VERSION,
        discipline_source=source,
        rule_basis=rule_basis,
    )
    return cache.get_profile(doc_id)  # type: ignore[return-value]


def _derive(
    cos: float,
    disc: Optional[float],
    overlap: float,
    threshold: float,
) -> Tuple[float, bool, bool]:
    signals = {"topic_cosine": cos, "discipline_match": disc, "term_overlap": overlap}
    score, _, missing = compose_score(signals)
    degraded = "discipline_match" in missing
    return score, score >= threshold, degraded


def _compute_pair_local(
    cache: ComparabilityCache,
    service: FeasibilityService,
    a: str,
    b: str,
    threshold: float,
) -> Dict[str, Any]:
    """本地算一对三分量并落库；不调 judge / LLM / embedding。"""
    pa = ensure_profile(cache, service, a)
    pb = ensure_profile(cache, service, b)
    ca = _profile_centroid(cache, a)
    cb = _profile_centroid(cache, b)
    cos = round(topic_cosine_score(ca, cb), 4)
    disc = discipline_score(pa.get("discipline"), pb.get("discipline"))
    overlap = round(term_overlap_score(_doc_texts(service, a), _doc_texts(service, b)), 4)
    score, feasible, degraded = _derive(cos, disc, overlap, threshold)
    reason = build_reason(
        feasible=feasible, cos=cos, disc_score=disc, overlap=overlap,
        tag_a=pa.get("discipline"), tag_b=pb.get("discipline"), degraded=degraded,
    )
    meta_a = _registry_meta(a)
    meta_b = _registry_meta(b)
    cache.upsert_pair(
        a, b,
        hash_left=meta_a.get("source_hash") or a,
        hash_right=meta_b.get("source_hash") or b,
        cos_theme=cos,
        discipline_agree=disc,
        term_jaccard=overlap,
        score=score,
        feasible=feasible,
        reason=reason,
        weight_version=_WEIGHT_VERSION,
        algo_version=ALGO_VERSION,
    )
    return {
        "cos_theme": cos, "discipline_agree": disc, "term_jaccard": overlap,
        "score": score, "feasible": feasible, "reason": reason, "degraded": degraded,
    }


def warm_up(service: Optional[FeasibilityService] = None, cache: Optional[ComparabilityCache] = None) -> Dict[str, Any]:
    """预热全矩阵：**只补缺口，不失效、不重算已完成的对**。

    - 现存对数 == n(n-1)/2 且分量版本（algo/weight）一致 → 不动任何行，``computed=0``；
    - 仅缺失的对 / 版本过期的对才补算，逐条 ``INSERT ... ON CONFLICT DO UPDATE``，不先删后插；
    - 规则标签刷新、全量重算由 ``--refresh-matrix`` 显式触发，启动路径不做级联失效。

    **402 韧性**：预热路径任何异常（LLM 402 / 网络 / 超时 / 向量库抖动）只记日志、
    跳过该文档或该对，绝不向上抛、绝不打死进程；失败的文档留在 ``pending_tag`` 队列，
    待外部依赖恢复后由下次预热 / ``--refresh-matrix`` 补齐。
    """
    global _WARM_ACTIVE
    with _WARM_LOCK:
        _WARM_ACTIVE = True
    try:
        service = service or FeasibilityService()
        cache = cache or get_cache()
        try:
            threshold = service._load_threshold()  # noqa: SLF001
            docs = sorted(service._index_paths().keys())
        except Exception as exc:  # 服务/索引不可用：留空矩阵，不阻断启动
            logger.exception(f"可比性预热：服务初始化失败，跳过本轮: {exc}")
            return {"profiles": 0, "pairs": 0, "computed": 0, "up_to_date": False,
                    "centroids": {"kept": 0, "rebuilt": 0, "missing": [], "drift_pairs": 0, "drift_max_abs": 0.0}}

        # 逐文档构建 profile；单篇失败不拖垮整轮，失败篇留待下轮
        for d in docs:
            try:
                ensure_profile(cache, service, d)
            except Exception as exc:  # 402 / 解析 / 向量库异常 → 降级跳过
                logger.warning(f"可比性预热：文档 profile 构建失败 {d}，跳过: {exc}")

        # 质心自检：只重建缺失 / 坏文件，不改动 pair 行
        try:
            centroid_report = rebuild_centroids(cache)
        except Exception as exc:
            logger.warning(f"可比性预热：质心自检失败: {exc}")
            centroid_report = {"kept": 0, "rebuilt": 0, "missing": [], "drift_pairs": 0, "drift_max_abs": 0.0}

        target = len(docs) * (len(docs) - 1) // 2
        existing = {(p["doc_a"], p["doc_b"]): p for p in cache.list_pairs()}
        current_ver = (ALGO_VERSION, _WEIGHT_VERSION)

        def _stale(p: Dict[str, Any]) -> bool:
            return (p["algo_version"], p["weight_version"]) != current_ver

        stale_keys = {k for k, p in existing.items() if _stale(p)}
        computed = 0
        for a, b in itertools.combinations(docs, 2):
            ka, kb = (a, b) if a < b else (b, a)
            if (ka, kb) in existing and (ka, kb) not in stale_keys:
                continue  # 已存在且版本一致 → 复用，不重算
            try:
                _compute_pair_local(cache, service, a, b, threshold)
                computed += 1
            except Exception as exc:  # 单对失败不阻断其余对
                logger.warning(f"可比性预热：配对计算失败 {a}-{b}，跳过: {exc}")

        up_to_date = len(existing) == target and not stale_keys

        # 规则打标清单（人工复核用）：doc_id → l1/l2/依据词
        for p in cache.list_profiles():
            if p.get("discipline_source") == "rule":
                disc = p.get("discipline") or {}
                logger.info(
                    f"规则打标 doc={p['doc_id']} l1={disc.get('l1')} "
                    f"l2={disc.get('l2')} basis={p.get('rule_basis')}"
                )

        try:
            cache.export_snapshot()
            cache.persist_stats()
        except Exception as exc:
            logger.warning(f"可比性预热：快照/统计落盘失败: {exc}")

        return {
            "profiles": len(docs),
            "pairs": len(cache.list_pairs()),
            "computed": computed,
            "up_to_date": up_to_date,
            "centroids": centroid_report,
        }
    except Exception as exc:  # 兜底：预热任何异常都不得打死进程
        logger.exception(f"可比性预热整体失败（已兜底，不影响服务启动）: {exc}")
        return {"profiles": 0, "pairs": 0, "computed": 0, "up_to_date": False,
                "centroids": {"kept": 0, "rebuilt": 0, "missing": [], "drift_pairs": 0, "drift_max_abs": 0.0}}
    finally:
        with _WARM_LOCK:
            _WARM_ACTIVE = False


def _matrix_version(threshold: float, profiles: List[Dict[str, Any]]) -> str:
    """矩阵版本指纹。

    哈希输入：``algo_version``、``prompt_version``、``weight_version``、阈值、
    文档 id 集合、各文档 ``source_hash``。**不含** pair 分量 / 质心数值——因此同一批
    数据重算后版本号不变属预期；前端比对该值判断文档集 / 口径是否变化从而重拉矩阵。
    """
    basis = "|".join([
        ALGO_VERSION, PROMPT_VERSION, _WEIGHT_VERSION, f"t{threshold}",
        ",".join(sorted(p["doc_id"] for p in profiles)),
        ",".join(sorted((p.get("source_hash") or "") for p in profiles)),
    ])
    return hashlib.sha1(basis.encode("utf-8")).hexdigest()[:12]


def matrix_payload(
    service: Optional[FeasibilityService] = None,
    cache: Optional[ComparabilityCache] = None,
) -> Dict[str, Any]:
    """整矩阵快照：全部无序对分量 + 派生值 + 覆盖统计 + 版本。"""
    service = service or FeasibilityService()
    cache = cache or get_cache()
    threshold = service._load_threshold()  # noqa: SLF001

    profiles = {p["doc_id"]: p for p in cache.list_profiles()}
    pairs = cache.list_pairs()
    items: List[Dict[str, Any]] = []
    complete = 0
    rule_pairs = 0
    for p in pairs:
        pa = profiles.get(p["doc_a"])
        pb = profiles.get(p["doc_b"])
        ta = (pa or {}).get("discipline")
        tb = (pb or {}).get("discipline")
        is_complete = bool(ta and tb)
        if is_complete:
            complete += 1
            if (pa or {}).get("discipline_source") == "rule" or (pb or {}).get("discipline_source") == "rule":
                rule_pairs += 1
        score, feasible, degraded = _derive(
            p["cos_theme"], p["discipline_agree"], p["term_jaccard"], threshold
        )
        reason = build_reason(
            feasible=feasible, cos=p["cos_theme"], disc_score=p["discipline_agree"],
            overlap=p["term_jaccard"], tag_a=ta, tag_b=tb, degraded=degraded,
        )
        items.append({
            "doc_a": p["doc_a"],
            "doc_b": p["doc_b"],
            "cos_theme": p["cos_theme"],
            "discipline_agree": p["discipline_agree"],
            "term_jaccard": p["term_jaccard"],
            "score": score,
            "feasible": feasible,
            "reason": reason,
            "degraded": degraded,
        })

    n = len(profiles)
    total = n * (n - 1) // 2
    pending_tag_ids = sorted(p["doc_id"] for p in profiles.values() if not p.get("discipline"))
    pending_tag = len(pending_tag_ids)
    source_counts: Dict[str, int] = {}
    for p in profiles.values():
        src = p.get("discipline_source") or "null"
        source_counts[src] = source_counts.get(src, 0) + 1
    degraded = len(pairs) - complete
    coverage = {
        "total": total,
        "computed": len(pairs),
        "complete": complete,
        "degraded": degraded,
        "rule_pairs": rule_pairs,
        "source_profiles": source_counts,
        "pending_tag": pending_tag,
        "pending_tag_ids": pending_tag_ids,
        "complete_ratio": round(complete / total, 4) if total else 1.0,
    }
    return {
        "matrix_version": _matrix_version(threshold, list(profiles.values())),
        "threshold": threshold,
        "refreshing": is_warming(),
        "coverage": coverage,
        "items": items,
    }


def compare_pair(
    left: str,
    right: str,
    service: Optional[FeasibilityService] = None,
    cache: Optional[ComparabilityCache] = None,
) -> Dict[str, Any]:
    """比较一对文档，返回带 ``cached`` / ``cache_age_s`` 的结论（读路径不触依赖）。"""
    service = service or FeasibilityService()
    cache = cache or get_cache()
    threshold = service._load_threshold()  # noqa: SLF001

    started = time.perf_counter()
    rec = cache.get_pair(left, right)

    if rec is not None:
        score, feasible, degraded = _derive(
            rec.cos_theme, rec.discipline_agree, rec.term_jaccard, threshold
        )
        prof_a = cache.get_profile(rec.doc_a)
        prof_b = cache.get_profile(rec.doc_b)
        reason = build_reason(
            feasible=feasible, cos=rec.cos_theme, disc_score=rec.discipline_agree,
            overlap=rec.term_jaccard,
            tag_a=(prof_a or {}).get("discipline"), tag_b=(prof_b or {}).get("discipline"),
            degraded=degraded,
        )
        cache.touch_hit(rec)
        age = (time.perf_counter() - started) * 1000.0
        cache.record_hit(age)
        return {
            "doc_id": right,
            "feasible": feasible,
            "score": score,
            "reason": reason,
            "threshold": threshold,
            "cached": True,
            "degraded": degraded,
            "cache_age_s": round(age / 1000.0, 6),
            "components": {
                "topic_cosine": rec.cos_theme,
                "discipline_match": rec.discipline_agree,
                "term_overlap": rec.term_jaccard,
            },
        }

    # 未命中：本地算分量落库（不调 judge / LLM / embedding）
    local = _compute_pair_local(cache, service, left, right, threshold)
    age = (time.perf_counter() - started) * 1000.0
    cache.record_miss(age)

    return {
        "doc_id": right,
        "feasible": local["feasible"],
        "score": local["score"],
        "reason": local["reason"],
        "threshold": threshold,
        "cached": False,
        "degraded": local["degraded"],
        "cache_age_s": round(age / 1000.0, 6),
        "components": {
            "topic_cosine": local["cos_theme"],
            "discipline_match": local["discipline_agree"],
            "term_overlap": local["term_jaccard"],
        },
    }
