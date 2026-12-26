# -*- coding: utf-8 -*-
"""P7 副评校准实验：把人工裁决暴露的判据回灌副评（qwen4-max）评测提示词，在
"章节定位"子集（27 题）上重跑，量化校准前后与人工 gold 的一致性。

口径与约束
----------
- 对照 gold：``eval/manual_adjudication_27.json``（27 条人工裁决，pass1 口径）。
- 回答 / 检索证据 / 原始主副评结论：复用 ``eval/results/dual_full193/dual_full193.jsonl``，
  本轮**不重跑生成侧**，也**不调用主评**（DeepSeek 账户 402 余额不足）。
- 校准只作用于"章节定位"题型；提示词主体（``build_judge_prompt`` 原输出）保持字节稳定，
  仅在 user 提示词末尾追加一段"章节定位专用补充规则"。该追加由可选开关控制：
  命令行 ``--rubric/--no-rubric``，或环境变量 ``JUDGE_SECTION_RUBRIC_ENABLED``
  （默认关闭）。生产评测脚本（``dual_full193.py``）不经过本脚本，默认行为不变。
- 幂等续跑：结果按 qid 缓存到 ``results/p7_judge_calibration/calibration_27.jsonl``，
  已落盘且无错误的题跳过；``--force`` 强制重跑。
- 不引入新依赖；不设置 ``DASHSCOPE_API_KEY``，副评走 ``judge_clients`` 既有封装。

用法（在 ``backend/`` 目录下）::

    # 只打印将发送的提示词（不调 LLM）
    python -m eval.p7_judge_calibration --dry-run

    # 27 题章节定位子集，校准版提示词重跑副评（单 pass，temperature=0）
    python -m eval.p7_judge_calibration --subset section --rubric

    # 仅用已落盘结果重算指标（不调 LLM）
    python -m eval.p7_judge_calibration --report-only
"""
from __future__ import annotations

import argparse
import json
import math
import os
import time
from collections import Counter
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

ROOT = Path(__file__).resolve().parents[1]  # backend/
if str(ROOT) not in __import__("sys").path:
    __import__("sys").path.insert(0, str(ROOT))

from eval.judge_clients import (  # noqa: E402
    BudgetTracker,
    HttpJudge,
    JudgeCallError,
    VERDICTS,
    build_judge_prompt,
    read_dotenv_file,
    resolve_judge_configs,
)

# --------------------------------------------------------------------------- #
# 路径与常量
# --------------------------------------------------------------------------- #

DUAL_JSONL = ROOT / "eval" / "results" / "dual_full193" / "dual_full193.jsonl"
GOLD_JSON = ROOT / "eval" / "manual_adjudication_27.json"
ENV_PATH = ROOT / ".env"
OUT_DIR = ROOT / "eval" / "results" / "p7_judge_calibration"
CALIB_JSONL = OUT_DIR / "calibration_27.jsonl"
SUMMARY_JSON = OUT_DIR / "summary.json"
DRY_RUN_JSONL = OUT_DIR / "dry_run_prompts.jsonl"

# 三分类统一标签：judge 输出 wrong ↔ 人工 gold 输出 incorrect，统一映射到 incorrect。
LABELS: Tuple[str, ...] = ("correct", "partial", "incorrect")
_LABEL_NORM = {"wrong": "incorrect", "incorrect": "incorrect"}

# 章节定位题型专用补充规则（4 条判据，按人工裁决口径写死；仅本题型注入）。
SECTION_RUBRIC_BLOCK = """【章节定位类题型专用补充规则（仅本题型适用）】
本题为章节定位类题目，在上述通用判定口径之外，追加以下判据：
1. 答案只要核心章节/小节标题正确；多带上一级章节名、章节号或页码，不影响正确性，判 correct。
2. 答案缺失层级信息（上级章节名、章节号、页码等），但核心章节/小节标题正确，判 correct。
3. 答错章节、定位到错误小节，或答非所问，判 incorrect。
4. partial 仅用于：核心标题方向正确，但表述含糊到无法确认具体是哪一章节；不得因附加冗余信息、或层级信息缺失而压为 partial。"""

ENV_RUBRIC_FLAG = "JUDGE_SECTION_RUBRIC_ENABLED"
DEFAULT_BUDGET_CNY: float = 0.30
GEN_INPUT_CHARS_PER_TOKEN: float = 1.5


# --------------------------------------------------------------------------- #
# 读取与归一化
# --------------------------------------------------------------------------- #


def _load_jsonl(path: Path) -> List[Dict[str, Any]]:
    if not path.exists():
        return []
    rows: List[Dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            rows.append(json.loads(line))
    return rows


def norm_label(v: Any) -> str:
    s = str(v or "").strip().lower()
    return _LABEL_NORM.get(s, s)


def _first_verdict(block: Optional[Dict[str, Any]]) -> str:
    verdicts = (block or {}).get("verdicts") or []
    if not verdicts:
        return ""
    return norm_label(verdicts[0])


def _first_pass(block: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    passes = (block or {}).get("passes") or {}
    return next(iter(passes.values()), {}) or {}


# --------------------------------------------------------------------------- #
# 指标：一致率 / Cohen κ / 误压误抬
# --------------------------------------------------------------------------- #


def cohen_kappa(labels_a: Sequence[str], labels_b: Sequence[str],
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


def metrics_vs_human(pred: Sequence[str], human: Sequence[str],
                     categories: Sequence[str] = LABELS) -> Dict[str, Any]:
    n = len(pred)
    agree = sum(1 for a, b in zip(pred, human) if a == b)
    tp = sum(1 for p, h in zip(pred, human) if p == "correct" and h == "correct")
    pred_pos = sum(1 for p in pred if p == "correct")
    gold_pos = sum(1 for h in human if h == "correct")
    prec = round(tp / pred_pos, 4) if pred_pos else None
    rec = round(tp / gold_pos, 4) if gold_pos else None
    # 误压：人工 correct，评审压成 partial（方向偏严）
    compress = sorted(q for q, p, h in zip(IDS, pred, human) if p == "partial" and h == "correct")
    # 误抬：人工 partial，评审抬成 correct（方向偏宽）
    inflate = sorted(q for q, p, h in zip(IDS, pred, human) if p == "correct" and h == "partial")
    confusion: Dict[str, Dict[str, int]] = {a: {b: 0 for b in categories} for a in categories}
    for p, h in zip(pred, human):
        if p in confusion and h in confusion[p]:
            confusion[p][h] += 1
    return {
        "n": n,
        "agree_n": agree,
        "agree_rate": round(agree / n, 4) if n else None,
        "cohen_kappa": cohen_kappa(list(pred), list(human), list(categories)),
        "correct_precision": prec,
        "correct_recall": rec,
        "correct_tp": tp,
        "correct_pred_pos": pred_pos,
        "correct_gold_pos": gold_pos,
        "compress_correct_to_partial": compress,
        "compress_n": len(compress),
        "inflate_partial_to_correct": inflate,
        "inflate_n": len(inflate),
        "confusion": confusion,
    }


IDS: List[str] = []  # 当前子集题号（模块级，供 metrics 取题号）


# --------------------------------------------------------------------------- #
# 提示词组装（主体字节稳定，可选追加题型补充规则）
# --------------------------------------------------------------------------- #


def build_q(dual_row: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "question": dual_row.get("question"),
        "answerable": dual_row.get("answerable", True),
        "gold_answer": dual_row.get("gold_answer"),
        "gold_answer_keywords": dual_row.get("gold_keywords") or [],
    }


def assemble_prompt(dual_row: Dict[str, Any], rubric_enabled: bool) -> str:
    original = build_judge_prompt(
        build_q(dual_row), dual_row.get("answer") or "", dual_row.get("citations")
    )
    if not rubric_enabled:
        return original
    return original + "\n\n" + SECTION_RUBRIC_BLOCK


# --------------------------------------------------------------------------- #
# 主流程
# --------------------------------------------------------------------------- #


def load_subset() -> Tuple[List[Dict[str, Any]], Dict[str, Dict[str, Any]]]:
    gold = json.loads(GOLD_JSON.read_text(encoding="utf-8"))
    dual = {r["id"]: r for r in _load_jsonl(DUAL_JSONL)}
    missing = [g["qid"] for g in gold if g["qid"] not in dual]
    if missing:
        raise SystemExit(f"dual jsonl 缺题：{missing}")
    return gold, dual


def existing_cache() -> Dict[str, Dict[str, Any]]:
    out: Dict[str, Dict[str, Any]] = {}
    for r in _load_jsonl(CALIB_JSONL):
        if r.get("calibrated", {}).get("verdict") and not r.get("calibrated", {}).get("error"):
            out[str(r["id"])] = r
    return out


def run_calibration(args: argparse.Namespace) -> int:
    global IDS
    gold, dual = load_subset()
    if args.limit > 0:
        gold = gold[: args.limit]
    IDS = [g["qid"] for g in gold]

    file_env = read_dotenv_file(ENV_PATH)
    _main_cfg, sec_cfg, _mode = resolve_judge_configs(
        cli={},
        file_env=file_env,
        fallback_llm_model=file_env.get("LLM_MODEL", ""),
        fallback_llm_base_url=file_env.get("LLM_BASE_URL", ""),
        fallback_llm_api_key=file_env.get("LLM_API_KEY", ""),
    )

    rubric_enabled = args.rubric
    out_dir = OUT_DIR
    out_dir.mkdir(parents=True, exist_ok=True)
    cache = {} if args.force else existing_cache()

    judge = HttpJudge(sec_cfg)
    budget = BudgetTracker(cap_cny=args.budget_cny)
    rows: List[Dict[str, Any]] = []
    t0 = time.perf_counter()

    for idx, g in enumerate(gold, start=1):
        qid = g["qid"]
        d = dual[qid]
        if qid in cache:
            rows.append(cache[qid])
            continue

        prompt_original = assemble_prompt(d, False)
        prompt_calibrated = assemble_prompt(d, True)
        prompt = prompt_calibrated if rubric_enabled else prompt_original
        outcome: Dict[str, Any]
        if args.dry_run:
            outcome = {"verdict": "", "reason": "", "error": "dry-run，未调用 LLM"}
        else:
            try:
                one = judge.judge(prompt)
                outcome = {
                    "verdict": norm_label(one.get("verdict")),
                    "reason": one.get("reason", ""),
                    "parsed": one.get("parsed"),
                    "usage": one.get("usage") or {},
                    "protocol_used": one.get("protocol_used"),
                    "error": None,
                }
                budget.add(one.get("usage") or {})
            except JudgeCallError as exc:
                outcome = {"verdict": "", "reason": "", "error": str(exc)[:200],
                           "usage": {}, "protocol_used": None}
            except Exception as exc:  # noqa: BLE001 - 评测侧兜底，如实记录
                outcome = {"verdict": "", "reason": "",
                           "error": f"{type(exc).__name__}: {exc}"[:200],
                           "usage": {}, "protocol_used": None}

        row = {
            "id": qid,
            "bucket": g["bucket"],
            "question": d.get("question"),
            "gold_answer": d.get("gold_answer"),
            "answer": (d.get("answer") or "")[:600],
            "original_main": {
                "verdict": _first_verdict(d.get("main")),
                "reason": _first_pass(d.get("main")).get("reason"),
            },
            "original_secondary": {
                "verdict": _first_verdict(d.get("secondary")),
                "reason": _first_pass(d.get("secondary")).get("reason"),
            },
            "human": g["human"],
            "rubric_enabled": rubric_enabled,
            "prompt_chars": len(prompt),
            "prompt_chars_original": len(prompt_original),
            "prompt_chars_calibrated": len(prompt_calibrated),
            "prompt_original": prompt_original if args.dry_run else None,
            "prompt_calibrated": prompt_calibrated if args.dry_run else None,
            "calibrated": outcome,
        }
        rows.append(row)
        # 增量落盘，崩溃可续
        CALIB_JSONL.parent.mkdir(parents=True, exist_ok=True)
        with open(CALIB_JSONL, "w", encoding="utf-8") as fp:
            for r in rows:
                fp.write(json.dumps(r, ensure_ascii=False) + "\n")

        if not args.dry_run:
            print(f"  [{idx}/{len(gold)}] {qid} 原副评={row['original_secondary']['verdict']} "
                  f"校准={outcome['verdict'] or '-'} 人工={g['human']} "
                  f"累计 {budget.total_cost_est} 元")
        if budget.exceeded:
            print(f"[p7-calib] 预算触顶：{budget.total_cost_est} 元 > {args.budget_cny} 元，停手落盘")
            break

    if args.dry_run:
        with open(DRY_RUN_JSONL, "w", encoding="utf-8") as fp:
            for r in rows:
                fp.write(json.dumps(r, ensure_ascii=False) + "\n")
        print(f"[p7-calib] dry-run：{len(rows)} 题提示词已写入 {DRY_RUN_JSONL}")
        return 0

    summary = build_summary(gold, dual, rows, sec_cfg, rubric_enabled, budget,
                            elapsed_s=round(time.perf_counter() - t0, 1))
    SUMMARY_JSON.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[p7-calib] 完成：{SUMMARY_JSON}")
    return 0


def baseline_block(gold: List[Dict[str, Any]], dual: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    global IDS
    IDS = [g["qid"] for g in gold]
    sec_pred = [_first_verdict(dual[g["qid"]].get("secondary")) for g in gold]
    main_pred = [_first_verdict(dual[g["qid"]].get("main")) for g in gold]
    human = [g["human"] for g in gold]
    return {
        "secondary_vs_human": metrics_vs_human(sec_pred, human),
        "main_vs_human": metrics_vs_human(main_pred, human),
        "human_distribution": dict(Counter(human)),
    }


def build_summary(gold: List[Dict[str, Any]], dual: Dict[str, Dict[str, Any]],
                  rows: List[Dict[str, Any]], sec_cfg: Any, rubric_enabled: bool,
                  budget: BudgetTracker, elapsed_s: float) -> Dict[str, Any]:
    global IDS
    IDS = [g["qid"] for g in gold]
    human = [g["human"] for g in gold]
    calib_pred = [r["calibrated"].get("verdict") or "" for r in rows]
    orig_pred = [r["original_secondary"]["verdict"] for r in rows]

    changed = [r["id"] for r in rows if r["calibrated"].get("verdict")
               and r["calibrated"]["verdict"] != r["original_secondary"]["verdict"]]
    calib_metrics = metrics_vs_human(calib_pred, human)

    usage: Dict[str, Any] = {
        "calls": budget.calls,
        "prompt_tokens": budget.prompt_tokens,
        "completion_tokens": budget.completion_tokens,
        "reasoning_tokens": budget.reasoning_tokens,
        "total_tokens": budget.prompt_tokens + budget.completion_tokens,
        "cost_cny_est": budget.total_cost_est,
        "price_assumption": {
            "input_per_m_cny": budget.input_price_per_m,
            "output_per_m_cny": budget.output_price_per_m,
            "note": "沿用 judge_clients 保守计价口径；reasoning 计入输出 tokens；实际账单以服务商控制台为准。",
        },
    }

    return {
        "generated_at": datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds"),
        "dataset": str(GOLD_JSON),
        "n": len(gold),
        "judge_secondary": sec_cfg.descriptor(),
        "rubric_enabled": rubric_enabled,
        "rubric_block": SECTION_RUBRIC_BLOCK,
        "calibration_passes": 1,
        "baseline": baseline_block(gold, dual),
        "calibrated": calib_metrics,
        "calib_vs_original": {
            "changed_n": len(changed),
            "changed_ids": changed,
        },
        "usage": usage,
        "budget": {"cap_cny": args_budget_cap, "exceeded": budget.exceeded},
        "elapsed_s": elapsed_s,
        "per_question": rows,
    }


# 供 build_summary 读取的预算上限（main 中赋值）
args_budget_cap: float = DEFAULT_BUDGET_CNY


def report_only(args: argparse.Namespace) -> int:
    gold, dual = load_subset()
    rows = _load_jsonl(CALIB_JSONL)
    rows = [r for r in rows if r["id"] in {g["qid"] for g in gold}]
    budget = BudgetTracker(cap_cny=args.budget_cny)
    for r in rows:
        budget.add(r.get("calibrated", {}).get("usage") or {})
    summary = build_summary(gold, dual, rows, _stub_sec_cfg(),
                            rows[0].get("rubric_enabled", False) if rows else False,
                            budget, elapsed_s=0.0)
    SUMMARY_JSON.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[p7-calib] report-only：{SUMMARY_JSON}")
    return 0


def _stub_sec_cfg() -> Any:
    class _Cfg:
        def descriptor(self) -> Dict[str, str]:
            return {"role": "secondary", "note": "report-only，配置沿用 dual_full193.jsonl"}
    return _Cfg()


def build_arg_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="P7 副评校准实验（章节定位 27 题）")
    ap.add_argument("--subset", choices=["section"], default="section")
    ap.add_argument("--dry-run", action="store_true", help="只组装并落盘提示词，不调 LLM")
    ap.add_argument("--report-only", action="store_true", help="仅用已落盘结果重算指标")
    ap.add_argument("--force", action="store_true", help="忽略缓存，强制重跑")
    ap.add_argument("--limit", type=int, default=0, help="只跑前 N 题（探活用，0=全部）")
    ap.add_argument("--rubric", dest="rubric", action="store_true", default=None,
                    help="注入章节定位补充规则（校准版提示词）")
    ap.add_argument("--no-rubric", dest="rubric", action="store_false",
                    help="不注入补充规则（原始提示词）")
    ap.add_argument("--budget-cny", type=float, default=DEFAULT_BUDGET_CNY)
    return ap


def main() -> int:
    global args_budget_cap
    args = build_arg_parser().parse_args()
    args_budget_cap = args.budget_cny
    if args.rubric is None:
        # 默认读环境变量；未设置则关闭（生产默认行为不变）
        args.rubric = os.environ.get(ENV_RUBRIC_FLAG, "").lower() in ("1", "true", "yes")
    if args.report_only:
        return report_only(args)
    return run_calibration(args)


if __name__ == "__main__":
    raise SystemExit(main())
