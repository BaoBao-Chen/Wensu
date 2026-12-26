# -*- coding: utf-8 -*-
"""P7 补题脚本：为「文档专属」与「方法过程」两类补充评测题。

流程（幂等、可断点续跑）：
1. 从真实 collection ``thesis_v2_bge_m3`` 读取 chunk（含 filename / page /
   section_id / section_title / section_path 等元数据），按 文档+页 汇总原文；
2. 用 ``LLM_*`` 配置（deepseek-flash，chat 协议）基于真实 chunk 文本生成候选题；
3. gold 片段**逐字命中校验**：归一化空白/换行后，gold_snippet 必须是该文档指定页
   原文的连续子串（不做同义改写、不跨页拼接）；不通过即丢弃并记录原因；
4. 与既有 193 题做字符 trigram Jaccard 查重，同事实换问法也判重；
5. 落盘新增题与 gold 映射，可选合并出全量文件（原 193 文件不改）。

用法（在 backend/ 目录下）::

    python -m eval.p7_gen_questions.py                 # 补齐两类目标题数
    python -m eval.p7_gen_questions.py --max-attempts 60
    python -m eval.p7_gen_questions.py --no-merge

只读取 app/ 下既有模块，不修改 app/ 任何代码；不重建索引、不动语料原件。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.config import get_settings  # noqa: E402
from app.core.vector_store import ChromaVectorStore  # noqa: E402

# --------------------------------------------------------------------------- #
# 路径与常量
# --------------------------------------------------------------------------- #
COLLECTION = "thesis_v2_bge_m3"
DATASET_DIR = ROOT / "eval" / "datasets"
QA_ALL = DATASET_DIR / "eval_qa_all.jsonl"
GOLD_ALL = DATASET_DIR / "gold_chunks_all.jsonl"
QA_EXTRA = DATASET_DIR / "eval_qa_extra_p7.jsonl"
GOLD_EXTRA = DATASET_DIR / "gold_chunks_extra_p7.jsonl"
WORK_DIR = DATASET_DIR / "_p7_work"
CANDIDATES_FILE = WORK_DIR / "p7_candidates.jsonl"
REJECTED_FILE = WORK_DIR / "p7_rejected.jsonl"
STATS_FILE = WORK_DIR / "p7_stats.json"
QA_MERGED = DATASET_DIR / "eval_qa_all_223.jsonl"
GOLD_MERGED = DATASET_DIR / "gold_chunks_all_223.jsonl"

# 计价口径（元 / 百万 tokens），与 eval/judge_clients.py 保持一致
INPUT_PRICE_PER_M = 2.0
OUTPUT_PRICE_PER_M = 8.0
COST_STOP_CNY = 2.0  # 累计费用超 2 元先停下报数

BUCKETS: Dict[str, Dict[str, Any]] = {
    "specific": {
        "type": "single_doc_specific",
        "type_cn": "文档专属题",
        "id_prefix": "P7-S",
        "target": 15,
        "definition": (
            "你是论文评测集出题专家。本题型为【文档专属题】：只依赖这一篇论文特有"
            "的具体事实或结论（如特定型号的芯片/材料/试剂、调查样本与学校、实验"
            "对象、具体数据、本文独有的结论归纳）；这些事实在别的论文里查不到，"
            "不是跨文档通用常识；不要出成研究方法/步骤流程题。"
        ),
        "ask_hint": "提问指向本文特有的具体事实（哪家/哪款/哪种/什么/多少/哪几类）。",
    },
    "process": {
        "type": "single_doc_process",
        "type_cn": "单文档方法过程题",
        "id_prefix": "P7-P",
        "target": 15,
        "definition": (
            "你是论文评测集出题专家。本题型为【方法过程题】：询问研究步骤、实验"
            "流程、数据处理方法、技术路线、系统/模型组成、方法分类、软件平台与"
            "控制策略等过程性内容，即问研究“怎么做、怎么分析、怎么实现”。"
            "不要出成单纯的数值/事实记忆题；不要出成作者个人履历/经历时间线；"
            "不要出成概念名词的定义或名词解释。"
        ),
        "ask_hint": "提问指向研究方法、步骤、流程、组成、分类、平台或策略。",
    },
}

# 既有两类题已覆盖的文档（避免新题再挤同一篇；仅做排序偏好，不硬性禁止）
EXISTING_TARGET_DOCS = {
    "b9f6984397e5", "4556c3ac35cb", "dcc566739fc2", "fa6512869e40",
}

JACCARD_DUP_THRESHOLD = 0.50   # 问题 trigram Jaccard 阈值
KEYWORD_JACCARD_DUP = 0.50     # 同文档关键词集合 Jaccard 阈值


# --------------------------------------------------------------------------- #
# 文本工具
# --------------------------------------------------------------------------- #
def norm_ws(text: Any) -> str:
    """归一化空白与换行：连续空白压成单空格，去首尾。"""
    return re.sub(r"\s+", " ", str(text or "")).strip()


def norm_compact(text: Any) -> str:
    """去掉全部空白后小写（用于容忍 OCR 插空格的兜底匹配）。"""
    return re.sub(r"\s+", "", str(text or "")).lower()


def trigram_set(text: str) -> set:
    t = norm_compact(text)
    if len(t) < 3:
        return {t} if t else set()
    return {t[i : i + 3] for i in range(len(t) - 2)}


def jaccard(a: set, b: set) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def load_jsonl(path: Path) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    if not path.exists():
        return rows
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            rows.append(json.loads(line))
    return rows


def dump_jsonl(path: Path, rows: List[Dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as fp:
        for row in rows:
            fp.write(json.dumps(row, ensure_ascii=False) + "\n")


# --------------------------------------------------------------------------- #
# 语料读取
# --------------------------------------------------------------------------- #
def load_corpus() -> Tuple[List[Dict[str, Any]], Dict[str, Dict[str, str]]]:
    """从 collection 读取全部 chunk；返回 chunk 列表与 doc->page->原文文本。"""
    store = ChromaVectorStore()
    col = store.get_or_create_collection(COLLECTION)
    got = col.get(include=["documents", "metadatas"])
    chunks: List[Dict[str, Any]] = []
    page_texts: Dict[str, Dict[str, List[str]]] = defaultdict(lambda: defaultdict(list))

    for cid, text, meta in zip(
        got.get("ids") or [], got.get("documents") or [], got.get("metadatas") or []
    ):
        m = dict(meta or {})
        doc_id = str(m.get("doc_id") or "")
        page = m.get("page")
        if page is None:
            page = m.get("page_start")
        page_key = str(page)
        rec = {
            "chunk_id": cid,
            "doc_id": doc_id,
            "filename": str(m.get("filename") or ""),
            "page": page,
            "section_id": str(m.get("section_id") or ""),
            "section_title": str(m.get("section_title") or ""),
            "section_path": str(m.get("section_path") or ""),
            "text": text or "",
        }
        chunks.append(rec)
        page_texts[doc_id][page_key].append(text or "")

    page_text_joined: Dict[str, Dict[str, str]] = {}
    for doc, pages in page_texts.items():
        page_text_joined[doc] = {p: "\n".join(ts) for p, ts in pages.items()}
    return chunks, page_text_joined


BAD_SECTION_PAT = re.compile(
    r"摘\s*要|Abstract|参考文献|参\s*考\s*文\s*献|致\s*谢|攻读硕士|攻读学位|"
    r"作者简介|发表论文|研究成果|Abstract"
)


def chunk_is_good(text: str, section_title: str = "") -> Tuple[bool, str]:
    if BAD_SECTION_PAT.search(section_title or ""):
        return False, "bad_section"
    if len(text) < 60:
        return False, "too_short"
    cjk = len(re.findall(r"[\u4e00-\u9fff]", text))
    if cjk < 40:
        return False, "low_cjk"
    if text.count("|") > 2:
        return False, "table_heavy"
    digit_like = len(re.findall(r"[0-9０-９%．.]", text))
    if digit_like / max(1, len(text)) > 0.35:
        return False, "digit_heavy"
    return True, ""


# --------------------------------------------------------------------------- #
# LLM 生成
# --------------------------------------------------------------------------- #
PROMPT_USER = """【文档】《{filename}》（第 {page} 页，章节：{section_title}）
【原文片段】
<<<
{text}
>>>

请基于以上原文片段出一道【{type_cn}】。要求：
1. {ask_hint}
2. gold_snippet 必须是原文片段中**连续的一段原文**，逐字复制，不得改写、增删字、
   不得跨句拼接；长度 8~60 字；
3. gold_answer 是依据片段给出的简短答案，不超过 60 字；
4. keywords 给 1~3 个最关键的检索词；
5. 只输出一行 JSON，不要解释：
{{"question":"...","gold_answer":"...","gold_snippet":"...","keywords":["..."]}}"""


def parse_llm_json(content: str) -> Optional[Dict[str, Any]]:
    if not content:
        return None
    text = content.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if fence:
        text = fence.group(1).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return None


def _one_chat(
    client: Any, settings: Any, messages: List[Dict[str, str]]
) -> Tuple[str, Optional[str], Dict[str, int]]:
    resp = client.chat.completions.create(
        model=settings.llm_model,
        messages=messages,
        temperature=settings.llm_temperature,
        max_tokens=2048,  # deepseek-flash 带推理，max_tokens 过小会被 reasoning 吃光导致正文空
        response_format={"type": "json_object"},
    )
    usage = resp.usage
    finish = getattr(resp.choices[0], "finish_reason", None)
    content = resp.choices[0].message.content or ""
    details = getattr(usage, "completion_tokens_details", None)
    reasoning = getattr(details, "reasoning_tokens", 0) or 0 if details else 0
    usage_dict = {
        "prompt_tokens": getattr(usage, "prompt_tokens", 0) or 0,
        "completion_tokens": getattr(usage, "completion_tokens", 0) or 0,
        "total_tokens": getattr(usage, "total_tokens", 0) or 0,
        "reasoning_tokens": reasoning,
    }
    return content, finish, usage_dict


def _merge_usage(a: Dict[str, int], b: Dict[str, int]) -> Dict[str, int]:
    return {k: a.get(k, 0) + b.get(k, 0) for k in
            ("prompt_tokens", "completion_tokens", "total_tokens", "reasoning_tokens")}


def llm_generate(
    client: Any, settings: Any, bucket: str, chunk: Dict[str, Any], text: str
) -> Tuple[Optional[Dict[str, Any]], Dict[str, int], str]:
    """返回 (候选, usage, 状态)；状态 ok / invalid_generation / parse_error。

    deepseek-flash 带推理：正文为空或 finish_reason=length 判 invalid_generation，
    内部重试一次。
    """
    spec = BUCKETS[bucket]
    messages = [
        {"role": "system", "content": spec["definition"]},
        {
            "role": "user",
            "content": PROMPT_USER.format(
                filename=chunk["filename"],
                page=chunk["page"],
                section_title=chunk["section_title"] or chunk["section_path"],
                text=text[:1400],
                type_cn=spec["type_cn"],
                ask_hint=spec["ask_hint"],
            ),
        },
    ]
    content, finish, usage = _one_chat(client, settings, messages)
    if not content.strip() or finish == "length":
        # 空正文 / 截断：重试一次
        content, finish, usage2 = _one_chat(client, settings, messages)
        usage = _merge_usage(usage, usage2)
        if not content.strip() or finish == "length":
            return None, usage, "invalid_generation"
    cand = parse_llm_json(content)
    if cand is None:
        return None, usage, "parse_error"
    return cand, usage, "ok"


# --------------------------------------------------------------------------- #
# 校验
# --------------------------------------------------------------------------- #
def verify_verbatim(
    snippet: str, doc_id: str, page_key: str, page_texts: Dict[str, Dict[str, str]]
) -> Tuple[bool, str]:
    """gold_snippet 逐字命中该页原文；返回 (是否通过, 匹配口径)。"""
    if doc_id not in page_texts or page_key not in page_texts[doc_id]:
        return False, "missing_page"
    page_raw = page_texts[doc_id][page_key]
    if not norm_ws(snippet):
        return False, "empty_snippet"
    if norm_ws(snippet) in norm_ws(page_raw):
        return True, "whitespace_norm"
    if norm_compact(snippet) in norm_compact(page_raw):
        return True, "compact_fallback"
    return False, "not_verbatim"


def is_dup(
    question: str,
    keywords: List[str],
    doc_id: str,
    existing: List[Dict[str, Any]],
    accepted: List[Dict[str, Any]],
) -> Tuple[bool, str]:
    q_tri = trigram_set(question)
    kw_norm = {norm_compact(k) for k in keywords if norm_compact(k)}
    for ref in existing + accepted:
        ref_tri = trigram_set(ref.get("question", ""))
        jac = jaccard(q_tri, ref_tri)
        if jac >= JACCARD_DUP_THRESHOLD:
            return True, f"question_jaccard={jac:.2f} vs {ref.get('id')}"
        ref_kw = {norm_compact(k) for k in ref.get("gold_answer_keywords", [])}
        if ref.get("gold_doc_ids") and doc_id in ref["gold_doc_ids"]:
            if kw_norm and ref_kw:
                kj = jaccard(kw_norm, ref_kw)
                if kj >= KEYWORD_JACCARD_DUP:
                    return True, f"keyword_jaccard={kj:.2f} vs {ref.get('id')}"
    return False, ""


# --------------------------------------------------------------------------- #
# 记录构建
# --------------------------------------------------------------------------- #
def build_records(
    bucket: str, seq: int, chunk: Dict[str, Any], cand: Dict[str, Any], snippet: str
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    spec = BUCKETS[bucket]
    qid = f"{spec['id_prefix']}{seq:02d}"
    doc_id = chunk["doc_id"]
    keywords = [str(k) for k in (cand.get("keywords") or []) if str(k).strip()][:3]
    section_id = chunk["section_id"]
    evidence = {
        "doc_id": doc_id,
        "chunk_id": chunk["chunk_id"],
        "page": chunk["page"],
        "section_id": section_id,
        "section_title": chunk["section_title"],
        "section_path": chunk["section_path"],
        "snippet": snippet,
        "keywords": keywords,
    }
    qa_row = {
        "id": qid,
        "type": spec["type"],
        "type_cn": spec["type_cn"],
        "answerable": True,
        "question": str(cand.get("question", "")).strip(),
        "gold_answer": str(cand.get("gold_answer", "")).strip()[:60],
        "gold_answer_keywords": keywords,
        "gold_doc_ids": [doc_id],
        "gold_sections": [chunk["section_title"]] if chunk["section_title"] else [],
        "gold_evidence": [evidence],
        "source": "p7_llm_generated",
    }
    gold_row = {
        "id": qid,
        "type": spec["type"],
        "answerable": True,
        "question": qa_row["question"],
        "gold_doc_ids": [doc_id],
        "gold_sections": qa_row["gold_sections"],
        "gold_section_ids": [section_id] if section_id else [],
        "gold_section_keys": [f"{doc_id}::{section_id}"] if section_id else [],
        "gold_chunk_ids": [chunk["chunk_id"]],
        "gold_evidence": [evidence],
        "gold_answer": qa_row["gold_answer"],
        "gold_answer_keywords": keywords,
        "method": "direct_chunk_id_from_real_collection",
        "remap": {"section": None, "chunk": None},
    }
    return qa_row, gold_row


# --------------------------------------------------------------------------- #
# 主流程
# --------------------------------------------------------------------------- #
def main() -> int:
    ap = argparse.ArgumentParser(description="P7 补题与 gold 逐字命中校验")
    ap.add_argument("--specific-target", type=int, default=BUCKETS["specific"]["target"])
    ap.add_argument("--process-target", type=int, default=BUCKETS["process"]["target"])
    ap.add_argument("--max-attempts", type=int, default=60, help="每类最多调用 LLM 的候选轮次")
    ap.add_argument("--no-merge", action="store_true", help="不产出合并全量文件")
    args = ap.parse_args()

    WORK_DIR.mkdir(parents=True, exist_ok=True)
    settings = get_settings()

    # 既有 193 题（查重基准；只读，不改）
    existing_qa = load_jsonl(QA_ALL)
    existing_gold = load_jsonl(GOLD_ALL)
    existing_ids = {r["id"] for r in existing_qa}

    # 续跑：已落盘的新增题直接载入（master 列表）
    out_qa = load_jsonl(QA_EXTRA)
    out_gold = load_jsonl(GOLD_EXTRA)
    accepted_by_bucket: Dict[str, List[Dict[str, Any]]] = {
        b: [r for r in out_qa if r["type"] == BUCKETS[b]["type"]]
        for b in BUCKETS
    }
    # 已处理过的 chunk（断点续跑时不再重复调用）：已接受 + 此前被拒绝的
    done_chunks: set = {r["gold_evidence"][0]["chunk_id"] for r in out_qa}
    prev_rejected = load_jsonl(REJECTED_FILE)
    for r in prev_rejected:
        if r.get("chunk_id"):
            done_chunks.add(r["chunk_id"])

    chunks, page_texts = load_corpus()

    # 候选 chunk 排队：既有两类题覆盖的文档排后面；按文档名、chunk 顺序稳定排列
    by_doc: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for c in chunks:
        good, _ = chunk_is_good(c["text"], c["section_title"])
        if good:
            by_doc[c["doc_id"]].append(c)
    # 已被接受题占用的文档排后；优先从未用过的文档选题，保证覆盖面
    used_docs = {r["gold_doc_ids"][0] for r in out_qa if r.get("gold_doc_ids")}
    doc_ids = sorted(
        by_doc.keys(),
        key=lambda d: (d in used_docs, d in EXISTING_TARGET_DOCS, by_doc[d][0]["filename"]),
    )

    prev_stats_dict: Dict[str, Any] = {}
    if STATS_FILE.exists():
        try:
            prev_stats_dict = json.loads(STATS_FILE.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            prev_stats_dict = {}
    prev_tokens = prev_stats_dict.get("tokens", {})
    stats: Dict[str, Any] = {
        "collection": COLLECTION,
        "model": settings.llm_model,
        "base_url": settings.llm_base_url,
        "buckets": {},
        "tokens": {
            "prompt_tokens": prev_tokens.get("prompt_tokens", 0),
            "completion_tokens": prev_tokens.get("completion_tokens", 0),
            "total_tokens": prev_tokens.get("total_tokens", 0),
            "reasoning_tokens": prev_tokens.get("reasoning_tokens", 0),
        },
        "cost_cny": prev_stats_dict.get("cost_cny", 0.0),
        "dedup": {"existing_count": len(existing_qa),
                  "dup_rejected": prev_stats_dict.get("dedup", {}).get("dup_rejected", 0)},
    }
    rejected_rows: List[Dict[str, Any]] = list(prev_rejected)
    candidate_rows: List[Dict[str, Any]] = load_jsonl(CANDIDATES_FILE)

    from openai import OpenAI  # noqa: E402
    client = OpenAI(
        api_key=settings.llm_api_key,
        base_url=settings.llm_base_url,
        timeout=60.0,
    )

    targets = {"specific": args.specific_target, "process": args.process_target}
    DOC_CAP = 1  # 每篇文档在本批最多出 1 题，保证覆盖面

    for bucket, target in targets.items():
        spec = BUCKETS[bucket]
        accepted = accepted_by_bucket[bucket]
        need = max(0, target - len(accepted))
        bstat: Dict[str, Any] = {
            "target_extra": target,
            "already_accepted": len(accepted),
            "accepted_new": 0,
            "attempted": 0,
            "rejected": Counter(),
            "accepted_by_doc": Counter(),
        }
        if need == 0:
            stats["buckets"][bucket] = bstat
            continue

        seq = max(
            [int(re.match(rf"{spec['id_prefix']}(\d+)$", r["id"]).group(1))
             for r in accepted if re.match(rf"{spec['id_prefix']}\d+$", r["id"])]
            or [0]
        )
        attempts = 0
        queue_exhausted = False

        while need > 0 and not queue_exhausted and attempts < args.max_attempts:
            queue_exhausted = True
            for doc_id in doc_ids:
                if need == 0 or attempts >= args.max_attempts:
                    break
                # 同一文档本批最多出 DOC_CAP 题，保证覆盖面
                doc_accepts = sum(
                    1 for r in accepted if r["gold_doc_ids"] and r["gold_doc_ids"][0] == doc_id
                )
                if doc_accepts >= DOC_CAP:
                    continue
                for chunk in by_doc[doc_id]:
                    if need == 0 or attempts >= args.max_attempts:
                        break
                    if doc_accepts >= DOC_CAP:
                        break
                    if chunk["chunk_id"] in done_chunks:
                        continue
                    queue_exhausted = False
                    attempts += 1
                    bstat["attempted"] += 1
                    done_chunks.add(chunk["chunk_id"])

                    try:
                        cand, usage, gen_status = llm_generate(
                            client, settings, bucket, chunk, chunk["text"]
                        )
                    except Exception as exc:  # 网络/协议错误：记原因，继续下一候选
                        bstat["rejected"]["llm_error"] += 1
                        rejected_rows.append({
                            "bucket": bucket, "chunk_id": chunk["chunk_id"],
                            "doc_id": doc_id, "page": chunk["page"],
                            "reason": "llm_error", "detail": str(exc)[:200],
                        })
                        continue

                    stats["tokens"]["prompt_tokens"] += usage["prompt_tokens"]
                    stats["tokens"]["completion_tokens"] += usage["completion_tokens"]
                    stats["tokens"]["total_tokens"] += usage["total_tokens"]
                    stats["tokens"]["reasoning_tokens"] += usage.get("reasoning_tokens", 0)
                    stats["cost_cny"] += (
                        usage["prompt_tokens"] / 1e6 * INPUT_PRICE_PER_M
                        + usage["completion_tokens"] / 1e6 * OUTPUT_PRICE_PER_M
                    )

                    if gen_status == "invalid_generation":
                        bstat["rejected"]["invalid_generation"] += 1
                        rejected_rows.append({
                            "bucket": bucket, "chunk_id": chunk["chunk_id"],
                            "doc_id": doc_id, "page": chunk["page"],
                            "reason": "invalid_generation",
                            "detail": "正文为空或 finish_reason=length（已重试一次）",
                        })
                        continue

                    if cand is None:
                        bstat["rejected"]["parse_error"] += 1
                        rejected_rows.append({
                            "bucket": bucket, "chunk_id": chunk["chunk_id"],
                            "doc_id": doc_id, "page": chunk["page"],
                            "reason": "parse_error", "detail": "LLM 返回非 JSON",
                        })
                        continue

                    question = str(cand.get("question", "")).strip()
                    answer = str(cand.get("gold_answer", "")).strip()
                    snippet = str(cand.get("gold_snippet", "")).strip()
                    keywords = [str(k) for k in (cand.get("keywords") or []) if str(k).strip()]

                    # 字段完整性
                    if not question or not answer or not snippet or len(snippet) < 6:
                        reason = "missing_fields"
                        bstat["rejected"][reason] += 1
                        rejected_rows.append({
                            "bucket": bucket, "chunk_id": chunk["chunk_id"],
                            "doc_id": doc_id, "page": chunk["page"],
                            "reason": reason, "detail": "题面/答案/片段缺失或片段过短",
                            "raw": cand,
                        })
                        continue

                    # 逐字命中校验
                    ok, vreason = verify_verbatim(
                        snippet, doc_id, str(chunk["page"]), page_texts
                    )
                    if not ok:
                        reason = "not_verbatim" if vreason == "not_verbatim" else "missing_page"
                        bstat["rejected"][reason] += 1
                        rejected_rows.append({
                            "bucket": bucket, "chunk_id": chunk["chunk_id"],
                            "doc_id": doc_id, "page": chunk["page"],
                            "reason": reason, "detail": vreason, "raw": cand,
                        })
                        continue

                    # 查重（既有 193 + 本次已接受）
                    dup, dup_detail = is_dup(question, keywords, doc_id, existing_qa, accepted)
                    if dup:
                        bstat["rejected"]["dup_existing"] += 1
                        stats["dedup"]["dup_rejected"] += 1
                        rejected_rows.append({
                            "bucket": bucket, "chunk_id": chunk["chunk_id"],
                            "doc_id": doc_id, "page": chunk["page"],
                            "reason": "dup_existing", "detail": dup_detail, "raw": cand,
                        })
                        continue

                    # 类型轻校验：题面必须贴合本桶（process 含方法/流程/组成等线索；
                    # specific 为本文具体事实问法），否则记类型不符
                    if bucket == "process":
                        type_pat = re.compile(
                            r"方法|步骤|流程|组成|分类|平台|策略|路线|过程|系统|模型|"
                            r"实验|处理|方式|手段|软件|统计|建模|干预|调查|分析|实现|"
                            r"技术路线|控制策略"
                        )
                        bad_q_pat = re.compile(
                            r"毕业|分配|履历|经历|沿革|界定|定义|作者简介|判断标准"
                        )
                        if not type_pat.search(question) or bad_q_pat.search(question):
                            bstat["rejected"]["type_mismatch"] += 1
                            rejected_rows.append({
                                "bucket": bucket, "chunk_id": chunk["chunk_id"],
                                "doc_id": doc_id, "page": chunk["page"],
                                "reason": "type_mismatch",
                                "detail": "题面缺方法过程线索，或属履历/定义/标准类非过程题",
                                "raw": cand,
                            })
                            continue
                    # specific 不做强关键词限制，避免误杀具体事实题

                    seq += 1
                    qa_row, gold_row = build_records(bucket, seq, chunk, cand, snippet)
                    if qa_row["id"] in existing_ids:
                        bstat["rejected"]["id_collision"] += 1
                        continue
                    accepted.append(qa_row)
                    out_qa.append(qa_row)
                    out_gold.append(gold_row)
                    doc_accepts += 1
                    bstat["accepted_new"] += 1
                    bstat["accepted_by_doc"][doc_id] += 1
                    need -= 1
                    candidate_rows.append({
                        "status": "accepted", "bucket": bucket, **qa_row,
                        "verify": vreason,
                    })

                    # 费用闸：超 2 元先停下报数
                    if stats["cost_cny"] > COST_STOP_CNY:
                        print(f"[STOP] 累计费用 {stats['cost_cny']:.3f} 元 > {COST_STOP_CNY}，停止生成")
                        break
                if stats["cost_cny"] > COST_STOP_CNY:
                    break

        bstat["rejected"] = dict(bstat["rejected"])
        bstat["accepted_by_doc"] = dict(bstat["accepted_by_doc"])
        stats["buckets"][bucket] = bstat
        print(
            f"[{bucket}] 新增 {bstat['accepted_new']} / 目标 {target}，"
            f"尝试 {bstat['attempted']}，拒绝 {sum(bstat['rejected'].values())}，"
            f"原因 {bstat['rejected']}"
        )

    # 落盘（覆盖写新增题；原 193 文件不动）
    dump_jsonl(QA_EXTRA, out_qa)
    dump_jsonl(GOLD_EXTRA, out_gold)
    dump_jsonl(CANDIDATES_FILE, candidate_rows)
    dump_jsonl(REJECTED_FILE, rejected_rows)
    STATS_FILE.write_text(json.dumps(stats, ensure_ascii=False, indent=2), encoding="utf-8")

    # 可选合并全量文件（原 193 不改，仅拼接副本）
    if not args.no_merge:
        merged_qa = existing_qa + out_qa
        merged_gold = existing_gold + out_gold
        dump_jsonl(QA_MERGED, merged_qa)
        dump_jsonl(GOLD_MERGED, merged_gold)
        print(f"[MERGE] {QA_MERGED.name}: {len(merged_qa)} 题；{GOLD_MERGED.name}: {len(merged_gold)} 条")

    print(f"[COST] tokens={stats['tokens']}  费用≈{stats['cost_cny']:.3f} 元")
    print(f"[STATS] {STATS_FILE}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
