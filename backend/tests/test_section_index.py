"""测试：章节树预聚合索引（section_index）。

覆盖：
- 首次现算回填，二次命中不再读 Chroma；
- 返回值为深拷贝，就地改 children / 节点字段不污染缓存；
- ``invalidate(doc_id)`` 精准失效、``invalidate()`` 全清；
- 元数据变化后经 ``invalidate_metadata_cache`` 失效重算，不会读到旧树；
- 删除文档后索引不再保留旧树；
- 章节节点数与 ``build_section_tree`` 口径一致。

库：tmp_path 上的 SQLite（monkeypatch APP_DB_PATH + init_db）；向量库用计数替身。
"""
from __future__ import annotations

import pytest

from app import db
from app.config import get_settings
from app.services import registry_service, section_index


class _CountingCollection:
    def __init__(self, metadatas: list[dict]):
        self._metadatas = metadatas
        self.get_calls = 0

    def get(self, include=None):
        self.get_calls += 1
        return {"metadatas": self._metadatas}


class _FakeStore:
    def __init__(self, by_collection: dict[str, list[dict]]):
        self._cols = {n: _CountingCollection(m) for n, m in by_collection.items()}
        self.collection_calls = 0

    def list_collections(self):
        return list(self._cols)

    def get_or_create_collection(self, name):
        self.collection_calls += 1
        return self._cols[name]

    def collection_count(self, name):
        return len(self._cols[name].get(include=["metadatas"])["metadatas"])


class _Engine:
    def __init__(self, store: _FakeStore):
        self.vector_store = store


def _meta(doc_id, section_id, title, **extra):
    meta = {"doc_id": doc_id, "filename": f"{doc_id}.pdf", "source": f"{doc_id}.pdf"}
    if section_id:
        meta.update(
            {
                "section_id": section_id,
                "section_title": title,
                "section_level": extra.pop("section_level", 1),
                "page_start": extra.pop("page_start", 2),
            }
        )
    meta.update(extra)
    return meta


@pytest.fixture
def isolated_db(tmp_path, monkeypatch):
    db_file = tmp_path / "section_index_test.db"
    monkeypatch.setenv("APP_DB_PATH", str(db_file))
    get_settings.cache_clear()
    db.init_db()
    registry_service.invalidate_metadata_cache()
    section_index.invalidate()
    yield db_file
    get_settings.cache_clear()
    registry_service.invalidate_metadata_cache()
    section_index.invalidate()


def _tree(engine, doc_id):
    return section_index.get_tree(doc_id, engine)


class TestSectionIndex:
    def test_first_build_then_hit(self, isolated_db):
        metas = [
            _meta("d1", "s1", "第1章 引言", section_level=1, page_start=1),
            _meta("d1", "s2", "1.1 背景", section_level=2, page_start=1),
            _meta("d2", "t1", "第1章 方法", section_level=1, page_start=2),
        ]
        store = _FakeStore({"kb": metas})
        engine = _Engine(store)

        first = _tree(engine, "d1")
        second = _tree(engine, "d1")
        # 二次命中：不再打开 collection 重读 metadata
        assert store._cols["kb"].get_calls == 1
        assert [n["id"] for n in first] == ["s1"]
        assert [c["id"] for c in first[0]["children"]] == ["s2"]
        assert first == second

    def test_returned_tree_is_deepcopy(self, isolated_db):
        metas = [
            _meta("d1", "s1", "第1章 引言", section_level=1, page_start=1),
            _meta("d1", "s2", "1.1 背景", section_level=2, page_start=1),
        ]
        engine = _Engine(_FakeStore({"kb": metas}))

        tree = _tree(engine, "d1")
        tree[0]["title"] = "被篡改"
        tree[0]["children"].append({"id": "ghost", "title": "幽灵"})

        again = _tree(engine, "d1")
        assert again[0]["title"] == "第1章 引言"
        assert len(again[0]["children"]) == 1

    def test_invalidate_single_doc(self, isolated_db):
        metas = [
            _meta("d1", "s1", "第1章 引言", section_level=1, page_start=1),
            _meta("d2", "t1", "第1章 方法", section_level=1, page_start=2),
        ]
        store = _FakeStore({"kb": metas})
        engine = _Engine(store)

        _tree(engine, "d1")
        _tree(engine, "d2")
        section_index.invalidate("d1")
        # d1 被清，d2 仍在缓存
        assert "d1" not in _trees_dump()
        assert "d2" in _trees_dump()
        # d1 回填重建（metadata 快照仍在第一层缓存，不再打 Chroma）
        rebuilt = _tree(engine, "d1")
        assert rebuilt is not None
        assert "d1" in _trees_dump()

    def test_invalidate_all(self, isolated_db):
        metas = [_meta("d1", "s1", "第1章 引言", section_level=1, page_start=1)]
        engine = _Engine(_FakeStore({"kb": metas}))
        _tree(engine, "d1")
        section_index.invalidate()
        assert _trees_dump() == {}

    def test_metadata_change_triggers_recompute(self, isolated_db):
        metas = [_meta("d1", "s1", "第1章 引言", section_level=1, page_start=1)]
        store = _FakeStore({"kb": metas})
        engine = _Engine(store)

        before = _tree(engine, "d1")
        assert len(before[0]["children"]) == 0

        # 另一写入方把 metadata 改成含子节；未失效前索引仍是旧树
        store._cols["kb"]._metadatas = [
            _meta("d1", "s1", "第1章 引言", section_level=1, page_start=1),
            _meta("d1", "s2", "1.1 背景", section_level=2, page_start=1),
        ]
        stale = _tree(engine, "d1")
        assert len(stale[0]["children"]) == 0

        # 元数据缓存失效（写路径统一入口）→ 章节索引一并失效并重算
        registry_service.invalidate_metadata_cache()
        fresh = _tree(engine, "d1")
        assert [c["id"] for c in fresh[0]["children"]] == ["s2"]

    def test_delete_document_drops_tree(self, isolated_db):
        metas = [
            _meta("d1", "s1", "第1章 引言", section_level=1, page_start=1),
            _meta("d2", "t1", "第1章 方法", section_level=1, page_start=2),
        ]
        store = _FakeStore({"kb": metas})
        engine = _Engine(store)

        registry_service.backfill_from_vector_store(engine)
        _tree(engine, "d1")
        _tree(engine, "d2")

        # 模拟路由层先清 Chroma，再删注册表行
        store._cols["kb"]._metadatas = [m for m in store._cols["kb"]._metadatas if m["doc_id"] != "d1"]
        assert registry_service.delete_document("d1") is True

        after = section_index.get_tree("d1", engine)
        assert after is None
        # d2 仍可取到
        assert section_index.get_tree("d2", engine) is not None

    def test_section_counts_match_tree_nodes(self, isolated_db):
        metas = [
            _meta("d1", "s1", "第1章 引言", section_level=1, page_start=1),
            _meta("d1", "s2", "1.1 背景", section_level=2, page_start=1),
            _meta("d1", "s3", "1.2 方法", section_level=2, page_start=2),
            _meta("d2", "t1", "第1章 方法", section_level=1, page_start=2),
        ]
        engine = _Engine(_FakeStore({"kb": metas}))
        counts = section_index.get_section_counts(engine)
        assert counts == {"d1": 3, "d2": 1}

        # 与 registry 聚合口径一致
        reg_counts = registry_service.aggregate_doc_section_counts(engine)
        assert counts == reg_counts


def _trees_dump() -> dict:
    return dict(section_index._trees)
