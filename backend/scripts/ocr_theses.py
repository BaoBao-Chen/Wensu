"""云端 PaddleOCR-VL Job API 批量离线 OCR（一次性数据准备，在线链路不依赖）。

职责边界（硬约束）:
- 本脚本只做离线数据准备:提交任务 -> 轮询进度 -> 下载原始 jsonl -> 按物理页拆成
  per-page Markdown 落盘。在线服务只读本地 markdown,断网可跑,不调用本脚本。
- 不改动 ``backend/app/**``、不改动前端。
- token 仅从环境变量 / ``backend/.env`` 的 ``PADDLEOCR_TOKEN`` 读取,绝不写入任何
  .py/.md/.json/.log/.env.example,也绝不打印(含异常堆栈/headers);调试只打印长度。

页码映射（冒烟实测结论,2026-12-25,5 页切片,位图逐页比对确认;详见报告）:
- 一条 jsonl 记录可含 **多个** `layoutParsingResults` 项(实测 record0=4 项、record1=1 项),
  因此必须**跨记录按顺序展平**所有 item,一个 item = 一个物理页;不能按记录计数。
- 展平后 item 序号 0-based -> 物理页 1-based:item 0 对应 PDF 第 1 页,item k 对应第 k+1 页
  (已用渲染位图 Read 比对:第 1/2/3/5 页首行与 OCR markdown 首行一致)。payload 内无显式
  页码字段,顺序即页码。
- 落盘文件名 ``page_XXXX.md`` 与 PDF 物理页 **1-based** 一一对应;原始 jsonl 保留在
  同目录 ``raw.jsonl`` 供审计,``page_map.json`` 记录展平序号/记录号/项号与物理页的对应。

用法:
    # 5 页冒烟(切前 N 页成临时小 PDF,产物落到 <doc_id>/smoke/)
    python scripts/ocr_theses.py --doc b9f6984397e5 --limit-pages 5

    # 全量跑 4 篇(并发默认 2,上限 3;jobId 落 jobs.json 可续跑)
    python scripts/ocr_theses.py

    # 单篇全量 / 强制重跑 / 指定并发
    python scripts/ocr_theses.py --doc fa6512869e40
    python scripts/ocr_theses.py --doc <doc_id> --force
    python scripts/ocr_theses.py --concurrency 3
"""
from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import random
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests

ROOT = Path(__file__).resolve().parent.parent
ENV_FILE = ROOT / ".env"
CORPUS_DIR = ROOT / "data" / "corpus" / "theses"
OCR_DIR = ROOT / "data" / "ocr"
JOBS_FILE = OCR_DIR / "jobs.json"

# 注册表 doc_id 与 PDF 文件名一一对应(与 SQLite documents 表一致)
DOCS: list[dict[str, str]] = [
    {"doc_id": "b9f6984397e5", "filename": "基于LabVIEW的电机实验系统研究与设计_林爽.pdf"},
    {"doc_id": "4556c3ac35cb", "filename": "形貌可控纳米TiO_2的制备及光催化性能_赵静贤.pdf"},
    {"doc_id": "dcc566739fc2", "filename": "面向对象的电动助力转向系统仿真分析_董亮.pdf"},
    {"doc_id": "fa6512869e40", "filename": "高等教育大众化背景下大学生的择业观研究_宋林艳.pdf"},
    {"doc_id": "ce4fba161a56", "filename": "大学生太极拳锻炼态度及其影响因素的研究_王琳.pdf"},
]


def _discover_scanned_docs() -> list[dict[str, str]]:
    """扫描语料目录,把 DOCS 里没登记、但确实是纯图扫描件的 PDF 补进来。

    判定口径与 ``app/core/document_loader.py`` 一致:全文字符数 <= 阈值即扫描件。
    这样新增扫描件时不用手改 doc_id(它是 md5(绝对路径)[:12] 推出来的),只需要
    把 PDF 放进 ``data/corpus/theses/`` 再跑 ``--discover``。
    """
    import hashlib

    import pdfplumber

    known = {d["doc_id"] for d in DOCS}
    found: list[dict[str, str]] = []
    for pdf in sorted(CORPUS_DIR.glob("*.pdf")):
        doc_id = hashlib.md5(str(pdf.absolute()).encode("utf-8")).hexdigest()[:12]
        if doc_id in known:
            continue
        try:
            with pdfplumber.open(str(pdf)) as doc:
                chars = sum(len((pg.extract_text() or "").strip()) for pg in doc.pages)
        except Exception as exc:  # pragma: no cover - 坏文件跳过
            print(f"[skip] {pdf.name}: 打不开 ({exc})")
            continue
        if chars <= 2000:  # SCANNED_CHAR_THRESHOLD 同源口径
            found.append({"doc_id": doc_id, "filename": pdf.name})
    return found

DEFAULT_JOB_URL = "https://paddleocr.aistudio-app.com/api/v2/ocr/jobs"
DEFAULT_MODEL = "PaddleOCR-VL-1.8"
MAX_WORKERS_CAP = 3          # 并发硬上限:<=3
POLL_INTERVAL_SEC = 5.0
HTTP_TIMEOUT_SEC = 180
MAX_RETRIES = 6               # 429/5xx/网络异常最大重试次数
BACKOFF_CAP_SEC = 60.0

# 映射规则(冒烟实测):跨记录展平 layoutParsingResults,展平序号 k(0-based) -> 物理页 k+1(1-based)
FLATTEN_RULE = (
    "flatten layoutParsingResults across jsonl records in order; "
    "flat index k (0-based) -> physical page k+1 (1-based)"
)


# --------------------------------------------------------------------------- #
# 配置 / token（只读,不回显）
# --------------------------------------------------------------------------- #
def _read_env_file(path: Path) -> dict[str, str]:
    """极简 .env 解析;不引入 python-dotenv。"""
    out: dict[str, str] = {}
    if not path.is_file():
        return out
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def load_config() -> dict[str, str]:
    env = _read_env_file(ENV_FILE)
    token = os.environ.get("PADDLEOCR_TOKEN") or env.get("PADDLEOCR_TOKEN") or ""
    if not token:
        raise SystemExit("未找到 PADDLEOCR_TOKEN(环境变量或 backend/.env),终止。")
    cfg = {
        "token": token,
        "job_url": (os.environ.get("PADDLEOCR_JOB_URL") or env.get("PADDLEOCR_JOB_URL") or DEFAULT_JOB_URL).rstrip("/"),
        "model": os.environ.get("PADDLEOCR_MODEL") or env.get("PADDLEOCR_MODEL") or DEFAULT_MODEL,
    }
    # 只允许打印长度,绝不打印值
    print(f"[config] token 已加载(len={len(cfg['token'])}), model={cfg['model']}")
    return cfg


def new_session(token: str) -> requests.Session:
    """注意:multipart 提交时不要在此/请求上固定 Content-Type,否则 requests 无法
    自动生成 boundary,服务端直接 400。"""
    s = requests.Session()
    s.headers.update({"Authorization": f"Bearer {token}"})
    return s


# --------------------------------------------------------------------------- #
# 带指数退避(含 jitter)的 HTTP 调用
# --------------------------------------------------------------------------- #
def request_with_retry(
    session: requests.Session,
    method: str,
    url: str,
    stats: dict[str, int],
    **kwargs: Any,
) -> requests.Response:
    backoff = 2.0
    last_err: Exception | None = None
    kwargs.setdefault("timeout", HTTP_TIMEOUT_SEC)
    for attempt in range(MAX_RETRIES + 1):
        try:
            resp = session.request(method, url, **kwargs)
            if resp.status_code == 429 or 500 <= resp.status_code < 600:
                if attempt < MAX_RETRIES:
                    sleep = min(BACKOFF_CAP_SEC, backoff) + random.uniform(0, backoff)
                    stats["retries"] += 1
                    print(f"  [retry] HTTP {resp.status_code}, 退避 {sleep:.1f}s(第 {attempt + 1} 次)")
                    time.sleep(sleep)
                    backoff *= 2
                    continue
                resp.raise_for_status()
            return resp
        except requests.RequestException as exc:  # 连接超时/DNS/断连等
            last_err = exc
            if attempt < MAX_RETRIES:
                sleep = min(BACKOFF_CAP_SEC, backoff) + random.uniform(0, backoff)
                stats["retries"] += 1
                print(f"  [retry] 网络异常 {type(exc).__name__}, 退避 {sleep:.1f}s(第 {attempt + 1} 次)")
                time.sleep(sleep)
                backoff *= 2
                continue
            raise
    assert last_err is not None
    raise last_err


# --------------------------------------------------------------------------- #
# Job API
# --------------------------------------------------------------------------- #
def optional_payload() -> dict[str, Any]:
    """这批端正扫描件关掉方向分类/去扭曲/图表识别,省时间。"""
    return {
        "useDocOrientationClassify": False,
        "useDocUnwarping": False,
        "useChartRecognition": False,
    }


def submit_job(session: requests.Session, pdf_path: Path, cfg: dict[str, str], stats: dict[str, int]) -> str:
    with open(pdf_path, "rb") as fh:
        files = {"file": (pdf_path.name, fh, "application/pdf")}
        data = {
            "model": cfg["model"],
            "optionalPayload": json.dumps(optional_payload(), ensure_ascii=False),
        }
        resp = request_with_retry(session, "POST", cfg["job_url"], stats, data=data, files=files)
    body = resp.json()
    data = body.get("data") or body
    job_id = data.get("jobId") or data.get("id") or body.get("jobId")
    if not job_id:
        raise RuntimeError(f"提交响应未包含 jobId: keys={list(body.keys())}")
    return str(job_id)


def poll_job(session: requests.Session, job_id: str, cfg: dict[str, str], stats: dict[str, int]) -> dict[str, Any]:
    url = f"{cfg['job_url']}/{job_id}"
    while True:
        resp = request_with_retry(session, "GET", url, stats)
        body = resp.json()
        data = body.get("data") or body
        state = data.get("state")
        prog = data.get("extractProgress") or {}
        total = prog.get("totalPages")
        extracted = prog.get("extractedPages")
        if total is not None:
            print(f"  [{job_id}] 进度 {extracted}/{total}")
        if state == "done":
            return data
        if state == "failed":
            raise RuntimeError(f"任务失败: {data.get('errorMsg') or 'unknown error'}")
        time.sleep(POLL_INTERVAL_SEC)


def download_jsonl(session: requests.Session, json_url: str, dest: Path, stats: dict[str, int]) -> None:
    """下载 jsonl。注意:jsonUrl 是 BOS 预签名地址,必须**不带**业务 Authorization 头,
    否则 BOS 把 Bearer token 当成 BCE 签名,返回 400 MissingDateHeader。"""
    plain = requests.Session()
    resp = request_with_retry(plain, "GET", json_url, stats)
    body = resp.content
    # 校验:错误响应是单行、顶层带 code/message 且不含 result 的 JSON;
    # 正常产物是多行 jsonl,只解析首行探测,避免整文 JSONDecodeError。
    try:
        first_line = body.decode("utf-8").splitlines()[0]
        probe = json.loads(first_line)
        if isinstance(probe, dict) and "result" not in probe and ("code" in probe or "message" in probe):
            raise RuntimeError(f"jsonl 下载返回错误: code={probe.get('code')}, message={probe.get('message')}")
    except (UnicodeDecodeError, IndexError, json.JSONDecodeError):
        pass
    dest.write_bytes(body)


# --------------------------------------------------------------------------- #
# PDF 切片(冒烟用)与 jsonl 解析
# --------------------------------------------------------------------------- #
def slice_pdf(src: Path, dst: Path, n: int) -> None:
    from pypdf import PdfReader, PdfWriter

    reader = PdfReader(str(src))
    writer = PdfWriter()
    for i in range(min(n, len(reader.pages))):
        writer.add_page(reader.pages[i])
    dst.parent.mkdir(parents=True, exist_ok=True)
    with open(dst, "wb") as fh:
        writer.write(fh)


def pdf_page_count(path: Path) -> int:
    import fitz

    doc = fitz.open(path)
    n = doc.page_count
    doc.close()
    return n


def load_jsonl_records(jsonl_path: Path) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for line in jsonl_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            records.append(json.loads(line))
    return records


def iter_page_items(records: list[dict[str, Any]]):
    """跨记录按顺序展平 layoutParsingResults。

    Yields (record_index, item_index, item)。实测:一条记录可含多个 item,
    一个 item 对应一个物理页;展平顺序即物理页顺序。
    """
    for rec_index, rec in enumerate(records):
        lpr = (rec.get("result") or {}).get("layoutParsingResults") or []
        for item_index, item in enumerate(lpr):
            yield rec_index, item_index, item


def inspect_records(records: list[dict[str, Any]]) -> dict[str, Any]:
    """统计记录数、展平后的页数、每条记录的 item 数,供页码映射校准。"""
    items_per_record: list[dict[str, Any]] = []
    total_items = 0
    for rec_index, rec in enumerate(records):
        lpr = (rec.get("result") or {}).get("layoutParsingResults") or []
        md_items = [i for i, it in enumerate(lpr) if (it.get("markdown") or {}).get("text")]
        data_info = (rec.get("result") or {}).get("dataInfo") or {}
        items_per_record.append({
            "record_index": rec_index,
            "items": len(lpr),
            "markdown_items": md_items,
            "dataInfo_numPages": data_info.get("numPages"),
        })
        total_items += len(lpr)
    return {"records": len(records), "flattened_pages": total_items, "per_record": items_per_record}


def page_markdown_from_item(item: dict[str, Any]) -> str:
    md = item.get("markdown") or {}
    text = md.get("text")
    return text.strip() if text and text.strip() else ""


# --------------------------------------------------------------------------- #
# 账本(jobs.json):jobId 落盘,支持续跑/单篇重跑
# --------------------------------------------------------------------------- #
def load_ledger() -> dict[str, Any]:
    if JOBS_FILE.is_file():
        return json.loads(JOBS_FILE.read_text(encoding="utf-8"))
    return {}


def save_ledger(ledger: dict[str, Any]) -> None:
    OCR_DIR.mkdir(parents=True, exist_ok=True)
    JOBS_FILE.write_text(json.dumps(ledger, ensure_ascii=False, indent=2), encoding="utf-8")


def split_records_to_pages(
    doc_id: str,
    records: list[dict[str, Any]],
    work_dir: Path,
    mapping_rule: str,
) -> int:
    """把 jsonl 记录展平成 per-page markdown。

    映射规则(冒烟实测):跨记录按顺序展平 layoutParsingResults,
    展平序号 k(0-based) -> 物理页 k+1(1-based)。page_map.json 保留审计信息。
    """
    page_map: list[dict[str, Any]] = []
    written = 0
    for flat_index, (rec_index, item_index, item) in enumerate(iter_page_items(records)):
        page_no = flat_index + 1  # 1-based 物理页
        md = page_markdown_from_item(item)
        fname = f"page_{page_no:04d}.md"
        (work_dir / fname).write_text(md + "\n", encoding="utf-8")
        page_map.append({
            "page_no": page_no,
            "record_index": rec_index,
            "item_index": item_index,
            "chars": len(md),
        })
        written += 1
    audit = {
        "doc_id": doc_id,
        "mapping_rule": mapping_rule,
        "total_records": len(records),
        "total_pages": written,
        "pages": page_map,
    }
    (work_dir / "page_map.json").write_text(
        json.dumps(audit, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return written


def write_readme(doc_id: str, filename: str, work_dir: Path, total_pages: int) -> None:
    readme = f"""# OCR 产物说明 — {doc_id}

- 源 PDF: `{filename}`
- 生成时间(UTC): {datetime.now(timezone.utc).isoformat(timespec='seconds')}
- 页数: {total_pages}
- 命名规则: `page_XXXX.md` 与 PDF **物理页 1-based** 一一对应(`page_0001.md` = 第 1 页)。
- `raw.jsonl` 为云端 Job 返回的原始 jsonl(审计保留);`page_map.json` 为记录↔物理页映射审计。
- 本目录为一次性离线数据准备产物;在线服务只读本地 markdown,不依赖云端 OCR 链路。
"""
    (work_dir / "README.md").write_text(readme, encoding="utf-8")


# --------------------------------------------------------------------------- #
# 单篇处理
# --------------------------------------------------------------------------- #
def process_doc(
    doc: dict[str, str],
    cfg: dict[str, str],
    ledger: dict[str, Any],
    args: argparse.Namespace,
) -> dict[str, Any]:
    doc_id = doc["doc_id"]
    pdf = CORPUS_DIR / doc["filename"]
    if not pdf.is_file():
        raise FileNotFoundError(f"找不到 PDF: {pdf.name}")

    smoke = args.limit_pages > 0
    work_dir = OCR_DIR / doc_id / ("smoke" if smoke else "")
    work_dir.mkdir(parents=True, exist_ok=True)
    ledger_key = f"{doc_id}#smoke" if smoke else doc_id

    stats = {"retries": 0}
    started = time.time()
    entry = ledger.get(ledger_key, {})

    # 续跑:已完成且原始 jsonl 在位 -> 只补拆 markdown,不重新提交
    raw_jsonl = work_dir / "raw.jsonl"
    if (
        entry.get("state") == "done"
        and raw_jsonl.is_file()
        and not args.force
        and args.resume
    ):
        records = load_jsonl_records(raw_jsonl)
        n = split_records_to_pages(doc_id, records, work_dir, entry.get("mapping_rule", FLATTEN_RULE))
        print(f"[{doc_id}] 续跑命中已完成任务,复用 raw.jsonl,{n} 页")
        return {"doc_id": doc_id, "pages": n, "retries": stats["retries"], "elapsed": time.time() - started, "state": "done(cached)"}

    session = new_session(cfg["token"])

    job_id = entry.get("job_id") if (not args.force and args.resume) else None
    if not job_id:
        upload_path: Path
        if smoke:
            upload_path = work_dir / "slice.pdf"
            slice_pdf(pdf, upload_path, args.limit_pages)
            print(f"[{doc_id}] 冒烟切片: 前 {args.limit_pages} 页 -> {upload_path.name}")
        else:
            upload_path = pdf
        job_id = submit_job(session, upload_path, cfg, stats)
        entry = {
            "doc_id": doc_id,
            "filename": doc["filename"],
            "job_id": job_id,
            "submitted_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "state": "running",
            "smoke": smoke,
        }
        ledger[ledger_key] = entry
        save_ledger(ledger)
        print(f"[{doc_id}] 已提交 jobId={job_id}")
    else:
        print(f"[{doc_id}] 续跑已有 jobId={job_id}")

    data = poll_job(session, job_id, cfg, stats)
    result_url = data.get("resultUrl") or {}
    json_url = result_url.get("jsonUrl")
    if not json_url:
        raise RuntimeError("done 状态但缺少 resultUrl.jsonUrl")

    download_jsonl(session, json_url, raw_jsonl, stats)
    records = load_jsonl_records(raw_jsonl)
    inspection = inspect_records(records)
    expected_pages = args.limit_pages if smoke else pdf_page_count(pdf)
    n_pages = split_records_to_pages(doc_id, records, work_dir, FLATTEN_RULE)
    write_readme(doc_id, doc["filename"], work_dir, n_pages)
    page_count_match = n_pages == expected_pages
    if not page_count_match:
        print(f"  [warn] 页数不一致: OCR 展平 {n_pages} 页, PDF 期望 {expected_pages} 页")

    entry.update({
        "state": "done",
        "finished_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "total_pages": n_pages,
        "expected_pages": expected_pages,
        "page_count_match": page_count_match,
        "jsonl_path": str(raw_jsonl),
        "retry_count": stats["retries"],
        "inspection": inspection,
    })
    ledger[ledger_key] = entry
    save_ledger(ledger)

    elapsed = time.time() - started
    print(f"[{doc_id}] 完成: {n_pages} 页, 耗时 {elapsed:.1f}s, 重试 {stats['retries']} 次")
    return {"doc_id": doc_id, "pages": n_pages, "retries": stats["retries"], "elapsed": elapsed, "state": "done"}


def main() -> int:
    parser = argparse.ArgumentParser(description="云端 PaddleOCR-VL 批量离线 OCR")
    parser.add_argument("--doc", help="只跑指定 doc_id;缺省跑注册表全部 5 篇")
    parser.add_argument("--discover", action="store_true",
                        help="先扫描语料目录,把新出现的纯图扫描件自动补进待跑清单")
    parser.add_argument("--limit-pages", type=int, default=0, help="冒烟:只切前 N 页,产物落 smoke/")
    parser.add_argument("--concurrency", type=int, default=2, help=f"并发数,上限 {MAX_WORKERS_CAP}")
    parser.add_argument("--force", action="store_true", help="忽略账本,重新提交")
    parser.add_argument("--resume", action=argparse.BooleanOptionalAction, default=True,
                        help="续跑:复用 jobs.json 中已有 jobId 与已完成 raw.jsonl(默认开启;--no-resume 关闭)")
    args = parser.parse_args()

    args.concurrency = max(1, min(args.concurrency, MAX_WORKERS_CAP))

    cfg = load_config()
    ledger = load_ledger()

    docs = DOCS
    if args.discover:
        extra = _discover_scanned_docs()
        for item in extra:
            print(f"[discover] 新增扫描件: {item['filename']} -> {item['doc_id']}")
            DOCS.append(item)
        docs = DOCS
    if args.doc:
        docs = [d for d in DOCS if d["doc_id"] == args.doc]
        if not docs:
            raise SystemExit(f"注册表中找不到 doc_id={args.doc}")

    t0 = time.time()
    results: list[dict[str, Any]] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.concurrency) as pool:
        futures = {pool.submit(process_doc, d, cfg, ledger, args): d for d in docs}
        for fut in concurrent.futures.as_completed(futures):
            d = futures[fut]
            try:
                results.append(fut.result())
            except Exception as exc:  # 单篇失败不影响其他篇,可单独重跑
                print(f"[{d['doc_id']}] 失败: {type(exc).__name__}: {exc}")
                results.append({"doc_id": d["doc_id"], "pages": 0, "retries": -1, "elapsed": 0, "state": f"failed: {exc}"})

    total_pages = sum(r["pages"] for r in results)
    total_retries = sum(max(0, r["retries"]) for r in results)
    wall = time.time() - t0
    print("=" * 60)
    print(f"汇总: {len(results)} 篇, 总页数 {total_pages}, 总重试 {total_retries}, 墙钟 {wall:.1f}s")
    for r in sorted(results, key=lambda x: x["doc_id"]):
        print(f"  {r['doc_id']}: pages={r['pages']}, retries={r['retries']}, elapsed={r['elapsed']:.1f}s, state={r['state']}")
    return 0 if all(str(r["state"]).startswith("done") for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
