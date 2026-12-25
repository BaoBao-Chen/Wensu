"""扫描件 chunk → OCR 页 的页码映射校验（自动化，替代人工抽检）

判据（两级）：
1. **页内命中**：chunk 正文前 40 个有效字符（去空白、去 LaTeX 标记）必须能在
   ``page_{page_start}.md`` 或 ``page_{page_end}.md`` 里找到 → 说明 chunk 的
   ``page`` 元数据确实指向它自己所在的物理页；
2. **页外不串**：同一段文字不应在"该页 ± 0"之外的其他页出现（若在其他页也出现，
   说明这段是跨页重复的页眉/表头，不构成错位，单独计数说明）。

只读脚本：不写向量库、不改 OCR 产物。

用法：
    python scripts/verify_ocr_chunk_pages.py                 # 4 篇扫描件
    python scripts/verify_ocr_chunk_pages.py --samples 30    # 每篇抽 30 块
"""
from __future__ import annotations

import argparse
import hashlib
import json
import random
import re
import sys
from pathlib import Path
from typing import Dict, List

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

from app.config import get_settings  # noqa: E402
from app.core.document_loader import DocumentLoader  # noqa: E402
from app.core.sectionizer import chunk_document  # noqa: E402

CORPUS = ROOT / "data" / "corpus" / "theses"


def _norm(text: str) -> str:
    """归一化：去空白、去 LaTeX 的 $ 与花括号、去 HTML 标签与表格竖线、统一全角标点。

    去 HTML 标签与 ``|`` 是因为 OCR 原始页文件里表格是 ``<table><td>``，
    而 chunk 文本里表格已被转成 Markdown 管道表；两边都去掉结构符号后
    比较的是"同样一段文字是否出现在这一页"，而不是"格式是否一致"。
    """
    t = re.sub(r"<[^>]+>", "", text)
    t = re.sub(r"[\s\u3000]+", "", t)
    t = t.replace("$", "").replace("{", "").replace("}", "").replace("|", "")
    t = t.replace("，", ",").replace("：", ":").replace("（", "(").replace("）", ")")
    return t


def _page_texts(ocr_dir: Path) -> Dict[int, str]:
    out: Dict[int, str] = {}
    for f in ocr_dir.glob("page_*.md"):
        m = re.match(r"page_(\d+)\.md$", f.name)
        if m:
            out[int(m.group(1))] = _norm(f.read_text(encoding="utf-8", errors="replace"))
    return out


def _probes(chunk_text: str, overlap: int) -> List[str]:
    """生成用于页内匹配的探针。

    注意两个真实难点，不处理会误判成"页码错位"：
    1. **窗口重叠**：切块会把上一块的尾部 ``overlap`` 个字符拼到下一块开头，
       这段文字物理上属于**上一页**，直接拿块首去本页找必然落空 →
       从 ``overlap`` 之后再取探针（首探针仍保留，只用于统计）；
    2. **跨页块**：40 字探针可能横跨两页边界，两页都不会完整包含 →
       再取 24 / 12 字的短探针兜底。
    """
    base = re.sub(r"^[|#\->*\s]+", "", _norm(chunk_text))
    probes = [base[:40]] if len(base) >= 8 else []
    tail = base[overlap:] if len(base) > overlap + 8 else ""
    for n in (40, 24, 12):
        if len(tail) >= n:
            probes.append(tail[:n])
    return [p for p in probes if len(p) >= 8]


def main() -> int:
    ap = argparse.ArgumentParser(description="扫描件 chunk 页码映射校验")
    ap.add_argument("--samples", type=int, default=25, help="每篇抽样块数（0=全量）")
    ap.add_argument("--seed", type=int, default=20261225)
    ap.add_argument("--json", default="")
    args = ap.parse_args()

    settings = get_settings()
    ocr_root = Path(settings.ocr_dir)
    loader = DocumentLoader()
    rng = random.Random(args.seed)
    report: List[dict] = []

    for pdf in sorted(CORPUS.glob("*.pdf")):
        doc_id = hashlib.md5(str(pdf.absolute()).encode("utf-8")).hexdigest()[:12]
        ocr_dir = ocr_root / doc_id
        if not ocr_dir.is_dir():
            continue  # 只有扫描件有 OCR 产物
        pages = _page_texts(ocr_dir)
        doc = loader.load(pdf)
        chunks = chunk_document(doc, doc_id=doc_id, window=settings.chunk_size,
                                overlap=settings.chunk_overlap)
        pool = list(chunks)
        if args.samples and len(pool) > args.samples:
            pool = rng.sample(pool, args.samples)

        checked = hit = cross_page = overlap_only = 0
        misses: List[dict] = []
        for c in pool:
            probes = _probes(c.text, settings.chunk_overlap)
            if not probes:
                continue
            checked += 1
            ps = int(c.metadata.get("page_start") or c.metadata.get("page") or 0)
            pe = int(c.metadata.get("page_end") or ps)
            win = range(max(1, ps), pe + 1)
            hit_idx = None
            for i, probe in enumerate(probes):
                if any(probe in pages.get(p, "") for p in win):
                    hit_idx = i
                    break
            if hit_idx is not None:
                hit += 1
                if hit_idx > 0:
                    overlap_only += 1  # 块首是上一块的重叠尾巴，跳过 overlap 后才命中
                probe = probes[hit_idx]
                if any(probe in txt for p, txt in pages.items() if p not in win):
                    cross_page += 1
            else:
                misses.append(
                    {
                        "chunk_id": c.chunk_id,
                        "page_start": ps,
                        "page_end": pe,
                        "section_path": c.metadata.get("section_path"),
                        "probe": probes[0],
                    }
                )

        rate = round(hit / checked, 4) if checked else 0.0
        row = {
            "doc_id": doc_id,
            "file": pdf.name,
            "chunks_total": len(chunks),
            "chunks_checked": checked,
            "page_hit": hit,
            "page_hit_ratio": rate,
            "overlap_prefix_only": overlap_only,
            "also_on_other_pages": cross_page,
            "misses": misses[:10],
        }
        report.append(row)
        print(
            f"{pdf.name[:30]:32s} chunks={len(chunks):4d} 抽检={checked:3d} "
            f"页内命中={hit:3d}（{rate:.2%}） 其中重叠前缀={overlap_only} "
            f"跨页重复={cross_page} 未命中={len(misses)}"
        )

    overall_checked = sum(r["chunks_checked"] for r in report)
    overall_hit = sum(r["page_hit"] for r in report)
    summary = {
        "documents": len(report),
        "chunks_checked": overall_checked,
        "page_hit": overall_hit,
        "page_hit_ratio": round(overall_hit / overall_checked, 4) if overall_checked else 0.0,
        "documents_detail": report,
    }
    print(
        f"\n合计：{len(report)} 篇 / 抽检 {overall_checked} 块 / 页内命中 {overall_hit}"
        f"（{summary['page_hit_ratio']:.2%}）"
    )
    if args.json:
        Path(args.json).write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"已写入 {args.json}")
    return 0 if summary["page_hit_ratio"] >= 0.98 else 1


if __name__ == "__main__":
    raise SystemExit(main())