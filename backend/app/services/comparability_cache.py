"""可比性持久化缓存层（profile + pair_matrix + 进程内热缓存）。

三层结构（需求：同一对不重复计算 / 阈值可调只重算派生值 / 每次结果落盘）：

- **第一层 ``doc_profile``**：按 ``doc_id + source_hash`` 沉淀学科标签、主题向量质心、
  术语集合、摘要首句、字数、章节数。质心以 **float32 二进制** 落盘到
  ``data/comparability/centroids/<doc_id>_<hash>.f32``，禁止 JSON 数组。
- **第二层 ``pair_matrix``**：规范化无序对 ``(min(doc_id), max(doc_id))``，只存三个
  分量原始值（``cos_theme`` / ``discipline_agree`` / ``term_jaccard``），``score`` /
  ``feasible`` / ``reason`` 为派生值，可由“缓存分量 + 当前阈值/权重”重算得出，阈值
  调整时只重算派生值，不重跑请求、不重算向量。
- **第三层 进程内热缓存**：按对的 LRU，重启自然失效但可从磁盘恢复；写入用
  ``INSERT ... ON CONFLICT DO UPDATE``，同一对并发由进程内锁 + 唯一键保证只算一次。

存储沿用既有业务 SQLite（``app.db`` 公共连接），手写幂等迁移，不引入 Alembic / 新依赖。

注意：DeepSeek 账户当前 402 余额不足，**本模块不调用任何生成/打标 LLM**。学科标签
只来自现成种子（``eval/results/feasibility/pairs.jsonl``）与既有 artifact 缓存；
确实缺失时 ``discipline=null``，``discipline_agree`` 按缺失/降级权重处理，不编造标签。
"""
from __future__ import annotations

import array
import hashlib
import json
import os
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from app.config import get_settings
from app.db import session
from app.utils.logger import logger

# ---- 版本与参数（落库，便于失效判定）--------------------------------------
ALGO_VERSION = "comparability-v1"
# 学科标签打标模板版本；种子来自一次离线 LLM 打标，记为该版本。
PROMPT_VERSION = "feasibility-tag-v1"
TERM_TOP_N = 8
HOT_LRU_MAX = 512
# 信号分量在 pair 行的列名（cos_theme / discipline_agree / term_jaccard）
_COMPONENT_COLUMNS = ("cos_theme", "discipline_agree", "term_jaccard")
_CENTROID_WRITE_LOCK = threading.Lock()


def _short_hash(value: str, n: int = 12) -> str:
    """短 hash（≤13 位），用于质心文件名与快照公开基线。"""
    return hashlib.sha1(value.encode("utf-8")).hexdigest()[:n]


# ---- 幂等 DDL -------------------------------------------------------------
_SCHEMA = [
    """
    CREATE TABLE IF NOT EXISTS doc_profile(
      doc_id TEXT, source_hash TEXT, discipline TEXT, discipline_conf REAL,
      centroid_path TEXT, terms_json TEXT, abstract_first TEXT,
      words INTEGER, chapters INTEGER, prompt_version TEXT,
      discipline_source TEXT, rule_basis TEXT,
      created_at TEXT, PRIMARY KEY(doc_id, source_hash))
    """,
    """
    CREATE TABLE IF NOT EXISTS pair_matrix(
      doc_a TEXT, doc_b TEXT, hash_a TEXT, hash_b TEXT,
      cos_theme REAL, discipline_agree REAL, term_jaccard REAL,
      score REAL, feasible INTEGER, reason TEXT,
      weight_version TEXT, algo_version TEXT,
      created_at TEXT, updated_at TEXT, hit_count INTEGER DEFAULT 0, last_hit_at TEXT,
      PRIMARY KEY(doc_a, doc_b))
    """,
    "CREATE INDEX IF NOT EXISTS idx_pair_a ON pair_matrix(doc_a)",
    "CREATE INDEX IF NOT EXISTS idx_pair_b ON pair_matrix(doc_b)",
]


def init_schema(db_path: Optional[str] = None) -> None:
    """幂等建表/索引（沿用 ``app.db`` 公共连接，无 ORM）；旧库补列。

    ``db_path`` 显式指定库文件（测试隔离用）；缺省走全局配置库。
    """
    with session(db_path) as conn:
        for stmt in _SCHEMA:
            conn.execute(stmt)
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(doc_profile)")}
        for col, decl in (("discipline_source", "TEXT"), ("rule_basis", "TEXT")):
            if col not in cols:
                conn.execute(f"ALTER TABLE doc_profile ADD COLUMN {col} {decl}")


# 后端根目录（app/services/<本文件> → parents[2]），相对路径一律据此解析，不依赖 cwd
_BACKEND_ROOT = Path(__file__).resolve().parents[2]
CENTROID_DIM = 1024
_CENTROID_BYTES = CENTROID_DIM * 4


def _resolve_dir(raw: str) -> Path:
    p = Path(raw)
    if not p.is_absolute():
        p = _BACKEND_ROOT / p
    p.mkdir(parents=True, exist_ok=True)
    (p / "centroids").mkdir(parents=True, exist_ok=True)
    return p


def _dir() -> Path:
    return _resolve_dir(get_settings().comparability_dir)


def _centroid_path(doc_id: str, source_hash: str) -> Path:
    return _dir() / "centroids" / f"{doc_id}_{_short_hash(source_hash)}.f32"


def _store_path_for_centroid(path: Path) -> str:
    """入库路径：位于 backend/ 根下的默认库内文件存 POSIX 相对路径（跨机迁移可直接用）；
    外部自定义目录（如测试 tmp_path）仍存绝对路径，保持调用方兼容。"""
    resolved = path.resolve()
    root = _BACKEND_ROOT.resolve()
    if root in resolved.parents:
        return resolved.relative_to(root).as_posix()
    return str(path)


def _resolve_centroid_file(path_str: str) -> Path:
    """把库里的 centroid_path 解析为本机文件 Path（兼容相对路径与跨机旧绝对路径）。

    顺序：① 原记录解析（绝对路径直用，相对路径按 backend/ 根解析，不依赖 cwd）→
    ② 记录里的路径在本机不存在时，按纯文件名在当前 comparability_dir/centroids/ 下兜底找回 →
    ③ 都找不到时返回当前 centroids 目录下的目标位置（供写方/删除方定位）。
    """
    raw = Path(path_str)
    candidate = raw if raw.is_absolute() else (_BACKEND_ROOT / raw)
    if candidate.exists():
        return candidate
    name = Path(path_str.replace("\\", "/")).name
    if name:
        local_candidate = _dir() / "centroids" / name
        if local_candidate.exists():
            return local_candidate
        return local_candidate
    return candidate


# ---- 质心 f32 二进制（stdlib array，不引 numpy / 不存 JSON 数组）------------
def write_centroid_f32(doc_id: str, source_hash: str, centroid: List[float]) -> str:
    """写质心 f32，返回入库路径字符串（默认 backend/ 内为可移植相对路径）；维度不符或写盘失败直接抛错，不静默降级。"""
    if len(centroid) != CENTROID_DIM:
        raise ValueError(
            f"质心维度错误: doc={doc_id} dim={len(centroid)} expected={CENTROID_DIM}"
        )
    path = _centroid_path(doc_id, source_hash)
    arr = array.array("f", [float(x) for x in centroid])
    tmp = path.with_name(path.name + ".tmp")
    with _CENTROID_WRITE_LOCK:
        try:
            with open(tmp, "wb") as fh:
                arr.tofile(fh)
                fh.flush()
            if tmp.stat().st_size != _CENTROID_BYTES:
                raise OSError(f"质心落盘字节数不符: {tmp}")
            os.replace(tmp, path)
        except OSError as exc:
            logger.error("质心落盘失败 doc=%s: %s", doc_id, exc)
            raise
    return _store_path_for_centroid(path)


def read_centroid_f32(path: str) -> Optional[List[float]]:
    """读质心；相对路径按 backend/ 根解析，旧绝对路径跨机失效时按文件名在本机 centroids 兜底；异常返回 None。"""
    if not path:
        return None
    p = _resolve_centroid_file(path)
    if not p.exists():
        return None
    try:
        if p.stat().st_size != _CENTROID_BYTES:
            logger.warning("质心文件字节数不符: %s", p)
            return None
        arr = array.array("f")
        with open(p, "rb") as fh:
            arr.fromfile(fh, CENTROID_DIM)
        if len(arr) != CENTROID_DIM:
            return None
        return list(arr)
    except OSError:
        return None


# ---- 规范化无序对（三信号对称，见 feasibility_service：topic/discipline/term 均与顺序无关）----
def _pair_key(left: str, right: str) -> Tuple[str, str]:
    return (left, right) if left < right else (right, left)


@dataclass
class PairRecord:
    """pair_matrix 一行（分量原始值 + 派生值）。"""

    doc_a: str
    doc_b: str
    hash_a: Optional[str]
    hash_b: Optional[str]
    cos_theme: float
    discipline_agree: float
    term_jaccard: float
    score: float
    feasible: bool
    reason: str
    weight_version: str
    algo_version: str
    created_at: str
    updated_at: str
    hit_count: int = 0
    last_hit_at: Optional[str] = None

    def components(self) -> Dict[str, float]:
        return {
            "topic_cosine": self.cos_theme,
            "discipline_match": self.discipline_agree,
            "term_overlap": self.term_jaccard,
        }


@dataclass
class CacheStats:
    """累计统计：跨重启不清零；耗时用累计和 / 样本数算均值，不存明细列表。"""

    hit: int = 0
    miss: int = 0
    computed: int = 0
    invalidated: int = 0
    hit_sum_ms: float = 0.0
    hit_n: int = 0
    miss_sum_ms: float = 0.0
    miss_n: int = 0

    def add_latency(self, kind: str, ms: float) -> None:
        if kind == "hit":
            self.hit_sum_ms += ms
            self.hit_n += 1
        else:
            self.miss_sum_ms += ms
            self.miss_n += 1

    @staticmethod
    def _avg(sum_ms: float, n: int) -> Optional[float]:
        return round(sum_ms / n, 3) if n else None

    def as_dict(self) -> Dict[str, Any]:
        return {
            "hit": self.hit,
            "miss": self.miss,
            "computed": self.computed,
            "invalidated": self.invalidated,
            "avg_hit_latency_ms": self._avg(self.hit_sum_ms, self.hit_n),
            "avg_miss_latency_ms": self._avg(self.miss_sum_ms, self.miss_n),
            "sample_sizes": {"hit": self.hit_n, "miss": self.miss_n},
        }

    def merge(self, other: Dict[str, Any]) -> None:
        if not other:
            return
        self.hit += int(other.get("hit", 0))
        self.miss += int(other.get("miss", 0))
        self.computed += int(other.get("computed", 0))
        self.invalidated += int(other.get("invalidated", 0))
        ss = other.get("sample_sizes") or {}
        hn = int(ss.get("hit", 0) or 0)
        mn = int(ss.get("miss", 0) or 0)
        if hn and other.get("avg_hit_latency_ms") is not None:
            self.hit_sum_ms += float(other["avg_hit_latency_ms"]) * hn
            self.hit_n += hn
        if mn and other.get("avg_miss_latency_ms") is not None:
            self.miss_sum_ms += float(other["avg_miss_latency_ms"]) * mn
            self.miss_n += mn


class ComparabilityCache:
    """profile + pair_matrix + LRU 热缓存的线程安全门面。"""

    def __init__(self, *, db_path: Optional[str] = None, hot_max: int = HOT_LRU_MAX) -> None:
        self._lock = threading.RLock()
        self._hot: OrderedDict[str, PairRecord] = OrderedDict()
        self._hot_max = hot_max
        self._pending_hits: Dict[str, int] = {}
        self._stats = CacheStats()
        # 显式库路径（测试隔离用）；缺省走全局配置库
        self._db_path = str(db_path) if db_path else None
        init_schema(self._db_path)
        self._load_stats()

    def _session(self):
        """按本实例显式库路径开事务（缺省回退全局配置库）。"""
        return session(self._db_path)

    # ---------- 统计（持久化 + 进程内增量，跨重启累计）----------
    def _stats_path(self) -> Path:
        return _dir() / "cache_stats.json"

    def _load_stats(self) -> None:
        target = self._stats_path()
        if not target.exists():
            return
        try:
            self._stats.merge(json.loads(target.read_text(encoding="utf-8")))
        except (json.JSONDecodeError, OSError):
            logger.warning("读取 cache_stats.json 失败，按空统计启动")

    def persist_stats(self) -> None:
        """把累计统计落盘；计数 / 均值 / 样本数一起存。"""
        target = self._stats_path()
        try:
            target.write_text(
                json.dumps(self._stats.as_dict(), ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except OSError as exc:
            logger.warning("cache_stats.json 落盘失败: %s", exc)

    def reset(self) -> None:
        """清空热缓存与落库表（测试隔离用；生产不调用）。"""
        self._flush_hits()
        with self._lock:
            self._hot.clear()
            self._pending_hits.clear()
        init_schema(self._db_path)
        with self._session() as conn:
            conn.execute("DELETE FROM pair_matrix")
            conn.execute("DELETE FROM doc_profile")

    def _flush_hits(self) -> None:
        """把内存累计的命中计数落库（写入路径 / 导出 / 删除前统一刷新）。"""
        if not self._pending_hits:
            return
        now = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime())
        with self._session() as conn:
            for key, n in self._pending_hits.items():
                ka, kb = key.split("::")
                conn.execute(
                    "UPDATE pair_matrix SET hit_count=hit_count+?, last_hit_at=? "
                    "WHERE doc_a=? AND doc_b=?", (n, now, ka, kb),
                )
        self._pending_hits.clear()

    # ---------- 统计 ----------
    def stats(self) -> Dict[str, Any]:
        with self._lock:
            return self._stats.as_dict()

    def record_hit(self, age_ms: float) -> None:
        with self._lock:
            self._stats.hit += 1
            self._stats.add_latency("hit", age_ms)
        self.persist_stats()

    def record_miss(self, age_ms: float) -> None:
        with self._lock:
            self._stats.miss += 1
            self._stats.computed += 1
            self._stats.add_latency("miss", age_ms)
        self.persist_stats()

    def record_invalidated(self, n: int) -> None:
        with self._lock:
            self._stats.invalidated += n
        self.persist_stats()

    # ---------- profile ----------
    def get_profile(self, doc_id: str) -> Optional[Dict[str, Any]]:
        with self._session() as conn:
            row = conn.execute(
                "SELECT * FROM doc_profile WHERE doc_id = ? ORDER BY source_hash DESC LIMIT 1",
                (doc_id,),
            ).fetchone()
        if row is None:
            return None
        return self._row_to_profile(row)

    @staticmethod
    def _row_to_profile(row: Any) -> Dict[str, Any]:
        return {
            "doc_id": row["doc_id"],
            "source_hash": row["source_hash"],
            "discipline": json.loads(row["discipline"]) if row["discipline"] else None,
            "discipline_conf": row["discipline_conf"],
            "centroid_path": row["centroid_path"],
            "terms": json.loads(row["terms_json"]) if row["terms_json"] else [],
            "abstract_first": row["abstract_first"],
            "words": row["words"],
            "chapters": row["chapters"],
            "prompt_version": row["prompt_version"],
            "discipline_source": row["discipline_source"] if "discipline_source" in row.keys() else None,
            "rule_basis": row["rule_basis"] if "rule_basis" in row.keys() else None,
            "created_at": row["created_at"],
        }

    def upsert_profile(
        self,
        *,
        doc_id: str,
        source_hash: str,
        discipline: Optional[Dict[str, Any]],
        discipline_conf: Optional[float],
        centroid: Optional[List[float]],
        terms: List[str],
        abstract_first: Optional[str],
        words: Optional[int],
        chapters: Optional[int],
        prompt_version: str = PROMPT_VERSION,
        discipline_source: Optional[str] = None,
        rule_basis: Optional[List[str]] = None,
    ) -> None:
        centroid_path = None
        if centroid:
            centroid_path = write_centroid_f32(doc_id, source_hash, centroid)
        with self._session() as conn:
            conn.execute(
                """
                INSERT INTO doc_profile
                    (doc_id, source_hash, discipline, discipline_conf, centroid_path,
                     terms_json, abstract_first, words, chapters, prompt_version,
                     discipline_source, rule_basis, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(doc_id, source_hash) DO UPDATE SET
                    discipline=excluded.discipline,
                    discipline_conf=excluded.discipline_conf,
                    centroid_path=excluded.centroid_path,
                    terms_json=excluded.terms_json,
                    abstract_first=excluded.abstract_first,
                    words=excluded.words,
                    chapters=excluded.chapters,
                    prompt_version=excluded.prompt_version,
                    discipline_source=excluded.discipline_source,
                    rule_basis=excluded.rule_basis
                """,
                (
                    doc_id,
                    source_hash,
                    json.dumps(discipline, ensure_ascii=False) if discipline else None,
                    discipline_conf,
                    centroid_path,
                    json.dumps(terms, ensure_ascii=False),
                    abstract_first,
                    words,
                    chapters,
                    prompt_version,
                    discipline_source,
                    json.dumps(rule_basis, ensure_ascii=False) if rule_basis else None,
                    time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime()),
                ),
            )

    def set_centroid(self, doc_id: str, source_hash: str, centroid: List[float]) -> str:
        """仅重建/更新某篇质心 f32 与路径（不改动标签等其它字段）。返回入库路径字符串（默认目录下为相对路径）。"""
        path = write_centroid_f32(doc_id, source_hash, centroid)
        with self._session() as conn:
            conn.execute(
                "UPDATE doc_profile SET centroid_path=? WHERE doc_id=? AND source_hash=?",
                (path, doc_id, source_hash),
            )
        return path

    # ---------- pair ----------
    @staticmethod
    def _row_to_pair(row: Any) -> PairRecord:
        return PairRecord(
            doc_a=row["doc_a"],
            doc_b=row["doc_b"],
            hash_a=row["hash_a"],
            hash_b=row["hash_b"],
            cos_theme=row["cos_theme"],
            discipline_agree=row["discipline_agree"],
            term_jaccard=row["term_jaccard"],
            score=row["score"],
            feasible=bool(row["feasible"]),
            reason=row["reason"],
            weight_version=row["weight_version"],
            algo_version=row["algo_version"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            hit_count=row["hit_count"] or 0,
            last_hit_at=row["last_hit_at"],
        )

    def _hot_key(self, a: str, b: str) -> str:
        ka, kb = _pair_key(a, b)
        return f"{ka}::{kb}"

    def get_pair(self, left: str, right: str) -> Optional[PairRecord]:
        ka, kb = _pair_key(left, right)
        key = self._hot_key(ka, kb)
        with self._lock:
            cached = self._hot.get(key)
            if cached is not None:
                self._hot.move_to_end(key)
                return cached
        with self._session() as conn:
            row = conn.execute(
                "SELECT * FROM pair_matrix WHERE doc_a = ? AND doc_b = ?", (ka, kb)
            ).fetchone()
        if row is None:
            return None
        rec = self._row_to_pair(row)
        with self._lock:
            self._hot[key] = rec
            self._hot.move_to_end(key)
            if len(self._hot) > self._hot_max:
                self._hot.popitem(last=False)
        return rec

    def upsert_pair(
        self,
        left: str,
        right: str,
        *,
        hash_left: Optional[str],
        hash_right: Optional[str],
        cos_theme: float,
        discipline_agree: float,
        term_jaccard: float,
        score: float,
        feasible: bool,
        reason: str,
        weight_version: str,
        algo_version: str = ALGO_VERSION,
    ) -> PairRecord:
        ka, kb = _pair_key(left, right)
        hash_a, hash_b = (hash_left, hash_right) if ka == left else (hash_right, hash_left)
        now = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime())
        self._flush_hits()
        with self._session() as conn:
            existing = conn.execute(
                "SELECT hit_count FROM pair_matrix WHERE doc_a=? AND doc_b=?", (ka, kb)
            ).fetchone()
            hit_count = (existing["hit_count"] or 0) if existing else 0
            conn.execute(
                """
                INSERT INTO pair_matrix
                    (doc_a, doc_b, hash_a, hash_b, cos_theme, discipline_agree, term_jaccard,
                     score, feasible, reason, weight_version, algo_version,
                     created_at, updated_at, hit_count, last_hit_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(doc_a, doc_b) DO UPDATE SET
                    hash_a=excluded.hash_a, hash_b=excluded.hash_b,
                    cos_theme=excluded.cos_theme,
                    discipline_agree=excluded.discipline_agree,
                    term_jaccard=excluded.term_jaccard,
                    score=excluded.score, feasible=excluded.feasible, reason=excluded.reason,
                    weight_version=excluded.weight_version, algo_version=excluded.algo_version,
                    updated_at=excluded.updated_at
                """,
                (
                    ka, kb, hash_a, hash_b,
                    cos_theme, discipline_agree, term_jaccard,
                    score, int(feasible), reason, weight_version, algo_version,
                    now, now, hit_count, now,
                ),
            )
        rec = PairRecord(
            doc_a=ka, doc_b=kb, hash_a=hash_a, hash_b=hash_b,
            cos_theme=cos_theme, discipline_agree=discipline_agree, term_jaccard=term_jaccard,
            score=score, feasible=feasible, reason=reason,
            weight_version=weight_version, algo_version=algo_version,
            created_at=now, updated_at=now, hit_count=hit_count, last_hit_at=now,
        )
        with self._lock:
            self._hot[self._hot_key(ka, kb)] = rec
        return rec

    def touch_hit(self, rec: PairRecord) -> None:
        """命中后内存递增 hit_count / last_hit_at；落库延后到写入路径统一 flush。"""
        now = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime())
        key = self._hot_key(rec.doc_a, rec.doc_b)
        with self._lock:
            rec.hit_count += 1
            rec.last_hit_at = now
            self._pending_hits[key] = self._pending_hits.get(key, 0) + 1

    # ---------- 失效与清理 ----------
    def invalidate_doc(self, doc_id: str) -> int:
        """source_hash / 打标版本变化 → 级联清掉所有涉及它的 pair（两个索引各删一遍）。

        返回删除的 pair 条数。profile 行由调用方按新 hash 重建；这里只清 pair。
        """
        with self._session() as conn:
            cur = conn.execute(
                "DELETE FROM pair_matrix WHERE doc_a=? OR doc_b=?", (doc_id, doc_id)
            )
            n = cur.rowcount or 0
        with self._lock:
            for key in [k for k in self._hot if k.split("::")[0] == doc_id or k.split("::")[1] == doc_id]:
                self._hot.pop(key, None)
        if n:
            self.record_invalidated(n)
        logger.info("comparability 级联失效: doc=%s 清理 pair=%d", doc_id, n)
        return n

    def delete_doc(self, doc_id: str) -> Dict[str, Any]:
        """文档 DELETE：清 profile / 质心文件 / 相关 pair / 孤儿质心文件。"""
        profiles = self.list_profiles()
        removed_pairs = self.invalidate_doc(doc_id)
        centroid_files: List[str] = []
        with self._session() as conn:
            rows = conn.execute(
                "SELECT centroid_path FROM doc_profile WHERE doc_id=?", (doc_id,)
            ).fetchall()
            for r in rows:
                if r["centroid_path"]:
                    centroid_files.append(r["centroid_path"])
            conn.execute("DELETE FROM doc_profile WHERE doc_id=?", (doc_id,))
        for f in centroid_files:
            try:
                _resolve_centroid_file(f).unlink(missing_ok=True)
            except OSError:
                pass
        # 清孤儿质心：统一解析为本机绝对路径再比对，兼容库中混有相对路径或跨机旧绝对路径
        referenced = {
            str(_resolve_centroid_file(p["centroid_path"]).resolve())
            for p in self.list_profiles()
            if p["centroid_path"]
        }
        removed_orphans = 0
        for f in _dir().glob("centroids/*.f32"):
            if str(f.resolve()) not in referenced:
                f.unlink(missing_ok=True)
                removed_orphans += 1
        return {"doc_id": doc_id, "pairs": removed_pairs, "profiles": len(rows),
                "centroids_removed": len(centroid_files), "orphans_cleaned": removed_orphans}

    def list_profiles(self) -> List[Dict[str, Any]]:
        # 自愈：__init__ 时的库路径可能与调用期解析到的库不同（测试会替换全局库路径），
        # 这里再幂等建一次表，避免 warm_up 阶段 no such table: doc_profile。
        init_schema(self._db_path)
        with self._session() as conn:
            rows = conn.execute("SELECT * FROM doc_profile ORDER BY doc_id").fetchall()
        return [self._row_to_profile(r) for r in rows]

    def list_pairs(self) -> List[Dict[str, Any]]:
        init_schema(self._db_path)
        with self._session() as conn:
            rows = conn.execute("SELECT * FROM pair_matrix ORDER BY doc_a, doc_b").fetchall()
        return [self._row_to_pair(r).__dict__ for r in rows]

    # ---------- 可观测统计 ----------
    def dump_stats(self) -> str:
        """把 hit/miss/computed/invalidated 与平均耗时落一份 stats JSON。"""
        import json as _json

        target = _dir() / "cache_stats.json"
        target.write_text(_json.dumps(self.stats(), ensure_ascii=False, indent=2), encoding="utf-8")
        return str(target)

    # ---------- 快照导出 / 导入（不含原文，短 hash，可往返一致）----------
    def snapshot_path(self) -> Path:
        return _dir() / "comparability_snapshot.json"

    def export_snapshot(self, path: Optional[str] = None) -> str:
        self._flush_hits()
        self.dump_stats()
        snap = {
            "algo_version": ALGO_VERSION,
            "prompt_version": PROMPT_VERSION,
            "profiles": [
                {
                    "doc_id": p["doc_id"],
                    "source_hash": _short_hash(p["source_hash"]),
                    "discipline": p["discipline"],
                    "terms": p["terms"],
                    "abstract_first": p["abstract_first"],
                    "words": p["words"],
                    "chapters": p["chapters"],
                    "prompt_version": p["prompt_version"],
                    "discipline_source": p.get("discipline_source"),
                    "rule_basis": p.get("rule_basis"),
                }
                for p in self.list_profiles()
            ],
            "pairs": [
                {
                    "doc_a": p["doc_a"],
                    "doc_b": p["doc_b"],
                    "hash_a": _short_hash(p["hash_a"]) if p["hash_a"] else None,
                    "hash_b": _short_hash(p["hash_b"]) if p["hash_b"] else None,
                    "cos_theme": p["cos_theme"],
                    "discipline_agree": p["discipline_agree"],
                    "term_jaccard": p["term_jaccard"],
                    "score": p["score"],
                    "feasible": bool(p["feasible"]),
                    "reason": p["reason"],
                    "weight_version": p["weight_version"],
                    "algo_version": p["algo_version"],
                }
                for p in self.list_pairs()
            ],
        }
        target = Path(path) if path else self.snapshot_path()
        target.parent.mkdir(parents=True, exist_ok=True)
        with open(target, "w", encoding="utf-8") as fh:
            json.dump(snap, fh, ensure_ascii=False, indent=2)
        return str(target)

    def import_snapshot(self, path: str) -> Dict[str, int]:
        with open(path, encoding="utf-8") as fh:
            snap = json.load(fh)
        n_profile = n_pair = 0
        with self._session() as conn:
            for p in snap.get("profiles", []):
                conn.execute(
                    """
                    INSERT INTO doc_profile
                        (doc_id, source_hash, discipline, discipline_conf, centroid_path,
                         terms_json, abstract_first, words, chapters, prompt_version,
                         discipline_source, rule_basis, created_at)
                    VALUES (?, ?, ?, ?, NULL, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(doc_id, source_hash) DO UPDATE SET
                        discipline=excluded.discipline, terms_json=excluded.terms_json,
                        abstract_first=excluded.abstract_first, words=excluded.words,
                        chapters=excluded.chapters, prompt_version=excluded.prompt_version,
                        discipline_source=excluded.discipline_source,
                        rule_basis=excluded.rule_basis
                    """,
                    (
                        p["doc_id"], p["source_hash"],
                        json.dumps(p["discipline"], ensure_ascii=False) if p["discipline"] else None,
                        None, json.dumps(p["terms"], ensure_ascii=False),
                        p.get("abstract_first"), p.get("words"), p.get("chapters"),
                        p.get("prompt_version", PROMPT_VERSION),
                        p.get("discipline_source"),
                        json.dumps(p.get("rule_basis"), ensure_ascii=False) if p.get("rule_basis") else None,
                        time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime()),
                    ),
                )
                n_profile += 1
            for p in snap.get("pairs", []):
                ka, kb = _pair_key(p["doc_a"], p["doc_b"])
                conn.execute(
                    """
                    INSERT INTO pair_matrix
                        (doc_a, doc_b, hash_a, hash_b, cos_theme, discipline_agree, term_jaccard,
                         score, feasible, reason, weight_version, algo_version,
                         created_at, updated_at, hit_count, last_hit_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, NULL)
                    ON CONFLICT(doc_a, doc_b) DO UPDATE SET
                        cos_theme=excluded.cos_theme, discipline_agree=excluded.discipline_agree,
                        term_jaccard=excluded.term_jaccard, score=excluded.score,
                        feasible=excluded.feasible, reason=excluded.reason,
                        weight_version=excluded.weight_version, algo_version=excluded.algo_version
                    """,
                    (
                        ka, kb, p.get("hash_a"), p.get("hash_b"),
                        p["cos_theme"], p["discipline_agree"], p["term_jaccard"],
                        p["score"], int(p["feasible"]), p["reason"],
                        p["weight_version"], p["algo_version"],
                        time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime()),
                        time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime()),
                    ),
                )
                n_pair += 1
        return {"profiles": n_profile, "pairs": n_pair}


# ---- 单例（进程内热缓存随进程）-------------------------------------------
_singleton: Optional[ComparabilityCache] = None
_singleton_lock = threading.Lock()


def get_cache() -> ComparabilityCache:
    global _singleton
    if _singleton is None:
        with _singleton_lock:
            if _singleton is None:
                _singleton = ComparabilityCache()
    return _singleton
