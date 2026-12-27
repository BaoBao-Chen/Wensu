"""跨文档对比接口

- POST   /api/compare              发起多文档对比
- GET    /api/compare/{id}          读取历史对比详情
- GET    /api/compare?limit=20      最近对比列表（仅摘要字段）
"""
from __future__ import annotations

from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException

from app.config import get_settings
from app.models.compare import (
    CompareDetailRequest,
    CompareRequest,
    FeasibilityRequest,
)
from app.services.compare_service import (
    CompareError,
    CompareLLMOutputError,
    CompareService,
    CompareValidationError,
    ComparisonNotFoundError,
    DocumentNotFoundError,
    InfeasibleComparisonError,
    get_compare_service,
)
from app.services.feasibility_service import (
    FeasibilityError,
    FeasibilityNotFoundError,
    FeasibilityService,
    FeasibilityValidationError,
    get_feasibility_service,
)

router = APIRouter(prefix="/api/compare", tags=["compare"])


def _clean_doc_ids(raw: Optional[List[str]]) -> List[str]:
    return [d.strip() for d in dict.fromkeys(raw or []) if d and str(d).strip()]


@router.post("")
def compare(
    payload: CompareRequest,
    service: CompareService = Depends(get_compare_service),
):
    settings = get_settings()
    doc_ids = _clean_doc_ids(payload.doc_ids)

    if len(doc_ids) < 2 or len(doc_ids) > settings.compare_max_docs:
        raise HTTPException(
            status_code=400,
            detail=f"doc_ids 数量须在 2~{settings.compare_max_docs} 之间（当前 {len(doc_ids)}）",
        )

    try:
        return service.compare(
            doc_ids=doc_ids,
            dimensions=payload.dimensions,
            collection=payload.collection,
            question=payload.question,
        )
    except CompareValidationError as exc:
        raise HTTPException(status_code=400, detail=exc.message)
    except DocumentNotFoundError as exc:
        raise HTTPException(status_code=404, detail=exc.message)
    except ComparisonNotFoundError as exc:
        raise HTTPException(status_code=404, detail=exc.message)
    except CompareLLMOutputError as exc:
        raise HTTPException(
            status_code=502,
            detail={"message": exc.message, "raw_snippet": exc.raw_snippet},
        )
    except CompareError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message)


@router.post("/detail")
def compare_detail(
    payload: CompareDetailRequest,
    service: CompareService = Depends(get_compare_service),
):
    """逐文档返回本题下的证据片段（页码 / 章节路径 / 相似度）、摘要与差异点"""
    doc_ids = _clean_doc_ids(payload.doc_ids)
    if len(doc_ids) < 2 or len(doc_ids) > get_settings().compare_max_docs:
        raise HTTPException(
            status_code=400,
            detail=f"doc_ids 数量须在 2~{get_settings().compare_max_docs} 之间（当前 {len(doc_ids)}）",
        )
    try:
        return service.compare_detail(
            doc_ids=doc_ids,
            question=payload.question,
            collection=payload.collection,
            dimensions=payload.dimensions,
            force=payload.force,
            bypass_feasibility=payload.bypass_feasibility,
        )
    except CompareValidationError as exc:
        raise HTTPException(status_code=400, detail=exc.message)
    except DocumentNotFoundError as exc:
        raise HTTPException(status_code=404, detail=exc.message)
    except ComparisonNotFoundError as exc:
        raise HTTPException(status_code=404, detail=exc.message)
    except InfeasibleComparisonError as exc:
        raise HTTPException(status_code=409, detail=exc.message)
    except CompareLLMOutputError as exc:
        raise HTTPException(
            status_code=502,
            detail={"message": exc.message, "raw_snippet": exc.raw_snippet},
        )
    except CompareError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message)


@router.post("/feasibility")
def feasibility(
    payload: FeasibilityRequest,
    service: FeasibilityService = Depends(get_feasibility_service),
):
    """两篇文档可比性判断：主题质心 + 学科匹配 + 术语重合三信号合成打分。

    04 屏先调本接口；``feasible=false`` 时前端展示拒绝态，不发起 ``/detail``。
    """
    try:
        return service.judge(
            left_doc_id=payload.left_doc_id,
            right_doc_id=payload.right_doc_id,
        )
    except FeasibilityValidationError as exc:
        raise HTTPException(status_code=400, detail=exc.message)
    except FeasibilityNotFoundError as exc:
        raise HTTPException(status_code=404, detail=exc.message)
    except FeasibilityError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message)


@router.get("")
def list_recent(
    limit: int = 20,
    service: CompareService = Depends(get_compare_service),
):
    settings = get_settings()
    limit = max(1, min(int(limit), settings.history_max_page_size))
    items = service.list_recent(limit=limit)
    return {"items": items, "count": len(items)}


@router.get("/{comparison_id}")
def get_comparison(
    comparison_id: str,
    service: CompareService = Depends(get_compare_service),
):
    try:
        return service.get_comparison(comparison_id)
    except ComparisonNotFoundError as exc:
        raise HTTPException(status_code=404, detail=exc.message)
    except DocumentNotFoundError as exc:
        raise HTTPException(status_code=404, detail=exc.message)
