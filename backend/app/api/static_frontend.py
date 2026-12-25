"""单端口托管：由 FastAPI 直接对外提供前端构建产物（SPA）。

设计要点
- **只在存在构建产物时生效**：`frontend/dist/index.html` 不存在则所有非 API 路径返回 404，
  这样本地开发仍可继续用 Vite（5173）热更新，后端行为不变，测试环境也不会被 dist 干扰。
- **API 优先**：`/api/**`、`/docs`、`/redoc`、`/openapi.json` 永不落到 SPA 兜底，避免出现
  "接口拼错却返回一坨 HTML" 的排查黑洞。
- **SPA 深链**：`/library`、`/compare` 这类前端路由没有对应物理文件，统一回落 `index.html`，
  由 react-router 接管；带扩展名的静态资源若不存在则真 404（不能回落，否则 JS 报 MIME 错误）。
- **单端口的意义**：答辩演示时只开一个端口（默认 8000），前后端同源，CORS 与代理配置全部省掉。
"""
from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse, JSONResponse

# 这些前缀由 FastAPI 自己处理，绝不回落到 SPA
_RESERVED_PREFIXES = ("api/", "docs", "redoc", "openapi.json")
_RESERVED_EXACT = {"api", "docs", "redoc", "openapi.json"}


def resolve_dist_index(dist_dir: str | Path) -> Path | None:
    """返回 `dist/index.html` 的绝对路径；不存在返回 None（= 不启用单端口托管）"""
    index = Path(dist_dir) / "index.html"
    try:
        return index.resolve() if index.is_file() else None
    except OSError:  # pragma: no cover - 路径非法等极端情况
        return None


def mount_frontend(app: FastAPI, dist_dir: str | Path) -> bool:
    """把前端产物挂到 FastAPI 上；返回是否真的挂上了（dist 不存在则返回 False）"""
    dist_root = Path(dist_dir).resolve()
    index = resolve_dist_index(dist_root)
    if index is None:
        return False

    @app.get("/{full_path:path}", include_in_schema=False)
    def spa_fallback(full_path: str):  # noqa: ANN202 - FastAPI 路由
        raw = (full_path or "").lstrip("/")
        if raw in _RESERVED_EXACT or raw.startswith(_RESERVED_PREFIXES):
            return JSONResponse(status_code=404, content={"detail": "Not Found"})

        if raw:
            candidate = (dist_root / raw).resolve()
            # 防目录穿越：必须仍在 dist 内
            try:
                candidate.relative_to(dist_root)
            except ValueError:
                return JSONResponse(status_code=404, content={"detail": "Not Found"})
            if candidate.is_file():
                return FileResponse(candidate)
            # 带扩展名却找不到文件 → 真 404，不要回落成 HTML
            if candidate.suffix:
                return JSONResponse(status_code=404, content={"detail": "Not Found"})
        return FileResponse(index)

    return True