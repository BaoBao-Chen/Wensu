"""03b OCR 字准率人工抽检：对照高清位图人工转写 100 字左右基准文本，与 OCR 输出比对。

基准文本来自肉眼阅读渲染位图后逐字转写（GT），OCR 文本来自 03_ocr_test.py 保存的 txt。
字准率 = 序列匹配命中字符数 / GT 字符数（去空白后按字符级 difflib 对齐）。
"""
from __future__ import annotations

import difflib
import json
import pathlib
import re

OUT = pathlib.Path(__file__).parent / "_out" / "ocr"

# 人工转写基准（逐字读位图），key = OCR txt 文件前缀
GT = {
    "基于LabVIEW的_p26": {
        "ref_file": "基于LabVIEW的_p26.txt",
        "gt": ("因为驱动电压和绕组电流信号都是150Hz的低频信号，对运放没有特别的要求，"
               "所以选用通用型运放uA741即可满足要求。另外，只要差动运放使用同一个电源供电，"
               "那么，经过差动运放放大后的差模电压信号就是具有公共参考端的浮地信号。"),
        "note": "林爽 p26 第二段（正文密集段）",
    },
    "形貌可控纳米TiO__p24": {
        "ref_file": "形貌可控纳米TiO__p24.txt",
        "gt": ("印染废水通常含有芳香基、胺基、偶氮基等致癌物质，采用一般生物化学法降解率"
               "通常很低。大量研究发现，用纳米TiO2光催化降解染料，不仅能有效破坏染料中的发色"
               "基，而且可以破坏染料分子中的芳香基，达到完全降解的目的。"),
        "note": "赵静贤 p24 1.5.2 段（正文密集段）",
    },
}


def clean(s: str) -> str:
    return re.sub(r"\s+", "", s)


def char_level(gt: str, ocr: str) -> dict:
    sm = difflib.SequenceMatcher(None, gt, ocr, autojunk=False)
    matching = sum(b.size for b in sm.get_matching_blocks())
    ops = []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag != "equal":
            ops.append({"tag": tag, "gt": gt[i1:i2], "ocr": ocr[j1:j2]})
    return {
        "gt_chars": len(gt),
        "matching_chars": matching,
        "accuracy": round(matching / len(gt), 4),
        "edits": ops,
    }


def main() -> dict:
    result: list[dict] = []
    for key, item in GT.items():
        ocr_text = (OUT / item["ref_file"]).read_text(encoding="utf-8")
        gt = clean(item["gt"])
        ocr_clean = clean(ocr_text)
        # 在 OCR 文本中定位 GT 前缀所在段落，截取等长窗口比对
        prefix = gt[:12]
        pos = ocr_clean.find(prefix)
        window = ocr_clean[pos:pos + len(gt)] if pos >= 0 else ocr_clean
        rec = {"key": key, "note": item["note"], **char_level(gt, window)}
        result.append(rec)
        print(f"{key} 字准率={rec['accuracy']} ({rec['matching_chars']}/{rec['gt_chars']})  edits={rec['edits']}")

    summary = {
        "samples": result,
        "avg_accuracy": round(sum(r["accuracy"] for r in result) / len(result), 4),
    }
    # 合并进 ocr_result.json
    res_path = OUT / "ocr_result.json"
    payload = json.loads(res_path.read_text(encoding="utf-8"))
    payload["accuracy"] = summary
    res_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"ocr_accuracy": summary}


if __name__ == "__main__":
    main()
