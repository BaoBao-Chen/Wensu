"""可比性引导：批量候选判断接口

与单对接口 ``POST /api/compare/feasibility``（见 ``routes_compare.py``）不同，
本接口在用户选中第一篇文档后，**一次性**批量返回其余全部候选文档的可比性结论，
供前端做渐进高亮 / 置灰引导；前端不再逐篇发 N 个单对请求。

打分 / 阈值 / 中文理由全部复用 :class:`FeasibilityService`（含其磁盘 artifact 缓存），
本模块不另写相似度算法。单个候选判断抛错时，该候选记为不可比并附带兜底理由，
不影响其余候选与整体响应。
"""
from __future__ import annotations

import threading
from typing import Any, Dict, List

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.services.comparability_orchestrator import compare_pair, matrix_payload, warm_up
from app.services.comparability_cache import get_cache
from app.services.feasibility_service import (
    DEFAULT_THRESHOLD,
    FeasibilityError,
    FeasibilityNotFoundError,
    FeasibilityService,
    FeasibilityValidationError,
    get_feasibility_service,
)

router = APIRouter(prefix="/api/compare/feasibility", tags=["compare"])


class CandidatesRequest(BaseModel):
    """POST /api/compare/feasibility/candidates 请求体：已选中的第一篇文档 id"""

    doc_id: str = Field(..., min_length=1, description="已选中的第一篇文档 id")


# 单篇判断异常时的兜底理由（不可比，可在 hover 中展示）
_FALLBACK_UNKNOWN_REASON = "该文档暂时无法判断与首篇的可比性，请换一篇试试。"


def _collect_candidates(
    service: FeasibilityService,
    left_doc_id: str,
) -> Dict[str, Any]:
    """批量判断 left 与其余全部候选的可比性。

    Returns:
        ``{left_doc_id, threshold, items}``；items 按 score 降序。
    """
    left = left_doc_id.strip()
    if not left:
        raise FeasibilityValidationError("doc_id 不能为空")

    # 复用服务自身的文档索引（与 judge 解析路径同源）；不存在交由 judge 抛 404
    index = service._index_paths()  # noqa: SLF001 - 复用既有索引，不改动服务
    if left not in index:
        raise FeasibilityNotFoundError(f"文档不存在: {left}")

    candidate_ids = [doc_id for doc_id in index.keys() if doc_id != left]

    items: List[Dict[str, Any]] = []
    threshold: float = DEFAULT_THRESHOLD

    for right_id in candidate_ids:
        try:
            verdict = compare_pair(left, right_id, service=service)
            threshold = float(verdict.get("threshold", threshold))
            items.append(
                {
                    "doc_id": right_id,
                    "feasible": bool(verdict.get("feasible", False)),
                    "score": float(verdict.get("score", 0.0)),
                    "reason": str(verdict.get("reason", "")),
                    "cached": bool(verdict.get("cached", False)),
                    "degraded": bool(verdict.get("degraded", False)),
                    "cache_age_s": float(verdict.get("cache_age_s", 0.0)),
                }
            )
        except FeasibilityError as exc:
            # 单篇失败不阻断整体：记为不可比，附带可读理由
            items.append(
                {
                    "doc_id": right_id,
                    "feasible": False,
                    "score": 0.0,
                    "reason": str(getattr(exc, "message", "") or _FALLBACK_UNKNOWN_REASON),
                    "cached": False,
                    "cache_age_s": 0.0,
                }
            )
        except Exception as exc:  # 兜底：解析 / 嵌入等意外异常不拖垮批量响应
            items.append(
                {
                    "doc_id": right_id,
                    "feasible": False,
                    "score": 0.0,
                    "reason": f"{_FALLBACK_UNKNOWN_REASON}（{type(exc).__name__}）",
                    "cached": False,
                    "cache_age_s": 0.0,
                }
            )

    # 按合成分降序返回（前端展示顺序不受影响）
    items.sort(key=lambda item: item["score"], reverse=True)

    # 顶层缓存口径：cached=本次请求全部候选都来自缓存；cache_age_s=最旧一条候选的年龄
    all_cached = bool(items) and all(item["cached"] for item in items)
    oldest_age = round(max((item["cache_age_s"] for item in items), default=0.0), 6)

    return {
        "left_doc_id": left,
        "threshold": threshold,
        "cached": all_cached,
        "cache_age_s": oldest_age,
        "items": items,
    }


@router.get("/matrix")
def feasibility_matrix(
    service: FeasibilityService = Depends(get_feasibility_service),
):
    """整矩阵快照：全部无序对分量 + 派生值 + 覆盖统计 + 版本（前端进页面拉一次，切换本地派生）。"""
    return matrix_payload(service=service)


_WARMING = threading.Lock()


@router.post("/matrix/recompute")
def feasibility_recompute(
    service: FeasibilityService = Depends(get_feasibility_service),
):
    """后台增量补算缺失对（不阻塞请求）；返回当前覆盖统计。重复点击不重复起跑。"""
    started = False
    if _WARMING.acquire(blocking=False):
        def _run() -> None:
            try:
                warm_up(service=service)
            except Exception as exc:  # 后台补算失败不阻断接口
                from app.utils.logger import logger

                logger.warning("可比性矩阵增量补算失败: %s", exc)
            finally:
                _WARMING.release()

        threading.Thread(target=_run, daemon=True).start()
        started = True

    payload = matrix_payload(service=service)
    return {"started": started, "coverage": payload["coverage"], "matrix_version": payload["matrix_version"]}


@router.post("/candidates")
def feasibility_candidates(
    payload: CandidatesRequest,
    service: FeasibilityService = Depends(get_feasibility_service),
):
    """批量返回首篇与其余全部候选的可比性结论（一次请求，内部复用打分与磁盘缓存）。"""
    try:
        return _collect_candidates(service, payload.doc_id)
    except FeasibilityValidationError as exc:
        raise HTTPException(status_code=400, detail=exc.message)
    except FeasibilityNotFoundError as exc:
        raise HTTPException(status_code=404, detail=exc.message)
    except FeasibilityError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message)
