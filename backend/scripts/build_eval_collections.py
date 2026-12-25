"""为 E4/E5 建对照知识库（阶段4）

两个派生库（都复用 ``scripts/import_samples.py`` 的 doc_id 归集逻辑，
保证与线上库同样的本地真实学位论文语料、同样的 doc_id 映射）：

- ``thesis_bge_m3_c800``：同一 bge-m3(1024)，只把切片窗口 500 → 800（E4 chunk_size 消融）
- ``thesis_qwen3``：换 ``Qwen/Qwen3-Embedding-8B``(4096)，切片参数同线上（E5 嵌入对比）

用法::

    python scripts/build_eval_collections.py --what c800
    python scripts/build_eval_collections.py --what qwen3
    python scripts/build_eval_collections.py --what c800,qwen3

注意：环境变量必须在 ``import app.*`` 之前设置（本脚本按此顺序处理），
且这两条命令各自独立进程运行，不影响正在跑的服务。
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

DEFAULT_SAMPLES = str(ROOT / "data" / "corpus" / "theses")


def _ingest(collection: str, samples_dir: str) -> None:
    """按 mixed 口径（优先 PDF，缺失回落 DOCX）入库"""
    from app.config import get_settings

    get_settings.cache_clear()

    sys.path.insert(0, str(ROOT / "scripts"))
    from import_samples import _collect_samples, _pick, _describe  # 复用归集逻辑
    from app.core.rag_engine import RAGEngine

    settings = get_settings()
    print(
        f"[{collection}] embedding={settings.embedding_model} dim={settings.embedding_dimension} "
        f"chunk={settings.chunk_size}/{settings.chunk_overlap}"
    )

    grouped = _collect_samples(Path(samples_dir))
    picked = _pick(grouped, "mixed")
    engine = RAGEngine()
    engine.vector_store.delete_collection(collection)
    print(f"[{collection}] 已清空旧 collection")

    total = 0
    for code, path in picked:
        stats = _describe(path, code) or {}
        meta = {
            "doc_id": code,
            "doc_code": code,
            "title": path.stem,
            "source_format": path.suffix.lstrip("."),
            "sample_set": "real_thesis",
            "page_count": str(stats.get("page_count", 0)),
            "page_count_estimated": "true" if stats else "false",
        }
        result = engine.ingest_file(path, collection=collection, metadata=meta)
        status = "OK" if result.success else f"FAIL {result.error}"
        print(f"  {code} {path.name} -> {result.num_chunks} chunks [{status}]")
        total += result.num_chunks
    print(f"[{collection}] 合计 {total} chunks")


def main() -> int:
    ap = argparse.ArgumentParser(description="建 E4/E5 对照知识库")
    ap.add_argument("--what", default="c800", help="c800 / qwen3，逗号分隔")
    ap.add_argument("--samples-dir", default=DEFAULT_SAMPLES)
    args = ap.parse_args()

    todo = [x.strip().lower() for x in args.what.split(",") if x.strip()]
    if "c800" in todo:
        os.environ["CHUNK_SIZE"] = "800"
        os.environ["CHUNK_OVERLAP"] = "50"
        _ingest("thesis_bge_m3_c800", args.samples_dir)
    if "qwen3" in todo:
        os.environ["EMBEDDING_MODEL"] = "Qwen/Qwen3-Embedding-8B"
        os.environ["EMBEDDING_DIMENSION"] = "4096"
        os.environ["CHUNK_SIZE"] = "500"
        os.environ["CHUNK_OVERLAP"] = "50"
        _ingest("thesis_qwen3", args.samples_dir)
    return 0


if __name__ == "__main__":
    sys.exit(main())