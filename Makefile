# 文溯 WenSu · 项目根 Makefile
# 依赖管理：后端 uv（pyproject.toml + uv.lock），前端 pnpm（由 Node 自带 Corepack 按 package.json#packageManager 精确提供，无需全局安装）
# 兼容 Windows GNU Make（cmd.exe 作为默认 shell，无 bash 语法）与 Linux/macOS。
# 环境变量通过 GNU Make export 指令导出，不依赖 shell 的 `VAR=val cmd` 写法。

UV ?= uv
# Node 与 pnpm 均通过 fnm 按 frontend/.node-version 解析（直接运行 node 与自带 corepack.js，不依赖 shell hook 与 .cmd/.ps1 shim）
NODE ?= $(shell $(UV) run --no-project python scripts/fnm_node.py node)
PNPM ?= $(shell $(UV) run --no-project python scripts/fnm_node.py pnpm)
BACKEND_PORT ?= 8000
FRONTEND_PORT ?= 5173
COREPACK_NPM_REGISTRY ?= https://registry.npmmirror.com

# 导出给子进程（脚本与 Vite 共用同一组端口与 real 模式）
export BACKEND_PORT
export FRONTEND_PORT
export COREPACK_NPM_REGISTRY
export VITE_API_MODE := real
export VITE_API_BASE := /api
export VITE_PROXY_TARGET := http://127.0.0.1:8000

.DEFAULT_GOAL := help

.PHONY: help install setup sync lock export-requirements env init-env \
        backend frontend dev-backend dev-frontend start stop \
        test test-backend test-frontend typecheck lint build \
        clean doctor

help:
	@echo WenSu Makefile targets:
	@echo   make setup / install   安装全部依赖（后端 uv sync + 前端 pnpm install --frozen-lockfile）
	@echo   make lock              重新生成后端 uv.lock（修改 backend/pyproject.toml 后执行）
	@echo   make export-requirements 用 uv export 导出 requirements.txt / requirements-dev.txt（不手改）
	@echo   make init-env          首次初始化配置文件（复制 .env.example 为 .env / .env.local，不覆盖已有）
	@echo   make backend           前台启动后端 FastAPI  http://127.0.0.1:8000
	@echo   make frontend          前台启动前端 Vite    http://127.0.0.1:5173
	@echo   make start / stop      后台一键启动 / 停止前后端（Makefile + uv 原生管理，不依赖 PowerShell）
	@echo   make test              全量测试（后端 pytest + 前端 vitest）
	@echo   make test-backend      仅跑后端 pytest
	@echo   make test-frontend     仅跑前端 vitest
	@echo   make typecheck         前端 TypeScript 类型检查（tsc --noEmit）
	@echo   make lint              前端 ESLint
	@echo   make build             前端生产构建（强制 real 模式 + tsc + vite build）
	@echo   make doctor            检查本机工具链版本是否就绪
	@echo   make clean             清理 Python 缓存（不碰数据库、上传文件与向量库）

install: setup
setup:
	cd backend && $(UV) sync
	cd frontend && $(PNPM) install --frozen-lockfile

sync:
	cd backend && $(UV) sync

lock:
	cd backend && $(UV) lock

export-requirements:
	cd backend && $(UV) export --format requirements-txt --no-dev --no-emit-project --no-hashes -o requirements.txt
	cd backend && $(UV) export --format requirements-txt --group dev --no-default-groups --no-emit-project --no-hashes -o requirements-dev.txt

init-env:
	cd backend && $(UV) run --no-project python -c "import pathlib,shutil; pairs=[('.env.example','.env')]; [shutil.copy(f,t) for f,t in pairs if not pathlib.Path(t).exists()]; print('backend env ready')"
	cd frontend && $(UV) run --no-project python -c "import pathlib,shutil; pairs=[('.env.example','.env.local')]; [shutil.copy(f,t) for f,t in pairs if not pathlib.Path(t).exists()]; print('frontend env ready')"

doctor:
	@echo make $(MAKE_VERSION) ready
	fnm --version
	$(UV) --version
	$(NODE) --version
	$(PNPM) --version
	cd backend && $(UV) run python --version

backend dev-backend:
	cd backend && $(UV) run uvicorn app.main:app --host 127.0.0.1 --port $(BACKEND_PORT)

frontend dev-frontend:
	cd frontend && $(PNPM) dev --host 127.0.0.1 --port $(FRONTEND_PORT) --strictPort

start:
	$(UV) run --no-project python scripts/dev.py start

stop:
	$(UV) run --no-project python scripts/dev.py stop

test: test-backend test-frontend

test-backend:
	cd backend && $(UV) run pytest tests -q

test-frontend:
	cd frontend && $(PNPM) test

typecheck:
	cd frontend && $(PNPM) typecheck

lint:
	cd frontend && $(PNPM) lint

build:
	cd frontend && $(PNPM) build

clean:
	cd backend && $(UV) run --no-project python -c "import pathlib,shutil; [shutil.rmtree(p,ignore_errors=True) for p in pathlib.Path('.').rglob('__pycache__')]; shutil.rmtree('.pytest_cache',ignore_errors=True); print('python caches cleaned')"
