"""对话问答接口"""
from __future__ import annotations

import asyncio
import hashlib
import json
import time
from typing import Any, AsyncIterator, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from sse_starlette.sse import EventSourceResponse

from app.config import get_settings
from app.core.llm_client import ChatMessage
from app.core.rag_engine import LLMGenerationError, RAGEngine
from app.db import session, utc_now
from app.models.chat import ChatRequest, ChatResponse, CitationModel, FeedbackRequest
from app.services import history_service
from app.services.engine_provider import get_rag_engine
from app.utils.logger import logger

router = APIRouter(prefix="/api/chat", tags=["chat"])

# 需要按 JSON 序列化的事件（其余事件是纯文本增量）
_JSON_EVENTS = {"citations", "retrieval", "verification", "conversation", "steps", "message"}

# 带进 LLM 的历史上下文最大消息条数（超出取最近若干轮）
_HISTORY_MAX_MESSAGES = 12

# 上游生成失败时对外的脱敏文案；原始异常只进日志，不进答案 / reason / 落库
_PUBLIC_GENERATION_ERROR = "回答生成失败，请稍后重试"

# steps 事件固定的 7 个步骤 id（前端只按 id 绑定图标与顺序）
_STEP_IDS = ["intent", "recall", "section", "rerank", "crosscheck", "conflict", "compose"]


def _build_steps(
    retrieval: Any,
    no_evidence: bool,
    citations: Any = None,
    timings: Any = None,
) -> list[dict]:
    """按检索指标组装 7 步过程面板；未埋点的步骤 ``elapsed_ms=None``，不编造数值。

    两段式回填：
    - 第一段（检索阶段）：``timings=None``，crosscheck / conflict / compose 的
      ``elapsed_ms`` 为 null，因为生成与校验尚未结束，测不到真实耗时；
    - 第二段（生成结束后）：路由层把引擎 ``step_timings`` 事件里的实测耗时传入，
      同 id 步骤覆盖更新，前端按 id upsert 渲染，不追加重复行。

    可用实测耗时（来自 retrieval metric）：
    - ``intent_latency_ms``：意图判定（仅跨文档通道触发时埋点）；
    - ``recall_latency_ms``：向量召回（嵌入 + 检索）；
    - ``rerank_latency_ms``：语义重排。

    ``section`` 这一步的 detail 由**真实 citations 的 section_path 去重**得到，
    不是写死的文案；chat 链路没有独立的多文档冲突判定检测器，conflict 的
    ``elapsed_ms`` 保持 null，对比一致性由 /compare 链路负责。
    """
    metric: dict = retrieval if isinstance(retrieval, dict) else {}
    timing: dict = timings if isinstance(timings, dict) else {}
    candidates = metric.get("candidates")
    kept = metric.get("kept")
    max_score = metric.get("evidence_max_score")

    def _detail_recall() -> str:
        if candidates is None:
            return ""
        return f"召回 {candidates} 个候选片段"

    def _detail_rerank() -> str:
        parts = []
        if kept is not None:
            parts.append(f"过门槛保留 {kept} 段")
        if max_score is not None:
            parts.append(f"最高相关得分 {max_score}")
        return "，".join(parts)

    def _detail_section() -> tuple[str, bool]:
        """用 citations 的真实章节路径聚合：命中几个章节、首个章节标题是什么"""
        paths: list[str] = []
        titles: list[str] = []
        for cite in citations or []:
            if not isinstance(cite, dict):
                continue
            path = (cite.get("section_path") or "").strip()
            title = (cite.get("section_title") or "").strip()
            key = path or title
            if key and key not in paths:
                paths.append(key)
                titles.append(title or path.split(">")[-1].strip())
        if not paths:
            return ("未定位到章节（无引用片段）", False)
        head = titles[0] if titles else ""
        if len(paths) == 1:
            return (f"定位到 1 个章节：{head}", True)
        return (f"定位到 {len(paths)} 个章节，首个：{head}", True)

    section_detail, section_hit = _detail_section()
    skipped = "skipped" if no_evidence else "done"
    return [
        {
            "id": "intent",
            "label": "解析问题意图",
            "detail": "判定单文档问答 / 跨文档比对意图",
            "elapsed_ms": metric.get("intent_latency_ms"),
            "status": "done",
        },
        {
            "id": "recall",
            "label": "全文向量检索",
            "detail": _detail_recall(),
            "elapsed_ms": metric.get("recall_latency_ms"),
            "status": "done",
        },
        {
            "id": "section",
            "label": "按章节结构定位",
            "detail": section_detail,
            "elapsed_ms": None,
            "status": "done" if section_hit else skipped,
        },
        {
            "id": "rerank",
            "label": "重排模型精排",
            "detail": _detail_rerank(),
            "elapsed_ms": metric.get("rerank_latency_ms"),
            "status": "done",
        },
        {
            "id": "crosscheck",
            "label": "交叉验证",
            "detail": "证据逐项与原文比对",
            "elapsed_ms": timing.get("crosscheck_ms"),
            "status": skipped,
        },
        {
            "id": "conflict",
            "label": "冲突判定",
            "detail": "多文档结论一致性判定",
            "elapsed_ms": timing.get("conflict_ms"),
            "status": skipped,
        },
        {
            "id": "compose",
            "label": "生成答案",
            "detail": "逐句绑定原文片段并标注页码",
            "elapsed_ms": timing.get("compose_ms"),
            "status": skipped if no_evidence else "done",
        },
    ]


def _to_chat_messages(history) -> list[ChatMessage]:
    if not history:
        return []
    return [ChatMessage(m.role, m.content) for m in history]


def _history_from_db(conversation_id: Optional[str]) -> list[ChatMessage]:
    """按服务端会话 DB 重建历史上下文；客户端传入的 history 不予采信。

    已有会话的历史轮次以 SQLite 为准（防伪造历史注入上下文）；读取失败 /
    会话不存在时按空上下文处理，不阻断问答主流程。
    """
    if not conversation_id:
        return []
    try:
        conv = history_service.get_conversation(conversation_id, with_messages=True)
    except Exception as exc:  # pragma: no cover - 历史不可用不阻断问答
        logger.warning(f"读取会话历史失败，按空上下文处理: {exc}")
        return []
    if not conv:
        return []
    messages: list[ChatMessage] = []
    for m in (conv.get("messages") or [])[-_HISTORY_MAX_MESSAGES:]:
        role = m.get("role")
        if role not in ("user", "assistant", "system"):
            continue
        content = (m.get("content") or "").strip()
        if content:
            messages.append(ChatMessage(role, m["content"]))
    return messages


def _validate_doc_ids(doc_ids: Optional[List[str]]) -> List[str]:
    """校验限定检索的 doc_id 真实存在；幽灵 id 返回 400 并在 detail 中列出。

    不存在的文档不静默收窄检索范围；去重后保持原顺序。
    """
    if not doc_ids:
        return []
    ids = list(
        dict.fromkeys(str(d).strip() for d in doc_ids if str(d).strip())
    )
    if not ids:
        return []
    existing: set[str] = set()
    with session() as conn:
        placeholders = ",".join("?" for _ in ids)
        rows = conn.execute(
            f"SELECT doc_id FROM documents WHERE doc_id IN ({placeholders})",
            ids,
        ).fetchall()
        existing = {row["doc_id"] for row in rows}
    invalid = [d for d in ids if d not in existing]
    if invalid:
        raise HTTPException(
            status_code=400,
            detail={"message": "存在不存在的文档 ID", "invalid_doc_ids": invalid},
        )
    return ids


def _serialize(event: dict) -> dict:
    """把引擎事件转成 SSE 帧：结构化事件走 JSON，delta/error 走纯文本"""
    kind = event["type"]
    data: Any = event.get("data")
    if kind in _JSON_EVENTS:
        payload = json.dumps(data if data is not None else {}, ensure_ascii=False)
    else:
        payload = "" if data is None else str(data)
    return {"event": kind, "data": payload}


def _build_session_key(request: Optional[Request], payload: ChatRequest, collection: str) -> str:
    """客户端稳定标识：优先用前端固定标识，否则用 UA + IP + collection 哈希"""
    explicit = (payload.session_key or "").strip()
    if explicit:
        return explicit
    ua = ""
    ip = ""
    if request is not None:
        ua = request.headers.get("user-agent", "") or ""
        ip = request.client.host if request.client else ""
    raw = f"{ua}|{ip}|{collection}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def _resolve_conversation_id(
    payload: ChatRequest,
    collection: str,
    request: Optional[Request] = None,
) -> tuple[Optional[str], bool]:
    """阶段3.1：确定本轮归属的会话。

    返回 ``(conversation_id, created)``；``created=True`` 表示本轮新建，
    便于在"没产出任何内容"时回收空会话。

    解析顺序：
    1. ``new_conversation=True``（前端 /chat/new 首问）→ **直接新建**，即使同时带了
       ``conversation_id`` 也忽略该旧会话（显式新建意图优先，Q-01：新对话不得并进
       上一条会话）；
    2. 传了 ``conversation_id`` → 校验存在性后直接使用；
    3. 未传 → 同一 ``session_key`` 在复用窗口内取最近会话（同一 collection）；
    4. 仍未命中 → 同一客户端重复问同一句、或窗口内已有"同一句的单轮会话"，
       直接复用那条会话（避免侧栏并排出两条同名会话）；
    5. 仍未命中 → 新建会话并落 ``session_key``。

    任何异常返回 ``(None, False)``，不影响问答主流程。
    """
    try:
        settings = get_settings()
        session_key = _build_session_key(request, payload, collection)
        if payload.new_conversation:
            title = (payload.question or "").strip()[:20] or "新对话"
            return history_service.create_conversation(
                title=title, collection=collection, session_key=session_key
            )["id"], True
        if payload.conversation_id:
            conv = history_service.get_conversation(
                payload.conversation_id, with_messages=False
            )
            if conv:
                return conv["id"], False
        reused = history_service.find_recent_conversation(
            session_key,
            collection=collection,
            within_minutes=settings.conversation_reuse_window_minutes,
        )
        if reused:
            return reused["id"], False
        same_question = history_service.find_conversation_by_first_question(
            payload.question or "",
            collection=collection,
            session_key=session_key,
        )
        if same_question:
            return same_question["id"], False
        title = (payload.question or "").strip()[:20] or "新对话"
        return history_service.create_conversation(
            title=title, collection=collection, session_key=session_key
        )["id"], True
    except Exception as exc:  # pragma: no cover - 历史功能不可用不应阻断问答
        logger.warning(f"会话初始化失败，本轮不写历史: {exc}")
        return None, False


def _discard_empty_conversation(conversation_id: Optional[str], created: bool) -> None:
    """本轮没有任何产出（异常中断/客户端提前断开）时回收刚建的空会话"""
    if not conversation_id or not created:
        return
    try:
        conv = history_service.get_conversation(conversation_id, with_messages=True)
        if conv is not None and not conv["messages"]:
            history_service.delete_conversation(conversation_id)
    except Exception as exc:  # pragma: no cover
        logger.warning(f"回收空会话失败: {exc}")


def _persist_turn(
    *,
    conversation_id: Optional[str],
    question: str,
    answer: str,
    collection: str,
    citations: Any,
    retrieval: Any,
    verification: Any,
    no_context: bool,
    latency_ms: int,
    first_token_ms: Optional[int],
    replace_message_id: Optional[str] = None,
) -> Optional[dict]:
    """把一轮问答写入 SQLite；返回 assistant 消息行（含 id / turn_index）。

    - 传了 ``replace_message_id``（Q-02 重新生成）→ **原地覆盖**该轮答案，
      不新增 user/assistant，会话内不出现重复 turn；
      覆盖失败（消息不存在/不属于本会话）时回退为追加，保证内容不丢；
    - 其余情况正常追加一对 user + assistant。

    任何异常都只记日志，不影响返回；落库失败时返回 None。
    """
    if not conversation_id:
        return None
    try:
        retrieval_meta = {"retrieval": retrieval, "verification": verification}
        if replace_message_id:
            replaced = history_service.replace_message(
                conversation_id, replace_message_id, answer,
                citations=citations, retrieval=retrieval_meta,
                no_context=no_context, latency_ms=latency_ms,
                first_token_ms=first_token_ms,
            )
            if replaced is not None:
                return replaced
            logger.info(
                f"重新生成目标消息 {replace_message_id} 不可覆盖，回退为追加新轮次"
            )
        history_service.append_message(
            conversation_id, "user", question,
            citations=None, retrieval=None,
            no_context=no_context, latency_ms=latency_ms,
            first_token_ms=first_token_ms,
        )
        assistant = history_service.append_message(
            conversation_id, "assistant", answer,
            citations=citations, retrieval=retrieval_meta,
            no_context=no_context, latency_ms=latency_ms,
            first_token_ms=first_token_ms,
        )
        return assistant
    except Exception as exc:  # pragma: no cover
        logger.warning(f"历史落库失败（本轮不记录）: {exc}")
        return None


@router.post("", response_model=ChatResponse)
def chat(
    payload: ChatRequest,
    request: Request,
    engine: RAGEngine = Depends(get_rag_engine),
):
    """同步问答 (非流式)"""
    if payload.stream:
        raise HTTPException(
            status_code=400,
            detail="流式请求请使用 /api/chat/stream 端点",
        )
    settings = get_settings()
    collection = payload.collection or settings.default_collection
    doc_ids = _validate_doc_ids(payload.doc_ids)
    conversation_id, created = _resolve_conversation_id(payload, collection, request)
    # 历史以服务端 DB 为准；客户端传入的 history 不采信（防伪造历史注入上下文）
    history = _history_from_db(conversation_id)
    question = payload.question.strip()

    started = time.perf_counter()
    try:
        result = engine.query(
            question=question,
            collection=collection,
            history=history,
            doc_ids=doc_ids,
            deep=payload.deep,
            force_cite=payload.force_cite,
        )
    except LLMGenerationError as exc:
        logger.warning(f"非流式问答生成失败: {exc}")
        # 失败整轮不落库：不写 user 行，也不把报错文案/空答案写成 assistant 行
        _discard_empty_conversation(conversation_id, created)
        raise HTTPException(status_code=502, detail=_PUBLIC_GENERATION_ERROR)
    latency_ms = int((time.perf_counter() - started) * 1000)

    if not result.answer.strip():
        _discard_empty_conversation(conversation_id, created)
        raise HTTPException(status_code=502, detail=_PUBLIC_GENERATION_ERROR)

    _persist_turn(
        conversation_id=conversation_id,
        question=question,
        answer=result.answer,
        collection=collection,
        citations=result.citations,
        retrieval=result.retrieval,
        verification=result.verification,
        no_context=result.no_context,
        latency_ms=latency_ms,
        first_token_ms=None,
        replace_message_id=payload.replace_message_id,
    )

    return ChatResponse(
        question=result.question,
        answer=result.answer,
        citations=[
            CitationModel(
                index=c.index,
                source=c.source,
                text_snippet=c.text_snippet,
                score=c.score,
                doc_id=c.doc_id,
                doc_name=c.doc_name,
                section_id=c.section_id,
                section_title=c.section_title,
                section_path=c.section_path,
                page_start=c.page_start,
                page_end=c.page_end,
                chunk_id=c.chunk_id,
                vector_score=c.vector_score,
            )
            for c in result.citations
        ],
        no_context=result.no_context,
        collection=collection,
        verification=result.verification,
        retrieval=result.retrieval,
        conversation_id=conversation_id,
        refused_by=result.refused_by,
    )


@router.post("/stream")
async def chat_stream(
    payload: ChatRequest,
    request: Request,
    engine: RAGEngine = Depends(get_rag_engine),
):
    """流式问答 (SSE)

    事件流格式（顺序固定）:
    - event: conversation  -> 本轮会话 ID (JSON 对象，阶段3 新增；历史功能不可用时为空)
    - event: citations     -> 引用列表 (JSON 数组，含 doc_id/section_title/page_start/chunk_id)
    - event: steps         -> 第一段步骤帧（检索阶段实时下发；生成后三步 elapsed_ms=null）
    - event: retrieval     -> 本次召回/重排过程指标 (JSON 对象)
    - event: delta          -> 增量 token (字符串，多条)
    - event: verification   -> 答案校验结果 (JSON 对象)
    - event: message       -> 落库后的 assistant 消息 id（JSON: {message_id, turn_index}）
    - event: steps         -> 第二段步骤回填帧（同 id 覆盖更新生成后三步的实测耗时）
    - event: done           -> 结束标志
    - event: error          -> 错误消息（仅在异常时出现）
    """
    settings = get_settings()
    collection = payload.collection or settings.default_collection
    doc_ids = _validate_doc_ids(payload.doc_ids)
    conversation_id, created = _resolve_conversation_id(payload, collection, request)
    # 历史以服务端 DB 为准；客户端传入的 history 不采信（防伪造历史注入上下文）
    history = _history_from_db(conversation_id)
    question = payload.question.strip()

    async def event_generator() -> AsyncIterator[dict]:
        started = time.perf_counter()
        first_token_ms: Optional[int] = None
        answer_parts: list[str] = []
        citations: Any = []
        retrieval: Any = None
        verification: Any = None
        step_timings: Any = None
        no_context = False
        failed = False
        got_done = False
        aborted = False
        assistant_msg: Optional[dict] = None

        yield _serialize({"type": "conversation", "data": {"conversation_id": conversation_id}})
        try:
            async for event in engine.aquery_stream(
                question=question,
                collection=collection,
                history=history,
                doc_ids=doc_ids,
                deep=payload.deep,
                force_cite=payload.force_cite,
            ):
                # 周期性探测客户端断开：断开即停止拉取，走空会话回收
                if await request.is_disconnected():
                    aborted = True
                    break
                kind = event.get("type")
                data = event.get("data")
                if kind == "citations":
                    citations = data or []
                    no_context = len(citations) == 0
                    yield _serialize(event)
                elif kind == "retrieval":
                    retrieval = data
                    if isinstance(data, dict) and data.get("no_evidence"):
                        no_context = True
                    # 第一段 steps 帧：检索阶段实时下发；生成后三步耗时此时测不到，置 null
                    steps = _build_steps(retrieval, no_evidence=no_context, citations=citations)
                    yield _serialize({"type": "steps", "data": steps})
                    yield _serialize(event)
                elif kind == "step_timings":
                    # 引擎内部事件：生成后三步实测耗时，不外发；收到后立即补发第二段
                    # steps 回填帧，同 id 覆盖更新 crosscheck / conflict / compose，
                    # 前端按 step id upsert，不追加重复行。无实测耗时的步骤保持 null。
                    step_timings = data
                    backfill = _build_steps(
                        retrieval,
                        no_evidence=no_context,
                        citations=citations,
                        timings=step_timings,
                    )
                    yield _serialize({"type": "steps", "data": backfill})
                elif kind == "verification":
                    verification = data
                    yield _serialize(event)
                elif kind == "delta":
                    if first_token_ms is None:
                        first_token_ms = int((time.perf_counter() - started) * 1000)
                    answer_parts.append("" if data is None else str(data))
                    yield _serialize(event)
                elif kind == "done":
                    # 引擎自带的 done 不透传；由路由层落库后再统一发 message + done
                    got_done = True
                    continue
                elif kind == "error":
                    # 上游错误帧：原始异常串只进日志，对外发脱敏 error 帧；
                    # 本轮按失败处理，不把半截 / 空答案当正常完成落库
                    failed = True
                    logger.warning(f"流式问答上游错误: {data}")
                    yield {"event": "error", "data": _PUBLIC_GENERATION_ERROR}
                else:
                    yield _serialize(event)
        except asyncio.CancelledError:
            # 客户端断开 / 流被取消：回收本轮新建的空会话，再向上抛出取消。
            # 清理走同步 sqlite 短事务，不在取消路径上再次 await，避免清理被二次取消。
            _discard_empty_conversation(conversation_id, created)
            raise
        except GeneratorExit:
            _discard_empty_conversation(conversation_id, created)
            raise
        except Exception as exc:
            logger.exception("stream 异常")
            failed = True
            yield {"event": "error", "data": _PUBLIC_GENERATION_ERROR}
        finally:
            answer = "".join(answer_parts)
            # 只有"收到正常 done 帧 + 答案非空 + 未失败"才落正常一轮；
            # 断流 / 错误帧 / 空回复 / 客户端断开均不写 assistant 正常行。
            success = (not failed) and got_done and bool(answer.strip())
            if success:
                assistant_msg = _persist_turn(
                    conversation_id=conversation_id,
                    question=question,
                    answer=answer,
                    collection=collection,
                    citations=citations,
                    retrieval=retrieval,
                    verification=verification,
                    no_context=no_context,
                    latency_ms=int((time.perf_counter() - started) * 1000),
                    first_token_ms=first_token_ms,
                    replace_message_id=payload.replace_message_id,
                )
            else:
                # 异常中断 / 断流 / 空答案 / 客户端提前断开：不写历史，并回收空会话
                _discard_empty_conversation(conversation_id, created)

        # 落库后的 assistant 消息 id（C-05 反馈闭环用）；在 done 之前下发
        if assistant_msg is not None:
            yield _serialize({
                "type": "message",
                "data": {
                    "message_id": assistant_msg.get("id"),
                    "turn_index": assistant_msg.get("turn_index"),
                },
            })
        if not aborted and not failed:
            yield {"event": "done", "data": None}

    return EventSourceResponse(event_generator())


# --------------------------------------------------------------------------- #
# C-05 消息反馈（点赞 / 点踩 / 撤销）
# --------------------------------------------------------------------------- #

messages_router = APIRouter(prefix="/api/messages", tags=["messages"])


@messages_router.post("/{message_id}/feedback")
def post_message_feedback(message_id: str, payload: FeedbackRequest):
    """写 ``messages.feedback`` + ``feedback_at``；feedback=0 撤销评价并清空时间戳。"""
    with session() as conn:
        row = conn.execute(
            "SELECT id FROM messages WHERE id = ?", (message_id,)
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="消息不存在")
        feedback_at = utc_now() if payload.feedback != 0 else None
        conn.execute(
            "UPDATE messages SET feedback = ?, feedback_at = ? WHERE id = ?",
            (payload.feedback, feedback_at, message_id),
        )
    return {
        "message_id": message_id,
        "feedback": payload.feedback,
        "updated_at": feedback_at,
    }