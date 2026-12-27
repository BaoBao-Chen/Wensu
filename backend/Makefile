# 后端目录 Makefile（兼容保留）：
# - 依赖统一用 uv 管理（pyproject.toml + uv.lock），启动本目录的 FastAPI 服务
# - 项目级一键启停/前后端全量测试请直接用仓库根目录的 Makefile（make setup / make start / make test）
# - 不再包含旧版 Streamlit 前端目标（旧 Streamlit 已废弃）

UV ?= uv
BACKEND_PORT ?= 8000

.PHONY: help install install-dev sync lock backend test test-fast clean eval-real eval-real-fast

help:
	@echo Backend uv targets:
	@echo   make install / sync   uv sync 安装依赖（含 dev 测试组）
	@echo   make lock             uv lock 更新锁文件
	@echo   make backend          uv run uvicorn 启动后端 :$(BACKEND_PORT)（不加 --reload，避免多实例）
	@echo   make test             uv run pytest 全量测试
	@echo   make test-fast        uv run pytest 失败即停
	@echo   make eval-real        真实语料评测（104 题，需配置 API Key）
	@echo   make eval-real-fast   仅检索指标评测（不调 LLM 生成答案）
	@echo   项目根目录还有 make setup / start / stop / build / typecheck 等全局目标

install sync install-dev:
	$(UV) sync

lock:
	$(UV) lock

backend:
	$(UV) run uvicorn app.main:app --host 127.0.0.1 --port $(BACKEND_PORT)

test:
	$(UV) run pytest tests -q

test-fast:
	$(UV) run pytest tests -q -x

eval-real:
	$(UV) run python -m eval.run_real_eval

eval-real-fast:
	$(UV) run python -m eval.run_real_eval --answer-mode retrieval

clean:
	$(UV) run --no-project python -c "import pathlib,shutil; [shutil.rmtree(p,ignore_errors=True) for p in pathlib.Path('.').rglob('__pycache__')]; shutil.rmtree('.pytest_cache',ignore_errors=True); print('clean done')"
