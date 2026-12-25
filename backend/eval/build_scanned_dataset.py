# -*- coding: utf-8 -*-
"""扫描件评测题集生成器（12 篇语料标定配套）。

产出：
- ``eval/datasets/eval_qa_scanned.jsonl``：题目（对齐 ``eval_qa.jsonl`` 字段结构）
- ``eval/datasets/gold_chunks_scanned.jsonl``：gold 映射（对齐 ``gold_chunks.jsonl``）
- ``eval/results/scan_backcheck.json``：每题 OCR 页码回查明细（供报告引用）

题目全部由人工依据 collection 真实 chunk 正文反推；evidence 的 chunk_id / page /
section 取自 collection 元数据，页码再用 ``data/ocr/<doc_id>/page_XXXX.md`` 回查。
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parents[1]
DATASET_DIR = ROOT / "eval" / "datasets"
DUMP = ROOT / "eval" / "results" / "scanned_chunks_dump.jsonl"
OCR_ROOT = ROOT / "data" / "ocr"

TYPE_CN = {
    "single_doc_factual": "单文档事实数值题",
    "single_doc_process": "单文档方法过程题",
    "single_doc_specific": "文档专属题",
    "unanswerable": "无答案拒答题",
}

# (chunk 前缀, 回查 token 列表，归一化去空白后子串匹配)
SPEC: List[Dict[str, Any]] = [
    # ---------- b9f6984397e5 林爽 ----------
    {
        "id": "S01", "type": "single_doc_factual", "answerable": True,
        "question": "本文是以哪个大学生创新性实验项目为基础、采用什么技术来设计电机实验系统的？",
        "gold_answer": "以大学生创新性实验项目“基于 LabVIEW 的电机实验系统的设计”为基础，采用虚拟仪器技术设计电机实验系统。",
        "keywords": ["虚拟仪器技术", "LabVIEW", "电机实验系统"],
        "doc_id": "b9f6984397e5",
        "ev": [("0570d8945f847a43", ["虚拟仪器技术", "LabVIEW"])],
    },
    {
        "id": "S02", "type": "single_doc_factual", "answerable": True,
        "question": "本文实验所用三相异步电动机的额定功率 PN 和额定电压 UN 分别是多少？",
        "gold_answer": "PN=180W，UN=380V（IN=0.65A，Y 接法，nN=1400rpm）。",
        "keywords": ["180W", "380V"],
        "doc_id": "b9f6984397e5",
        "ev": [("edb6ee715dd5bece", ["180", "380"])],
    },
    {
        "id": "S03", "type": "single_doc_factual", "answerable": True,
        "question": "与传统仪器相比，虚拟仪器的价格大约是传统仪器的多少？",
        "gold_answer": "约为传统仪器价格的 1/5～1/10。",
        "keywords": ["1/5", "1/10"],
        "doc_id": "b9f6984397e5",
        "ev": [("7fc9ad6c1c53e064", ["1/5", "1/10"])],
    },
    {
        "id": "S04", "type": "single_doc_specific", "answerable": True,
        "question": "本文数据采集卡最终选用哪家公司的哪款模数转换芯片作为主芯片？",
        "gold_answer": "AD 公司（ADI）的 AD7891。",
        "keywords": ["AD7891"],
        "doc_id": "b9f6984397e5",
        "ev": [("f0dcb00c43d0845e", ["AD7891"])],
    },
    {
        "id": "S05", "type": "single_doc_factual", "answerable": True,
        "question": "本文数据传送电路最终选定哪种总线方案？",
        "gold_answer": "ISA 总线数据传输方案。",
        "keywords": ["ISA 总线"],
        "doc_id": "b9f6984397e5",
        "ev": [("90ba0de1d593c697", ["ISA 总线"])],
    },
    {
        "id": "S06", "type": "single_doc_process", "answerable": True,
        "question": "计算机数据采集系统由哪几部分组成？",
        "gold_answer": "由传感器、信号调理、数据采集硬件、数据传输总线、计算机主机和软件组成。",
        "keywords": ["传感器", "信号调理", "数据采集硬件", "数据传输总线", "计算机主机", "软件"],
        "doc_id": "b9f6984397e5",
        "ev": [("b39c771d0cdc74c3", ["传感器", "信号调理"])],
    },
    {
        "id": "S07", "type": "single_doc_factual", "answerable": True,
        "question": "本文测试系统开发选用的操作系统是什么？",
        "gold_answer": "Windows 2000。",
        "keywords": ["Windows 2000"],
        "doc_id": "b9f6984397e5",
        "ev": [("bd0fe5306230edcf", ["Windows 2000"])],
    },
    {
        "id": "S08", "type": "unanswerable", "answerable": False,
        "question": "本文电机实验系统采用的 DSP 主控芯片型号是什么？",
        "gold_answer": "", "keywords": [], "doc_id": "b9f6984397e5", "ev": [],
        "note": "正文数据采集卡主芯片为 AD7891，未选 DSP 主控芯片；属该文没有的内容。",
    },
    # ---------- 4556c3ac35cb 赵静贤 ----------
    {
        "id": "S09", "type": "single_doc_factual", "answerable": True,
        "question": "溶胶-凝胶法制备 TiO2 时，各原料的最佳体积配比（钛酸四丁酯:无水乙醇:去离子水:硝酸:乙酰丙酮）是多少？最佳反应温度是多少？",
        "gold_answer": "体积比 1:7:0.7:0.1:0.15，最佳反应温度 25–30℃。",
        "keywords": ["1:7:0.7:0.1:0.15", "25-30"],
        "doc_id": "4556c3ac35cb",
        "ev": [("ffd0feb1e37ac961", ["1:7:0.7:0.1:0.15", "25-30"])],
    },
    {
        "id": "S10", "type": "single_doc_factual", "answerable": True,
        "question": "以甲基橙为评价对象时，最佳煅烧温度、煅烧时间和催化剂用量分别是多少？",
        "gold_answer": "煅烧温度 600℃、煅烧时间 2h、催化剂用量 3g/L（0.06g）。",
        "keywords": ["600℃", "2h", "3g/L"],
        "doc_id": "4556c3ac35cb",
        "ev": [("5a7889fef1f18a03", ["600", "3g/L"])],
    },
    {
        "id": "S11", "type": "single_doc_factual", "answerable": True,
        "question": "自然界中 TiO2 常见的三种结晶形态是什么？",
        "gold_answer": "金红石型、锐钛矿型和板钛矿型。",
        "keywords": ["金红石型", "锐钛矿型", "板钛矿型"],
        "doc_id": "4556c3ac35cb",
        "ev": [("022bbd8378ad240f", ["金红石型", "锐钛矿型", "板钛矿型"])],
    },
    {
        "id": "S12", "type": "single_doc_process", "answerable": True,
        "question": "本文把纳米 TiO2 粉体制备方法归纳为哪两大类？",
        "gold_answer": "气相法和液相法两大类。",
        "keywords": ["气相法", "液相法"],
        "doc_id": "4556c3ac35cb",
        "ev": [("86a6c3ef0acfb5ae", ["气相法", "液相法"])],
    },
    {
        "id": "S13", "type": "single_doc_specific", "answerable": True,
        "question": "本文光催化性能评价选用的目标降解物是什么？",
        "gold_answer": "甲基橙（模拟印染废水）。",
        "keywords": ["甲基橙"],
        "doc_id": "4556c3ac35cb",
        "ev": [("fd947de8d1d885eb", ["甲基橙"])],
    },
    {
        "id": "S14", "type": "single_doc_factual", "answerable": True,
        "question": "脱脂棉模板制备的 TiO2 中空微管，其直径和壁厚分别约为多少？",
        "gold_answer": "直径 3–5μm，壁厚约 100nm。",
        "keywords": ["3-5μm", "100nm"],
        "doc_id": "4556c3ac35cb",
        "ev": [("ee32354e366a4b1c", ["3-5", "100nm"])],
    },
    {
        "id": "S15", "type": "single_doc_factual", "answerable": True,
        "question": "掺杂 Fe3+ 带状纳米 TiO2 样品在 150min 内对甲基橙的光催化效率分别是多少？",
        "gold_answer": "分别为 80.8%、85.6%、88.4%。",
        "keywords": ["80.8%", "85.6%", "88.4%"],
        "doc_id": "4556c3ac35cb",
        "ev": [("79506e853a8ec51d", ["80.8", "85.6", "88.4"])],
    },
    {
        "id": "S16", "type": "unanswerable", "answerable": False,
        "question": "本文采用水热法制备 TiO2 时使用的水热反应釜型号是哪一款？",
        "gold_answer": "", "keywords": [], "doc_id": "4556c3ac35cb", "ev": [],
        "note": "正文 1.3.3 仅综述水热法，实验未采用水热法，也未给反应釜型号。",
    },
    # ---------- dcc566739fc2 董亮 ----------
    {
        "id": "S17", "type": "single_doc_process", "answerable": True,
        "question": "汽车转向系统从纯机械转向开始，依次经历了哪些助力转向形式，最终发展到什么系统？",
        "gold_answer": "纯机械转向 → 液压助力转向（HPS）→ 电控液压助力转向（EHPS）→ 电动助力转向（EPS）→ 线控转向系统（SBW）。",
        "keywords": ["HPS", "EHPS", "EPS", "SBW"],
        "doc_id": "dcc566739fc2",
        "ev": [("472cbb017f01b4ea", ["HPS", "EHPS"])],
    },
    {
        "id": "S18", "type": "single_doc_factual", "answerable": True,
        "question": "按电动机布置位置不同，EPS 分为哪三种类型？",
        "gold_answer": "转向柱助力式（Column Type）、转向器齿轮助力式（Pinion Type）、齿条助力式（Rack Type）。",
        "keywords": ["转向柱助力式", "齿轮助力式", "齿条助力式"],
        "doc_id": "dcc566739fc2",
        "ev": [("749b3739c2e8b401", ["转向柱助力式", "齿条助力式"])],
    },
    {
        "id": "S19", "type": "single_doc_factual", "answerable": True,
        "question": "EPS 系统在机械转向系统基础上增加了哪几个组成部分？",
        "gold_answer": "电机减速器总成、转向盘转矩传感器及电控单元。",
        "keywords": ["电机减速器总成", "转矩传感器", "电控单元"],
        "doc_id": "dcc566739fc2",
        "ev": [("fe9c99e02eea2107", ["减速器总成", "转矩传感器", "电控单元"])],
    },
    {
        "id": "S20", "type": "single_doc_process", "answerable": True,
        "question": "本文整车机械模型与 EPS 控制模型分别在什么软件平台上建立？采用什么控制策略？",
        "gold_answer": "整车机械模型在 Modelica/Dymola 中建立，EPS 控制模型在 Matlab/Simulink 中建立，采用闭环目标电流 PID 控制策略。",
        "keywords": ["Dymola", "Simulink", "PID"],
        "doc_id": "dcc566739fc2",
        "ev": [("cbffcbda8c8104c0", ["Dymola", "Simulink", "PID"])],
    },
    {
        "id": "S21", "type": "single_doc_factual", "answerable": True,
        "question": "转向轻便性仿真试验中，未加助力和加助力时方向盘转矩分别约为多少？力矩减少了多少？",
        "gold_answer": "未加助力约 6 N·m，加助力约 2 N·m，力矩减少 66%。",
        "keywords": ["6 N·m", "2 N·m", "66%"],
        "doc_id": "dcc566739fc2",
        "ev": [("ade5a4de4edaccda", ["6 \\, N", "2 \\, N", "66%"])],
    },
    {
        "id": "S22", "type": "single_doc_factual", "answerable": True,
        "question": "车速超过多少时 EPS 停止助力？",
        "gold_answer": "车速超过 80km/h 时停止助力。",
        "keywords": ["80km/h"],
        "doc_id": "dcc566739fc2",
        "ev": [("49174b61e28d2919", ["80km/h"])],
    },
    {
        "id": "S23", "type": "single_doc_specific", "answerable": True,
        "question": "xPC Target 是什么公司基于什么体系框架的附加产品？它采用什么双机结构？",
        "gold_answer": "MathWorks 公司基于 RTW 体系框架的附加产品；采用双机型结构：宿主机运行 Simulink，目标机执行所生成代码。",
        "keywords": ["MathWorks", "RTW", "双机型"],
        "doc_id": "dcc566739fc2",
        "ev": [("5aca8358dd5d0296", ["RTW", "双机型"])],
    },
    {
        "id": "S24", "type": "unanswerable", "answerable": False,
        "question": "本文对装配 EPS 的实车进行了道路试验，实测整车油耗相比无 EPS 车型下降了多少？",
        "gold_answer": "", "keywords": [], "doc_id": "dcc566739fc2", "ev": [],
        "note": "本文仅做联合仿真与 xPC Target 无硬件实时仿真，未做实车道路试验与油耗实测。",
    },
    # ---------- fa6512869e40 宋林艳 ----------
    {
        "id": "S25", "type": "single_doc_factual", "answerable": True,
        "question": "据本文数据，2013 年我国高校毕业生人数将达到多少万？",
        "gold_answer": "699 万。",
        "keywords": ["699万"],
        "doc_id": "fa6512869e40",
        "ev": [("ef1c72dffbcc4255", ["699"])],
    },
    {
        "id": "S26", "type": "single_doc_specific", "answerable": True,
        "question": "本文问卷调查的调查样本是哪所学校的多少名全日制本科生，涵盖哪些科类？",
        "gold_answer": "中北大学 2000 名全日制本科生，涵盖理、工、社科、经济、管理、艺术、体育等科类。",
        "keywords": ["中北大学", "2000名", "全日制本科生"],
        "doc_id": "fa6512869e40",
        "ev": [("e8619c17864f7b94", ["2000名", "全日制本科生"])],
    },
    {
        "id": "S27", "type": "single_doc_factual", "answerable": True,
        "question": "本次问卷共发放、回收、有效问卷分别是多少份？回收率和有效率各是多少？",
        "gold_answer": "发放 2000 份，回收 1923 份（回收率 96.2%），有效 1888 份（有效率 94.4%）。",
        "keywords": ["1923", "1888", "96.2%", "94.4%"],
        "doc_id": "fa6512869e40",
        "ev": [("9284bb1be4308429", ["1923", "1888"])],
    },
    {
        "id": "S28", "type": "single_doc_process", "answerable": True,
        "question": "本文主要采用哪四种研究方法？",
        "gold_answer": "文献研究法、问卷调查法、个别访谈法、归纳与演绎等定性分析法。",
        "keywords": ["文献研究法", "问卷调查法", "个别访谈法", "定性分析"],
        "doc_id": "fa6512869e40",
        "ev": [("e57f897cd5f593e6", ["文献研究法", "问卷调查法", "个别访谈法"], [25])],
    },
    {
        "id": "S29", "type": "single_doc_factual", "answerable": True,
        "question": "毕业后近期打算中，立即找工作、考研、考公务员、自主创业的样本占比分别是多少？",
        "gold_answer": "立即找工作 40.2%，考研 25.1%，考公务员 22.8%，自主创业 8.2%。",
        "keywords": ["40.2%", "25.1%", "22.8%", "8.2%"],
        "doc_id": "fa6512869e40",
        "ev": [("ea0133df0bee124d", ["40.2", "25.1", "22.8"], [43])],
    },
    {
        "id": "S30", "type": "single_doc_specific", "answerable": True,
        "question": "本文把当前大学生择业观存在的突出问题概括为哪四个方面？",
        "gold_answer": "基层就业意识薄弱、没能制定详细可行的职业生涯规划、择业心态不够成熟稳定、择业理想目标偏高。",
        "keywords": ["基层就业意识薄弱", "职业生涯规划", "择业心态", "择业理想目标偏高"],
        "doc_id": "fa6512869e40",
        "ev": [
            ("207389bef50a1fe4", ["概括为四方面"]),
            ("13aebb586263fc97", ["基层就业意识薄弱"]),
            ("254cca4cb7887492", ["职业生涯规划"]),
            ("bbb306b50607c748", ["择业心态"]),
            ("c458e09e81e47e62", ["择业理想目标偏高"]),
        ],
    },
    {
        "id": "S31", "type": "unanswerable", "answerable": False,
        "question": "本文同时调查了北京、广州、上海三所高校毕业生的择业观并做了跨城市对比，三地样本量分别是多少？",
        "gold_answer": "", "keywords": [], "doc_id": "fa6512869e40", "ev": [],
        "note": "样本仅来自中北大学、以山西籍学生为主，无北京/广州/上海跨城市对比。",
    },
    {
        "id": "S32", "type": "unanswerable", "answerable": False,
        "question": "选择外资或三资企业的大学生，其平均期望月薪是多少？",
        "gold_answer": "", "keywords": [], "doc_id": "fa6512869e40", "ev": [],
        "note": "文中仅给出单位性质选择比例，未给出按单位性质分组的期望月薪。",
    },
]


def _norm(text: str) -> str:
    return re.sub(r"\s+", "", str(text or "").lower())


def load_dump() -> Dict[str, Dict[str, Any]]:
    out: Dict[str, Dict[str, Any]] = {}
    for line in DUMP.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        j = json.loads(line)
        out[j["chunk_id"]] = j
    return out


def load_ocr_page(doc_id: str, page: int) -> str:
    fp = OCR_ROOT / doc_id / f"page_{page:04d}.md"
    if not fp.exists():
        return ""
    return fp.read_text(encoding="utf-8")


def main() -> int:
    dump = load_dump()
    qa_rows: List[Dict[str, Any]] = []
    gold_rows: List[Dict[str, Any]] = []
    backcheck: List[Dict[str, Any]] = []
    errors: List[str] = []

    for spec in SPEC:
        evidences: List[Dict[str, Any]] = []
        gold_chunk_ids: List[str] = []
        gold_section_ids: List[str] = []
        gold_section_keys: List[str] = []
        gold_sections: List[str] = []
        back: Dict[str, Any] = {
            "id": spec["id"], "doc_id": spec["doc_id"], "answerable": spec["answerable"],
            "pages": [], "evidences": [], "status": "ok", "missing_tokens": [],
        }

        for ev_spec in spec["ev"]:
            prefix, tokens = ev_spec[0], ev_spec[1]
            extra_pages = ev_spec[2] if len(ev_spec) > 2 else []
            hit = next((c for cid, c in dump.items() if cid.startswith(prefix)), None)
            if hit is None:
                errors.append(f"{spec['id']}: chunk prefix {prefix} 未在 collection dump 中找到")
                continue
            page = int(hit["page_start"])
            pages = [page] + list(extra_pages)
            ocr_pages = {p: _norm(load_ocr_page(spec["doc_id"], p)) for p in pages}
            ocr_all = "".join(ocr_pages.values())
            missing = [t for t in tokens if _norm(t) not in ocr_all]
            if missing:
                back["missing_tokens"].extend(missing)
            token_page = {}
            for t in tokens:
                token_page[t] = [p for p in pages if _norm(t) in ocr_pages[p]]
            snippet = hit["text"][:300]
            ev = {
                "doc_id": spec["doc_id"],
                "chunk_id": hit["chunk_id"],
                "page": page,
                "section_id": hit["section_id"],
                "section_title": hit["section_title"],
                "section_path": hit["section_path"],
                "snippet": snippet,
                "keywords": spec["keywords"],
            }
            evidences.append(ev)
            gold_chunk_ids.append(hit["chunk_id"])
            if hit["section_id"] not in gold_section_ids:
                gold_section_ids.append(hit["section_id"])
                gold_section_keys.append(f"{spec['doc_id']}::{hit['section_id']}")
            if hit["section_title"] not in gold_sections:
                gold_sections.append(hit["section_title"])
            back["pages"].extend(pages)
            back["evidences"].append({
                "chunk_id": hit["chunk_id"], "page": page, "pages_checked": pages,
                "section_path": hit["section_path"], "tokens": tokens,
                "token_page": token_page, "missing": missing,
            })

        if spec["answerable"] and not evidences:
            errors.append(f"{spec['id']}: 可答题无有效 evidence")

        if back["missing_tokens"]:
            back["status"] = "token_missing"
        elif any(len(e.get("pages_checked") or []) > 1 for e in back["evidences"]):
            back["status"] = "spillover_ok"
        elif back["pages"]:
            back["status"] = "ok"
        backcheck.append(back)

        qa_row = {
            "id": spec["id"],
            "type": spec["type"],
            "type_cn": TYPE_CN[spec["type"]],
            "answerable": spec["answerable"],
            "question": spec["question"],
            "gold_answer": spec["gold_answer"],
            "gold_answer_keywords": spec["keywords"],
            "gold_doc_ids": [spec["doc_id"]] if spec["answerable"] else [],
            "gold_sections": gold_sections,
            "gold_evidence": evidences,
        }
        if spec.get("note"):
            qa_row["note"] = spec["note"]
        qa_rows.append(qa_row)

        gold_row = {
            "id": spec["id"],
            "type": spec["type"],
            "answerable": spec["answerable"],
            "question": spec["question"],
            "gold_doc_ids": [spec["doc_id"]] if spec["answerable"] else [],
            "gold_sections": gold_sections,
            "gold_section_ids": gold_section_ids,
            "gold_section_keys": gold_section_keys,
            "gold_chunk_ids": gold_chunk_ids,
            "gold_evidence": evidences,
            "gold_answer": spec["gold_answer"],
            "gold_answer_keywords": spec["keywords"],
            "method": "direct_chunk_id_from_real_collection",
        }
        gold_rows.append(gold_row)

    if errors:
        print("[FAIL] 题集构建校验未通过：")
        for e in errors:
            print("  -", e)
        return 1

    DATASET_DIR.mkdir(parents=True, exist_ok=True)
    qa_path = DATASET_DIR / "eval_qa_scanned.jsonl"
    gold_path = DATASET_DIR / "gold_chunks_scanned.jsonl"
    with qa_path.open("w", encoding="utf-8") as fp:
        for row in qa_rows:
            fp.write(json.dumps(row, ensure_ascii=False) + "\n")
    with gold_path.open("w", encoding="utf-8") as fp:
        for row in gold_rows:
            fp.write(json.dumps(row, ensure_ascii=False) + "\n")

    bc_path = ROOT / "eval" / "results" / "scan_backcheck.json"
    bc_path.parent.mkdir(parents=True, exist_ok=True)
    bc_path.write_text(json.dumps(backcheck, ensure_ascii=False, indent=2), encoding="utf-8")

    n_a = sum(1 for r in qa_rows if r["answerable"])
    print(f"[OK] 题集 {len(qa_rows)} 题（可答 {n_a} / 不可答 {len(qa_rows) - n_a}）")
    print(f"     qa: {qa_path}")
    print(f"     gold: {gold_path}")
    bad = [b["id"] for b in backcheck if b["status"] not in ("ok", "spillover_ok")]
    print(f"     回查异常题：{bad if bad else '无'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
