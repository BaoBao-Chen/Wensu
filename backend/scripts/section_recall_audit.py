# -*- coding: utf-8 -*-
"""章节召回率审计：目录条目（gold）vs 已建章节节点（built，来自 Chroma metadata）。

gold 目录条目的来源优先级（每篇取得到的最强来源）：
  1. PDF 内嵌大纲（PyMuPDF ``get_toc``，书签目录）；
  2. PDF 目录页文本（前 12 页内识别"目录 / 目次 / Contents"页，解析带编号或点导引的行）；
  3. OCR 离线 Markdown 目录页（``data/ocr/<doc_id>/`` 下以"目录"开头的页）；
  4. 以上都取不到 → 该篇列入 ``unavailable`` 清单，不计入召回率分母。

口径（判定标准）：
  - 一条 gold 条目算"已建成节点"：归一化后标题与某 built 节点标题一致（精确）；
    归一化不一致时再做子串包含兜底（fuzzy），匹配类型单独记录，不并入精确口径。
  - 归一化：去 LaTeX 公式（``$...$``）、Markdown 井号、前导章节编号（第X章 / X.Y.Z /
    § / 一、）、所有空白与标点，英文小写。
  - 伪板块（摘要 / Abstract / 关键词 / 目录 / 参考文献 / 致谢 / 附录 / 攻读成果 /
    原创性声明等）单独标注，不计入真实章节召回率分母，但在表中列示。

用法（在 backend 目录）::

    python scripts/section_recall_audit.py --out eval/_recall_audit.json
    python scripts/section_recall_audit.py --out eval/_recall_audit.json --md eval/_recall_audit.md
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

# --------------------------------------------------------------------------- #
# 归一化与判定规则
# --------------------------------------------------------------------------- #

_PSEUDO_RE = re.compile(
    r"^(?:摘\s*要|Abstract|ABSTRACT|关\s*键\s*词|Key\s*words|KEY\s*WORDS|"
    r"目\s*录|目\s*次|Contents|CONTENTS|参考文献|References|REFERENCES|"
    r"Bib\w*ograph\w*|致\s*谢|Acknowledg\w*|附\s*录|附件|Appendix|"
    r"攻读[\s\S]{0,12}(?:论文|成果|研究成果)|个人简历|"
    r"Papers?\s+[Pp]ublished\s+during[\s\S]{0,20}|"
    r"[硕士博士学士]学位论文|原创性声明|独创性声明|学位论文使用授权|"
    r"关于学位论文使用权的?说明|作者签名|导师签名|学位论文版权使用授权书)",
    re.IGNORECASE,
)

_CHAPTER_NUM_RE = re.compile(r"^第\s*[一二三四五六七八九十百零〇\d]+\s*[章篇部](?!分)")
_DOTTED_RE = re.compile(r"^(\d{1,2}(?:\.\d{1,2}){0,3})")
_CN_ENUM_RE = re.compile(r"^[一二三四五六七八九十]+\s*[、.]")
_LEADER_RE = re.compile(r"[.．·…]{3,}\s*\d{1,4}\s*$")
_MATH_RE = re.compile(r"\$[^$]*\$")
# 前导编号：第X章 / §1.2 / 1.2.3 / 1、 / 一、
_LEAD_NUM_RE = re.compile(
    r"^(?:第\s*[一二三四五六七八九十百零〇\d]+\s*[章篇部](?!分)\s*[、.．:：]?\s*"
    r"|§\s*|(?:\d{1,2}(?:\.\d{1,2}){0,3})[、.．\s]?\s*"
    r"|[一二三四五六七八九十]+\s*[、.]\s*)"
)
_PUNCT_RE = re.compile(r"[\s\u3000#*_`．.·、，,。；;：:（）()【】\[\]《》\"'“”‘’\-—/]")


_BRACKET_RE = re.compile(r"[\[〔][^\]〕]*[\]〕]")


def normalize_title(raw: str) -> str:
    """标题归一化（去公式 / 引注括号 / 编号 / 空白 / 标点，小写）。"""
    if not raw:
        return ""
    t = _MATH_RE.sub("", raw)
    t = _BRACKET_RE.sub("", t)  # 引注上标 [2][6][16] 之类
    t = _LEAD_NUM_RE.sub("", t)
    t = _PUNCT_RE.sub("", t)
    return t.strip().lower()


def is_pseudo(title: str) -> bool:
    return bool(_PSEUDO_RE.match(title.strip()))


def infer_level(title: str) -> Optional[int]:
    """按编号推断 gold 条目层级；无编号返回 None（顶层兜底记 1）。"""
    t = title.strip()
    if _CHAPTER_NUM_RE.match(t):
        return 1
    m = _DOTTED_RE.match(t)
    if m:
        return min(4, m.group(1).count(".") + 1)
    if _CN_ENUM_RE.match(t):
        return 2
    return None


def strip_leader(line: str) -> str:
    """去掉目录行尾部的点导引 + 页码。"""
    line = line.strip()
    line = re.sub(r"^#{1,6}\s+", "", line)
    line = _LEADER_RE.sub("", line).strip()
    return line


# --------------------------------------------------------------------------- #
# gold 来源
# --------------------------------------------------------------------------- #


def gold_from_outline(pdf_path: Path) -> List[Tuple[int, str]]:
    """PDF 内嵌大纲。"""
    try:
        import fitz
    except ImportError:
        return []
    try:
        doc = fitz.open(pdf_path)
        toc = doc.get_toc() or []
        doc.close()
    except Exception:
        return []
    out: List[Tuple[int, str]] = []
    for level, title, _page in toc:
        title = title.strip()
        if title:
            out.append((min(4, level), title))
    return out


def gold_from_pdf_toc_page(pdf_path: Path) -> List[Tuple[int, str]]:
    """解析 PDF 目录页文本（无内嵌大纲时兜底）。"""
    try:
        import fitz
    except ImportError:
        return []
    try:
        doc = fitz.open(pdf_path)
    except Exception:
        return []
    lines: List[str] = []
    toc_started = False
    collected = 0
    try:
        for pno in range(min(doc.page_count, 12)):
            text = doc[pno].get_text("text") or ""
            page_lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
            if not toc_started:
                head = (page_lines[0] if page_lines else "").strip("# ")
                if head in {"目录", "目次", "Contents", "CONTENTS", "目 录"}:
                    toc_started = True
                    body = page_lines[1:]
                else:
                    continue
            else:
                body = page_lines
            for ln in body:
                stripped = strip_leader(ln)
                if not stripped:
                    continue
                if stripped in {"目录", "目次", "Contents", "CONTENTS"}:
                    continue
                # 目录行必须带编号或点导引；否则视为正文页结束
                if _LEADER_RE.search(ln) or _DOTTED_RE.match(stripped) or _CHAPTER_NUM_RE.match(stripped):
                    lines.append(stripped)
                    collected += 1
                elif collected >= 3:
                    break
            if collected >= 8:
                break
    except Exception:
        lines = []
    finally:
        doc.close()
    out: List[Tuple[int, str]] = []
    for title in lines:
        lvl = infer_level(title) or 1
        out.append((lvl, title))
    return out


def gold_from_ocr(ocr_dir: Path) -> List[Tuple[int, str]]:
    """OCR Markdown 目录页解析。"""
    if not ocr_dir.is_dir():
        return []
    page_files = sorted(ocr_dir.glob("page_*.md"))
    toc_lines: List[str] = []
    toc_found = False
    for pf in page_files:
        raw = pf.read_text(encoding="utf-8", errors="ignore")
        head = raw.splitlines()[0].strip() if raw.splitlines() else ""
        if not toc_found and re.sub(r"^#+\s*", "", head).strip() not in {"目录", "目次", "Contents"}:
            continue
        toc_found = True
        for ln in raw.splitlines()[1:]:
            stripped = strip_leader(ln)
            if not stripped:
                continue
            if stripped in {"目录", "目次"}:
                continue
            if _LEADER_RE.search(ln) or _DOTTED_RE.match(stripped) or _CHAPTER_NUM_RE.match(stripped) or _CN_ENUM_RE.match(stripped):
                toc_lines.append(stripped)
            elif toc_lines:
                break
        if toc_lines:
            break
    out: List[Tuple[int, str]] = []
    for title in toc_lines:
        lvl = infer_level(title) or 1
        out.append((lvl, title))
    return out


# --------------------------------------------------------------------------- #
# built 侧（Chroma）
# --------------------------------------------------------------------------- #


def load_built(collection: str) -> Dict[str, Dict[str, Any]]:
    from app.core.vector_store import ChromaVectorStore

    store = ChromaVectorStore()
    col = store.get_or_create_collection(collection)
    got = col.get(include=["metadatas"])
    built: Dict[str, Dict[str, Any]] = {}
    for meta in got.get("metadatas") or []:
        m = dict(meta or {})
        doc_id = str(m.get("doc_id") or "").strip()
        if not doc_id:
            continue
        entry = built.setdefault(
            doc_id,
            {"filename": str(m.get("filename") or ""), "sections": []},
        )
        sid = str(m.get("section_id") or "").strip()
        if not sid:
            continue
        if any(s["id"] == sid for s in entry["sections"]):
            continue
        entry["sections"].append(
            {
                "id": sid,
                "title": str(m.get("section_title") or ""),
                "level": m.get("section_level"),
                "path": str(m.get("section_path") or ""),
            }
        )
    return built


def classify_branch(filename: str, outline_count: int, pages: int) -> str:
    """分支类型粗分：扫描件 / 学位论文文本层 / 期刊文本层。"""
    if outline_count > 0:
        return "学位论文文本层"
    if pages <= 12:
        return "期刊文本层"
    return "学位论文文本层(无大纲)"


# --------------------------------------------------------------------------- #
# 主流程
# --------------------------------------------------------------------------- #


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--collection", default="thesis_v2_bge_m3")
    ap.add_argument("--corpus", default=str(ROOT / "data" / "corpus" / "theses"))
    ap.add_argument("--ocr", default=str(ROOT / "data" / "ocr"))
    ap.add_argument("--out", default=str(ROOT / "eval" / "_recall_audit.json"))
    ap.add_argument("--md", default="")
    args = ap.parse_args()

    corpus_dir = Path(args.corpus)
    ocr_root = Path(args.ocr)
    built = load_built(args.collection)

    by_filename = {v["filename"]: did for did, v in built.items()}

    rows: List[Dict[str, Any]] = []
    unavailable: List[Dict[str, str]] = []
    missing_samples: List[Dict[str, str]] = []
    miss_level_counter: Counter = Counter()
    gold_level_counter: Counter = Counter()
    gold_real_total = 0
    matched_real_total = 0
    exact_total = 0
    fuzzy_total = 0
    built_total = 0

    for doc_id, entry in sorted(built.items(), key=lambda kv: kv[1]["filename"]):
        filename = entry["filename"]
        sections = entry["sections"]
        built_total += len(sections)
        built_norm: Dict[str, str] = {}
        for s in sections:
            built_norm.setdefault(normalize_title(s["title"]), s["title"])
        built_norm_set = set(built_norm)

        pdf = corpus_dir / filename
        gold: List[Tuple[int, str]] = []
        source = ""
        outline_count = 0
        pages = 0
        if pdf.is_file():
            outline = gold_from_outline(pdf)
            outline_count = len(outline)
            try:
                import fitz
                pages = fitz.open(pdf).page_count
            except Exception:
                pages = 0
            if outline:
                gold, source = outline, "pdf-outline"
            else:
                text_gold = gold_from_pdf_toc_page(pdf)
                if text_gold:
                    gold, source = text_gold, "pdf-toc-page"
        if not gold:
            ocr_gold = gold_from_ocr(ocr_root / doc_id)
            if ocr_gold:
                gold, source = ocr_gold, "ocr-markdown"

        if not gold:
            unavailable.append({"doc_id": doc_id, "filename": filename, "reason": "目录页/内嵌大纲均取不到"})
            rows.append(
                {
                    "doc_id": doc_id,
                    "filename": filename,
                    "branch": "扫描件" if (ocr_root / doc_id).is_dir() else "文本层",
                    "gold_total": None,
                    "gold_real": None,
                    "built_nodes": len(sections),
                    "exact_matched": None,
                    "fuzzy_matched": None,
                    "matched_real": None,
                    "recall_exact": None,
                    "recall_relaxed": None,
                    "source": "unavailable",
                    "missing": [],
                }
            )
            continue

        gold_real = [(lvl, t) for lvl, t in gold if not is_pseudo(t)]
        gold_pseudo = [(lvl, t) for lvl, t in gold if is_pseudo(t)]
        exact_matched = 0
        fuzzy_matched = 0
        missing: List[Dict[str, Any]] = []
        for lvl, title in gold_real:
            norm = normalize_title(title)
            if not norm:
                continue
            gold_level_counter[lvl] += 1
            if norm in built_norm_set:
                exact_matched += 1
                continue
            # fuzzy：子串包含兜底（标题措辞近义 / 脱字时）
            fuzzy = next((bt for bt in built_norm_set if norm and (norm in bt or bt in norm)), None)
            if fuzzy is not None:
                fuzzy_matched += 1
                missing.append({"level": lvl, "gold": title, "status": "fuzzy", "matched": built_norm[fuzzy]})
            else:
                miss_level_counter[lvl] += 1
                missing.append({"level": lvl, "gold": title, "status": "missing"})
                if len(missing_samples) < 20:
                    missing_samples.append({"doc_id": doc_id, "filename": filename, "level": lvl, "gold": title})

        gold_real_total += len(gold_real)
        exact_total = exact_total + exact_matched
        fuzzy_total = fuzzy_total + fuzzy_matched
        matched_real_total += exact_matched + fuzzy_matched
        recall_exact = round(exact_matched / len(gold_real), 4) if gold_real else None
        recall_relaxed = round((exact_matched + fuzzy_matched) / len(gold_real), 4) if gold_real else None
        branch = "扫描件" if (ocr_root / doc_id).is_dir() else classify_branch(filename, outline_count, pages)
        rows.append(
            {
                "doc_id": doc_id,
                "filename": filename,
                "branch": branch,
                "gold_total": len(gold),
                "gold_real": len(gold_real),
                "gold_pseudo": len(gold_pseudo),
                "built_nodes": len(sections),
                "exact_matched": exact_matched,
                "fuzzy_matched": fuzzy_matched,
                "matched_real": exact_matched + fuzzy_matched,
                "recall_exact": recall_exact,
                "recall_relaxed": recall_relaxed,
                "source": source,
                "missing": missing,
            }
        )

    overall = {
        "docs": len(built),
        "docs_with_gold": len(rows) - len(unavailable),
        "built_nodes_total": built_total,
        "gold_real_total": gold_real_total,
        "exact_matched_total": exact_total,
        "fuzzy_matched_total": fuzzy_total,
        "matched_real_total": matched_real_total,
        "recall_exact": round(exact_total / gold_real_total, 4) if gold_real_total else None,
        "recall_relaxed": round(matched_real_total / gold_real_total, 4) if gold_real_total else None,
        "gold_by_level": dict(sorted(gold_level_counter.items())),
        "missing_by_level": dict(sorted(miss_level_counter.items())),
    }

    result = {"overall": overall, "rows": rows, "unavailable": unavailable, "missing_samples": missing_samples}
    Path(args.out).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(overall, ensure_ascii=False, indent=2))
    print(f"\nunavailable: {len(unavailable)}")
    for u in unavailable:
        print("  -", u["doc_id"], u["filename"])
    print(f"\nwritten: {args.out}")

    if args.md:
        lines = ["| 篇名 | 分支 | 目录条目 | 真实章节 | 已建节点 | 召回(真实) | 来源 |",
                 "|---|---|---:|---:|---:|---:|---|"]
        for r in rows:
            recall = "—" if r["recall_relaxed"] is None else f"{r['recall_relaxed']:.1%}"
            lines.append(
                f"| {r['filename']} | {r['branch']} | {r['gold_total'] if r['gold_total'] is not None else '—'} "
                f"| {r['gold_real'] if r['gold_real'] is not None else '—'} | {r['built_nodes']} | {recall} | {r['source']} |"
            )
        Path(args.md).write_text("\n".join(lines), encoding="utf-8")
        print(f"written: {args.md}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
