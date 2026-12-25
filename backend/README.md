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

### 1. 建立虚拟环境与安装依赖

要求 Python 3.10+（旧项目实测 venv 解释器为 Python 3.10.20）。

```powershell
# 在 backend/ 目录下
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt
```

> 迁移验证阶段复用旧项目已装好依赖的 venv：
> `F:\project\smartkb-rag\.venv\Scripts\python.exe`，未在新目录重建 venv（chromadb 等依赖安装较慢）。

### 2. 配置

复制 `.env.example` 为 `.env` 并填入真实密钥（LLM / 嵌入 / 重排共用 SiliconFlow / OpenAI 兼容接口）。
`.env` 已被根目录 `.gitignore` 忽略，不会进入提交。关键配置：

- `APP_DB_PATH`：SQLite 业务库路径（章节摘要缓存 / 会话历史 / 对比记录 / **文档注册表**）。
- `VECTOR_DB_PATH`：ChromaDB 持久化目录。
- `UPLOAD_DIR`：上传原件存放目录。

### 3. 启动后端

```powershell
# 在 backend/ 目录下
uvicorn app.main:app --port 8000 --reload
```

- 健康检查：`GET http://127.0.0.1:8000/api/health`
- 接口文档（Swagger）：`http://127.0.0.1:8000/docs`

### 4. 运行测试

```powershell
# 全量（离线，无外网依赖）
python -m pytest -q

# 失败即停 / 查看详细用例
python -m pytest -x -v
```

## 接口契约

后端对外接口以《二次选型 / 00_前后端接口契约_v1.md》为准；既有路径与字段语义保持不变，
只允许新增字段或新增路径。文档域、问答 SSE `steps` 事件等 P0 落地情况见
`Wensu/docs/backend-migration.md`。
