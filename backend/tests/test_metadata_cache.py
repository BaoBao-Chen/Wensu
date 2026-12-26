"""测试：chunk metadata 进程内缓存（读侧）。

覆盖：
- 缓存命中后不再重复读 Chroma（计数桩）；
- 两次连续请求聚合结果一致；
- 缓存返回值为深拷贝，调用方就地修改不污染缓存；
- ``delete_document`` 显式失效后，重新聚合能读到最新真值。

库：tmp_path 上的 SQLite（monkeypatch APP_DB_PATH + init_db）；向量库用计数替身。
"""
from __future__ import annotations

import pytest

from app import db
from app.config import get_settings
from app.services import registry_service


# --------------------------------------------------------------------------- #
# 计数替身向量库
# --------------------------------------------------------------------------- #


class _CountingCollection:
    def __init__(self, metadatas: list[dict]):
        self._metadatas = metadatas
        self.get_calls = 0

    def get(self, include=None):
        self.get_calls += 1
        return {"metadatas": self._metadatas}


class _CountingStore:
    def __init__(self, by_collection: dict[str, list[dict]]):
        self._cols = {n: _CountingCollection(m) for n, m in by_collection.items()}
        self.list_calls = 0
        self.collection_calls = 0

    def list_collections(self):
        self.list_calls += 1
        return list(self._cols)

    def get_or_create_collection(self, name):
        self.collection_calls += 1
        return self._cols[name]

    def collection_count(self, name):
        return len(self._cols[name].get(include=["metadatas"])["metadatas"])


class _Engine:
    def __init__(self, store: _CountingStore):
        self.vector_store = store


def _meta(doc_id, filename, section_id=None, **extra):
    meta = {"doc_id": doc_id, "filename": filename, "source": filename}
    if section_id:
        meta.update(
            {
                "section_id": section_id,
                "section_title": section_id,
                "section_level": 1,
            }
        )
    meta.update(extra)
    return meta


@pytest.fixture
def isolated_db(tmp_path, monkeypatch):
    db_file = tmp_path / "cache_test.db"
    monkeypatch.setenv("APP_DB_PATH", str(db_file))
    get_settings.cache_clear()
    db.init_db()
    registry_service.invalidate_metadata_cache()
    yield db_file
    get_settings.cache_clear()
    registry_service.invalidate_metadata_cache()


class TestMetadataCache:
    def test_hit_does_not_reread_chroma(self, isolated_db):
        metas = [
            _meta("doc_10", "甲.pdf", "sec_1"),
            _meta("doc_10", "甲.pdf", "sec_2"),
            _meta("doc_11", "乙.pdf", "sec_1"),
        ]
        store = _CountingStore({"kb": metas})
        engine = _Engine(store)

        first = registry_service._iter_collection_metadatas(engine)
        second = registry_service._iter_collection_metadatas(engine)

        # 第二次命中缓存：不再打开 collection、不再拉 metadata
        # （list_collections 只是本地名单，每次都要调用来拼缓存键，不计入重读）
        assert store.collection_calls == 1
        assert store._cols["kb"].get_calls == 1
        assert first == second

    def test_aggregate_results_consistent_across_requests(self, isolated_db):
        metas = [
            _meta("doc_20", "甲.pdf", "sec_1"),
            _meta("doc_20", "甲.pdf", "sec_2"),
            _meta("doc_21", "乙.pdf", "sec_1"),
        ]
        engine = _Engine(_CountingStore({"kb": metas}))

        counts_first = registry_service.aggregate_doc_section_counts(engine)
        counts_second = registry_service.aggregate_doc_section_counts(engine)
        assert counts_first == counts_second == {"doc_20": 2, "doc_21": 1}

        docs_first = registry_service.aggregate_vector_docs(engine)
        docs_second = registry_service.aggregate_vector_docs(engine)
        assert docs_first == docs_second
        assert docs_first["doc_20"]["chapters"] == 2

    def test_returned_value_is_deepcopy(self, isolated_db):
        metas = [_meta("doc_30", "甲.pdf", "sec_1")]
        engine = _Engine(_CountingStore({"kb": metas}))

        snap = registry_service._iter_collection_metadatas(engine)
        # 就地改返回值，不应污染缓存
        snap["kb"][0]["section_id"] = "tampered"
        snap["kb"].append({"doc_id": "ghost"})

        again = registry_service._iter_collection_metadatas(engine)
        assert again["kb"][0]["section_id"] == "sec_1"
        assert len(again["kb"]) == 1

    def test_delete_document_invalidates_cache(self, isolated_db):
        metas = [
            _meta("doc_40", "甲.pdf", "sec_1"),
            _meta("doc_40", "甲.pdf", "sec_2"),
            _meta("doc_41", "乙.pdf", "sec_1"),
        ]
        store = _CountingStore({"kb": metas})
        engine = _Engine(store)

        registry_service.backfill_from_vector_store(engine)
        before = registry_service.aggregate_doc_section_counts(engine)
        assert before == {"doc_40": 2, "doc_41": 1}
        reads_after_first = store._cols["kb"].get_calls

        # 模拟路由层先清 Chroma 片段（按 doc_id 删），再删注册表行 + 摘要缓存，
        # 删完显式清缓存
        store._cols["kb"]._metadatas = [
            m for m in store._cols["kb"]._metadatas if m["doc_id"] != "doc_40"
        ]
        assert registry_service.delete_document("doc_40") is True

        after = registry_service.aggregate_doc_section_counts(engine)
        # 已删文档不再出现在聚合结果中
        assert "doc_40" not in after
        assert after == {"doc_41": 1}
        # 缓存被失效：第二次聚合重新读了 Chroma
        assert store._cols["kb"].get_calls > reads_after_first
        assert registry_service.get_document("doc_40") is None

    def test_explicit_invalidate_reloads_latest(self, isolated_db):
        store = _CountingStore({"kb": [_meta("doc_50", "甲.pdf", "sec_1")]})
        engine = _Engine(store)

        registry_service._iter_collection_metadatas(engine)

        # 库内 metadata 变了（模拟另一写入方），未失效前缓存仍是旧值
        store._cols["kb"]._metadatas = [
            _meta("doc_50", "甲.pdf", "sec_1"),
            _meta("doc_51", "乙.pdf", "sec_2"),
        ]
        stale = registry_service._iter_collection_metadatas(engine)
        assert all(m.get("doc_id") != "doc_51" for m in stale["kb"])

        registry_service.invalidate_metadata_cache()
        fresh = registry_service._iter_collection_metadatas(engine)
        assert any(m.get("doc_id") == "doc_51" for m in fresh["kb"])
