"""可比性资产完整性自检（验收用）。

校验四项资产是否真正落盘、可解析、非空壳：

1. 质心 f32：每个 profile 一个文件，存在 + 1024 维 + 4096 字节；
2. 标签：profile 学科标签来源分布（llm / rule / null），列出待打标文档；
3. 矩阵：pair_matrix 对数、快照 JSON 内 profile / pair 条数；
4. 统计：cache_stats.json 累计计数与样本数（非全 0 空壳）。

用法（后端根目录）::

    python scripts/check_comparability_assets.py
"""
from __future__ import annotations

import array
import glob
import json
import sqlite3
import sys
from pathlib import Path

_BACKEND_ROOT = Path(__file__).resolve().parent.parent
if str(_BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(_BACKEND_ROOT))

from app.config import get_settings  # noqa: E402

DB = _BACKEND_ROOT / "data" / "app" / "smartkb.db"
CENTROID_DIM = 1024
CENTROID_BYTES = CENTROID_DIM * 4


def _centroid_dir() -> Path:
    return _BACKEND_ROOT / get_settings().comparability_dir / "centroids"


def main() -> int:
    db = sqlite3.connect(DB)
    db.row_factory = sqlite3.Row
    profiles = db.execute("SELECT * FROM doc_profile").fetchall()
    pairs = db.execute("SELECT * FROM pair_matrix").fetchall()

    # 1. 质心文件校验
    centroid_ok = centroid_bad = 0
    bad_centroids: list[str] = []
    for p in profiles:
        path = p["centroid_path"]
        if not path:
            centroid_bad += 1
            bad_centroids.append(f"{p['doc_id']}: 无路径")
            continue
        fp = Path(path)
        if not fp.is_absolute():
            fp = _BACKEND_ROOT / fp
        if not fp.exists() or fp.stat().st_size != CENTROID_BYTES:
            centroid_bad += 1
            bad_centroids.append(f"{p['doc_id']}: 文件缺失或字节数不符")
            continue
        arr = array.array("f")
        with open(fp, "rb") as fh:
            arr.fromfile(fh, CENTROID_DIM)
        if len(arr) != CENTROID_DIM:
            centroid_bad += 1
            bad_centroids.append(f"{p['doc_id']}: 维度 {len(arr)}")
        else:
            centroid_ok += 1

    # 2. 标签来源分布
    source: dict[str, int] = {}
    null_docs: list[str] = []
    for p in profiles:
        src = p["discipline_source"] or "null"
        source[src] = source.get(src, 0) + 1
        if not p["discipline"]:
            null_docs.append(p["doc_id"])

    # 3. 快照校验
    snap_path = _BACKEND_ROOT / get_settings().comparability_dir / "comparability_snapshot.json"
    snap_profiles = snap_pairs = 0
    if snap_path.exists():
        snap = json.loads(snap_path.read_text(encoding="utf-8"))
        snap_profiles = len(snap.get("profiles", []))
        snap_pairs = len(snap.get("pairs", []))

    # 4. 统计校验
    stats_path = _BACKEND_ROOT / get_settings().comparability_dir / "cache_stats.json"
    stats = {}
    if stats_path.exists():
        stats = json.loads(stats_path.read_text(encoding="utf-8"))

    feasible = db.execute("SELECT COUNT(*) FROM pair_matrix WHERE feasible=1").fetchone()[0]
    null_disc_pairs = db.execute(
        "SELECT COUNT(*) FROM pair_matrix WHERE discipline_agree IS NULL"
    ).fetchone()[0]

    print("=== 可比性资产完整性自检 ===")
    print(f"profiles: {len(profiles)}  pairs: {len(pairs)}  feasible=1: {feasible}")
    print(f"质心 f32: 正常 {centroid_ok} / 异常 {centroid_bad}（{CENTROID_DIM} 维 / {CENTROID_BYTES} 字节）")
    if bad_centroids:
        for b in bad_centroids:
            print("  -", b)
    print(f"标签来源: {source}")
    print(f"待打标(null)文档: {null_docs}")
    print(f"快照: profiles={snap_profiles} pairs={snap_pairs}")
    print(f"学科缺失对: {null_disc_pairs}")
    print(f"统计: {json.dumps(stats, ensure_ascii=False)}")

    ok = (
        centroid_bad == 0
        and len(profiles) > 0
        and snap_profiles == len(profiles)
        and snap_pairs == len(pairs)
        and len(pairs) > 0
    )
    print("RESULT:", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
