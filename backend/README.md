# 文溯 WenSu · 后端（backend）

> 本目录由 SmartKB（`smartkb-rag`）后端干净迁移而来。原始说明见 [README.smartkb.md](README.smartkb.md)。
> 旧 Streamlit 前端已废弃，不在本目录范围内；前端由 `Wensu/frontend` 按《前后端接口契约 v1》独立实现。

## 目录结构

```
backend/
├── app/            # FastAPI 应用：api 路由 / core 引擎 / services / models / utils
├── tests/         # pytest 用例（不依赖外网，LLM / 嵌入 / 向量库均在测试内 mock）
├── prompts/       # 提示词模板
├── eval/           # 评测集、指标与历史评测结果（命令行 `make eval` 使用）
├── scripts/       # 导入、冒烟、校验、评测脚本
├── docs/          # 后端接口 / 架构 / 部署文档
├── data/          # 运行期数据（uploads / chroma_db / app），已 gitignore，仅保留 .gitkeep
├── .env           # 本机密钥配置（不入库；复制自旧项目，勿提交）
└── .env.example   # 配置项示例与注释
```

## 本仓库运行方式

### 0. 必装工具

项目以 **Makefile + uv + Corepack(pnpm)** 为标准工作流，拉取仓库后需要提前准备：
- **Git**、**Make**、**uv**（Python 解释器与后端依赖全由 uv 自动获取/管理，无需手动安装 Python）
- **Node.js LTS**（自带 Corepack，自动按 `frontend/package.json` 的 `packageManager` 字段调用精确版本 `pnpm@11.22.0`，无需全局安装 pnpm）

### 1. 建立虚拟环境与安装依赖（uv）

Python 版本由 `pyproject.toml` 的 `requires-python = ">=3.10,<3.12"` 约束：**装 uv 即可，不需要手动下载 Python**——`uv` 会自动下载/使用其托管的 Python 3.10 或 3.11（实测自动用托管 Python 3.11.18 全新安装并 670 个测试全过）。

```powershell
# 在 backend/ 目录下：创建/复用 .venv 并按 pyproject.toml + uv.lock 精确同步（含 dev 测试组）
uv sync

# 若新增/修改了 pyproject.toml 依赖：
uv lock
uv sync
```

> `pyproject.toml` + `uv.lock` 是依赖唯一来源。新增/修改依赖一律用 `uv add 包名` / `uv remove 包名`；
> `requirements.txt` / `requirements-dev.txt` 由 `make export-requirements`（`uv export`）自动生成，**不要手动编辑**。
> `uv run ...` 会自动使用本目录 `.venv`，无需手动 Activate。

### 2. 配置

复制 `.env.example` 为 `.env` 并填入真实密钥（LLM / 嵌入 / 重排共用 SiliconFlow / OpenAI 兼容接口）。
`.env` 已被根目录 `.gitignore` 忽略，不会进入提交。关键配置：

- `APP_DB_PATH`：SQLite 业务库路径（章节摘要缓存 / 会话历史 / 对比记录 / **文档注册表**）。
- `VECTOR_DB_PATH`：ChromaDB 持久化目录。
- `UPLOAD_DIR`：上传原件存放目录。

### 3. 启动后端

```powershell
# 在 backend/ 目录下（推荐不启用 --reload，避免文件变动产生多实例）
uv run uvicorn app.main:app --host 127.0.0.1 --port 8000

# 或使用本目录 Makefile：make backend
```

- 健康检查：`GET http://127.0.0.1:8000/api/health`
- 接口文档（Swagger）：`http://127.0.0.1:8000/docs`

### 4. 运行测试

```powershell
# 全量（离线，无外网依赖）
uv run pytest tests -q

# 失败即停 / 查看详细用例
uv run pytest tests -x -v
```

## 接口契约

后端对外接口以《二次选型 / 00_前后端接口契约_v1.md》为准；既有路径与字段语义保持不变，
只允许新增字段或新增路径。文档域、问答 SSE `steps` 事件等 P0 落地情况见
`Wensu/docs/backend-migration.md`。
