.PHONY: help install install-dev backend frontend dev start stop test test-fast lint import-samples anchors eval eval-gold eval-fast eval-threshold eval-test eval-real eval-real-fast rebuild-index clean

# SmartKB 本地开发 Makefile
# - 全部目标使用项目 venv 内的解释器（.venv/Scripts/python.exe），不会串到系统 Python
# - 不含任何容器化目标
PY := .venv/Scripts/python.exe
BACKEND_PORT ?= 8000
FRONTEND_PORT ?= 8501
COLLECTION ?= thesis_bge_m3
SAMPLES_DIR ?= data/corpus/theses

help:
	@echo "SmartKB make targets:"
	@echo "  make install          install runtime deps (requirements.txt)"
	@echo "  make install-dev      install dev/test deps (requirements-dev.txt)"
	@echo "  make start            start backend :$(BACKEND_PORT) + frontend :$(FRONTEND_PORT) (scripts/start_all.ps1)"
	@echo "  make stop             stop both processes (scripts/stop_all.ps1)"
	@echo "  make backend          start backend only (foreground)"
	@echo "  make frontend         start frontend only (foreground)"
	@echo "  make dev              print how to start both"
	@echo "  make test             full test suite with coverage"
	@echo "  make test-fast        fail-fast test run"
	@echo "  make import-samples   ingest the local real thesis corpus into $(COLLECTION)"
	@echo "  make anchors          verify chunk anchors can be traced back to source"
	@echo "  make eval             evaluation center: gold -> metrics -> E1/E3/E4 (EVAL_GROUPS=)"
	@echo "  make eval-gold        rebuild eval/datasets/gold_chunks.jsonl only"
	@echo "  make eval-fast        retrieval metrics only (no LLM answer generation)"
	@echo "  make eval-threshold   evidence threshold sweep 0.30/0.35/0.40 on q029,q031"
	@echo "  make eval-test        metrics unit tests (hand-calculated cases)"
	@echo "  make eval-real        real-corpus eval (104 Q, retrieval + real LLM answer); one command"
	@echo "  make eval-real-fast   real-corpus retrieval metrics only (no LLM)"
	@echo "  make rebuild-index    rebuild vectors from data/uploads (after phase 1)"
	@echo "  make lint             hint for ruff / black"
	@echo "  make clean            remove caches and temp files"

install:
	$(PY) -m pip install -r requirements.txt

install-dev:
	$(PY) -m pip install -r requirements-dev.txt

start:
	powershell -NoProfile -ExecutionPolicy Bypass -File scripts/start_all.ps1

stop:
	powershell -NoProfile -ExecutionPolicy Bypass -File scripts/stop_all.ps1

backend:
	$(PY) -m uvicorn app.main:app --reload --host 127.0.0.1 --port $(BACKEND_PORT)

frontend:
	$(PY) -m streamlit run frontend/streamlit_app.py --server.port=$(FRONTEND_PORT) --server.headless=true

dev:
	@echo "Use: make start   (or: powershell -ExecutionPolicy Bypass -File scripts/start_all.ps1)"
	@echo "Or run in two terminals: make backend  /  make frontend"

test:
	$(PY) -m pytest tests/ -v --cov=app --cov-report=term-missing

test-fast:
	$(PY) -m pytest tests/ -v -x

lint:
	@echo "if ruff is installed: ruff check app/ tests/"
	@echo "if black is installed: black app/ tests/"

import-samples:
	$(PY) scripts/import_samples.py --collection $(COLLECTION) --format mixed --dir "$(SAMPLES_DIR)"

anchors:
	$(PY) scripts/check_anchors.py --collection $(COLLECTION) --per-doc 2

# 评估中心（阶段4）：gold 映射 → 指标 → 实验矩阵 → 论文表格
# 用法：
#   make eval                     # 默认跑 E1,E3,E4（含答案生成 + LLM 双评抽样）
#   make eval EVAL_GROUPS=E4      # 只跑某组
#   make eval EVAL_DATASET=...    # 换其他评测集路径
EVAL_GROUPS ?= E1,E3,E4
# 注意：Windows 下 make 调子进程时非 ASCII 路径会被代码页破坏，评测集随仓库放置
EVAL_DATASET ?= eval/datasets/eval_qa.jsonl
EVAL_GOLD ?= eval/datasets/gold_chunks.jsonl
EVAL_JUDGE_SAMPLE ?= 8
EVAL_RUN_ID ?=
EVAL_OUT ?= eval/results

eval: eval-gold
	$(PY) scripts/run_eval.py --group $(EVAL_GROUPS) \
		--dataset "$(EVAL_DATASET)" --gold $(EVAL_GOLD) \
		--collection $(COLLECTION) \
		$(if $(EVAL_RUN_ID),--run-ids $(EVAL_RUN_ID),) \
		--out $(EVAL_OUT) \
		--judge-sample $(EVAL_JUDGE_SAMPLE)

eval-gold:
	$(PY) scripts/build_gold_chunks.py --dataset "$(EVAL_DATASET)" \
		--collection $(COLLECTION) --output $(EVAL_GOLD)

eval-fast:
	$(PY) scripts/run_eval.py --group $(EVAL_GROUPS) \
		--dataset "$(EVAL_DATASET)" --gold $(EVAL_GOLD) \
		--collection $(COLLECTION) --answer-mode retrieval

eval-threshold:
	$(PY) scripts/run_eval.py --group E4 \
		--dataset "$(EVAL_DATASET)" --gold $(EVAL_GOLD) \
		--collection $(COLLECTION) \
		--evidence-min-scores 0.30,0.35,0.40 --cases q029,q031

eval-test:
	$(PY) -m pytest tests/test_metrics.py -q

# 真实语料评测（thesis_v2_bge_m3，104 题）：检索指标 + 真实 LLM 答案 + 阈值扫描
#   make eval-real        完整跑批（调真实 embedding/rerank/LLM，耗时约 7~8 分钟）
#   make eval-real-fast   仅检索指标，不调 LLM
eval-real:
	$(PY) -m eval.run_real_eval

eval-real-fast:
	$(PY) -m eval.run_real_eval --answer-mode retrieval

ifeq ($(wildcard scripts/rebuild_index.py),)
rebuild-index:
	@echo "scripts/rebuild_index.py not implemented yet; use: make import-samples (adds --rebuild to wipe first)"
else
rebuild-index:
	$(PY) scripts/rebuild_index.py
endif

clean:
	$(PY) -c "import pathlib, shutil; dirs=list(pathlib.Path('.').rglob('__pycache__'))+[pathlib.Path('.pytest_cache'), pathlib.Path('htmlcov')]; [shutil.rmtree(p, ignore_errors=True) for p in dirs]; [p.unlink() for p in pathlib.Path('.').rglob('*.pyc')]; print('clean done')"