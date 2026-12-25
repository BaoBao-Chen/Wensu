# 部署与运行指南

> 本项目为本科毕业设计系统,采用**本地 Python 虚拟环境 + 双进程**方式运行,不引入容器、CI 与发布流水线。
> 后端为 FastAPI(默认 8000),前端为 Streamlit(默认 8501),两者通过本机 HTTP 通信。

## 一、环境准备

| 项目 | 要求 |
|---|---|
| 操作系统 | Windows 10/11(主要验证环境)或 Linux / macOS |
| Python | 3.10+(建议 3.11) |
| 端口 | 8000(后端)、8501(前端)需空闲 |
| 网络 | 可访问 SiliconFlow 与 LLM 服务商的 HTTPS 接口 |

## 二、安装

```powershell
# 1. 创建并激活虚拟环境(Windows PowerShell)
py -m venv .venv
.\.venv\Scripts\Activate.ps1

# 2. 安装依赖(运行时 + 测试)
python -m pip install --upgrade pip
python -m pip install -r requirements-dev.txt

# 3. 校验依赖无冲突
python -m pip check
```

> Linux / macOS:`python3 -m venv .venv && source .venv/bin/activate`,其余相同。

## 三、配置

```powershell
Copy-Item .env.example .env
# 编辑 .env:填入 LLM_API_KEY 与 EMBEDDING_API_KEY
```

最小配置示例:

```ini
# LLM(兼容 OpenAI 协议)
LLM_API_KEY=<你的 LLM 密钥>
LLM_BASE_URL=https://api.deepseek.com/v1
LLM_MODEL=deepseek-chat

# 嵌入(SiliconFlow 云端,OpenAI 兼容 /v1/embeddings)
EMBEDDING_PROVIDER=siliconflow
EMBEDDING_API_KEY=<你的 SiliconFlow 密钥>
EMBEDDING_BASE_URL=https://api.siliconflow.cn/v1
```

**密钥只写在 `.env` 中**:`.env` 已被 `.gitignore` 排除,不得提交,也不得出现在日志、界面、导出文件或文档里。

## 四、启动与停止(一键脚本)

```powershell
# 启动:后端 8000 + 前端 8501(后端后台、前端前台,Ctrl+C 停止前端)
powershell -ExecutionPolicy Bypass -File .\scripts\start_all.ps1

# 仅启动后端
powershell -ExecutionPolicy Bypass -File .\scripts\start_all.ps1 -NoFrontend

# 后台方式同时启动两个进程并立即返回(便于脚本化验证)
powershell -ExecutionPolicy Bypass -File .\scripts\start_all.ps1 -Background

# 停止:按端口清理 8000/8501
powershell -ExecutionPolicy Bypass -File .\scripts\stop_all.ps1
```

- Windows 下也可用 `scripts\start_all.bat` / `scripts\stop_all.bat`（CMD 包装）。
- 本项目仅维护 Windows 启动脚本（`.ps1` 为主、`.bat` 为包装），不提供 shell 脚本。
- 手动方式：`make backend`、`make frontend`（两个终端各一个）。

启动后:

| 地址 | 说明 |
|---|---|
| http://localhost:8501 | 前端界面 |
| http://localhost:8000/api/health | 后端健康检查(含嵌入/重排模型与维度) |
| http://localhost:8000/docs | 交互式 API 文档 |

## 五、导入本地真实学位论文语料

```powershell
# 导入 data/corpus/theses/ 下的本地真实学位论文语料
make import-samples
# 或
& .\.venv\Scripts\python.exe scripts\ingest_docs.py --path .\data\corpus\theses
```

导入后在前端「知识库管理」页可见 collection 与文档数;也可调用 `GET /api/knowledge/collections` 核对。

## 六、日志与数据

| 内容 | 位置 | 说明 |
|---|---|---|
| 后端日志 | `logs/backend.log` / `logs/backend.err.log` | 一键脚本写入,便于排障 |
| 前端日志 | 前台终端输出 | 也写入 `logs/frontend.log`(后台模式) |
| 向量库 | `./data/chroma_db` | Chroma 持久化目录 |
| 原始文件 | `./data/uploads/` | 上传的 PDF / DOCX / MD / TXT / HTML 原文件 |
| 业务库 | `./data/app/smartkb.db` | SQLite（会话历史、章节总结缓存、跨文档对比记录；启动时幂等建表） |

备份:整目录打包 `data/` 即可(不含密钥);`data/` 已加入 `.gitignore`,不随仓库分发。

## 七、常见问题

**Q: 嵌入接口返回 402 余额不足?**
A: 说明服务商账户额度已用完或套餐不包含该嵌入模型。请登录控制台充值/调整套餐,并核对 `EMBEDDING_MODEL` 是否为当前账号可用模型;密钥未通过鉴权通常返回 401。

**Q: 接口返回 409 维度不一致?**
A: 本次请求的向量维度与 collection 已有向量维度不一致。更换嵌入模型或维度后,必须删除旧 collection 并重新导入全部文档(重建索引),不可在同一 collection 内混写不同维度向量。

**Q: 如何重建某个 collection?**
A: 在「知识库管理」页删除该 collection 后重新上传;或调用 `DELETE /api/knowledge/collections/{name}` 再重新导入。重建前确认嵌入 provider / model / dimension 与目标一致。

**Q: 端口被占用启动失败?**
A: 先运行 `scripts/stop_all.ps1` 清理 8000/8501,或用 `Get-NetTCPConnection -LocalPort 8000` 查占用进程;也可用 `start_all.ps1 -BackendPort 8001 -FrontendPort 8502` 换端口。

**Q: 中文检索效果差?**
A: 先确认 `EMBEDDING_MODEL` / `EMBEDDING_DIMENSION` 已生效、collection 是在当前模型下重建的;可适当减小 `CHUNK_SIZE` 至 300 做对比。

**Q: 想接 Ollama 本地大模型(仅 LLM)?**
A: 嵌入仍走 SiliconFlow 云端,LLM 可切换:

```ini
LLM_BASE_URL=http://localhost:11434/v1
LLM_MODEL=qwen2.5:7b
LLM_API_KEY=ollama   # 占位即可
```

> 本系统定位为单机毕设演示,不涉及容器化、反向代理与多机部署;如需上线,再另行评估。