# -*- coding: utf-8 -*-
"""语义评测 LLM 双评（可复跑，一条命令）。

评审器可插拔：主评 / 副评各自独立配置（模型、base_url、key、协议），盲评；
协议支持 OpenAI 兼容 ``responses``（首选，json_schema 结构化输出）与
``chat/completions``（回退），responses 失败自动回退并记录 ``protocol_used``。

用法（在 ``backend/`` 目录下）::

    # 离线自测（本地桩，不发真实网络请求）
    F:\\project\\smartkb-rag\\.venv\\Scripts\\python.exe -m eval.semantic_dual_eval --selftest

    # 5 题真实小样冒烟（responses + json_schema，同题两次自洽）
    F:\\project\\smartkb-rag\\.venv\\Scripts\\python.exe -m eval.semantic_dual_eval --smoke 5

    # 全量双评（评测集重建完成后再跑）
    F:\\project\\smartkb-rag\\.venv\\Scripts\\python.exe -m eval.semantic_dual_eval

流程（全量模式）：
1. 固定随机种子从 ``eval/datasets/eval_qa.jsonl`` 分层抽样（可答 / 不可答）；
2. 复用 ``eval.runner.AnswerRunner`` 走真实 RAG 管线生成答案（不走 HTTP）；
3. 主评 / 副评独立盲评，输出结构化结论（``correct`` / ``partial`` / ``wrong`` + 理由）；
4. 预算硬上限：题数、单题评审输出 token、总费用（人民币），任一触顶立即停止并落盘；
5. 聚合：语义正确率、双评一致率（一致题数/总数 + Cohen's kappa）、不一致项清单。

产物
----
- ``eval/datasets/semantic_dual_eval_<YYYYMMDD>.jsonl``：逐题明细（增量落盘）
- ``eval/datasets/semantic_dual_eval_<YYYYMMDD>_summary.json``：聚合指标与预算台账
- ``--report-md`` 指定的 Markdown 报告

注意：本脚本只新增 ``backend/eval/`` 下的文件；不重建索引、不动向量库、
不打印任何密钥；不读取进程继承的 ``DASHSCOPE_API_KEY``。
"""
from __future__ import annotations

import argparse
import glob
import json
import math
import random
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

ROOT = Path(__file__).resolve().parents[1]  # backend/
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from eval.gold import load_dataset
from eval.metrics import is_keyword_correct, keyword_coverage
from eval.judge_clients import (
    SCORE_MAP,
    VERDICTS,
    HttpJudge,
    JudgeCallError,
    build_judge_prompt,
    read_dotenv_file,
    resolve_judge_configs,
    same_provider,
)
from eval.judge_stub import run_selftest

# --------------------------------------------------------------------------- #
# 硬编码预算与口径常量（修改这里即调整上限）
# --------------------------------------------------------------------------- #

SEED: int = 20261225
MAX_QUESTIONS: int = 80
SAMPLE_ANSWERABLE: int = 64
SAMPLE_UNANSWERABLE: int = 16
MAX_JUDGE_OUTPUT_TOKENS: int = 1200
MAX_COST_CNY: float = 8.0

# 保守计价口径（元 / 百万 tokens）。实际单价以服务商控制台为准。
INPUT_PRICE_PER_M: float = 2.0
OUTPUT_PRICE_PER_M: float = 8.0

GEN_INPUT_CHARS_PER_TOKEN: float = 1.5
GEN_OUTPUT_CHARS_PER_TOKEN: float = 1.0

DATASET_PATH = ROOT / "eval" / "datasets" / "eval_qa.jsonl"
BASELINE_ROW_CANDIDATES: List[Path] = [
    Path(r"C:\Users\21372\Desktop\珲\二次选型\实测\answer_rows_real_corpus.jsonl"),
    ROOT / "eval" / "results" / "real_eval" / "answer_rows.jsonl",
]
DEFAULT_REPORT_MD = Path(
    r"C:\Users\21372\Desktop\珲\二次选型\实测\语义评测双评报告.md"
)
ENV_PATH = ROOT / ".env"


# --------------------------------------------------------------------------- #
# 费用 / token 台账
# --------------------------------------------------------------------------- #


@dataclass
class Budget:
    cap_cny: float = MAX_COST_CNY
    judge_prompt_tokens: int = 0
    judge_completion_tokens: int = 0
    judge_reasoning_tokens: int = 0
    judge_calls: int = 0
    gen_prompt_tokens_est: float = 0.0
    gen_completion_tokens_est: float = 0.0
    stopped_reason: str = ""

    @property
    def budget_exceeded(self) -> bool:
        return self.total_cost_est > self.cap_cny

    @property
    def judge_cost(self) -> float:
        return (
            self.judge_prompt_tokens / 1e6 * INPUT_PRICE_PER_M
            + self.judge_completion_tokens / 1e6 * OUTPUT_PRICE_PER_M
        )

    @property
    def gen_cost_est(self) -> float:
        return (
            self.gen_prompt_tokens_est / 1e6 * INPUT_PRICE_PER_M
            + self.gen_completion_tokens_est / 1e6 * OUTPUT_PRICE_PER_M
        )

    @property
    def total_cost_est(self) -> float:
        return round(self.judge_cost + self.gen_cost_est, 4)

    def add_judge_usage(self, usage: Dict[str, int]) -> None:
        self.judge_prompt_tokens += int(usage.get("prompt_tokens", 0) or 0)
        self.judge_completion_tokens += int(usage.get("completion_tokens", 0) or 0)
        self.judge_reasoning_tokens += int(usage.get("reasoning_tokens", 0) or 0)
        self.judge_calls += 1

    def add_gen_estimate(self, prompt_tokens: float, completion_tokens: float) -> None:
        self.gen_prompt_tokens_est += prompt_tokens
        self.gen_completion_tokens_est += completion_tokens

    def as_dict(self) -> Dict[str, Any]:
        return {
            "max_questions": MAX_QUESTIONS,
            "max_judge_output_tokens": MAX_JUDGE_OUTPUT_TOKENS,
            "max_cost_cny": self.cap_cny,
            "budget_exceeded": self.budget_exceeded,
            "actual_cost_cny": self.total_cost_est,
            "price_assumption": {
                "input_per_m_cny": INPUT_PRICE_PER_M,
                "output_per_m_cny": OUTPUT_PRICE_PER_M,
                "note": "保守计价口径；reasoning_tokens 计入输出 tokens；生成侧 token 为字符长度估算。",
            },
            "judge_usage": {
                "calls": self.judge_calls,
                "prompt_tokens": self.judge_prompt_tokens,
                "completion_tokens": self.judge_completion_tokens,
                "reasoning_tokens": self.judge_reasoning_tokens,
                "cost_cny": round(self.judge_cost, 4),
            },
            "generation_estimate": {
                "prompt_tokens_est": round(self.gen_prompt_tokens_est, 1),
                "completion_tokens_est": round(self.gen_completion_tokens_est, 1),
                "cost_cny_est": round(self.gen_cost_est, 4),
                "note": "RAG 生成链未回流 usage，按字符长度保守估算。",
            },
            "total_cost_cny_est": self.total_cost_est,
            "stopped_reason": self.stopped_reason,
        }


# --------------------------------------------------------------------------- #
# 数据小工具
# --------------------------------------------------------------------------- #


def load_baseline_rows(paths: Sequence[Path]) -> Dict[str, Dict[str, Any]]:
    for p in paths:
        if p.exists():
            rows: Dict[str, Dict[str, Any]] = {}
            with open(p, "r", encoding="utf-8") as fp:
                for line in fp:
                    line = line.strip()
                    if line:
                        row = json.loads(line)
                        rows[str(row["id"])] = row
            return rows
    return {}


def sample_dataset(
    dataset: Sequence[Dict[str, Any]], seed: int
) -> Tuple[List[Dict[str, Any]], random.Random]:
    rng = random.Random(seed)
    answerable = [q for q in dataset if q.get("answerable", True)]
    unanswerable = [q for q in dataset if not q.get("answerable", True)]
    n_a = min(SAMPLE_ANSWERABLE, len(answerable))
    n_u = min(SAMPLE_UNANSWERABLE, len(unanswerable))
    picked = rng.sample(answerable, n_a) + rng.sample(unanswerable, n_u)
    rng.shuffle(picked)
    return picked[:MAX_QUESTIONS], rng


def _load_jsonl(path: Path) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    with open(path, "r", encoding="utf-8") as fp:
        for line in fp:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


# --------------------------------------------------------------------------- #
# 指标聚合
# --------------------------------------------------------------------------- #


def wilson_interval(k: int, n: int, z: float = 1.96) -> Tuple[float, float]:
    if n == 0:
        return (0.0, 0.0)
    p = k / n
    denom = 1 + z * z / n
    center = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return (round(center - half, 4), round(center + half, 4))


def cohen_kappa(labels_a: List[str], labels_b: List[str],
                categories: Sequence[str]) -> Optional[float]:
    n = len(labels_a)
    if n == 0:
        return None
    agree = sum(1 for a, b in zip(labels_a, labels_b) if a == b)
    po = agree / n
    pe = 0.0
    for c in categories:
        pa = sum(1 for x in labels_a if x == c) / n
        pb = sum(1 for x in labels_b if x == c) / n
        pe += pa * pb
    if pe >= 1.0:
        return 1.0
    return round((po - pe) / (1 - pe), 4)


def subset_metrics(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    judged = [r for r in rows if r.get("judge_a", {}).get("verdict")
              and r.get("judge_b", {}).get("verdict")]
    n = len(judged)
    if n == 0:
        return {"n": 0}

    def score(r: Dict[str, Any]) -> float:
        return (SCORE_MAP[r["judge_a"]["verdict"]] + SCORE_MAP[r["judge_b"]["verdict"]]) / 2

    both_correct = sum(1 for r in judged
                        if r["judge_a"]["verdict"] == "correct"
                        and r["judge_b"]["verdict"] == "correct")
    avg_scores = [score(r) for r in judged]
    judge_a_correct = sum(1 for r in judged if r["judge_a"]["verdict"] == "correct")
    judge_b_correct = sum(1 for r in judged if r["judge_b"]["verdict"] == "correct")

    labels_a = [r["judge_a"]["verdict"] for r in judged]
    labels_b = [r["judge_b"]["verdict"] for r in judged]
    agree_n = sum(1 for a, b in zip(labels_a, labels_b) if a == b)

    def split(rows_sub: List[Dict[str, Any]]) -> Dict[str, Any]:
        m = len(rows_sub)
        if m == 0:
            return {"n": 0}
        bc = sum(1 for r in rows_sub
                 if r["judge_a"]["verdict"] == "correct"
                 and r["judge_b"]["verdict"] == "correct")
        sc = [score(r) for r in rows_sub]
        return {
            "n": m,
            "consensus_correct_rate": round(bc / m, 4),
            "avg_score_rate": round(sum(sc) / m, 4),
        }

    answerable = [r for r in judged if r.get("answerable")]
    unanswerable = [r for r in judged if not r.get("answerable")]

    kw_fresh = [r for r in judged if r.get("answerable")]
    kw_fresh_correct = sum(1 for r in kw_fresh if r.get("keyword_correct_fresh"))
    kw_arch = [r for r in judged if r.get("answerable") and "keyword_correct_archived" in r]
    kw_arch_correct = sum(1 for r in kw_arch if r.get("keyword_correct_archived"))

    cross = {"semantic_consensus_correct_kw_hit": 0, "semantic_consensus_correct_kw_miss": 0,
             "semantic_not_consensus_kw_hit": 0, "semantic_not_consensus_kw_miss": 0}
    for r in answerable:
        sc_ok = r["judge_a"]["verdict"] == "correct" and r["judge_b"]["verdict"] == "correct"
        kw_ok = bool(r.get("keyword_correct_fresh"))
        if sc_ok and kw_ok:
            cross["semantic_consensus_correct_kw_hit"] += 1
        elif sc_ok and not kw_ok:
            cross["semantic_consensus_correct_kw_miss"] += 1
        elif not sc_ok and kw_ok:
            cross["semantic_not_consensus_kw_hit"] += 1
        else:
            cross["semantic_not_consensus_kw_miss"] += 1

    return {
        "n": n,
        "consensus_correct_rate": round(both_correct / n, 4),
        "avg_score_rate": round(sum(avg_scores) / n, 4),
        "judge_a_correct_rate": round(judge_a_correct / n, 4),
        "judge_b_correct_rate": round(judge_b_correct / n, 4),
        "answerable": split(answerable),
        "unanswerable": split(unanswerable),
        "agreement": {
            "agree_n": agree_n,
            "agree_rate": round(agree_n / n, 4),
            "cohen_kappa": cohen_kappa(labels_a, labels_b, list(VERDICTS)),
            "confusion": {
                a: {b: sum(1 for x, y in zip(labels_a, labels_b) if x == a and y == b)
                    for b in VERDICTS}
                for a in VERDICTS
            },
        },
        "keyword_proxy_subset": {
            "note": "同一题集子集上重算；全量基线 0.8171 为 82 道可答题口径。",
            "answerable_n": len(kw_fresh),
            "fresh_keyword_correct_rate": round(kw_fresh_correct / len(kw_fresh), 4) if kw_fresh else None,
            "archived_keyword_correct_rate": round(kw_arch_correct / len(kw_arch), 4) if kw_arch else None,
            "archived_n": len(kw_arch),
        },
        "cross_tab_consensus_vs_keyword": cross,
    }


def _consensus(r: Dict[str, Any]) -> bool:
    return r["judge_a"]["verdict"] == "correct" and r["judge_b"]["verdict"] == "correct"


def derive_extra(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    judged = [r for r in rows if r.get("judge_a", {}).get("verdict")
              and r.get("judge_b", {}).get("verdict")]
    ans = [r for r in judged if r.get("answerable")]

    def ci(k: int, n: int) -> Dict[str, Any]:
        return {"k": k, "n": n, "rate": round(k / n, 4) if n else None,
                "wilson95": list(wilson_interval(k, n))}

    k_all = sum(_consensus(r) for r in judged)
    k_ans = sum(_consensus(r) for r in ans)
    kw_ans = [r for r in ans if r.get("keyword_correct_fresh") is not None]
    k_kw = sum(bool(r["keyword_correct_fresh"]) for r in kw_ans)

    mismatches: List[Dict[str, Any]] = []
    for r in ans:
        s = _consensus(r)
        w = bool(r.get("keyword_correct_fresh"))
        if s != w:
            mismatches.append({
                "id": r["id"],
                "type": r.get("type_cn") or r.get("type"),
                "question": r.get("question"),
                "semantic_consensus_correct": s,
                "keyword_correct": w,
                "judge_a": r["judge_a"]["verdict"],
                "judge_b": r["judge_b"]["verdict"],
            })

    by_type: Dict[str, Dict[str, Any]] = {}
    bucket: Dict[str, List[int]] = {}
    for r in ans:
        t = r.get("type_cn") or r.get("type")
        bucket.setdefault(t, [0, 0])
        bucket[t][1] += 1
        bucket[t][0] += _consensus(r)
    for t, (a, b) in bucket.items():
        by_type[t] = {"consensus": a, "n": b, "rate": round(a / b, 4) if b else None}

    unparsed: List[Dict[str, Any]] = []
    max_ct = 0
    for r in judged:
        for j in ("judge_a", "judge_b"):
            v = r[j]
            usage = v.get("usage") or {}
            max_ct = max(max_ct, int(usage.get("completion_tokens", 0) or 0))
            if not v.get("parsed", True):
                unparsed.append({"id": r["id"], "judge": j, "verdict": v["verdict"],
                                 "completion_tokens": usage.get("completion_tokens", 0)})

    return {
        "ci": {
            "overall_consensus": ci(k_all, len(judged)),
            "answerable_consensus": ci(k_ans, len(ans)),
            "answerable_keyword": ci(k_kw, len(kw_ans)),
        },
        "mismatches": mismatches,
        "by_type": by_type,
        "unparsed_judgments": unparsed,
        "max_judge_completion_tokens": max_ct,
    }


# --------------------------------------------------------------------------- #
# report-only 与主流程
# --------------------------------------------------------------------------- #


def _report_only(args: argparse.Namespace, out_dir: Path) -> int:
    jsonl_path = Path(args.jsonl) if args.jsonl else None
    if jsonl_path is None:
        candidates = sorted(glob.glob(str(out_dir / "semantic_dual_eval_*.jsonl")))
        candidates = [c for c in candidates if not c.endswith("_summary.json")]
        if not candidates:
            print("[dual-eval] 未找到已有 jsonl，无法 report-only")
            return 1
        jsonl_path = Path(candidates[-1])
    summary_path = Path(args.summary_json) if args.summary_json else None
    if summary_path is None:
        stem = jsonl_path.name.replace(".jsonl", "")
        guess = jsonl_path.parent / f"{stem}_summary.json"
        summary_path = guess if guess.exists() else None

    rows = _load_jsonl(jsonl_path)
    summary: Dict[str, Any]
    if summary_path and summary_path.exists():
        summary = json.loads(summary_path.read_text(encoding="utf-8"))
    else:
        summary = {"seed": SEED, "sample": {"total": len(rows)}}
    summary["extra"] = derive_extra(rows)
    if summary_path:
        summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    if not args.no_report:
        write_report(Path(args.report_md), summary)
    print(f"[dual-eval] report-only：明细 {jsonl_path}，报告 {args.report_md}")
    return 0


def _cli_namespace(args: argparse.Namespace) -> Dict[str, str]:
    return {
        "main_model": args.judge_main_model or "",
        "main_base_url": args.judge_main_base_url or "",
        "main_api_key": args.judge_main_api_key or "",
        "main_protocol": args.judge_main_protocol or "",
        "secondary_model": args.judge_secondary_model or "",
        "secondary_base_url": args.judge_secondary_base_url or "",
        "secondary_api_key": args.judge_secondary_api_key or "",
        "secondary_protocol": args.judge_secondary_protocol or "",
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="语义评测 LLM 双评（评审器可插拔，responses/chat 双协议）")
    ap.add_argument("--dataset", default=str(DATASET_PATH))
    ap.add_argument("--out-dir", default=str(ROOT / "eval" / "datasets"))
    ap.add_argument("--report-md", default=str(DEFAULT_REPORT_MD))
    ap.add_argument("--no-report", action="store_true", help="不写 Markdown 报告")
    ap.add_argument("--limit", type=int, default=0, help="调试用：只跑前 N 题（不改变硬编码上限）")
    ap.add_argument("--report-only", action="store_true",
                    help="不调 LLM，仅从已有 jsonl/summary 重生成 Markdown 报告")
    ap.add_argument("--jsonl", default="", help="report-only 模式：指定逐题 jsonl 路径")
    ap.add_argument("--summary-json", default="", help="report-only 模式：指定 summary json 路径")
    ap.add_argument("--selftest", action="store_true",
                    help="本地桩三场景自测（不发真实网络请求），输出每场景 PASS/FAIL")
    ap.add_argument("--smoke", type=int, default=0, metavar="N",
                    help="真实小样冒烟：取前 N 题走 responses + json_schema，同题多次自洽")
    ap.add_argument("--consistency", type=int, default=2, metavar="N",
                    help="同题自洽次数（默认 2）：全部 verdict 一致才记 self_consistent=True")
    ap.add_argument("--budget-cny", type=float, default=MAX_COST_CNY, metavar="CNY",
                    help="评审预算硬上限（元，按含 reasoning 的总 tokens 计价，超闸即停）")
    ap.add_argument("--judge-main-model", default="", help="主评模型名（覆盖 .env）")
    ap.add_argument("--judge-main-base-url", default="", help="主评端点基址（覆盖 .env）")
    ap.add_argument("--judge-main-api-key", default="", help="主评密钥（覆盖 .env，勿写入产物）")
    ap.add_argument("--judge-main-protocol", choices=["responses", "chat", "stub"], default="",
                    help="主评协议：responses / chat / stub")
    ap.add_argument("--judge-secondary-model", default="", help="副评模型名（覆盖 .env）")
    ap.add_argument("--judge-secondary-base-url", default="", help="副评端点基址（覆盖 .env）")
    ap.add_argument("--judge-secondary-api-key", default="", help="副评密钥（覆盖 .env，勿写入产物）")
    ap.add_argument("--judge-secondary-protocol", choices=["responses", "chat", "stub"], default="",
                    help="副评协议：responses / chat / stub")
    args = ap.parse_args()

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    if args.selftest:
        return run_selftest()

    if args.smoke > 0:
        from eval.judge_smoke import run_smoke

        run_smoke(n=args.smoke, consistency=args.consistency,
                  budget_cny=args.budget_cny, cli=_cli_namespace(args))
        return 0

    if args.report_only:
        return _report_only(args, out_dir)

    from app.config import get_settings

    settings = get_settings()
    collection = settings.default_collection
    file_env = read_dotenv_file(ENV_PATH)

    main_cfg, sec_cfg, judge_mode = resolve_judge_configs(
        cli=_cli_namespace(args),
        file_env=file_env,
        fallback_llm_model=settings.llm_model,
        fallback_llm_base_url=settings.llm_base_url,
        fallback_llm_api_key=settings.llm_api_key,
    )

    budget = Budget(cap_cny=args.budget_cny)
    dataset = load_dataset(args.dataset)
    picked, _rng = sample_dataset(dataset, SEED)
    if args.limit > 0:
        picked = picked[: args.limit]
    baseline = load_baseline_rows(BASELINE_ROW_CANDIDATES)

    print(f"[dual-eval] 种子={SEED} 抽样 {len(picked)} 题"
          f"（可答 {sum(1 for q in picked if q.get('answerable', True))} / "
          f"不可答 {sum(1 for q in picked if not q.get('answerable', True))}）")
    print(f"[dual-eval] 评审模式={judge_mode}；主评={main_cfg.model}({main_cfg.provider})，"
          f"副评={sec_cfg.model}({sec_cfg.provider})，同厂={same_provider(main_cfg.model, sec_cfg.model)}")
    print(f"[dual-eval] 预算上限：题数≤{MAX_QUESTIONS}，单评输出≤{MAX_JUDGE_OUTPUT_TOKENS} tokens，"
          f"总费用≤{args.budget_cny} 元；同题自洽 {args.consistency} 次")

    from eval.runner import AnswerRunner
    from eval.retrieval import RetrievalConfig

    runner = AnswerRunner()
    runner.apply(RetrievalConfig(
        name="dual_eval", collection=collection, top_k=20, rerank_top_k=6,
        gate=0.35, rerank_mode="semantic",
    ))

    judges: List[HttpJudge] = [HttpJudge(main_cfg), HttpJudge(sec_cfg)]

    date_str = datetime.now(timezone(timedelta(hours=8))).strftime("%Y%m%d")
    jsonl_path = out_dir / f"semantic_dual_eval_{date_str}.jsonl"
    summary_path = out_dir / f"semantic_dual_eval_{date_str}_summary.json"

    rows: List[Dict[str, Any]] = []
    stopped = False
    t0 = time.perf_counter()

    with open(jsonl_path, "w", encoding="utf-8") as fp:
        for idx, q in enumerate(picked, start=1):
            if stopped:
                break
            qid = str(q["id"])
            row: Dict[str, Any] = {
                "id": qid,
                "type": q.get("type"),
                "type_cn": q.get("type_cn"),
                "answerable": bool(q.get("answerable", True)),
                "question": q.get("question"),
                "gold_answer": q.get("gold_answer"),
                "gold_keywords": q.get("gold_answer_keywords"),
                "judge_main": main_cfg.descriptor(),
                "judge_secondary": sec_cfg.descriptor(),
            }

            try:
                ans = runner.answer(str(q.get("question") or ""), collection)
            except Exception as exc:  # noqa: BLE001 - 评测侧兜底
                row["generation_error"] = f"{type(exc).__name__}: {exc}"[:200]
                rows.append(row)
                fp.write(json.dumps(row, ensure_ascii=False) + "\n")
                fp.flush()
                print(f"  [{idx}/{len(picked)}] {qid} 生成失败：{type(exc).__name__}，已跳过")
                continue

            answer_text = ans.get("answer") or ""
            citations = ans.get("citations") or []
            row["no_context"] = bool(ans.get("no_context"))
            row["refused_by"] = ans.get("refused_by")
            row["answer"] = answer_text.replace("\n", " ")[:600]
            row["citations"] = [
                {
                    "doc_id": c.get("doc_id"),
                    "section_title": c.get("section_title"),
                    "section_path": c.get("section_path"),
                    "score": c.get("score"),
                    "text_snippet": (c.get("text_snippet") or "")[:200],
                }
                for c in citations[:6]
            ]
            row["latency_ms"] = ans.get("latency_ms")

            gen_in = sum(len(c.get("text_snippet") or "") for c in citations) / GEN_INPUT_CHARS_PER_TOKEN
            gen_out = len(answer_text) / GEN_OUTPUT_CHARS_PER_TOKEN
            budget.add_gen_estimate(gen_in, gen_out)

            kws = q.get("gold_answer_keywords") or []
            row["keyword_coverage_fresh"] = round(keyword_coverage(answer_text, kws), 4)
            row["keyword_correct_fresh"] = is_keyword_correct(answer_text, kws) if kws else None
            arch = baseline.get(qid)
            if arch is not None:
                row["keyword_correct_archived"] = bool(arch.get("keyword_correct"))
                row["keyword_coverage_archived"] = arch.get("keyword_coverage")

            prompt = build_judge_prompt(q, answer_text, citations)
            judge_results: List[Dict[str, Any]] = []
            judge_passes: List[Dict[str, Any]] = []
            self_flags: List[bool] = []
            protocol_used: List[str] = []
            for ci, client in enumerate(judges):
                est_in_tokens = len(prompt) / GEN_INPUT_CHARS_PER_TOKEN
                proj_cost = (
                    est_in_tokens / 1e6 * INPUT_PRICE_PER_M
                    + MAX_JUDGE_OUTPUT_TOKENS / 1e6 * OUTPUT_PRICE_PER_M
                )
                if budget.total_cost_est + proj_cost > budget.cap_cny:
                    budget.stopped_reason = (
                        f"费用触顶：估算 {budget.total_cost_est} 元 + 预计 {round(proj_cost, 4)} 元 "
                        f"> 上限 {budget.cap_cny} 元"
                    )
                    stopped = True
                    row["stop_note"] = budget.stopped_reason
                    break
                try:
                    outcome = client.judge_n_times(prompt, args.consistency)
                except JudgeCallError as exc:
                    # 单评委调用异常不中断整轮：记为部分评审，跳过该评委，继续下一题
                    row.setdefault("judge_errors", []).append(
                        f"{'主评' if ci == 0 else '副评'}: {str(exc)[:160]}")
                    judge_results.append(None)
                    judge_passes.append(None)
                    self_flags.append(False)
                    protocol_used.append(None)
                    continue
                passes = outcome.get("passes") or {}
                for one in passes.values():
                    if one:
                        budget.add_judge_usage(one["usage"])
                first = next(iter(passes.values()), None)
                if first:
                    protocol_used.append(first["protocol_used"])
                judge_results.append(first)
                judge_passes.append(outcome)
                self_flags.append(outcome.get("self_consistent", False))

            if len(judge_results) == len(judges):
                row["judge_a"] = judge_results[0]
                row["judge_b"] = judge_results[1]
                row["judge_a_passes"] = judge_passes[0].get("passes")
                row["judge_b_passes"] = judge_passes[1].get("passes")
                row["judge_a_self_consistent"] = self_flags[0]
                row["judge_b_self_consistent"] = self_flags[1]
            else:
                row["judge_a"] = judge_results[0] if judge_results else None
                row["judge_b"] = None
                row["judge_partial"] = True
            row["protocol_used"] = {"main": protocol_used[0] if protocol_used else None,
                                    "secondary": protocol_used[1] if len(protocol_used) > 1 else None}

            rows.append(row)
            fp.write(json.dumps(row, ensure_ascii=False) + "\n")
            fp.flush()
            print(f"  [{idx}/{len(picked)}] {qid} "
                  f"A={row['judge_a']['verdict'] if row['judge_a'] else '-'} "
                  f"B={row['judge_b']['verdict'] if row['judge_b'] else '-'} "
                  f"累计估算费用={budget.total_cost_est} 元")

    if not budget.stopped_reason:
        budget.stopped_reason = "正常跑完，未触顶"

    metrics = subset_metrics(rows)
    extra = derive_extra(rows)
    disagreement = [
        {
            "id": r["id"],
            "type": r.get("type_cn") or r.get("type"),
            "answerable": r.get("answerable"),
            "question": r.get("question"),
            "answer": r.get("answer"),
            "judge_a": r.get("judge_a"),
            "judge_b": r.get("judge_b"),
            "arbitration_suggestion": "建议人工复核参考答案关键点与检索证据，取覆盖更全、无冲突的一方；"
            "若一方判 partial 另一方判 wrong，重点核对是否存在硬性错述。",
        }
        for r in rows
        if r.get("judge_a") and r.get("judge_b")
        and r["judge_a"]["verdict"] != r["judge_b"]["verdict"]
    ]

    elapsed_s = round(time.perf_counter() - t0, 1)

    def _consistency_rate(flag: str) -> Optional[float]:
        vals = [r[flag] for r in rows if r.get("judge_a_passes") is not None]
        if not vals:
            return None
        return round(sum(1 for v in vals if v) / len(vals), 4)

    summary: Dict[str, Any] = {
        "generated_at": datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds"),
        "seed": SEED,
        "sample": {
            "total": len(picked),
            "answerable": sum(1 for q in picked if q.get("answerable", True)),
            "unanswerable": sum(1 for q in picked if not q.get("answerable", True)),
        },
        "env": {
            "collection": collection,
            "llm_model": main_cfg.model,
            "judge_mode": judge_mode,
            "judges": [main_cfg.descriptor(), sec_cfg.descriptor()],
            "same_provider": same_provider(main_cfg.model, sec_cfg.model),
            "judge_models": [
                {"name": main_cfg.name, "model": main_cfg.model, "provider": main_cfg.provider},
                {"name": sec_cfg.name, "model": sec_cfg.model, "provider": sec_cfg.provider},
            ],
            "rerank_note": "评审与生成复用线上 RAG 配置（gate=0.35, top_k=20, rerank_top_k=6）。",
        },
        "consistency_passes": args.consistency,
        "self_consistency": {"main": _consistency_rate("judge_a_self_consistent"),
                             "secondary": _consistency_rate("judge_b_self_consistent")},
        "budget": budget.as_dict(),
        "metrics": metrics,
        "extra": extra,
        "disagreements": disagreement,
        "elapsed_s": elapsed_s,
        "baseline_keyword_fullset": {
            "answerable_n": 82,
            "keyword_correct_rate": 0.8171,
            "note": "上一轮 104 题全量评测中 82 道可答题的关键词代理准确率。",
        },
    }
    summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n[dual-eval] 完成，耗时 {elapsed_s}s；评审 {metrics.get('n', 0)} 题，"
          f"估算费用 {budget.total_cost_est} 元；不一致 {len(disagreement)} 题")
    print(f"[dual-eval] 明细：{jsonl_path}")
    print(f"[dual-eval] 汇总：{summary_path}")

    if not args.no_report:
        write_report(Path(args.report_md), summary)
    return 0


# --------------------------------------------------------------------------- #
# Markdown 报告
# --------------------------------------------------------------------------- #


def _proxy_verdict(extra: Dict[str, Any], m: Dict[str, Any]) -> Tuple[str, List[str]]:
    ci = extra.get("ci", {})
    sem = (ci.get("answerable_consensus") or {}).get("rate")
    kw = (ci.get("answerable_keyword") or {}).get("rate")
    n_ans = (ci.get("answerable_consensus") or {}).get("n", 0)
    mism = extra.get("mismatches", [])
    mismatch_rate = len(mism) / n_ans if n_ans else 1.0
    gap = abs((sem or 0) - (kw or 0))
    reasons: List[str] = []
    if sem is not None and kw is not None:
        reasons.append(f"同一子集可答题上语义一致口径 {sem} 与关键词代理 {kw}，点估计差 {round(gap, 4)}")
    reasons.append(f"代理与语义判定同向 {n_ans - len(mism)}/{n_ans} 题，错位 {len(mism)}/{n_ans}")
    if gap <= 0.03 and mismatch_rate <= 0.05:
        verdict = "可信"
    elif gap > 0.15 or mismatch_rate > 0.25:
        verdict = "不可信"
    else:
        verdict = "有条件可信"
    return verdict, reasons


def write_report(path: Path, summary: Dict[str, Any]) -> None:
    m = summary.get("metrics") or {}
    b = summary.get("budget") or {}
    env = summary.get("env") or {}
    kb = summary.get("baseline_keyword_fullset") or {}
    disagree = summary.get("disagreements") or []
    extra = summary.get("extra") or {}
    sample = summary.get("sample") or {}
    ci = extra.get("ci") or {}

    def ci_str(key: str) -> str:
        c = ci.get(key) or {}
        if not c.get("n"):
            return "-"
        lo, hi = c["wilson95"]
        return f"{c['rate']}（95% CI {lo}–{hi}，n={c['n']}）"

    lines: List[str] = [
        "# 语义评测 LLM 双评实测报告",
        "",
        f"- 生成时间：{summary.get('generated_at') or '（report-only 重生成）'}",
        f"- 抽样种子：{summary.get('seed')}（固定，可复现）",
        f"- 样本：{sample.get('total')} 题（可答 {sample.get('answerable')} / "
        f"不可答 {sample.get('unanswerable')}）",
        f"- 在线 collection：`{env.get('collection')}`",
        f"- 评审模式：**{env.get('judge_mode')}**；主副评同厂：**{env.get('same_provider')}**",
        "",
        "## 1. 方法",
        "",
        "1. 从 `eval_qa.jsonl` 按固定种子分层抽样，可答题与不可答题分别抽样，打乱后入评。",
        "2. 答案生成复用 `eval.runner.AnswerRunner` 走真实 RAG 管线（检索 → 证据门槛 → LLM）。",
        "3. 主评 / 副评独立盲评，互不可见对方结论；结构化输出 `correct` / `partial` / `wrong` + 理由。",
        "",
        "### 评审配置",
        "",
    ]
    for j in env.get("judges") or env.get("judge_models") or []:
        lines.append(f"- {j.get('name')}：模型 `{j.get('model')}`，协议/提供方 `{j.get('provider', j.get('protocol', '-'))}`")

    unparsed = extra.get("unparsed_judgments") or []
    lines += [
        "",
        "## 2. 预算与实际消耗",
        "",
        "| 预算项 | 上限 | 实际 |",
        "|---|---|---|",
        f"| 题数 | ≤ {b.get('max_questions')} | {sample.get('total')} |",
        f"| 单次评审输出 token | ≤ {b.get('max_judge_output_tokens')} | "
        f"合计 {b.get('judge_usage', {}).get('completion_tokens')}（"
        f"{b.get('judge_usage', {}).get('calls')} 次评审；单次最高 "
        f"{extra.get('max_judge_completion_tokens', '-')}） |",
        f"| 总费用（估算） | ≤ {b.get('max_cost_cny')} 元 | {b.get('total_cost_cny_est')} 元 |",
        "",
        f"- 评审真实 usage：输入 {b.get('judge_usage', {}).get('prompt_tokens')} tokens，"
        f"输出 {b.get('judge_usage', {}).get('completion_tokens')} tokens"
        f"（含 reasoning {b.get('judge_usage', {}).get('reasoning_tokens')}），"
        f"评审费用 {b.get('judge_usage', {}).get('cost_cny')} 元。",
        f"- 停止原因：{b.get('stopped_reason')}。",
    ]
    if unparsed:
        lines += ["", "> 注意：以下评审输出被截断或解析失败，按 `wrong` 保守计入："]
        for u in unparsed:
            lines.append(f"> - {u['id']} {u['judge']}：verdict={u['verdict']}，"
                         f"completion_tokens={u['completion_tokens']}")

    lines += [
        "",
        "## 3. 语义正确率",
        "",
        "口径：三分类转分值 correct=1.0 / partial=0.5 / wrong=0.0。",
        "一致口径=两评都判 correct；平均口径=两评分值取均值。",
        "",
        "| 口径 | 全部题 | 可答题 | 不可答题 |",
        "|---|---|---|---|",
        f"| 两评一致口径（两评都 correct） | {ci_str('overall_consensus')} | "
        f"{ci_str('answerable_consensus')} | "
        f"{(m.get('unanswerable') or {}).get('consensus_correct_rate')} |",
        f"| 取平均口径（两评分值均值） | {m.get('avg_score_rate')} | "
        f"{(m.get('answerable') or {}).get('avg_score_rate')} | "
        f"{(m.get('unanswerable') or {}).get('avg_score_rate')} |",
        "",
        f"- 主评单独判 correct 比例：{m.get('judge_a_correct_rate')}；"
        f"副评单独判 correct 比例：{m.get('judge_b_correct_rate')}。",
    ]

    by_type = extra.get("by_type") or {}
    if by_type:
        lines += ["", "可答题分型一致口径：", "", "| 题型 | 一致 correct | n | 一致率 |", "|---|---|---|---|"]
        for t, v in by_type.items():
            lines.append(f"| {t} | {v['consensus']} | {v['n']} | {v['rate']} |")

    lines += ["", "## 4. 双评一致率", ""]
    if m.get("n"):
        ag = m["agreement"]
        lines += [
            f"- 一致题数：{ag['agree_n']} / {m['n']}，一致率 {ag['agree_rate']}。",
            f"- Cohen's kappa：{ag['cohen_kappa']}（三分类：correct / partial / wrong）。",
            "",
            "| 主评＼副评 | correct | partial | wrong |",
            "|---|---|---|---|",
        ]
        for a in VERDICTS:
            row_c = ag["confusion"][a]
            lines.append(f"| {a} | {row_c['correct']} | {row_c['partial']} | {row_c['wrong']} |")
    else:
        lines.append("（无完成双评的题目）")

    kp = m.get("keyword_proxy_subset") or {}
    lines += [
        "",
        "## 5. 与关键词代理基线 0.8171 对照",
        "",
        f"- 全量基线（上一轮 82 道可答题）：关键词代理准确率 **{kb.get('keyword_correct_rate')}**"
        f"（n={kb.get('answerable_n')}）。",
        f"- 同一子集可答题（n={kp.get('answerable_n')}）：本次答案重算关键词命中 "
        f"**{kp.get('fresh_keyword_correct_rate')}**；上一轮归档口径 "
        f"**{kp.get('archived_keyword_correct_rate')}**（n={kp.get('archived_n')}）。",
        "",
        "交叉表（语义一致判 correct vs 关键词命中，可答题）：",
        "",
        "|  | 关键词命中 | 关键词未命中 |",
        "|---|---|---|",
    ]
    cross = m.get("cross_tab_consensus_vs_keyword") or {}
    lines += [
        f"| 语义一致判 correct | {cross.get('semantic_consensus_correct_kw_hit')} | {cross.get('semantic_consensus_correct_kw_miss')} |",
        f"| 语义未一致判 correct | {cross.get('semantic_not_consensus_kw_hit')} | {cross.get('semantic_not_consensus_kw_miss')} |",
    ]

    lines += ["", "## 6. 不一致项清单（交人工裁决）", ""]
    if disagree:
        lines += ["| 题号 | 题型 | 可答 | 题目 | 主评 | 副评 | 裁决建议 |", "|---|---|---|---|---|---|---|"]
        for d in disagree:
            ja = f"{d['judge_a']['verdict']}：{d['judge_a']['reason']}" if d.get("judge_a") else "-"
            jb = f"{d['judge_b']['verdict']}：{d['judge_b']['reason']}" if d.get("judge_b") else "-"
            lines.append(
                f"| {d['id']} | {d['type']} | {'是' if d['answerable'] else '否'} | "
                f"{str(d['question'])[:40]} | {ja} | {jb} | 人工复核关键点与证据冲突 |"
            )
    else:
        lines.append("（无不一致项）")

    verdict, reasons = _proxy_verdict(extra, m)
    lines += [
        "",
        "## 7. 结论与局限",
        "",
        f"- 本次仅 {sample.get('total')} 题，属于小样本探针，不足以支撑题型级、文档级细粒度结论。",
        "- 生成侧费用为字符长度估算，实际账单以服务商控制台为准。",
        "",
        f"**关键词代理可信度结论：{verdict}。**",
        "",
    ]
    for r in reasons:
        lines.append(f"- {r}")

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines), encoding="utf-8")


if __name__ == "__main__":
    raise SystemExit(main())
