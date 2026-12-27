"""可比性持久化缓存层验收测试（9 条中的缓存侧）。

隔离：临时 SQLite（``APP_DB_PATH``）+ 临时缓存目录（``COMPARABILITY_DIR``），桩服务
不触网、不调 LLM / 嵌入；``chroma_centroid`` 打桩为 None，质心取自临时 artifact。

覆盖：
1. 重复选同一文档：二次命中，分量只算一次（computed=1）
2. 第二次调用 ``cached=true`` 且更快
3. 改阈值只重算派生值：分量不变、``feasible`` 翻转、不新增计算
4. 文档 hash 变化 → 级联失效：相关对全清，其它对不受影响
5. 并发同一对只落一行（``hit_count`` 增长，无唯一键冲突）
6. DELETE 文档后 profile / 质心文件 / pair 干净
7. 快照导出 → 导入往返一致
"""
from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any, Dict, List

import pytest

from app.services.comparability_cache import ComparabilityCache
from app.services.comparability_orchestrator import (
    compare_pair,
    matrix_payload,
    rebuild_centroids,
    warm_up,
)
from app.services.feasibility_service import FeasibilityService


def _write_artifact(
    service: FeasibilityService,
    doc_id: str,
    *,
    tags: Dict[str, Any] | None = None,
    sections: List[str] | None = None,
    keywords: List[str] | None = None,
) -> None:
    f = service._cache_file(doc_id)  # noqa: SLF001
    f.parent.mkdir(parents=True, exist_ok=True)
    art = {
        "doc_id": doc_id,
        "path": "",
        "title": doc_id,
        "abstract": "摘要",
        "centroid": [0.1] * 1024,
        "section_titles": sections or [],
        "tags": tags,
    }
    if keywords and tags is not None:
        tags["keywords"] = keywords
    f.write_text(
        json.dumps({"doc_id": doc_id, "mtime": 0, "size": 0, "artifact": art}),
        encoding="utf-8",
    )


@pytest.fixture()
def isolated_cache(tmp_path, monkeypatch):
    # 独立 tmp 业务库 + 独立 tmp 可比性目录，禁止触碰真实 smartkb.db
    monkeypatch.setenv("APP_DB_PATH", str(tmp_path / "app.db"))
    monkeypatch.setenv("COMPARABILITY_DIR", str(tmp_path / "comparability"))
    # 不读真实向量库：质心退回临时 artifact
    monkeypatch.setattr(
        "app.services.comparability_orchestrator.chroma_centroid", lambda d: None
    )
    from app.config import get_settings
    from app.db import init_db
    from app.services import comparability_cache as cc_mod

    db_path = str(tmp_path / "app.db")
    get_settings.cache_clear()
    init_db(db_path)
    # 清进程内单例，避免上一用例的缓存实例 / 连接残留串到本用例
    cc_mod._singleton = None
    # 显式 tmp 库路径注入，绕开全局 settings / 环境变量竞态，保证用例间互不串库
    cache = ComparabilityCache(db_path=db_path)
    cache.reset()  # 显式清空表，保证从空表起步，不依赖用例执行顺序
    import sqlite3 as _sq, sys as _sys
    _dc = _sq.connect(db_path)
    _tp = _dc.execute("SELECT count(*) FROM pair_matrix").fetchone()[0]
    _pf = _dc.execute("SELECT count(*) FROM doc_profile").fetchone()[0]
    print(f"\n[DBG] {db_path} pairs={_tp} profiles={_pf}", file=_sys.stderr)
    yield cache
    cache.reset()
    cc_mod._singleton = None
    get_settings.cache_clear()


def _stub_service(tmp_path: Path, threshold: float = 0.55) -> FeasibilityService:
    service = FeasibilityService(cache_dir=tmp_path / "cache", threshold=threshold)
    files = {d: tmp_path / f"{d}.pdf" for d in ("A", "B", "C", "D")}
    for p in files.values():
        p.write_text("x", encoding="utf-8")
    service._path_index = files  # type: ignore[attr-defined]
    tags = {"l1": "教育学", "l2": "教育学", "keywords": ["教育", "对策"]}
    for d in files:
        _write_artifact(service, d, tags=dict(tags), sections=["摘要", "引言"], keywords=["教育", "对策"])
    return service


def test_repeat_same_doc_computed_once(isolated_cache, tmp_path):
    service = _stub_service(tmp_path)

    first = compare_pair("A", "B", service=service, cache=isolated_cache)
    second = compare_pair("A", "B", service=service, cache=isolated_cache)

    assert first["cached"] is False
    assert second["cached"] is True
    # 分量只计算一次；二次走命中
    assert isolated_cache.stats()["computed"] == 1
    assert isolated_cache.stats()["hit"] == 1


def test_second_call_faster_and_cached(isolated_cache, tmp_path):
    service = _stub_service(tmp_path)

    first = compare_pair("A", "B", service=service, cache=isolated_cache)
    second = compare_pair("A", "B", service=service, cache=isolated_cache)

    assert second["cached"] is True
    assert second["cache_age_s"] * 1000 < max(first["cache_age_s"] * 1000 / 5, 1.0)


def test_threshold_change_recomputes_derived_only(isolated_cache, tmp_path):
    service = _stub_service(tmp_path, threshold=0.55)
    # B 用不同章节 / 关键词，拉开术语重合度，使高阈值下可翻转为不可比
    _write_artifact(service, "B", sections=["另一章内容"], keywords=["另一术语"])
    hot = compare_pair("A", "B", service=service, cache=isolated_cache)
    assert hot["feasible"] is True
    computed_before = isolated_cache.stats()["computed"]

    strict = _stub_service(tmp_path, threshold=0.95)
    _write_artifact(strict, "B", sections=["另一章内容"], keywords=["另一术语"])
    cold = compare_pair("A", "B", service=strict, cache=isolated_cache)

    assert cold["cached"] is True
    assert isolated_cache.stats()["computed"] == computed_before  # 分量不重算
    assert cold["components"]["topic_cosine"] == hot["components"]["topic_cosine"]
    assert cold["feasible"] is False


def test_hash_change_cascades_invalidation(isolated_cache, tmp_path):
    service = _stub_service(tmp_path)
    for right in ("B", "C", "D"):
        compare_pair("A", right, service=service, cache=isolated_cache)
    compare_pair("B", "C", service=service, cache=isolated_cache)

    isolated_cache.invalidate_doc("A")

    remaining = {(p["doc_a"], p["doc_b"]) for p in isolated_cache.list_pairs()}
    assert ("A", "B") not in remaining and ("A", "C") not in remaining and ("A", "D") not in remaining
    assert ("B", "C") in remaining


def test_concurrent_same_pair_one_row(isolated_cache, tmp_path):
    service = _stub_service(tmp_path)
    barrier = threading.Barrier(8)

    def worker():
        barrier.wait()
        compare_pair("A", "B", service=service, cache=isolated_cache)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    compare_pair("A", "B", service=service, cache=isolated_cache)
    isolated_cache._flush_hits()

    rows = isolated_cache.list_pairs()
    assert len(rows) == 1
    assert rows[0]["hit_count"] >= 1


def test_delete_doc_cleans_profile_centroid_pair(isolated_cache, tmp_path):
    service = _stub_service(tmp_path)
    compare_pair("A", "B", service=service, cache=isolated_cache)

    isolated_cache.upsert_profile(
        doc_id="A", source_hash="hA", discipline={"l1": "教育学", "l2": "教育学", "keywords": ["x"]},
        discipline_conf=0.9, centroid=[0.1] * 1024, terms=["x"], abstract_first="摘要",
        words=100, chapters=3,
    )
    centroid_files = list(Path(isolated_cache.snapshot_path()).parent.glob("centroids/*.f32"))
    assert centroid_files

    result = isolated_cache.delete_doc("A")
    assert result["profiles"] >= 1
    assert result["pairs"] == 1

    assert isolated_cache.get_profile("A") is None
    assert isolated_cache.list_pairs() == []
    # A 的质心文件已清；B 仍有 profile，其质心文件作为有效引用保留
    remaining = [p.name for p in Path(isolated_cache.snapshot_path()).parent.glob("centroids/*.f32")]
    assert not any(name.startswith("A_") for name in remaining)


def test_snapshot_export_import_roundtrip(isolated_cache, tmp_path):
    service = _stub_service(tmp_path)
    for right in ("B", "C", "D"):
        compare_pair("A", right, service=service, cache=isolated_cache)
    compare_pair("B", "C", service=service, cache=isolated_cache)
    compare_pair("B", "D", service=service, cache=isolated_cache)
    compare_pair("C", "D", service=service, cache=isolated_cache)

    snap = isolated_cache.export_snapshot()
    before_pairs = isolated_cache.list_pairs()
    before_profiles = isolated_cache.list_profiles()

    with isolated_cache._session() as conn:  # noqa: SLF001
        conn.execute("DELETE FROM pair_matrix")
        conn.execute("DELETE FROM doc_profile")
    isolated_cache._hot.clear()  # type: ignore[attr-defined]

    imported = isolated_cache.import_snapshot(snap)
    assert imported["pairs"] == len(before_pairs)
    assert imported["profiles"] == len(before_profiles)

    after_pairs = isolated_cache.list_pairs()
    after_profiles = isolated_cache.list_profiles()
    assert [(p["doc_a"], p["doc_b"], p["cos_theme"]) for p in after_pairs] == \
           [(p["doc_a"], p["doc_b"], p["cos_theme"]) for p in before_pairs]
    assert [(p["doc_id"], p["terms"], p["abstract_first"]) for p in after_profiles] == \
           [(p["doc_id"], p["terms"], p["abstract_first"]) for p in before_profiles]

    # 快照往返：每一对的 score / feasible / 三分量必须一致
    before_by_key = {(p["doc_a"], p["doc_b"]): p for p in before_pairs}
    for p in after_pairs:
        b = before_by_key[(p["doc_a"], p["doc_b"])]
        assert p["score"] == b["score"]
        assert p["feasible"] == b["feasible"]
        assert (p["cos_theme"], p["discipline_agree"], p["term_jaccard"]) == \
               (b["cos_theme"], b["discipline_agree"], b["term_jaccard"])


def test_centroid_missing_detected_and_rebuilt(isolated_cache, tmp_path, monkeypatch):
    service = _stub_service(tmp_path)
    compare_pair("A", "B", service=service, cache=isolated_cache)
    monkeypatch.setattr(
        "app.services.comparability_orchestrator.chroma_centroid", lambda d: [0.1] * 1024
    )

    prof = isolated_cache.get_profile("A")
    Path(prof["centroid_path"]).unlink()

    report = rebuild_centroids(isolated_cache)
    assert report["missing"] == []
    assert report["rebuilt"] >= 1
    assert Path(prof["centroid_path"]).exists()


def test_centroid_path_portable_across_machines(isolated_cache, tmp_path, monkeypatch):
    """跨机迁移：默认 backend/ 内写入相对路径；旧绝对路径失效时按文件名在本机目录兜底；删除时不错删他人质心。"""
    from app.services import comparability_cache as cc

    # 1. backend/ 根内文件存相对 POSIX 路径（不依赖 cwd，不绑定 F:\ 盘）
    fake_in_root = cc._BACKEND_ROOT / "data" / "comparability" / "centroids" / "demo.f32"
    assert cc._store_path_for_centroid(fake_in_root) == "data/comparability/centroids/demo.f32"

    # 2. 模拟本机已有一份质心，但库里存的是上一台电脑 F:\project\... 的旧绝对路径
    from app.config import get_settings
    from app.services.comparability_cache import read_centroid_f32, write_centroid_f32

    local_vec = [0.25] * 1024
    write_centroid_f32("mig_doc", "hash_mig", local_vec)
    local_dir = cc._dir() / "centroids"
    matched = [f.name for f in local_dir.glob("mig_doc_*.f32")]
    assert len(matched) == 1
    legacy_abs = r"F:\project\Wensu\backend\data\comparability\centroids" + "\\" + matched[0]
    got = read_centroid_f32(legacy_abs)
    assert got == local_vec

    # 3. 相对路径记录 + delete_doc：解析到本机真实文件删除，孤儿扫描不误删其它仍被引用的质心
    root_for_test = tmp_path / "fake_backend"
    rel_a = "comparability/centroids/doc_a_vec.f32"
    abs_a = root_for_test / rel_a
    abs_a.parent.mkdir(parents=True, exist_ok=True)
    abs_a.write_bytes(b"\x00" * cc._CENTROID_BYTES)
    abs_b = root_for_test / "comparability/centroids/doc_b_vec.f32"
    abs_b.write_bytes(b"\x01" * cc._CENTROID_BYTES)
    monkeypatch.setattr(cc, "_BACKEND_ROOT", root_for_test)
    monkeypatch.setenv("COMPARABILITY_DIR", str(root_for_test / "comparability"))
    get_settings.cache_clear()

    isolated_cache.upsert_profile(
        doc_id="doc_a", source_hash="ha", discipline=None, discipline_conf=None,
        centroid=None, terms=[], abstract_first=None, words=None, chapters=None,
    )
    isolated_cache.upsert_profile(
        doc_id="doc_b", source_hash="hb", discipline=None, discipline_conf=None,
        centroid=None, terms=[], abstract_first=None, words=None, chapters=None,
    )
    with isolated_cache._session() as conn:
        conn.execute("UPDATE doc_profile SET centroid_path=? WHERE doc_id='doc_a'", (rel_a,))
        conn.execute("UPDATE doc_profile SET centroid_path=? WHERE doc_id='doc_b'", (str(abs_b),))
    isolated_cache.delete_doc("doc_a")
    assert not abs_a.exists()
    assert abs_b.exists()


def test_null_discipline_pair_is_degraded(isolated_cache, tmp_path, monkeypatch):
    service = _stub_service(tmp_path)
    monkeypatch.setattr(
        "app.services.comparability_orchestrator.chroma_centroid", lambda d: None
    )
    # B 不带标签（无种子 / 无 artifact 标签，规则也无命中）→ 学科信号缺失
    _write_artifact(service, "B", tags=None, sections=["另一章"], keywords=["另一词"])
    res = compare_pair("A", "B", service=service, cache=isolated_cache)
    assert res["degraded"] is True


def test_stats_persist_across_restart(isolated_cache, tmp_path):
    isolated_cache.record_hit(2.0)
    isolated_cache.record_miss(5.0)
    isolated_cache.record_invalidated(3)

    # 新实例模拟进程重启：从 cache_stats.json 恢复累计计数（同一 tmp 库路径）
    fresh = ComparabilityCache(db_path=isolated_cache._db_path)
    st = fresh.stats()
    assert st["hit"] == 1
    assert st["miss"] == 1
    assert st["computed"] == 1
    assert st["invalidated"] == 3
    assert st["sample_sizes"]["hit"] == 1
    assert st["sample_sizes"]["miss"] == 1
    assert st["avg_hit_latency_ms"] == 2.0
    assert st["avg_miss_latency_ms"] == 5.0


def test_matrix_payload_coverage_self_consistent(isolated_cache, tmp_path, monkeypatch):
    service = _stub_service(tmp_path)
    monkeypatch.setattr(
        "app.services.comparability_orchestrator.chroma_centroid", lambda d: None
    )
    docs = ["A", "B", "C", "D"]
    for i, a in enumerate(docs):
        for b in docs[i + 1:]:
            compare_pair(a, b, service=service, cache=isolated_cache)

    payload = matrix_payload(service=service, cache=isolated_cache)
    cov = payload["coverage"]
    # items 必须是全部对；complete + degraded == computed
    assert len(payload["items"]) == cov["computed"] == cov["total"]
    assert cov["complete"] + cov["degraded"] == cov["computed"]
    # 待打标清单与 null profile 一致
    null_profiles = {
        p["doc_id"] for p in isolated_cache.list_profiles() if not p.get("discipline")
    }
    assert set(cov["pending_tag_ids"]) == null_profiles
    # 每条候选都带 degraded 布尔位
    assert all(isinstance(item["degraded"], bool) for item in payload["items"])


def test_warm_up_idempotent_no_recompute(isolated_cache, tmp_path, monkeypatch):
    service = _stub_service(tmp_path)
    monkeypatch.setattr(
        "app.services.comparability_orchestrator.chroma_centroid", lambda d: None
    )
    first = warm_up(service=service, cache=isolated_cache)
    invalidated_after_first = isolated_cache.stats()["invalidated"]

    second = warm_up(service=service, cache=isolated_cache)
    # 稳态第二次启动：不补算、不动行、invalidated 不增长
    assert second["computed"] == 0
    assert second["up_to_date"] is True
    assert second["pairs"] == first["pairs"]
    assert isolated_cache.stats()["invalidated"] == invalidated_after_first


def _write_rule_artifact(service: FeasibilityService, doc_id: str, *, title: str, abstract: str) -> None:
    f = service._cache_file(doc_id)  # noqa: SLF001
    f.parent.mkdir(parents=True, exist_ok=True)
    art = {
        "doc_id": doc_id,
        "path": "",
        "title": title,
        "abstract": abstract,
        "centroid": [0.1] * 1024,
        "section_titles": ["体育教学"],
        "tags": None,  # 无缓存标签 → 走规则兜底
    }
    f.write_text(
        json.dumps({"doc_id": doc_id, "mtime": 0, "size": 0, "artifact": art}),
        encoding="utf-8",
    )


def test_warm_up_survives_external_402(isolated_cache, tmp_path, monkeypatch):
    """402 韧性：预热路径外部调用抛 APIStatusError(402) 不得打死进程。

    - 单篇外部失败只跳过该篇（留 pending_tag 队列），其余篇 / 其余对照常；
    - warm_up 不向上抛异常；/matrix 仍返回已算成功的矩阵，规则标签兜底。
    """
    import httpx
    import openai

    service = _stub_service(tmp_path)
    # 种子标签置空，强制走规则兜底路径
    monkeypatch.setattr(
        "app.services.comparability_orchestrator.load_seed_tags", lambda: {}
    )
    for d in ("A", "B", "C", "D"):
        _write_rule_artifact(service, d, title="高校体育教学研究", abstract="排球 大学生 体育 课程")

    def fake_centroid(doc_id: str):
        if doc_id == "B":
            resp = httpx.Response(status_code=402, request=httpx.Request("POST", "http://x"))
            raise openai.APIStatusError(
                "Error code: 402 - Insufficient Balance", response=resp, body=None
            )
        return None

    monkeypatch.setattr(
        "app.services.comparability_orchestrator.chroma_centroid", fake_centroid
    )

    # 不得抛异常；B 失败被隔离，其余照常预热
    report = warm_up(service=service, cache=isolated_cache)
    assert report["up_to_date"] is False
    assert report["pairs"] >= 0

    profs = {p["doc_id"]: p for p in isolated_cache.list_profiles()}
    # 失败篇落 null 占位留在 pending，不编造标签
    assert profs["B"].get("discipline") is None
    assert profs["B"].get("discipline_source") is None
    # 其余篇规则兜底成功
    assert profs["A"].get("discipline_source") == "rule"

    payload = matrix_payload(service=service, cache=isolated_cache)
    cov = payload["coverage"]
    assert cov["computed"] == len(payload["items"])
    assert cov["complete"] + cov["degraded"] == cov["computed"]
    assert "B" in cov["pending_tag_ids"]
    assert cov["pending_tag"] >= 1
