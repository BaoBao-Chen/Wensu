"""冒烟脚本：真实链路的历史会话与导出（打真实 HTTP + 真实 LLM/向量库）

与 ``smoke_history.py``（服务层自测、不联网）互补：本脚本验证**线上链路**
「问答 → 会话落库 → 三格式导出 → docx 可回读」是否真的通。

用法（需后端已在 http://127.0.0.1:8000 运行）:
    python scripts/smoke_history_http.py
    python scripts/smoke_history_http.py --collection thesis_bge_m3 --out-dir data/exports
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.request
from io import BytesIO
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

from docx import Document

QUESTIONS = [
    "该论文系统测试采用了哪些评估指标？",
    "这些指标分别在什么数据集上测得？",
]

DOCX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def _post_json(url: str, payload: dict, timeout: int = 300) -> dict:
    req = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _get_json(url: str, timeout: int = 300) -> dict:
    with urllib.request.urlopen(url, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _get_bytes(url: str, timeout: int = 300) -> tuple[bytes, str]:
    with urllib.request.urlopen(url, timeout=timeout) as resp:
        return resp.read(), resp.headers.get("Content-Type", "")


def main() -> int:
    parser = argparse.ArgumentParser(description="历史会话与导出（真实链路）")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--collection", default="thesis_bge_m3")
    parser.add_argument("--out-dir", default="data/exports")
    args = parser.parse_args()

    out_dir = ROOT / args.out_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    base = args.base_url.rstrip("/")

    # 1) 真实问答两轮：第一轮不带 conversation_id（自动建会话），第二轮带上
    conversation_id = None
    for turn, question in enumerate(QUESTIONS, start=1):
        payload = {"question": question, "collection": args.collection}
        if conversation_id:
            payload["conversation_id"] = conversation_id
        body = _post_json(f"{base}/api/chat", payload)
        conversation_id = body.get("conversation_id")
        assert conversation_id, "问答响应未回传 conversation_id"
        print(
            f"[{turn}] 问：{question}\n"
            f"    答：{(body.get('answer') or '')[:120].replace(chr(10), ' ')}…\n"
            f"    引用 {len(body.get('citations') or [])} 条，no_context={body.get('no_context')}，"
            f"会话 {conversation_id}"
        )

    # 2) 会话回读：4 条消息、引用含 doc_id/章节/页码
    conv = _get_json(f"{base}/api/conversations/{conversation_id}")
    messages = conv["messages"]
    assert len(messages) == 4, f"期望 4 条消息，实际 {len(messages)}"
    roles = [m["role"] for m in messages]
    assert roles == ["user", "assistant", "user", "assistant"], roles

    citation = next(
        (c for m in messages for c in (m.get("citations") or [])), None
    )
    assert citation, "会话消息里没有任何引用"
    for key in ("doc_id", "page_start"):
        assert citation.get(key) not in (None, ""), f"引用缺少 {key}"
    print(
        f"[回读] 消息 {len(messages)} 条；示例引用：{citation.get('doc_id')} · "
        f"{citation.get('section_title')} · 第 {citation.get('page_start')}-{citation.get('page_end')} 页"
    )

    # 3) 搜索命中（按标题）
    listing = _get_json(f"{base}/api/conversations?query={urllib.parse.quote(QUESTIONS[0][:8])}")
    assert listing["total"] >= 1, "会话搜索未命中"
    print(f"[搜索] query='{QUESTIONS[0][:8]}' → 命中 {listing['total']} 个会话")

    # 4) 三格式导出
    saved: dict[str, Path] = {}
    for fmt in ("md", "docx", "json"):
        data, media_type = _get_bytes(
            f"{base}/api/conversations/{conversation_id}/export?format={fmt}"
        )
        target = out_dir / f"{conversation_id}.{fmt}"
        target.write_bytes(data)
        saved[fmt] = target
        print(f"[导出] {fmt}: {target} ({len(data)} bytes, {media_type})")

    # 5) 校验导出内容
    md_text = saved["md"].read_text(encoding="utf-8")
    for token in (QUESTIONS[0][:6], citation["doc_id"]):
        assert token in md_text, f"md 缺少 {token}"
    assert "页" in md_text, "md 缺少页码标注"
    print("[校验] md 含问题、doc_id 与页码")

    docx_doc = Document(BytesIO(saved["docx"].read_bytes()))
    assert docx_doc.paragraphs, "docx 无法解析出段落"
    docx_text = "\n".join(p.text for p in docx_doc.paragraphs)
    assert citation["doc_id"] in docx_text, "docx 正文缺少 doc_id"
    print(f"[校验] docx 被 python-docx 重新打开成功，段落 {len(docx_doc.paragraphs)} 个")

    payload = json.loads(saved["json"].read_text(encoding="utf-8"))
    assert payload["conversation"]["id"] == conversation_id
    assert payload["messages"][1]["citations"], "json 缺少结构化 citations"
    print("[校验] json 结构正确，citations 已结构化")

    print(f"\n冒烟通过 ✅ 会话 {conversation_id}，导出目录 {out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())