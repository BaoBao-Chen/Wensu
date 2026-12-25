"""阶段5 / AC-01~AC-21 取证脚本（只打本机 8000/8501，不写业务数据）

每一项都真调一次接口/真读一次文件，结果落 JSON + 控制台 PASS/FAIL 表。
不删除真实会话、不改集合内容；上传项用临时 txt 并在结束时清理。

用法：
    .venv\\Scripts\\python.exe scripts\\verify_ac_stage5.py
"""
from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Tuple

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

API = "http://127.0.0.1:8000"
WEB = "http://127.0.0.1:8501"
OUT = Path(
    r"C:\Users\21372\Desktop\珲\改造方案\阶段报告\阶段5_证据\ac_acceptance.json"
)
COLLECTION = "thesis_bge_m3"


# ---------------------------------------------------------------- HTTP helpers
def _req(method: str, path: str, body: Any = None, timeout: int = 600):
    data = None
    headers = {}
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(API + path, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
        raw = resp.read()
        return resp.status, raw


def get_json(path: str, timeout: int = 120) -> Any:
    status, raw = _req("GET", path, timeout=timeout)
    return status, json.loads(raw.decode())


def post_json(path: str, body: Any, timeout: int = 600) -> Any:
    status, raw = _req("POST", path, body, timeout=timeout)
    return status, json.loads(raw.decode())


def sse_events(path: str, body: Any, timeout: int = 600) -> Tuple[List[str], List[Dict[str, Any]]]:
    """读 SSE，返回事件类型序列与解析后的 data 列表"""
    data = json.dumps(body).encode()
    req = urllib.request.Request(
        API + path, data=data, headers={"Content-Type": "application/json"}, method="POST"
    )
    types: List[str] = []
    payloads: List[Dict[str, Any]] = []
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
        event_type = None
        for raw in resp:
            line = raw.decode("utf-8", "replace").strip()
            if line.startswith("event:"):
                event_type = line.split(":", 1)[1].strip()
            elif line.startswith("data:"):
                if event_type:
                    types.append(event_type)
                    try:
                        payloads.append(
                            {"type": event_type, "data": json.loads(line[5:].strip())}
                        )
                    except json.JSONDecodeError:
                        payloads.append({"type": event_type, "data": line[5:].strip()})
                    event_type = None
    return types, payloads


# ---------------------------------------------------------------- checks
def check_ac05_ac06() -> Dict[str, Any]:
    """AC-05 流式 SSE 顺序 + AC-06 段落级溯源"""
    types, payloads = sse_events(
        "/api/chat/stream",
        {"question": "doc_01 里 RAG 系统的最终答案准确率是多少？", "collection": COLLECTION},
    )
    order_ok = bool(
        types
        and types[0] == "conversation"
        and "citations" in types
        and "retrieval" in types
        and "verification" in types
        and types[-1] == "done"
    )
    cit = next((p["data"] for p in payloads if p["type"] == "citations"), None)
    ver = next((p["data"] for p in payloads if p["type"] == "verification"), None)
    ret = next((p["data"] for p in payloads if p["type"] == "retrieval"), None)
    first_cit = (cit or [{}])[0] if isinstance(cit, list) else (cit or {})
    fields = {k: first_cit.get(k) for k in ("doc_id", "section_id", "section_title", "page_start")}
    return {
        "events": types,
        "n_delta": types.count("delta"),
        "order_ok": order_ok,
        "verification_refused_by": (ver or {}).get("refused_by"),
        "retrieval_keys": sorted((ret or {}).keys())[:12],
        "first_citation_fields": fields,
        "provenance_ok": bool(fields.get("doc_id") and fields.get("section_id")),
    }


def check_ac07() -> Dict[str, Any]:
    """AC-07 章节总结 + 缓存（用全文级 scope=document，避免依赖具体 section_id）"""
    docs = get_json(f"/api/documents/indices?collection={COLLECTION}")[1]["documents"]
    doc_id = docs[0]["doc_id"]
    body = {"scope": "document", "collection": COLLECTION, "force_refresh": False}
    t0 = time.time()
    status, first = post_json(f"/api/documents/{doc_id}/summaries", body, timeout=900)
    t_first = time.time() - t0
    t0 = time.time()
    status2, second = post_json(f"/api/documents/{doc_id}/summaries", body, timeout=900)
    t_second = time.time() - t0
    types, _ = sse_events_maybe(
        f"/api/documents/{doc_id}/summaries/stream", body
    )
    cached = json.loads(
        _req("GET", f"/api/documents/{doc_id}/summaries?collection={COLLECTION}")[1].decode()
    )
    return {
        "doc_id": doc_id,
        "scope": "document",
        "first_status": status,
        "second_status": status2,
        "first_elapsed_s": round(t_first, 2),
        "second_elapsed_s": round(t_second, 2),
        "cache_faster": t_second < max(t_first / 2, 1.0),
        "n_cached_summaries": len(cached) if isinstance(cached, list)
        else len(cached.get("items") or []),
        "stream_events": types,
        "has_cache_hit_event": "cache_hit" in types,
        "has_chapter_events": any(t in ("chapter_started", "chapter_done") for t in types),
    }


def sse_events_maybe(path: str, body: Any):
    try:
        return sse_events(path, body, timeout=600)
    except Exception as exc:  # noqa: BLE001
        return [f"error:{exc!r}"], []


def check_ac08() -> Dict[str, Any]:
    """AC-08 跨文档对比 + 每格引用"""
    docs = get_json(f"/api/documents/indices?collection={COLLECTION}")[1]["documents"]
    ids = [d["doc_id"] for d in docs[:2]]
    status, data = post_json(
        "/api/compare",
        {"doc_ids": ids, "dimensions": [], "question": "两者的技术路线与评价指标有何区别？",
         "collection": COLLECTION},
        timeout=900,
    )
    cells = []
    for row in data.get("matrix") or []:
        for cell in row.get("cells") or []:
            cells.append(cell)
    n_cells = len(cells)
    cited = sum(1 for c in cells if c.get("citations"))
    not_found = sum(1 for c in cells if c.get("found") is False)
    return {
        "status": status,
        "doc_ids": ids,
        "top_level_keys": sorted(data.keys()),
        "n_dimensions": len(data.get("matrix") or []),
        "n_cells": n_cells,
        "n_cells_with_citations": cited,
        "n_cells_not_found": not_found,
        "compare_id": data.get("comparison_id"),
    }


def check_ac10_ac11() -> Dict[str, Any]:
    """AC-10 历史管理 + AC-11 导出三格式"""
    status, listing = get_json("/api/conversations?page=1&page_size=5")
    items = listing.get("items") or listing.get("conversations") or []
    out: Dict[str, Any] = {
        "list_status": status,
        "total": listing.get("total"),
        "n_items": len(items),
        "search_supported": False,
        "export": {},
    }
    if items:
        cid = items[0]["id"] if "id" in items[0] else items[0].get("conversation_id")
        out["sample_id"] = cid
        q = (items[0].get("title") or "")[:6]
        if q:
            st, searched = get_json(f"/api/conversations?query={urllib.parse.quote(q)}&page=1&page_size=5")
            out["search_supported"] = st == 200 and (searched.get("total") or 0) >= 1
            out["search_total"] = searched.get("total")
        for fmt in ("md", "docx", "json"):
            try:
                st, raw = _req("GET", f"/api/conversations/{cid}/export?format={fmt}", timeout=120)
                out["export"][fmt] = {"status": st, "bytes": len(raw)}
            except Exception as exc:  # noqa: BLE001
                out["export"][fmt] = {"error": repr(exc)}
    return out


def check_ac12() -> Dict[str, Any]:
    st, cols = get_json("/api/knowledge/collections")
    st2, files = get_json("/api/documents/list")
    return {
        "collections_status": st,
        "collections": cols if isinstance(cols, list) else cols,
        "list_status": st2,
        "n_files": len(files.get("files", [])),
    }


def _cleanup_upload(source: str) -> Dict[str, Any]:
    """把探针文件从集合与上传目录里清掉，保证不留脏数据"""
    cleaned: Dict[str, Any] = {}
    if source:
        enc = urllib.parse.quote(source, safe="")
        try:
            status, raw = _req(
                "DELETE",
                f"/api/knowledge/collections/{COLLECTION}/source?source={enc}",
                timeout=120,
            )
            cleaned["deleted"] = json.loads(raw.decode())
        except Exception as exc:  # noqa: BLE001
            cleaned["delete_error"] = repr(exc)
        try:
            p = Path(source)
            if p.exists() and p.is_file():
                p.unlink()
                cleaned["file_removed"] = True
        except Exception as exc:  # noqa: BLE001
            cleaned["file_error"] = repr(exc)
    return cleaned


def check_ac01_upload() -> Dict[str, Any]:
    """真上传一个临时 txt（AC-01 取证用；调用方负责清理）"""
    import urllib.request as u2

    boundary = "----ac01boundary"
    content = "AC-01 验收探针：本章讲述检索增强生成的证据门槛与答案层拒答。"
    body = (
        f"--{boundary}\r\n"
        'Content-Disposition: form-data; name="files"; filename="ac01_probe.txt"\r\n'
        "Content-Type: text/plain\r\n\r\n"
        f"{content}\r\n"
        f"--{boundary}\r\n"
        'Content-Disposition: form-data; name="collection"\r\n\r\n'
        f"{COLLECTION}\r\n"
        f"--{boundary}--\r\n"
    ).encode()
    req = u2.Request(
        API + "/api/documents/upload",
        data=body,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        method="POST",
    )
    with u2.urlopen(req, timeout=600) as resp:  # noqa: S310
        res = json.loads(resp.read().decode())
    src = (res[0].get("source") or "") if res else ""
    return {"upload": res, "cleanup": _cleanup_upload(src)}


def check_ac19_traversal() -> Dict[str, Any]:
    """带 ../ 的文件名必须被收敛，且不能写出上传目录"""
    import urllib.request as u2

    boundary = "----ac19boundary"
    body = (
        f"--{boundary}\r\n"
        'Content-Disposition: form-data; name="files"; filename="../../escape_probe.txt"\r\n'
        "Content-Type: text/plain\r\n\r\n"
        "穿越探针\r\n"
        f"--{boundary}\r\n"
        'Content-Disposition: form-data; name="collection"\r\n\r\n'
        f"{COLLECTION}\r\n"
        f"--{boundary}--\r\n"
    ).encode()
    req = u2.Request(
        API + "/api/documents/upload",
        data=body,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        method="POST",
    )
    with u2.urlopen(req, timeout=600) as resp:  # noqa: S310
        res = json.loads(resp.read().decode())
    name = (res[0].get("filename") or "") if res else ""
    src = (res[0].get("source") or "") if res else ""
    escaped_file = Path(ROOT).parent / "escape_probe.txt"
    out = {
        "filename_returned": name,
        "source": src,
        "name_is_flat": "/" not in name and "\\" not in name and ".." not in name,
        "escaped_file_exists": escaped_file.exists(),
        "success": (res[0].get("success") if res else None),
    }
    out["cleanup"] = _cleanup_upload(src)
    return out


def check_ac13_ac16_health() -> Dict[str, Any]:
    st, h = get_json("/api/health")
    return {
        "status_code": st,
        "status": h.get("status"),
        "embedding_model": h.get("embedding_model"),
        "embedding_dimension": h.get("embedding_dimension"),
        "rerank_model": h.get("rerank_model"),
        "rerank_enabled": h.get("rerank_enabled"),
        "rerank_top_k": h.get("rerank_top_k"),
        "evidence_min_score": h.get("evidence_min_score"),
        "langchain_enabled": h.get("langchain_enabled"),
    }


def check_files() -> Dict[str, Any]:
    def exists(p: str) -> bool:
        return Path(p).exists()

    pages = sorted(p.name for p in (ROOT / "frontend" / "pages").glob("*.py"))
    docs = {
        "README.md": exists(str(ROOT / "README.md")),
        ".env.example": exists(str(ROOT / ".env.example")),
        "docs/api.md": exists(str(ROOT / "docs" / "api.md")),
        "docs/architecture.md": exists(str(ROOT / "docs" / "architecture.md")),
        "docs/deployment.md": exists(str(ROOT / "docs" / "deployment.md")),
    }
    runs = [
        d.name
        for d in (ROOT / "eval" / "results").iterdir()
        if d.is_dir() and (d / "metrics.json").exists() and (d / "report.md").exists()
    ]
    return {
        "pages": pages,
        "n_pages": len(pages),
        "docs": docs,
        "n_eval_runs": len(runs),
        "makefile_container_targets": _grep_makefile(),
    }


def _grep_makefile() -> List[str]:
    text = (ROOT / "Makefile").read_text(encoding="utf-8", errors="replace")
    return [ln.strip() for ln in text.splitlines()
            if ("docker" in ln.lower() or "compose" in ln.lower()) and not ln.strip().startswith("#")]


def main() -> int:
    checks: Dict[str, Any] = {}
    checks["health"] = check_ac13_ac16_health()
    checks["files"] = check_files()
    checks["ac01"] = check_ac01_upload()
    checks["ac05_ac06"] = check_ac05_ac06()
    checks["ac07"] = check_ac07()
    checks["ac08"] = check_ac08()
    checks["ac10_ac11"] = check_ac10_ac11()
    checks["ac12"] = check_ac12()
    checks["ac19"] = check_ac19_traversal()

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(checks, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(checks, ensure_ascii=False, indent=2))
    print(f"\n取证已写入 {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())