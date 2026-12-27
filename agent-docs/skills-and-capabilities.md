# Skill 主动搜索与使用指南（10 个优先推荐技能库）

本文件解决两件事：**让后续 Agent 养成“先找现成 Skill、主动下载复用”的习惯**，同时**确保外部 Skill 进来后绝不破坏本项目的工程红线**。下列 10 个 Skill 均来自公开权威仓库（`anthropics/skills`、`obra/superpowers`、`openai/skills`、`mattpocock/skills`），其目录与直链已逐个实测可访问（HTTP 200）。

## 1. 主动搜索与使用 Skill 的意识（默认工作习惯）

- **遇到任务先想一句：“这件事有没有成熟 Skill 已经踩过坑？”** 尤其是文档处理、浏览器验收测试、调试、测试设计、安全审查、代码评审、需求澄清、技术调研等领域，优先检索 Skill，而不是每次从零临时发明一套流程。
- **三级查找顺序**：
  1. **先查当前环境已安装的 Skill**：看运行时披露的 `<installed-skills>` / Local Skill directories，若已有同名或同类技能且不与本项目红线冲突，直接按规范读取使用；
  2. **再查本文件第 4 节的 10 个优先推荐技能**：命中场景时，直接按第 3 节方式下载整目录并读取 `SKILL.md`（不要求使用者每次下指令提醒你去装）；
  3. **以上都不匹配时，主动外搜**：去 `https://github.com/anthropics/skills`、`https://github.com/openai/skills`、`https://github.com/obra/superpowers`、`https://github.com/mattpocock/skills` 或其他公开技能市场（如 skills.sh、ClawHub 等公开技能索引）搜索；仍找不到合适的，再向使用者说明缺什么资源（给链接、白话说明），或提议自建 Skill。
- **重复性 SOP 沉淀成 Skill**：当某类操作在本项目被反复用到且跨项目可复用时，可用下方的 `skill-creator` 提炼为 Skill；但**只存放于仓库外的运行时技能目录或本地忽略目录，未经使用者同意不往 Git 仓库里塞第三方 Skill 副本**。
- **“下载”不等于“盲跑”**：第三方 Skill 本质上是写给 Agent 的指令 + 可能附带的脚本。下载后**必须先通读其 `SKILL.md`**，确认用途、触发条件与安全性；对其中要执行的脚本，先读脚本内容再决定运行，绝不未经审阅直接执行来路不明的 shell/PS 脚本。

## 2. 最高优先级铁律：本仓库规范 > 外部 Skill 的一切默认习惯

外部 Skill 大多面向通用环境（如类 Unix shell、pip/npm、Codex/Claude Code 特定目录、自动 Git 分支/worktree 流程）。**当外部 Skill 的说法与 `AGENT.md` 或 `agent-docs/` 冲突时，一律以 `AGENT.md` 和 `agent-docs/` 为准**，外部 Skill 只借用它的方法论与清单，不照搬它的命令与环境假设。

| 外部 Skill 常见默认动作 | 在本项目（WenSu）必须替换成的做法 |
|---|---|
| 用 `pip install` 安装 Python 包或建议装依赖 | **严禁**：只在 `backend/` 用 `uv add` / `uv sync` / `uv run ...`（只靠 `pyproject.toml` + `uv.lock`） |
| 用 npm 全局安装 pnpm，或直接跑 npm 脚本 | **严禁**：通过 Corepack 使用锁定版本 pnpm（`11.22.0`），Node 版本走 fnm（`frontend/.node-version` → `22.23.2`）；前端测试用 `make test-frontend`，后端测试用 `make test` 或 `cd backend; uv run pytest` |
| 自动 `git commit` / `git push` / 创建 worktree / 切分支 / 强推 | 本仓库改动文件或提交前按规范先说明并征得同意；**严禁**未经使用者明确要求强推远端、重写历史或动 `backend/data` |
| 让运行 `.sh` / `bash` 辅助脚本（本机 Shell 是 Windows PowerShell 7） | 先读懂脚本逻辑，用 PowerShell 7 等价命令或 `backend/.venv` 下的 Python 脚本实现；不要硬跑 bash 脚本失败后糊弄跳过 |
| 把调研笔记 / 评审报告 / 临时脚本直接写进仓库根目录或 `docs/` 并提交 | 临时产物统一放已被 `.gitignore` 忽略的 `.run/` 目录，或直接在回复里汇报；只有使用者明确要求沉淀进仓库时才写正式文档并显式 `git add` |
| 自动派生多个并行子智能体（sub-agent） | 服从当前宿主运行时的委派规则（如宿主规定未经用户明确要求不得自行委派，则改为当前 Agent 自己串行执行） |
| 为了“评测/测试”读取 `backend/data` 或上传到外部服务 | `backend/data` 永不提交、永不推送；涉及论文原文/向量库/OCR 文本时，只在本机按项目评测脚本流程处理，**未经授权绝不外传给第三方在线工具** |
| 外部 UI 风格覆盖项目既有视觉与产品契约 | 视觉参考基准是 `agent-docs/docs/design/index.html`；对比结果页**只输出「对比结论」**，外部 Skill 若建议加维度对齐表/方法差异表，直接砍掉不加 |

## 3. 下载与启用 SOP（整目录下载，不只抓一个 SKILL.md）

**为什么必须下载整个技能目录**：10 个推荐技能里有 8 个自带附属文件（如 `pdf` 带 `scripts/` 与 `REFERENCE.md`，`security-best-practices` 带 `references/python-fastapi-web-server-security.md` 等）。只下载单个 `SKILL.md` 会导致技能里的相对路径引用全部失效。

**下载落点纪律**：
- **绝不把第三方技能放进仓库 Git 跟踪目录**（不要放进根目录、`agent-docs/`、`backend/`、`frontend/`、`scripts/` 等已跟踪位置）。
- **临时下载/缓存目录用仓库根目录下的 `.run/skill-src/`**（`.run/` 已在 `.gitignore` 中，实测不污染 Git 状态）。下载后有两种使用方式，任选其一：
  - **即用即读（最干净、零环境改动）**：直接 Read 下载目录里的 `<技能目录>/SKILL.md` 并按其流程执行（附属脚本用相对路径从该目录运行）；
  - **安装到 Agent 运行时技能目录（跨会话自动触发）**：复制整个技能子文件夹到**当前 Agent 运行时环境信息里披露的 Local Skill directories**（如用户级技能目录）。不同 Agent 运行时目录不同，以运行时实际披露为准，**不要硬编码某台电脑的用户目录路径**。
- 下载完成后务必验证 `<目标技能目录>/SKILL.md` 存在，再删除多余克隆元数据或保留在 `.run/` 供复用；若遇 GitHub 网页访问慢，注意本机 Git 代理已配置在全局 git config（`git config --global --get http.proxy`），`git` 命令可正常走代理，裸 `curl` 不一定自动走系统代理。

### 3.1 通用整目录下载命令（Windows PowerShell 7 实测可用，绕开 GitHub API 匿名限流）

> 为什么推荐用 `git` 稀疏检出而不是调 GitHub REST API：匿名调用 `api.github.com` 在共享出口 IP 下很容易撞 `403 rate limit exceeded`；而 `git clone --filter=blob:none --sparse` 只拉树元数据和目标目录文件，轻量且稳定（本命令已在 PowerShell 7 实测验证，只拉目标目录、不串拉其他技能）。

以下载 `pdf` 为例（其他技能只需替换第 1 行的仓库地址、第 2 行的技能子目录路径）：

```powershell
# 在仓库根目录执行（.run/ 已被 gitignore 忽略，不会进 Git）
$repoUrl = 'https://github.com/anthropics/skills.git'
$skillSubDir = 'skills/pdf'   # 例：openai 的 security-best-practices 写 skills/.curated/security-best-practices
$cacheDir = '.run/skill-src/pdf-cache'
git clone --depth 1 --filter=blob:none --sparse $repoUrl $cacheDir
git -C $cacheDir sparse-checkout set $skillSubDir
# 验证整目录已就位
Test-Path (Join-Path $cacheDir "$skillSubDir/SKILL.md")
```

- **即用即读**：直接 Read `Join-Path $cacheDir "$skillSubDir/SKILL.md"`（例如 `.run/skill-src/pdf-cache/skills/pdf/SKILL.md`），其中引用的 `scripts/`、`references/` 也在同级目录下，可正常读取与调用。
- **安装到运行时技能目录**：将 `$cacheDir` 下的**技能叶子文件夹本身**（如 `pdf` 整个文件夹，而不是 `skills` 外层目录）复制到当前运行时披露的用户级 Skill 目录下，目标形如 `<运行时技能目录>/pdf/SKILL.md`。复制前先检查目标是否已存在同名技能，已存在时不要粗暴覆盖（先对比版本或征得同意）。

### 3.2 关于 `skill-installer` 的适配提醒

本清单第 9 个 `skill-installer` 自带 Python 安装脚本，但它是为 Codex 设计的：默认目标目录是 `$CODEX_HOME/skills`，且部分列表/安装流程会请求 `api.github.com`（可能遇到匿名限流 403）。在本机使用时：若脚本报 403 或目录不对，**直接用上面 3.1 的 `git sparse-checkout` 命令下载**，再复制到当前运行时披露的技能目录即可，不要被 `$CODEX_HOME` 绑死。

## 4. 本项目最可能用到的 10 个 Skill 清单（链接全部实测 HTTP 200）

### 4.1 快速索引

| # | Skill | 来源仓库 | 什么时候主动想到它 |
|---|---|---|---|
| 1 | `pdf` | `anthropics/skills` | 读取/提取论文或 PDF 的文字、表格、图片，合并/拆分/生成 PDF，扫描件 PDF 处理 |
| 2 | `webapp-testing` | `anthropics/skills` | 用 Playwright 验收本地 Web 应用、截图留证、抓控制台报错、复现 UI 交互 bug |
| 3 | `frontend-design` | `anthropics/skills` | 新建 UI 页面或重做视觉方案时，避免千篇一律模板感，把控字体与视觉层级 |
| 4 | `skill-creator` | `anthropics/skills` | 把可复用 SOP 创建成新 Skill、改进现有 Skill 的触发描述、做 Skill 效果评测 |
| 5 | `systematic-debugging` | `obra/superpowers` | 遇到 bug、测试失败、接口 4xx/5xx、回答异常时，先做根因定位再提修复方案 |
| 6 | `test-driven-development` | `obra/superpowers` | 实现新功能或修 bug 前，先写失败测试用例（红）再实现（绿）并重构 |
| 7 | `verification-before-completion` | `obra/superpowers` | 准备向用户汇报“完成了/修好了/测试通过了”之前，强制先跑命令拿到真实证据 |
| 8 | `security-best-practices` | `openai/skills` | 用户要求安全审查、或编写安全敏感代码时（自带 FastAPI 与 React 专属参考文档） |
| 9 | `skill-installer` | `openai/skills` | 需要按 GitHub 仓库路径批量查找/安装新技能、扩充自身技能库时（注意 3.2 适配） |
| 10 | `code-review` | `mattpocock/skills` | 改动较大或收官前，对照“仓库编码规范 + 原始需求规格”两条线审查变更 |

### 4.2 逐个详情与下载链接（以下 URL 均已实测 HTTP 200）

**1. `pdf`**（PDF 处理工具箱，含提取脚本与参考文档）
- 适用场景：处理论文 PDF、抽取表格与版面、合并/拆分 PDF、为解析实验核对 PDF 内容。
- 本项目注意点：只处理使用者明确授权的 PDF 文件；涉及 `backend/data` 下的语料时只在本机处理，**不上传外部服务、不把 PDF 或提取物提交进 Git**。脚本需要的额外 Python 包不要 `pip install`，先检查项目是否已有，确需新增走 `uv`（且先评估是否属于项目必要依赖）。
- 下载页（整目录）：`https://github.com/anthropics/skills/tree/main/skills/pdf`
- `SKILL.md` 原文直链：`https://raw.githubusercontent.com/anthropics/skills/main/skills/pdf/SKILL.md`

**2. `webapp-testing`**（Playwright 本地 Web 应用测试与截图）
- 适用场景：对 `http://127.0.0.1:5173` 做真实浏览器验证（如验收对比页只展示对比结论、上传/问答流程、截图取证、抓取浏览器 console 报错），契合本项目“真实模式实机验证、不拿假页面冒充”的红线。
- 本项目注意点：若脚本里直接写 `python xxx.py` 或 `pip install playwright`，本项目改用 `backend` 下 `uv run python ...`（若后端环境未装 Playwright 且需长期使用，经使用者确认后用 `uv add --dev` 安装，或用 `uv run --with playwright` 临时运行不污染 `pyproject.toml`）；测试账号/文件别用真实隐私数据。
- 下载页（整目录）：`https://github.com/anthropics/skills/tree/main/skills/webapp-testing`
- `SKILL.md` 原文直链：`https://raw.githubusercontent.com/anthropics/skills/main/skills/webapp-testing/SKILL.md`

**3. `frontend-design`**（有辨识度的前端视觉设计指南）
- 适用场景：新建 UI 页面、调整视觉层级与排版时参考字体搭配、留白与视觉方向，避免 AI 套模板感。
- 本项目注意点：**本项目已有既定视觉基准与产品契约**，UI 修改优先对齐 `agent-docs/docs/design/index.html` 的学术纸感风格，并保持对比页“只输出对比结论”。本 Skill 只用于局部审美与排版打磨，不用它的创意推翻既定设计。
- 下载页（整目录）：`https://github.com/anthropics/skills/tree/main/skills/frontend-design`
- `SKILL.md` 原文直链：`https://raw.githubusercontent.com/anthropics/skills/main/skills/frontend-design/SKILL.md`

**4. `skill-creator`**（创建、改进与评测 Skill）
- 适用场景：当使用者想新增一个 Skill、优化现有 Skill 触发准确率、或把重复操作沉淀为可复用技能时。
- 本项目注意点：创建的 Skill 默认放到运行时披露的用户级 Skill 目录（仓库外）；若使用者明确要求放进本仓库供他人复用，放独立非跟踪冲突位置并显式说明，且 Skill 内涉及本项目的命令必须遵守 `uv` / `fnm` / `pnpm`（Corepack）/ `make` 红线。
- 下载页（整目录）：`https://github.com/anthropics/skills/tree/main/skills/skill-creator`
- `SKILL.md` 原文直链：`https://raw.githubusercontent.com/anthropics/skills/main/skills/skill-creator/SKILL.md`

**5. `systematic-debugging`**（先找根因、再动代码的系统化调试流程）
- 适用场景：遇到任何 bug、测试失败、接口异常、检索结果不对时，**在提出修复方案之前**加载，防止“瞎猜原因改一行试试”。
- 本项目注意点：其附带的 `find-polluter.sh` 等示例脚本是 bash 写法，在本机 PowerShell 7 下不要直接跑 `.sh`，参考其定位逻辑改用 PowerShell 命令；调试过程中产生的临时日志/转储放 `.run/`（或已有的 gitignore 忽略项），不提交进 Git。
- 下载页（整目录）：`https://github.com/obra/superpowers/tree/main/skills/systematic-debugging`
- `SKILL.md` 原文直链：`https://raw.githubusercontent.com/obra/superpowers/main/skills/systematic-debugging/SKILL.md`

**6. `test-driven-development`**（红-绿-重构测试驱动开发）
- 适用场景：写新功能、修非平凡 bug 时，先写一个会失败的最小测试，再写实现让它通过，最后重构，杜绝“写完代码从不验证”。
- 本项目注意点：跑测试严格遵守本项目测试命令（后端 `cd backend; uv run pytest`，前端 `make test-frontend`），**严禁用 `pip` 或 `npm` 执行测试**；新增测试不得为了“绿”而放松断言或伪造 mock 结果冒充真实链路。
- 下载页（整目录）：`https://github.com/obra/superpowers/tree/main/skills/test-driven-development`
- `SKILL.md` 原文直链：`https://raw.githubusercontent.com/obra/superpowers/main/skills/test-driven-development/SKILL.md`

**7. `verification-before-completion`**（宣称完成前必须先拿出验证证据）
- 适用场景：**每次准备对用户说“已完成 / 已修复 / 测试全过 / 已经生效”之前**，强制自检是否真正跑过验证命令并看过输出。
- 本项目注意点：与本项目 `agent-docs/testing-and-safety.md` 的反糊弄精神完全一致，可直接叠加执行；汇报时写清实际跑了什么命令、真实结果数字是多少，没跑过的部分明确说“未验证”，绝不模糊带过。
- 下载页（整目录）：`https://github.com/obra/superpowers/tree/main/skills/verification-before-completion`
- `SKILL.md` 原文直链：`https://raw.githubusercontent.com/obra/superpowers/main/skills/verification-before-completion/SKILL.md`

**8. `security-best-practices`**（框架级安全审查，含 FastAPI 与 React 参考）
- 适用场景：使用者要求安全审查/安全建议时（该 Skill 自身定义了触发边界：仅在使用者明确要求安全审查或安全编码帮助时触发，不随便对所有代码强行加戏）。它自带 `references/python-fastapi-web-server-security.md` 与 `references/javascript-typescript-react-web-frontend-security.md`，正好对应本项目的 FastAPI + React 技术栈。
- 本项目注意点：审查报告默认先在回复里汇报或存 `.run/`；涉及 `.env` / Key 泄露排查时**只检查变量名是否入库与是否出现在 Git 跟踪文件中，绝不打印明文 Key 值到对话或报告里**。
- 下载页（整目录，路径含隐藏目录 `.curated`）：`https://github.com/openai/skills/tree/main/skills/.curated/security-best-practices`
- `SKILL.md` 原文直链：`https://raw.githubusercontent.com/openai/skills/main/skills/.curated/security-best-practices/SKILL.md`

**9. `skill-installer`**（从 GitHub 仓库或精选列表安装新 Skill）
- 适用场景：当本文件列出的 10 个技能不够用，需要从 `openai/skills` 精选库或任意 GitHub 仓库扩充技能时，借助它的流程批量发现与安装。
- 本项目注意点：注意第 3.2 节的两个适配点（默认目标目录 `$CODEX_HOME/skills` 需替换为当前运行时披露的技能目录；遇 `api.github.com` 匿名 403 限流时改用 3.1 的 `git sparse-checkout`）。路径含隐藏目录 `.system`，`sparse-checkout` 路径要写全 `skills/.system/skill-installer`。
- 下载页（整目录）：`https://github.com/openai/skills/tree/main/skills/.system/skill-installer`
- `SKILL.md` 原文直链：`https://raw.githubusercontent.com/openai/skills/main/skills/.system/skill-installer/SKILL.md`

**10. `code-review`**（对照仓库规范与原始需求双轴评审变更）
- 适用场景：一段功能改完后、或收官前，对照本仓库 `AGENT.md` / `agent-docs/` 编码与工程红线 + 用户原始需求，检查“有没有违规”和“有没有做偏/漏做”。
- 本项目注意点：该 Skill 原设计会并行派生子智能体分别审 Standards 和 Spec——在本机若宿主规则不允许未经用户要求自行派生子智能体，就由当前 Agent **自己按两条轴分别做一轮检查**；评审出的问题先报告，不要未经允许自动 commit 或 push。
- 下载页（整目录）：`https://github.com/mattpocock/skills/tree/main/skills/engineering/code-review`
- `SKILL.md` 原文直链：`https://raw.githubusercontent.com/mattpocock/skills/main/skills/engineering/code-review/SKILL.md`
