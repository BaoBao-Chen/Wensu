"""冒烟脚本：历史会话服务链路（不打真实 API / 真实 LLM）

直接走 ``history_service``：建会话 → ``record_turn``（带引用）→ 导出
md / docx / json 三种格式，产物落到 ``--out-dir``，并打印关键字段校验结果。

用法:
    python scripts/smoke_history.py
    python scripts/smoke_history.py --out-dir data/smoke_history
"""
from __future__ import annotations

import argparse
import json
import sys
from io import BytesIO
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

from docx import Document

from app import db
from app.services import history_service

SAMPLE_CITATION = {
    "index": 1,
    "source": "doc_001.pdf",
    "text_snippet": "注意力机制通过加权求和聚合检索到的片段信息",
    "score": 0.82,
    "doc_id": "doc_001",
    "section_title": "第三章 方法",
    "section_path": "第三章/3.2 注意力",
    "page_start": 5,
    "page_end": 6,
    "chunk_id": "chunk-001",
}


def main() -> int:
    parser = argparse.ArgumentParser(description="历史会话服务冒烟")
    parser.add_argument("--out-dir", default="data/smoke_history", help="导出产物目录")
    args = parser.parse_args()

    out_dir = ROOT / args.out_dir
    out_dir.mkdir(parents=True, exist_ok=True)

    db.init_db()

    # 1. 记录一轮问答（自动新建会话）
    cid = history_service.record_turn(
        "第三章讲了什么方法",
        "第三章提出了注意力加权聚合方法。",
        citations=[SAMPLE_CITATION],
        retrieval={"recall_top_k": 20, "rerank_top_k": 6},
        verification={"passed": True},
        model="test-model",
    )
    conv = history_service.get_conversation(cid)
    print(f"[1] 会话已记录: id={cid} title={conv['title']}")

    # 2. 三种格式导出并落盘
    saved = []
    for fmt in ("md", "docx", "json"):
        data, filename, media_type = history_service.export_conversation(cid, fmt)
        target = out_dir / filename
        target.write_bytes(data)
        saved.append((fmt, target, media_type))
        print(f"[2] 导出 {fmt}: {target.name} ({len(data)} bytes, {media_type})")

    # 3. 校验：md/docx 引用三要素齐全；json 可解析
    md_text = (out_dir / saved[0][1].name).read_text(encoding="utf-8")
    for token in ("doc_001", "第三章 方法", "第 5-6 页"):
        assert token in md_text, f"md 缺少引用要素: {token}"
    print("[3] md 引用三要素（doc_id / 章节 / 页码）齐全")

    docx_doc = Document(BytesIO((out_dir / saved[1][1].name).read_bytes()))
    assert len(docx_doc.paragraphs) > 0
    print("[4] docx 可被 python-docx 重新打开，段落数:", len(docx_doc.paragraphs))

    payload = json.loads((out_dir / saved[2][1].name).read_text(encoding="utf-8"))
    assert payload["messages"][1]["citations"][0]["doc_id"] == "doc_001"
    print("[5] json 结构正确，citations 反序列化通过")

    print("冒烟通过 ✅")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
