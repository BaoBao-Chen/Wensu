"""测试：文档注册表服务（P0）

覆盖：
- upsert / get / list（分页、筛选、模糊搜索）；
- 从向量库 metadata 幂等回填（重复调用不重复插入）；
- 章节聚合；
- overview 统计口径（documents/chapters/chunks、无历史时 citation_coverage=null）。

库：tmp_path 上的 SQLite（monkeypatch APP_DB_PATH + init_db）；向量库用替身，不依赖外网。
"""
from __future__ import annotations

import pytest

from app import db
from app.config import get_settings
from app.services import registry_service


# --------------------------------------------------------------------------- #
# 替身向量库
# --------------------------------------------------------------------------- #


class _FakeCollection:
    def __init__(self, metadatas: list[dict]):
        self._metadatas = metadatas

    def get(self, include=None):
        return {"metadatas": self._metadatas}


class _FakeStore:
    def __init__(self, by_collection: dict[str, list[dict]]):
        self._by_collection = {
            name: _FakeCollection(metas) for name, metas in by_collection.items()
        }

    def list_collections(self):
        return list(self._by_collection)

    def get_or_create_collection(self, name):
        return self._by_collection[name]

    def collection_count(self, name):
        return len(self._by_collection[name].get(include=["metadatas"])["metadatas"])


class _FakeEngine:
    def __init__(self, store: _FakeStore):
        self.vector_store = store


@pytest.fixture
def registry_db(tmp_path, monkeypatch):
    db_file = tmp_path / "registry_test.db"
    monkeypatch.setenv("APP_DB_PATH", str(db_file))
    get_settings.cache_clear()
    db.init_db()
    yield db_file
    get_settings.cache_clear()


def _meta(doc_id, filename, section_id=None, section_title=None, **extra):
    meta = {"doc_id": doc_id, "filename": filename, "source": filename}
    if section_id:
        meta.update(
            {
                "section_id": section_id,
                "section_title": section_title or section_id,
                "section_level": 1,
                "char_length": 120,
                "page_start": 2,
                "page_end": 4,
            }
        )
    meta.update(extra)
    return meta


class TestRegistryCrud:
    def test_upsert_and_get(self, registry_db):
        row = registry_service.upsert_document(
            doc_id="doc_01",
            filename="中北大学开设沙滩排球选项课的可行性研究_李士荣.pdf",
            doc_name="中北大学开设沙滩排球选项课的可行性研究",
            size_bytes=343524,
            pages=32,
            chapters=12,
            chunks=268,
            collection="thesis_bge_m3",
        )
        assert row["doc_id"] == "doc_01"
        assert row["file_type"] == "pdf"
        assert row["status"] == "indexed"
        assert row["progress"] == 100

        got = registry_service.get_document("doc_01")
        assert got is not None
        assert got["doc_name"] == "中北大学开设沙滩排球选项课的可行性研究"
        assert got["chapters"] == 12

    def test_upsert_keeps_uploaded_at(self, registry_db):
        first = registry_service.upsert_document(
            doc_id="doc_02", filename="a.md", chunks=3
        )
        second = registry_service.upsert_document(
            doc_id="doc_02", filename="a.md", chunks=5
        )
        assert first["uploaded_at"] == second["uploaded_at"]
        assert second["chunks"] == 5

    def test_list_filters_and_pagination(self, registry_db):
        for i in range(5):
            registry_service.upsert_document(
                doc_id=f"doc_{i:02d}",
                filename=f"paper_{i}.pdf",
                file_type="pdf",
                chunks=i,
                collection="kb",
            )
        page = registry_service.list_documents(page=1, page_size=2)
        assert page["total"] == 5
        assert len(page["items"]) == 2
        # 按文件名模糊搜索
        filtered = registry_service.list_documents(query="paper_3")
        assert filtered["total"] == 1
        assert filtered["items"][0]["doc_id"] == "doc_03"
        # 类型筛选
        by_type = registry_service.list_documents(file_type="pdf")
        assert by_type["total"] == 5
        other = registry_service.list_documents(file_type="docx")
        assert other["total"] == 0


class TestBackfill:
    def test_backfill_idempotent(self, registry_db):
        metas = [
            _meta("doc_10", "论文甲.pdf", "sec_1", "第1章 引言"),
            _meta("doc_10", "论文甲.pdf", "sec_2", "第2章 方法"),
            _meta("doc_10", "论文甲.pdf", "sec_2", "第2章 方法"),
            _meta("doc_11", "论文乙.docx", "sec_1", "第1章 相关工作"),
        ]
        engine = _FakeEngine(_FakeStore({"thesis_bge_m3": metas}))

        first = registry_service.backfill_from_vector_store(engine)
        assert first == 2
        # 二次回填不重复插入
        second = registry_service.backfill_from_vector_store(engine)
        assert second == 0

        listing = registry_service.list_documents()
        assert listing["total"] == 2
        by_id = {r["doc_id"]: r for r in listing["items"]}
        assert by_id["doc_10"]["chunks"] == 3
        assert by_id["doc_10"]["chapters"] == 2
        assert by_id["doc_11"]["file_type"] == "docx"

    def test_overview_stats(self, registry_db):
        metas = [
            _meta("doc_20", "甲.pdf", "sec_1", "第1章"),
            _meta("doc_20", "甲.pdf", "sec_2", "第2章"),
            _meta("doc_21", "乙.pdf", "sec_1", "第1章"),
        ]
        engine = _FakeEngine(_FakeStore({"kb": metas}))
        overview = registry_service.overview(engine)

        assert overview["documents"] == 2
        assert overview["chapters"] == 3
        assert overview["chunks"] == 3
        # 无历史会话：无依据陈述 0，引用覆盖率为 null（前端显示 —）
        assert overview["unsupported_claims"] == 0
        assert overview["citation_coverage"] is None
        assert len(overview["recent_documents"]) <= 5

    def test_aggregate_sections(self, registry_db):
        metas = [
            _meta("doc_30", "甲.pdf", "sec_1", "第1章 引言", char_length=200),
            _meta("doc_30", "甲.pdf", "sec_1", "第1章 引言", char_length=180),
            _meta("doc_30", "甲.pdf", "sec_2", "第2章 方法"),
        ]
        sections = registry_service.aggregate_sections(metas)
        assert len(sections) == 2
        first = next(s for s in sections if s["section_id"] == "sec_1")
        assert first["chunk_count"] == 2
        assert first["char_count"] == 380
        assert first["page_start"] == 2


def _flatten(nodes: list[dict]) -> list[dict]:
    out: list[dict] = []
    for n in nodes:
        out.append(n)
        out.extend(_flatten(n.get("children") or []))
    return out


class TestSectionTreeInference:
    """读侧父子推断：chunk 元数据缺 ``section_parent_id`` 时，按 level + 出现顺序挂父子。"""

    def test_stack_inference_by_explicit_level(self, registry_db):
        # 注意：所有 chunk 元数据都不带 section_parent_id（模拟老 31 篇）
        metas = [
            _meta("doc_x", "甲.pdf", "a", "第1章 引言", section_level=1, page_start=1),
            _meta("doc_x", "甲.pdf", "b", "1.1 背景", section_level=2, page_start=1),
            _meta("doc_x", "甲.pdf", "c", "1.2 方法", section_level=2, page_start=1),
            _meta("doc_x", "甲.pdf", "d", "第2章 相关工作", section_level=1, page_start=2),
        ]
        sections = registry_service.aggregate_sections(metas)
        tree = registry_service.build_section_tree(sections)

        by_id = {n["id"]: n for n in _flatten(tree)}
        assert [n["id"] for n in tree] == ["a", "d"]
        assert by_id["a"]["parent_id"] is None
        assert by_id["d"]["parent_id"] is None
        assert [c["id"] for c in by_id["a"]["children"]] == ["b", "c"]
        assert by_id["b"]["parent_id"] == "a"
        assert by_id["c"]["parent_id"] == "a"
        assert by_id["d"]["children"] == []
        # 显式 level 来自元数据，不标推断
        assert by_id["a"]["level_inferred"] is False

    def test_level_inferred_from_section_path(self, registry_db):
        # level 缺失 → 用 section_path 段数推断；标 level_inferred=true
        metas = [
            _meta("doc_y", "乙.pdf", "p", "第1章", section_level=None,
                  section_path="第1章", page_start=1),
            _meta("doc_y", "乙.pdf", "q", "1.1 背景", section_level=None,
                  section_path="第1章 > 1.1 背景", page_start=1),
        ]
        sections = registry_service.aggregate_sections(metas)
        tree = registry_service.build_section_tree(sections)
        by_id = {n["id"]: n for n in _flatten(tree)}
        assert by_id["p"]["level"] == 1
        assert by_id["q"]["level"] == 2
        assert by_id["q"]["parent_id"] == "p"
        assert by_id["p"]["level_inferred"] is True
        assert by_id["q"]["level_inferred"] is True

    def test_missing_level_and_path_falls_back_top_level(self, registry_db):
        metas = [
            _meta("doc_z", "丙.pdf", "x", "无层级标题", section_level=None,
                  section_path="", page_start=1),
            _meta("doc_z", "丙.pdf", "y", "另一个标题", section_level=None,
                  section_path="", page_start=1),
        ]
        sections = registry_service.aggregate_sections(metas)
        tree = registry_service.build_section_tree(sections)
        assert len(tree) == 2
        for node in tree:
            assert node["level"] == 1
            assert node["parent_id"] is None
            assert node["level_inferred"] is True
