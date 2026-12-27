# 本地数据、日志与第三方 Key 管理（agent-docs/data-and-keys.md）

> 本文档只列文件路径、变量名与平台网址，**绝不记录任何真实 API Key 值**。真实密钥只放本地 `backend/.env`（已被 `.gitignore` 忽略）。

## 1. 文档四分类约定（用户拍板的项目规范）
1. **给人看的文档** → 仅根目录 `README.md`（真人去哪办 Key、装工具、最简启动方式；由用户本人亲自维护，Agent 不要擅自覆盖）。
2. **系统运行时产生/保存、绝不能删的文件** → 见本文第 2 节，全部本地保存、**不进 Git**。
3. **系统运行日志** → 见本文第 3 节，本地保留用于排障、不进 Git。
4. **给 Agent 读的文档** → 根目录 `AGENT.md`（入口）+ `agent-docs/`（**进 Git**）。给 Agent 看的工程说明统一在这里维护，不去改根目录或子目录的 README。

## 2. 运行时不可删数据（`backend/data/` 全部永不入库）

`.gitignore` 已配置整目录忽略 `backend/data/`（不带任何 `.gitkeep` 例外），Git 索引中也已彻底移除所有 `backend/data/` 下文件。新克隆仓库首次启动后端时，`backend/app/config.py` 和 `backend/app/db.py` 会通过 `mkdir(parents=True, exist_ok=True)` 自动创建所需子目录，**不需要靠 `.gitkeep` 占位入库**。

**跨机私发可移植性**：`doc_profile.centroid_path` 默认写入相对 `backend/` 根的 POSIX 相对路径（`data/comparability/centroids/...`），代码读取与 `delete_doc` 孤儿清理统一走 `_resolve_centroid_file`（相对路径按 `_BACKEND_ROOT` 解析，遇到旧电脑遗留的 `F:\...` 等绝对路径且本机不存在时按文件名在当前 `centroids/` 目录兜底找回），因此把整个 `backend/data` 私发给他人、放到任意目录都不会因路径前缀不同导致质心余弦静默按 0 计算。

内部再分两档保护级别：

### A. 不可再生原件（打死不能删、不能清空）
| 路径 | 内容 | 删掉的后果 |
|---|---|---|
| `backend/.env` | 本地 API Key、模型端点、阈值参数配置 | 密钥与调好的参数丢失，服务起不来或调错模型 |
| `backend/data/corpus/` | 本地测试论文语料 PDF/DOCX（默认放 `corpus/theses/`，不入库） | 原始语料丢失将无法复现对应评测；论文版权属原作者，严禁入库分发 |
| `backend/data/uploads/` | 用户在前端界面上传的原始文档 | 用户上传的原件丢失，PDF 原页跳转失效 |
| `backend/data/app/` | SQLite 数据库 `smartkb.db`（由 `APP_DB_PATH=./data/app/smartkb.db` 指定） | **问答会话历史、跨文档对比记录（`comparisons` 表）、章节摘要缓存、文档注册表全部清零！** |

### B. 昂贵派生物（可从原件重建，但费钱费时，默认同样不删）
| 路径 | 内容 | 重建成本 |
|---|---|---|
| `backend/data/ocr/` | 离线 OCR 产出的 Markdown / 原始 jsonl（本地派生文件） | 需重新调百度 PaddleOCR-VL API，消耗额度且等待时间长 |
| `backend/data/chroma_db/` | Chroma 向量库（本地二进制索引） | 需把论文重新切分并调 SiliconFlow 嵌入模型重算向量 |
| `backend/data/comparability/` | 可比性质心缓存、命中统计、运行快照 JSON（纯本地缓存） | 重算需跑批量向量计算，默认保留不删 |

### Git 防残留规则（Agent 每次改 `.gitignore` 或提交前检查）
- 提交前可用 `git ls-files backend/data` 自检：**正常输出必须为空**（任何一行输出都说明有 `backend/data` 文件被跟踪了，必须立即 `git rm --cached <路径>` 移出索引，绝不删本地磁盘文件）。
- `git check-ignore -v backend/data/test.pdf` 应命中 `.gitignore` 中的 `backend/data/`。
- 严禁把 `backend/data` 下的内容复制到仓库其他目录（如 `agent-docs/`、`backend/eval/` 根目录）变相提交。离线评测输出目录 `backend/eval/results/` 也已在 `.gitignore` 忽略（含大段论文原文，不进库）。

## 3. 运行日志（第 3 类：本地排障用，不进 Git）
- **主要运行日志**：
  - `.run/backend.log`、`.run/frontend.log`：`make start` 后台拉起前后端时重定向写入的标准输出/错误日志（`.run/` 整目录已 gitignore，由脚本自动重建）。
  - `backend/logs/` 等应用日志目录，以及本地手动启动脚本重定向产生的日志文件。
  - 服务日志通常已被 `*.log` 与 `backend/data/`、`.run/` 规则覆盖忽略。
- **运行纪律**：`.run/` 只放启停状态文件（`pids.json`）、运行日志和明确的临时验证产物。排错时写的临时探针脚本/截图不要长期堆在 `.run/` 根目录（用户会定期清理 `.run`），正式有价值的验证逻辑应沉淀为 `backend/tests/` 或 `frontend/src/**/*.test.ts` 中的正式测试用例，而不是一次性脚本。
- **日志禁忌**：禁止在日志或异常回显里打印完整 API Key、完整 `Authorization` 请求头（当前 `ocr_jobs.py` 等代码约定密钥不进日志，改动相关代码时延续此约定）。

## 4. `backend/.env` 变量分组说明（对照 `.env.example`）
| 分组 | 关键变量 | 说明 |
|---|---|---|
| 主对话 LLM | `LLM_API_KEY`、`LLM_BASE_URL`、`LLM_MODEL` | OpenAI 兼容接口（模型与地址以 `.env` 为准，`.env.example` 默认 DeepSeek）；离线主评默认复用此配置（除非设了 `JUDGE_MAIN_*`） |
| 嵌入 Embedding | `EMBEDDING_PROVIDER`、`EMBEDDING_MODEL`、`EMBEDDING_DIMENSION`、`EMBEDDING_BASE_URL`、`EMBEDDING_API_KEY`、`EMBEDDING_TIMEOUT_SECONDS`、`EMBEDDING_BATCH_SIZE` | SiliconFlow `Pro/BAAI/bge-m3`（1024 维）；**建议 `EMBEDDING_TIMEOUT_SECONDS=10` 配合超时容错，防止坏 Key 让请求无限挂起** |
| 重排 Rerank | `RERANK_ENABLED`、`RERANK_MODEL`、`RERANK_BASE_URL`、`RERANK_API_KEY`、`RERANK_TIMEOUT_SECONDS` | 模型 `Qwen/Qwen3-Reranker-8B`；`RERANK_API_KEY` 留空时复用 `EMBEDDING_API_KEY`；失败自动降级并在响应标记 `rerank_degraded=true` |
| 检索与拒答 | `RETRIEVAL_TOP_K`、`RERANK_TOP_K`、`SIMILARITY_THRESHOLD`、`EVIDENCE_MIN_SCORE`、`NO_CONTEXT_TEMPLATE_*` | 硬证据门槛未过直接拒答，不送 LLM |
| 持久化路径 | `VECTOR_DB_PATH`、`UPLOAD_DIR`、`APP_DB_PATH`、`DEFAULT_COLLECTION` | 默认相对路径都是相对 `backend/` 工作目录解析（`./data/...`），启动 uvicorn 时 cwd 必须是 `backend/` |
| 离线 OCR | `PADDLEOCR_TOKEN`、`PADDLEOCR_JOB_URL`、`PADDLEOCR_MODEL` | 仅离线论文 OCR 使用；`PADDLEOCR_MODEL=PaddleOCR-VL-1.8` |
| 离线双评评审器 | 旧合并组 `JUDGE_PROVIDER`、`JUDGE_LLM_API_KEY`、`JUDGE_BASE_URL`、`JUDGE_MODEL`、`JUDGE_FALLBACK_BASE_URL`；细分覆盖组 `JUDGE_MAIN_*`、`JUDGE_SECONDARY_*` | 主评默认复用 `LLM_*`；副评用 `JUDGE_LLM_API_KEY`/`JUDGE_BASE_URL`/`JUDGE_MODEL`（或 `JUDGE_SECONDARY_*`）指定异厂模型如 `qwen4-max`，协议支持 `responses`（OpenAI 兼容 `/responses`）回退 `chat` |
| 前端 | `frontend/.env.local`：`VITE_API_MODE=real`、`VITE_API_BASE=/api`、`VITE_PROXY_TARGET=http://127.0.0.1:8000` | 前端 env 前缀必须是 `VITE_` 才会打进浏览器包 |

### `.env` 文件排版约定（人与 AI 都要遵守）
`backend/.env` 与 `backend/.env.example` 采用统一三段式排版：
1. **第一段（文件最上方）＝ API Key 专区**：4 个需真人申请的 Key（`LLM_API_KEY`、`EMBEDDING_API_KEY`、`PADDLEOCR_TOKEN`、`JUDGE_LLM_API_KEY`）置顶留空排列（**这是用户专门排好的版式：Key 上方不写网址注释，Agent 不得擅自往里插 URL 注释或重排**；官网申请网址统一见根目录 `README.md` 第一部分与本文第 5 节表）；`RERANK_API_KEY` 作为可选占位保持注释（`# RERANK_API_KEY=`，留空自动复用嵌入 Key）。**`.env.example` 除 4 个密钥留空外，其余参数值必须与作者本机 `.env` 一致**（配合“只私发 `backend/data`”场景，让克隆者只填 4 个 Key 即得到与作者相同的运行配置；`.env.example` 额外保留的 `SUMMARY_*`/`COMPARE_*` 等行均已核对与 `config.py` 默认值一致）。
2. **第二段（上半部常改区）＝ 模型/接口/阈值等常用配置**：模型名、接口 Base URL、检索与防幻觉阈值、切块策略、OCR 端点与模型、评审器参数、服务端口与跨域。
3. **第三段（底部默认区）＝ 一般不改的路径与缓存参数**：向量库路径、默认集合名、数据库路径、总结与对比默认参数。
**修改规则**：调整变量位置时严禁改动任何 `KEY=value` 值本身（脚本重排后用原文件逐键比对整行字符串校验）；以后新增配置必须归入对应区，`.env.example` 保持同款布局但所有 Key 值留空。改完 `.env` 需 `make stop && make start` 重启后端生效。

## 5. 真人必须亲自去官网办的 4 个 Key / Token（无法由 AI 代领）

| 平台 | 真人申请网址 | 对应变量与用途 | 特别提醒 |
|---|---|---|---|
| **硅基流动 SiliconFlow** | https://cloud.siliconflow.cn/me/account/ak | `EMBEDDING_API_KEY`（向量嵌入 `Pro/BAAI/bge-m3`）以及 `RERANK_API_KEY`（语义重排 `Qwen/Qwen3-Reranker-8B`，留空则复用嵌入 Key） | **Key 格式正在换代：`sk-` 开头的旧 Key 在 2027 年 1 月 1 日被官方废弃，必须创建并使用 `pk-` 开头的新 Key**。填入 `.env` 时直接贴纯 Key，不要带引号或多余空格 |
| **DeepSeek 深度求索** | https://platform.deepseek.com/api_keys | `LLM_API_KEY`（主对话问答生成；默认离线主评也复用它），配套 `LLM_BASE_URL`、`LLM_MODEL` | 账户需有余额；Key 通常 `sk-` 开头（DeepSeek 自家平台与硅基流动的 Key 格式规则互不通用，别混填） |
| **百度 AI Studio（PaddleOCR）** | https://aistudio.baidu.com/paddleocr | `PADDLEOCR_TOKEN`（离线论文扫描件 OCR，模型 **`PaddleOCR-VL-1.8`**） | 用于跑 PaddleOCR Job API 离线识别语料；日常在线问答不依赖它，但没跑过 OCR 的新语料需要它预处理 |
| **千问平台** | https://platform.qianwenai.com/home/api-keys?region=cn-beijing | 千问模型 KEY：用于离线评测/双评中的**千问副评评审器**（`JUDGE_LLM_API_KEY` 或 `JUDGE_SECONDARY_API_KEY`，搭配对应 `*_BASE_URL` 与 `*_MODEL`），也可在需要时配给兼容 OpenAI 协议的 `LLM_*` | 需真人注册登录该平台并在控制台创建 API-KEY；注意选对区域（链接带 `region=cn-beijing`）与对应 OpenAI 兼容接入地址，协议为 `/responses` 时确认模型支持该端点，不支持就切 `chat` |

### 5.1 Agent 先读本机 Key、实测能用就不找人要（标准 SOP，向人要 Key 前必做）

> **对齐根目录 `README.md` 第一部分**：使用者按 README 指引把 4 个 Key 放到 **Windows 系统环境变量**（用户级 User 或系统级 Machine）中，再去让智能体读 `AGENT.md`。因此 **Agent 的第一动作是从本机把 Key 找出来并实测，而不是一上来把申请链接甩给用户**。只有本机确实没有、或实测确认不灵，才进入第 5 节与 `AGENT.md`「交互契约」第 3 条的索要/警告/退出流程。

4 个 Key 变量名：`LLM_API_KEY`（DeepSeek）、`EMBEDDING_API_KEY`（硅基流动，Rerank 默认复用它）、`PADDLEOCR_TOKEN`（百度 PaddleOCR-VL-1.8）、`JUDGE_LLM_API_KEY`（千问副评）。

#### Step 1 — 本机多来源收集并安全落到 `backend/.env`（已实测脚本）
按下面优先级为每个变量找第一个非空值：`backend/.env` 已填值 → 当前进程环境变量（Process）→ Windows 用户级环境变量（User）→ Windows 系统级环境变量（Machine）→ 本仓库 `.run/` 下本地备份（如 `.run/.env.before-reorder.bak`，仅读取绝不入库）。

找到后直接写入本地 `backend/.env`（不存在会先走 `make init-env` 从模板生成；只改对应 `KEY=` 行，其余行不动）。在**仓库根目录 PowerShell 7** 执行：

```powershell
$names = 'LLM_API_KEY','EMBEDDING_API_KEY','PADDLEOCR_TOKEN','JUDGE_LLM_API_KEY'
$envPath = 'backend/.env'
if (-not (Test-Path $envPath)) { make init-env | Out-Null }
$lines = Get-Content -LiteralPath $envPath -Encoding UTF8
$envMap = @{}
foreach ($line in $lines) {
  if ($line -match '^\s*([^#=\s]+)\s*=\s*(.*)$') { $envMap[$matches[1]] = $matches[2].Trim().Trim('"').Trim("'") }
}
foreach ($n in $names) {
  $found = $null; $src = ''
  $cands = @(
    @($envMap[$n], 'backend/.env'),
    @([Environment]::GetEnvironmentVariable($n, 'Process'), 'Process'),
    @([Environment]::GetEnvironmentVariable($n, 'User'), 'User'),
    @([Environment]::GetEnvironmentVariable($n, 'Machine'), 'Machine')
  )
  foreach ($pair in $cands) {
    if ($pair[0] -and $pair[0].Trim()) { $found = $pair[0].Trim(); $src = $pair[1]; break }
  }
  if ($found) {
    $pattern = '^' + [regex]::Escape($n) + '=.*$'
    $newLine = "${n}=$found"
    if ($envMap.ContainsKey($n)) {
      $lines = @($lines | ForEach-Object { if ($_ -match $pattern) { $newLine } else { $_ } })
    } else {
      $lines = @($newLine) + @($lines)
    }
    Write-Output "$n : collected from $src (len=$($found.Length))"
  } else {
    Write-Output "$n : NOT found locally"
  }
}
Set-Content -LiteralPath $envPath -Value $lines -Encoding utf8NoBom
```

**为什么必须落到 `backend/.env`，不能只靠系统环境变量**（代码级事实，别侥幸）：
1. Windows 里刚设置的 User/Machine 环境变量**不会自动出现在已打开的终端或 Agent 宿主父进程的 `$env:` 中**；而 PowerShell 工具每次调用又是全新进程，上一轮临时设的 `$env:NAME` 下一轮就没了。`[Environment]::GetEnvironmentVariable($n, 'User'/'Machine')` 直接读注册表，无论终端多早打开都能读到最新值。
2. 后端在线问答的 pydantic `Settings`（`app/config.py`）虽然环境变量优先于 `.env`，但**离线双评脚本**（`backend/eval/judge_clients.py` 的 `read_dotenv_file` + `resolve_judge_configs`）**只读 `.env` 文件解析出的字典和命令行参数，完全不读 `os.environ`**。所以不把系统环境变量里的 Key 写进 `backend/.env`，兄弟离线跑双评必然拿不到 Key。
3. **旧环境变量盖新值防护**：pydantic `Settings` 与 `python-dotenv` 存在「进程环境变量里若已有同名变量会优先用环境变量值」的规则（踩坑记录见本文第 6 节）。若 Step 1 发现 `backend/.env` 与 User/Machine 环境变量里存着**两个不同的非空值**（常见于系统环境变量残留旧坏 Key），先用 Step 2 实测哪个灵；若系统环境变量里的已不灵，则写入 `.env` 后，在**同一次 PowerShell 调用里**执行 `$env:LLM_API_KEY = '<已验证灵的值>'; make start`（替换真实值或从 `.env` 读入 `$env:LLM_API_KEY`，让子进程继承正确值），并提醒用户清理或更新那条旧的系统环境变量。

#### Step 2 — 最小真实请求实测「灵不灵」（只输出状态，绝不打印 Key）
按需验证、不株连无关环节：
- **当前只做日常在线问答 / 检索 / 对比**：只需实测 `EMBEDDING_API_KEY` 与 `LLM_API_KEY`；`PADDLEOCR_TOKEN`（仅新扫描件离线 OCR 用）和 `JUDGE_LLM_API_KEY`（仅离线双评副评用）留空或未验证时**不要卡死在线问答**。
- **当前要做离线双评**：额外实测千问副评 Key；**当前要跑新扫描件 OCR**：另测 PaddleOCR Token（可用一次最小 OCR 任务鉴权或实际任务返回码判断，401 才算不灵）。

在 `backend/` 目录下用 PowerShell 7 here-string 管道执行（下方脚本能同时测嵌入、DeepSeek 主对话、千问副评；脚本已在本机实测三平台均返回 `OK`）：

```powershell
@'
from dotenv import dotenv_values
from openai import OpenAI, APIStatusError, APIConnectionError
cfg = dotenv_values('.env')
checks = [
    ('EMBEDDING_API_KEY', lambda: OpenAI(api_key=cfg.get('EMBEDDING_API_KEY'), base_url=cfg.get('EMBEDDING_BASE_URL'), timeout=15).embeddings.create(model=cfg.get('EMBEDDING_MODEL', 'Pro/BAAI/bge-m3'), input='ping')),
    ('LLM_API_KEY', lambda: OpenAI(api_key=cfg.get('LLM_API_KEY'), base_url=cfg.get('LLM_BASE_URL'), timeout=20).chat.completions.create(model=cfg.get('LLM_MODEL', 'deepseek-flash'), messages=[{'role': 'user', 'content': 'ping'}], max_tokens=1)),
    ('JUDGE_LLM_API_KEY', lambda: OpenAI(api_key=cfg.get('JUDGE_LLM_API_KEY'), base_url=cfg.get('JUDGE_BASE_URL'), timeout=30).chat.completions.create(model=cfg.get('JUDGE_MODEL', 'qwen4-max'), messages=[{'role': 'user', 'content': 'ping'}], max_tokens=1)),
]
for name, fn in checks:
    if not (cfg.get(name) or '').strip():
        print(f'{name}: EMPTY')
        continue
    try:
        fn()
        print(f'{name}: OK')
    except APIStatusError as e:
        print(f'{name}: HTTP {e.status_code}')
    except APIConnectionError:
        print(f'{name}: CONNECTION_ERROR')
    except Exception as e:
        print(f'{name}: ERROR {type(e).__name__}')
'@ | uv run python -
```
若当前任务只做日常在线问答，可只跑 `EMBEDDING_API_KEY` 与 `LLM_API_KEY` 两项（删掉 `JUDGE_LLM_API_KEY` 那一项即可）。

#### Step 3 — 结果分流（别把欠费或断网当成 Key 不灵）
| 实测结果 | 含义 | Agent 正确动作 |
|---|---|---|
| `OK` | Key 有效可用 | **直接继续干活，绝不再向用户提申请 Key 链接**；改完 `.env` 若服务在跑需 `make stop && make start` 重启生效 |
| `HTTP 401` / `HTTP 403` | Key 无效、被撤销、填错平台（或 PaddleOCR Token 失效） | 判“不灵” → 向用户白话索要新 Key（给官方直达链接；DeepSeek 新建 Key 页 `https://platform.deepseek.com/api_keys`，充值查余额页 `https://platform.deepseek.com/usage`） |
| `HTTP 402` | **Key 是真的，但账户余额不足/欠费** | 向用户索要“去平台充值”，**不要让人家重新办 Key**；给对应平台控制台链接 |
| `CONNECTION_ERROR` / `HTTP 502/503` / 超时 / SSL 报错 | 网络、代理或平台临时抖动，**不是 Key 失效的证据** | 先排查本机网络/代理或稍后重试（见 `toolchain-and-mirrors.md`），**严禁据此让用户重办 Key** |
| `EMPTY` / `NOT found locally` | 本机各来源确实都没有 | 走 `AGENT.md` 交互契约第 3–4 条：第 1 次白话索要并给链接 → 屡次敷衍“继续”再警告、退出交互（只卡依赖该 Key 的环节） |

#### 安全红线（不可违反）
- 全程**绝不输出完整 Key**：日志、异常回显、工具输出、回复话术、测试断言里最多显示前 3–4 位前缀与长度（如 `pk-… len=51`），严禁 `print(key)` 或打印完整请求头。
- 找到的 Key **只写本地 `backend/.env`**（`.gitignore` 已忽略），绝不写入任何 Git 跟踪文件、文档、`agent-docs/`、提交信息或私发给第三人的压缩包（用户私发包仅限 `backend/data`，本来就不含 `.env`）。

## 6. API Key 排错实战经验（“读环境变量失败，复制纯 KEY 成功”怎么查）
本项目曾遇到：环境变量里读出来的 `EMBEDDING_API_KEY` 发请求失败，手动复制纯 Key 放进代码/请求里却成功。常见根因与标准排查步骤：
1. **多个环境变量来源互相覆盖（最常见）**：
   - Windows 存在「Machine（系统）级」「User（用户）级」和当前进程级环境变量。曾经机器里残留了一个旧的坏 Key（`pk-xz...` 或已废弃的 `sk-...`）在系统/用户环境变量里，而 `python-dotenv` 默认加载 `.env` 时**不会覆盖已存在的进程环境变量**（`override=False`），结果后端进程优先读到了残留的旧坏 Key，而不是你刚写进 `.env` 的新 Key。
   - 排查：改 `.env` 后**必须彻底重启后端 uvicorn 进程**（`make stop && make start`），不要指望热重载。必要时检查 `[Environment]::GetEnvironmentVariable('EMBEDDING_API_KEY','User')` 和 `'Machine'` 是否残留同名旧变量（清理前先确认是不是你自己要的变量）。
2. **Key 里混入了不可见字符**：`.env` 里手工复制粘贴带了首尾空格、换行 `\r`、双引号 `"..."` 或零宽字符。只读诊断时不要打印完整 Key，在 `backend/` 下执行：
   ```bash
   uv run python -c "import os; from dotenv import load_dotenv; load_dotenv('.env'); k=os.environ.get('EMBEDDING_API_KEY',''); print('prefix=',k[:3],'len=',len(k),'has_space=',k!=k.strip())"
   ```
   正常 `pk-` Key 应满足 `prefix= pk-` 且 `has_space= False`。
3. **直接在 `.env` 明文贴纯 Key**：不要给值外面包双引号或写注释（部分 dotenv 场景会把多余字符当值的一部分，或引起转义歧义），统一写成 `EMBEDDING_API_KEY=pk-xxxx` 一行干净格式。
