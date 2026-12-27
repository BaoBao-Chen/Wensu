# Skill 主动搜索、自动下载与使用指南（本地技能库 `.run/skill-src/`）

本文件规定四件事：
1. **`grilling` 与 `find-skills` 是核心思维工具**：灰色地带多时先用 `grilling` 把用户真正想要的挖出来；问题定义明确后先用 `find-skills` 找现成解决方案，**不让模型一上来只靠自己推导**。
2. **预置技能随初始化自动下载到本机仓库目录下的 `.run/skill-src/`**：用户克隆项目后执行 `make setup`（或 `make install` / `make init-env`）即自动完成 27 个第三方技能的下载，同时镜像项目自有的**基建型技能 `skill-dispatch`** 到 `.run/skill-src/skill-dispatch/`（本地共 28 个技能目录），无需用户手工一个个下。
3. **第三方下载内容永不进 Git，链接与基建源才进文档**：所有第三方 Skill 实体文件只保存在本机已被 `.gitignore` 忽略的 `.run/skill-src/`（及缓存 `.run/skill-cache/`）里；Git 里保存本文件、`AGENT.md` 中的链接与下载方式，以及项目自有的基建技能 `agent-docs/infra-skills/skill-dispatch/`。面向人类使用者的大白话说明书在 `agent-docs/skills-user-guide.md`（`README.md` 已挂链接）。
4. **所有本地 Skill 都带“半自动触发场景”，由 `skill-dispatch` 协议统一调度**：`scripts/sync_skills.py` 每次运行（包括 `--add` 追加新技能时）都会在本地每个 `SKILL.md` 的 frontmatter 之后自动写入「WenSu 半自动触发约定」块（触发场景、收益、标准话术），并生成 `.run/skill-src/INDEX.md`。**命中触发场景时 Agent 主动向用户提议并说明收益；用户发 `请使用 <技能名>，帮我…` 才正式触发，只回“OK/好/继续”不触发**（完整协议见 `agent-docs/infra-skills/skill-dispatch/SKILL.md`）。
5. **外部 Skill 的方法论可用，但本仓库工程红线最大**：外部 Skill 里的 `pip`、`npm` 全局装包、自动 Git 提交/推送、写 issue tracker、写仓库未跟踪目录等默认做法，一律按第 4 节替换成 WenSu 规范。

> 下文列出的全部 GitHub 目录页与 `raw.githubusercontent.com` 直链，均已逐个实测返回 **HTTP 200**；`scripts/sync_skills.py` 与本文命令均已在 Windows PowerShell 7 + `uv` + `fnm` 环境实测通过。

## 1. 主动使用与查找顺序（默认工作习惯）

- **先分清当前处在哪个阶段**：
  - **问题/方案还模糊（灰色地带多）** → 先用 `grilling`（第 5 节）：把用户真正想要什么问清楚、把隐藏分叉摆出来，**未达成共识前不动手执行**。
  - **问题定义已明确（知道要解决什么具体问题）** → 先用 `find-skills`（第 6 节）和本地技能库找现成办法，**而不是先让模型自行推导实现细节**。模型自己的推导用来理解 Skill、判断适配性与补缺，不作为绕过成熟方案的起点。
- **问题定义明确后的三级查找顺序**：
  1. **先查本地已自动下载的技能库 `.run/skill-src/`**：27 个预置技能已由初始化脚本放在本地（见第 7 节清单），用 `Read` 读取对应 `.run/skill-src/<技能名>/SKILL.md` 即可直接使用；若当前运行时环境本身还披露 `<installed-skills>` 里已有同类技能且不违背本项目红线，也可用。
  2. **本地没有匹配项时，走 `find-skills` 搜索技能生态**：先看排行榜 `https://skills.sh/`，再运行 `skills find` 关键词搜索（实测命令见第 6.2 节），按质量与口碑筛选。
  3. **以上都找不到时**：再去 `anthropics/skills`、`openai/skills`、`obra/superpowers`、`cursor/plugins` 等公开仓库定向查找；确实没有现成技能时，向使用者说明“没找到现成 Skill，接下来我直接实现/或帮你建一个 Skill”，经同意后自己实现。

## 2. 初始化自动下载机制（`scripts/sync_skills.py`）

### 2.1 触发时机与命令

| 命令（在仓库根目录执行） | 行为 | 是否经过实测 |
|---|---|---|
| `make setup` 或 `make install` | 装后端 `uv sync`、前端锁定 pnpm 依赖后，**自动执行 `scripts/sync_skills.py`** 同步 27 个预置技能到 `.run/skill-src/` | 已实测 |
| `make init-env` | 复制缺失的 `.env` / `.env.local`（不覆盖已有）后，**自动执行 `scripts/sync_skills.py`** | 已实测 |
| `make skills` | 单独同步预置技能：**已下载的技能直接跳过（零网络，实测约 0.5 秒完成），缺哪个补哪个** | 已实测 |
| `uv run --no-project python scripts/sync_skills.py --refresh` | 强制重新拉取上游最新版本覆盖本地 `.run/skill-src/` 对应目录 | 支持 |
| `uv run --no-project python scripts/sync_skills.py --add <owner/repo>@<skill>` | 把清单外指定的单个技能整目录下载到 `.run/skill-src/<skill>/`（找不到或网络失败返回退出码 1） | 已实测成功与失败两种路径 |

**下载方式的技术细节**：
- 纯 Python 标准库脚本，统一通过 `uv run --no-project python` 执行，不要求后端已建虚拟环境，不修改 `pyproject.toml` / `uv.lock`。
- 按来源仓库分组（`anthropics/skills`、`obra/superpowers`、`openai/skills`、`mattpocock/skills`、`vercel-labs/skills`、`cursor/plugins` 共 6 个仓库），每个仓库只做一次 `git clone --depth 1 --filter=blob:none --sparse` 到本地缓存 `.run/skill-cache/`，再用 `git sparse-checkout set <子目录列表>` **一次性拉取该仓库内所需的全部技能目录**（避开 GitHub REST API 匿名 403 限流，也不拉无关技能）。含隐藏目录 `skills/.curated`、`skills/.system` 的稀疏检出已实测成功。
- 检出后把每个技能的**整个目录**（含 `SKILL.md`、`scripts/`、`references/`、附属 `.md` 等全部文件）复制到扁平路径 `.run/skill-src/<技能名>/`，Agent 只需记这一个固定路径模式。

### 2.2 为什么初始化永远不会被下载技能卡死

- **网络故障 / 离线容错**：默认批量同步模式下，某个仓库 clone 超时或失败只打印 `[skills-sync] 警告：... 不影响项目启动` 到 stderr 并继续处理其他仓库，**脚本退出码仍为 0**，`make setup` 与 `make init-env` 不会因此中断。若 CI 需要严格检查可加 `--strict`。
- **幂等与自修复**：所有目标技能的 `SKILL.md` 已存在于 `.run/skill-src/` 时直接跳过网络；只有缺文件或显式 `--refresh` 才访问 GitHub。复制前会安全清理对应 `.run/skill-src/<技能名>` 旧目录，不留上游已删除的陈旧文件；清理函数带路径边界保护，只允许操作 `.run/skill-src` 和 `.run/skill-cache` 内部子目录。

### 2.3 Git 永不追踪 Skill 实体的双保险

`.gitignore` 已包含 `.run/`，并额外显式列出以下条目（即使以后有人改了 `.run/` 规则也仍然兜底）：

```gitignore
.run/skill-src/
.run/skill-cache/
.agents/skills/
.claude/skills/
.codex/skills/
```

实测验证结果：`make skills` 下载 27 个技能后，`git status --short` **完全不出现任何 Skill 文件**，`git ls-files .run .agents .claude .codex` 为空，`git check-ignore -v` 全部命中忽略规则。
- **绝对禁止**对 Skill 文件执行 `git add -f` 强塞进仓库；发现意外跟踪时用 `git rm -r --cached` 移出索引（不删本机文件）并向用户报告。
- **提交前自检**：每次准备 `git commit` 前看 `git diff --cached --name-status`，确保里面只有代码或规范文档，没有第三方 Skill 目录。

## 3. 在 Agent 中如何使用下载到 `.run/skill-src/` 的技能

1. **即用即读（默认、最干净）**：`.run/skill-src/` 就在项目根目录下，Agent 直接用 `Read` 读取 `.run/skill-src/<技能名>/SKILL.md`（附属脚本/参考文档都在同一目录，相对引用天然有效），按其方法论执行。无需往仓库里建软链、无需改运行时全局配置。
2. **如需跨会话被宿主自动触发**：可以额外把整个技能文件夹复制到当前 Agent 运行时披露的**外部 Local Skill directories**（以环境上下文实际列出的目录为准，不要硬编码某台电脑的用户目录）。复制到外部目录后，`.run/skill-src/` 里的本地副本仍可保留作为统一来源。
3. **先读再审再执行**：任何第三方 Skill（包括本清单预下载的）在使用前都要通读 `SKILL.md`；其中要求运行的脚本先查看脚本内容确认安全再运行。
4. **注意 pstack 技能的触发标记**：`cursor/plugins` 的 `pstack/skills` 下技能 frontmatter 普遍带 `disable-model-invocation: true`（原为 Cursor 设计，要求用户显式用 `/技能名` 触发以防误调）。若宿主运行时严格禁止自动触发，就向用户建议触发或征得用户同意后手动 `Read` 其 `SKILL.md` 执行；若宿主忽略该字段或允许 Agent 主动读取参考，则按触发场景正常使用。不要把这条 Cursor 私有标记误当成项目 bug 去删改本地下载文件。

## 4. 最高优先级铁律：本仓库规范 > 外部 Skill 的一切默认习惯

外部 Skill 大多面向通用类 Unix shell、pip/npm、Codex/Claude Code 目录或自动 Git 流程。发生冲突时一律以 `AGENT.md` 和 `agent-docs/` 为准，只借外部 Skill 的方法论。

| 外部 Skill 常见默认动作 | 在本项目（WenSu）必须替换成的做法 |
|---|---|
| 用 `pip install` 安装 Python 包或建议装依赖 | **严禁**：只在 `backend/` 用 `uv add` / `uv sync` / `uv run ...`（只靠 `pyproject.toml` + `uv.lock`） |
| 用 npm 全局安装 pnpm，或直接跑 npm 脚本 | **严禁**：通过 Corepack 使用锁定 pnpm（`11.22.0`），Node 版本走 fnm（`frontend/.node-version` → `22.23.2`）；测试用 `make test` / `make test-frontend` |
| `find-skills` 默认让用户跑 `npx` / `skills add` 写项目技能目录 | 跑 `npx` 一律走 `scripts/fnm_node.py npx`（见 6.2）；安装技能统一用 `sync_skills.py --add` 落到 `.run/skill-src/`，不往项目写软链 |
| 自动 `git commit` / `git push` / worktree / 切分支 | 本仓库改动文件或提交前按规范先说明并征得同意；**严禁**未经明确要求强推远端、重写历史或动 `backend/data` |
| 运行 `.sh` / `bash` 辅助脚本（本机 Shell 是 Windows PowerShell 7） | 读懂脚本逻辑后用 PowerShell 7 或 `uv run python` 等价实现，不硬跑 `.sh` |
| 把调研笔记 / 评审报告 / 原型 / 问卷直接写到当前目录或仓库根目录 | 写入已被忽略的 `.run/` 子目录（如 `.run/research/`、`.run/questionnaires/`、`.run/prototypes/`），或直接在回复中汇报；只有用户明确要求才写进 Git 文档 |
| 自动派生子智能体 / 并行 workers / worktrees 对抗审查 | 服从宿主委派规则（未获用户明确要求时，由当前 Agent 在主线程内自行执行对应检查步骤） |
| 把 `backend/data` 内容发给外部脚本或在线服务 | `backend/data` 永不提交、永不外传，只在本机按项目授权流程处理；不打印明文 Key |
| 外部 UI 风格覆盖既有视觉与对比页契约 | 视觉参考 `agent-docs/docs/design/index.html`；对比结果页**只输出「对比结论」** |

## 5. `grilling`：踏平灰色地带、挖出用户真正想要的（核心技能，随初始化自动下载）

- **本机自动下载位置**：`.run/skill-src/grilling/SKILL.md`（未下载前执行 `make skills`）
- **来源与下载链接（已实测 HTTP 200）**：
  - 技能目录页：`https://github.com/mattpocock/skills/tree/main/skills/productivity/grilling`
  - `SKILL.md` 原文直链：`https://raw.githubusercontent.com/mattpocock/skills/main/skills/productivity/grilling/SKILL.md`
- **什么时候用**：用户提出一个方案、决策或想法但表述模糊、隐藏灰色地带多（与 `AGENT.md`「模糊决策先澄清」、`governance-and-values.md` 第 9 节联动），或用户明确说“拷问我一下 / grill / 帮我挑需求毛病 / 帮我理清真正想要的”。

### 5.1 原 Skill 的核心方法：设计树 + 当前可问边界（frontier）分轮拷问
1. **把问题画成设计树**：顶层目标往下分支出互相依赖的子决策，每个决策下面又挂着依赖它的决策。
2. **只问当前“frontier”（前置问题已经定下来的那批问题）**：按**轮次（rounds）**提问，一轮把整个 frontier 的问题一次性问完，不要一次甩 20 个互相纠缠的终极问题。
3. **每题编号并给出推荐答案，措辞让用户回一句“是/对”就等于接受你的推荐**。格式模板（本项目改为中文正文）：
   ```text
   ❓ **Q1** - **<问题标题>**：<问题描述与具体选项；附上选错的代价与选它的收获>

   ➡️ <你的推荐答案与简短理由>

   ---

   ❓ **Q2** - **<问题标题>**：……

   ➡️ <你的推荐答案>
   ```
4. **等用户回答后再推下一轮**：用户每回答一轮，已敲定的决策会解锁下一层原本不能问的决策；依赖本轮未决问题的子问题放到后续轮次，绝不替用户乱猜前置答案。
5. **frontier 清空才收工，且必须用户确认**：所有分支走过、没有未说明的默认假设后，总结共同理解，**在用户确认“我们理解一致”之前不执行方案**。

### 5.2 在本项目使用时的强制适配点
- **查事实是你的活，永远别问用户能自己查到的事**：文件存不存在、代码怎么写的、端口有没有监听、测试过没过，Agent 自己用工具查。原 Skill 说“派 sub-agent 去查事实”——若宿主规则要求未经用户同意不得派子智能体，**由当前 Agent 在主线程直接查**。
- **和代价/收获 + 价值观画像绑定**：每道题不要只问偏好，把选项的代价与收获讲明白（参见 `governance-and-values.md` 9.2）；一轮下来顺便收集用户的价值观偏好。
- **对小白用户减量降维**：frontier 一次控制在 2–4 个问题，大白话 + 选项，不让用户面对术语墙；但“回 yes 即接受推荐”只对**正当决策**成立——严令禁止的红线（如 `pip`、提交 `backend/data`）绝不作为“推荐答案”让用户点头放行。
- **和缺资源卡关规则兼容**：grilling 问的是“需求与决策”，不是向用户索要 API Key；缺 Key/充值仍走交互契约第 3 条的卡关 SOP。

## 6. `find-skills`：问题定义明确时先找现成办法，不让模型裸推导（核心技能，随初始化自动下载）

- **本机自动下载位置**：`.run/skill-src/find-skills/SKILL.md`（未下载前执行 `make skills`）
- **来源与下载链接（已实测 HTTP 200）**：
  - 技能目录页：`https://github.com/vercel-labs/skills/tree/main/skills/find-skills`
  - `SKILL.md` 原文直链：`https://raw.githubusercontent.com/vercel-labs/skills/main/skills/find-skills/SKILL.md`
  - 技能排行榜与浏览入口：`https://skills.sh/`（已实测 HTTP 200）

### 6.1 触发与跳过边界
- **强制优先使用**：问题定义已经明确，需要找解决特定任务的能力/流程（如“怎么自动化验收 React 表格”、“有没有 PDF 表格提取的成熟方法”、“怎么写某类测试”），或用户明确要求“找一个 Skill / 有没有现成 Skill / 装个 Skill”时——**先查现成 Skill，再自己推导方案**。
- **跳过不用**：纯常识性问答、一两句就能解释清楚的普通问题、以及问题本身还没问清楚（问题还模糊时先回第 5 节 `grilling`，不要在需求都没搞明白时乱搜 Skill）。

### 6.2 实测可用的搜索命令（走 fnm 管理的 Node，不依赖系统全局 Node）

原 Skill 写的是直接敲 `npx skills find <query>`。本项目 Node 由 fnm 按 `frontend/.node-version`（`22.23.2`）管理，为避免调到系统其他版本 Node 或卡在 PowerShell `.ps1` shim，`scripts/fnm_node.py` 专门提供 `npx` 透传动作（直接执行该 Node 目录下的 `npx-cli.js`）。**在仓库根目录执行以下命令**（已在 PowerShell 7 实测返回退出码 0 并输出结构化列表）：

```powershell
# 按关键词搜索（把 "react testing" 换成当前任务的具体关键词）
uv run --no-project python scripts/fnm_node.py npx --yes skills find "react testing"

# 可选：限定在可信 GitHub 作者/组织内搜（例如只看 anthropics 或 vercel-labs）
uv run --no-project python scripts/fnm_node.py npx --yes skills find "<关键词>" --owner anthropics
```

- **实测输出形态**：非交互 Shell 下直接打印候选列表，每条形如 `<owner>/<repo>@<skill名> <安装量> installs`，下方附 `https://skills.sh/<owner>/<repo>/<skill名>` 详情链接。一次宽泛关键词可能返回几十条（输出很长），**只看排在前面的高安装量候选**，并可用 `--owner` 缩小范围；不要顺手把管道末尾接提前截断命令误判为失败（脚本自身退出码为 0）。
- `--yes` 说明：这里的 `npx --yes` 只是让 npx 自动拉取 `skills` CLI 包本身到本机 npm 缓存（在仓库外），**不是跳过安装技能的安全确认**。本清单预置的 27 个技能已由项目维护者审核并写进 `scripts/sync_skills.py` 白名单，可随初始化免确认自动下载。

### 6.3 质量核验与本项目“只存本地”的安装方式

**推荐给用户或自己采用前必须做质量核验**（继承原 Skill 要求）：
1. **安装量**：优先 1K+ 安装；100 以下的冷门技能要格外谨慎（结合来源判断）；
2. **来源口碑**：`anthropics`、`vercel-labs`、`openai` 等知名组织/作者更可信，陌生个人仓库提高警惕；
3. **详情页核验**：打开对应的 `https://skills.sh/...` 链接看介绍与审计状态（如网络可达）；
4. **下载后先读源码**：`Read` 下载后的 `SKILL.md` 及其中引用的脚本，确认没有恶意命令或与本项目红线冲突的指令，再决定使用。

**清单外陌生技能的确认纪律**：`find-skills` 原版要求“未经用户明确同意绝不安装新技能”。这适用于**清单外新搜到的陌生技能**——安装前先向用户列出：技能名、来源仓库、安装量、链接、它准备干什么，征得用户同意后下载（第 5.1 节白名单里的 27 个除外，它们已由维护者批准随初始化自动下载）。

**本项目统一落地命令（绝不使用会往项目写软链的 `skills add`）**：
原 Skill 默认推荐 `npx skills add <owner/repo@skill>`，它会在项目里创建 `.agents/skills/`、`.claude/skills/` 等目录和符号链接（虽然这些目录我们已在 `.gitignore` 里兜底忽略，但会搞乱目录结构）。本项目改用下面这条已实测的命令，直接把整目录落到 `.run/skill-src/<skill>/`，**只存本地、永不进 Git、不建跨目录软链**：

```powershell
# 格式：uv run --no-project python scripts/sync_skills.py --add <owner/repo>@<skill名>
uv run --no-project python scripts/sync_skills.py --add anthropics/skills@pdf
```

下载成功后脚本会打印本地路径（如 `.run/skill-src/<技能名>/SKILL.md`）并返回 0；若技能名不存在或网络失败返回 1 并打印原因，绝不假装下载成功。下载完成后用 `Read` 读取该本地 `SKILL.md` 开始干活。也可以临时用 `skills use <owner/repo>@<skill>` 只生成使用提示而不落盘（同样建议通过 `fnm_node.py npx --yes skills use ...` 调用）。

## 7. 预置 27 个自动下载技能总清单

以下 27 个技能全部写入 `scripts/sync_skills.py` 的 `REPO_MANIFEST`，初始化自动下载到 `.run/skill-src/<下表“本地名”>/SKILL.md`：

| # | 本地名（`.run/skill-src/<本地名>/`） | 来源子目录 | 一句话用途 |
|---|---|---|---|
| 1 | `grilling` | `mattpocock/skills` `skills/productivity/grilling` | 深挖模糊需求灰色地带（详见第 5 节） |
| 2 | `find-skills` | `vercel-labs/skills` `skills/find-skills` | 问题明确后搜索现成技能方案（详见第 6 节） |
| 3 | `pdf` | `anthropics/skills` `skills/pdf` | PDF 文本/表格/图片提取与处理 |
| 4 | `webapp-testing` | `anthropics/skills` `skills/webapp-testing` | Playwright 验收本地页面、截图、抓报错 |
| 5 | `frontend-design` | `anthropics/skills` `skills/frontend-design` | UI 视觉层级与排版审美打磨 |
| 6 | `skill-creator` | `anthropics/skills` `skills/skill-creator` | 创建/改进/评测新 Skill |
| 7 | `systematic-debugging` | `obra/superpowers` `skills/systematic-debugging` | 先根因定位再提修复的系统调试 |
| 8 | `test-driven-development` | `obra/superpowers` `skills/test-driven-development` | 红-绿-重构测试驱动开发 |
| 9 | `verification-before-completion` | `obra/superpowers` `skills/verification-before-completion` | 宣称完成前先跑命令拿验证证据 |
| 10 | `security-best-practices` | `openai/skills` `skills/.curated/security-best-practices` | FastAPI / React 等框架级安全审查 |
| 11 | `skill-installer` | `openai/skills` `skills/.system/skill-installer` | 从 GitHub 仓库路径安装技能（适配见 7.1） |
| 12 | `code-review` | `mattpocock/skills` `skills/engineering/code-review` | 对照仓库规范与需求规格双轴评审代码 |
| 13 | `codebase-design` | `mattpocock/skills` `skills/engineering/codebase-design` | 深模块接口与接缝设计词汇（7.2） |
| 14 | `diagnosing-bugs` | `mattpocock/skills` `skills/engineering/diagnosing-bugs` | 疑难 bug 与性能回退诊断闭环（7.2） |
| 15 | `research` | `mattpocock/skills` `skills/engineering/research` | 依据一手资料做技术调研（7.2） |
| 16 | `to-questionnaire` | `mattpocock/skills` `skills/productivity/to-questionnaire` | 把单人答不了的问题变成问卷（7.2） |
| 17 | `writing-for-agents` | `mattpocock/skills` `skills/productivity/writing-for-agents` | 撰写高质量 AGENT.md 与 Skill 指针（7.2） |
| 18 | `how` | `cursor/plugins` `pstack/skills/how` | 代码走读、模块归属与分层讲解（7.3） |
| 19 | `why` | `cursor/plugins` `pstack/skills/why` | 设计决策依据与取舍溯源（7.3） |
| 20 | `blast-radius` | `cursor/plugins` `pstack/skills/blast-radius` | 评估改动爆炸半径并用真实运行证明安全（7.3） |
| 21 | `principle-explain-the-number` | `cursor/plugins` `pstack/skills/principle-explain-the-number` | 汇报评测/性能数字前先验证没测错（7.3） |
| 22 | `typescript-best-practices` | `cursor/plugins` `pstack/skills/typescript-best-practices` | TS/TSX 类型纪律最佳实践（7.3） |
| 23 | `principle-type-system-discipline` | `cursor/plugins` `pstack/skills/principle-type-system-discipline` | 让非法状态在类型上无法表达（7.3） |
| 24 | `principle-boundary-discipline` | `cursor/plugins` `pstack/skills/principle-boundary-discipline` | 在系统边界集中校验，内部保持纯粹（7.3） |
| 25 | `principle-subtract-before-you-add` | `cursor/plugins` `pstack/skills/principle-subtract-before-you-add` | 先做减法清理死代码再加新东西（7.3） |
| 26 | `principle-make-operations-idempotent` | `cursor/plugins` `pstack/skills/principle-make-operations-idempotent` | 生命周期/重试命令幂等设计（7.3） |
| 27 | `correct` | `cursor/plugins` `pstack/skills/correct` | 把反复犯的错固化成架构/类型/测试约束（7.3） |

### 7.1 原有 10 个技能（第 3–12 号）的链接与本地化适配要点
（这 10 个技能现在也已包含在初始化自动下载里，无需手动拉取；下表链接供查看上游与更新来源。）

- **`pdf`**（PDF 处理）
  - 链接：`https://github.com/anthropics/skills/tree/main/skills/pdf` ｜ 原文：`https://raw.githubusercontent.com/anthropics/skills/main/skills/pdf/SKILL.md`
  - 适配：只处理用户授权 PDF；`backend/data` 内语料不外传、不入库。额外 Python 包不 `pip install`，确需安装走 `uv`（临时运行可用 `uv run --with` 不污染项目声明）。
- **`webapp-testing`**（Playwright Web 验收）
  - 链接：`https://github.com/anthropics/skills/tree/main/skills/webapp-testing` ｜ 原文：`https://raw.githubusercontent.com/anthropics/skills/main/skills/webapp-testing/SKILL.md`
  - 适配：对 `http://127.0.0.1:5173` 做真实浏览器验证；脚本用 `backend` 下 `uv run python` 执行，未装 Playwright 时用 `uv run --with playwright` 临时带依赖运行（避免随意改项目依赖）。
- **`frontend-design`**（前端审美）
  - 链接：`https://github.com/anthropics/skills/tree/main/skills/frontend-design` ｜ 原文：`https://raw.githubusercontent.com/anthropics/skills/main/skills/frontend-design/SKILL.md`
  - 适配：只打磨局部审美与排版，视觉基准仍以 `agent-docs/docs/design/index.html` 为准，对比页只保留对比结论。
- **`skill-creator`**（建/改/评测 Skill）
  - 链接：`https://github.com/anthropics/skills/tree/main/skills/skill-creator` ｜ 原文：`https://raw.githubusercontent.com/anthropics/skills/main/skills/skill-creator/SKILL.md`
  - 适配：新建 Skill 默认写到运行时外部技能目录或 `.run/`；未经用户同意不把自建/第三方 Skill 文件夹提交进 Git。
- **`systematic-debugging`**（系统调试）
  - 链接：`https://github.com/obra/superpowers/tree/main/skills/systematic-debugging` ｜ 原文：`https://raw.githubusercontent.com/obra/superpowers/main/skills/systematic-debugging/SKILL.md`
  - 适配：`.sh` 示例脚本（如 `find-polluter.sh`）在 Windows 上不硬跑，按其逻辑用 PowerShell 等价实现；临时复现脚本放 `.run/`。
- **`test-driven-development`**（TDD）
  - 链接：`https://github.com/obra/superpowers/tree/main/skills/test-driven-development` ｜ 原文：`https://raw.githubusercontent.com/obra/superpowers/main/skills/test-driven-development/SKILL.md`
  - 适配：测试命令严格用 `cd backend; uv run pytest` 或 `make test-frontend`，严禁 `pip` / `npm`；绝不放松断言造绿测试。
- **`verification-before-completion`**（完工前验证）
  - 链接：`https://github.com/obra/superpowers/tree/main/skills/verification-before-completion` ｜ 原文：`https://raw.githubusercontent.com/obra/superpowers/main/skills/verification-before-completion/SKILL.md`
  - 适配：与 `agent-docs/testing-and-safety.md` 叠加执行，汇报写清实际跑过的命令与真实数字，没验证的明确说“未验证”。
- **`security-best-practices`**（安全审查）
  - 链接：`https://github.com/openai/skills/tree/main/skills/.curated/security-best-practices` ｜ 原文：`https://raw.githubusercontent.com/openai/skills/main/skills/.curated/security-best-practices/SKILL.md`
  - 适配：自带 `references/python-fastapi-web-server-security.md` 和 `references/javascript-typescript-react-web-frontend-security.md`（已随整目录下载到本地）；原 Skill 设定为仅在用户明确要求安全指导/审查时触发；审查报告存 `.run/` 或直接回复，绝不打印明文 Key。
- **`skill-installer`**（安装 Skill）
  - 链接：`https://github.com/openai/skills/tree/main/skills/.system/skill-installer` ｜ 原文：`https://raw.githubusercontent.com/openai/skills/main/skills/.system/skill-installer/SKILL.md`
  - 适配：它的 Python 脚本默认装到 Codex 的 `$CODEX_HOME/skills` 且部分调用走 `api.github.com`（可能遇匿名 403）。在本项目**统一优先用 `scripts/sync_skills.py --add`**，更稳且保证只进 `.run/skill-src/`。
- **`code-review`**（代码评审）
  - 链接：`https://github.com/mattpocock/skills/tree/main/skills/engineering/code-review` ｜ 原文：`https://raw.githubusercontent.com/mattpocock/skills/main/skills/engineering/code-review/SKILL.md`
  - 适配：原设计并行派生子智能体审 Standards/Spec——若宿主未获用户同意不许派子智能体，改为当前 Agent 自己按“规范合规 + 需求符合”两条轴串行审查；只报告问题，不擅自 commit/push。

### 7.2 本轮从 `mattpocock/skills` 新增精选的 5 个技能（链接均已实测 HTTP 200）
说明：只选了仓库**正式目录** `skills/engineering/` 与 `skills/productivity/` 下的成熟技能（不选 `skills/in-progress/` 半成品）。

1. **`codebase-design`**（深模块设计）
   - 本地：`.run/skill-src/codebase-design/SKILL.md`（含同目录 `DEEPENING.md`、`DESIGN-IT-TWICE.md`，整目录已带齐）
   - 链接：`https://github.com/mattpocock/skills/tree/main/skills/engineering/codebase-design` ｜ 原文：`https://raw.githubusercontent.com/mattpocock/skills/main/skills/engineering/codebase-design/SKILL.md`
   - 何时用：设计或重构后端 RAG 检索/问答/解析模块接口、决定接缝放哪里、提升可测试性时。
   - 适配：它强调“统一术语（Module/Interface/Seam）”，在团队中文讨论时可先用中文解释概念再标英文术语，别硬拿术语要求纠正用户说话。
2. **`diagnosing-bugs`**（疑难 bug / 性能回退诊断）
   - 本地：`.run/skill-src/diagnosing-bugs/SKILL.md`
   - 链接：`https://github.com/mattpocock/skills/tree/main/skills/engineering/diagnosing-bugs` ｜ 原文：`https://raw.githubusercontent.com/mattpocock/skills/main/skills/engineering/diagnosing-bugs/SKILL.md`
   - 何时用：用户报告某功能坏了、报错、变慢，或性能回退需要复现诊断闭环时。
   - 适配：其 `hitl-loop.template.sh` 是 bash 模板，Windows 下改写为 PowerShell 7 或 Python 复现脚本放在 `.run/` 执行，不直接跑 `.sh`。
3. **`research`**（基于一手来源的调研）
   - 本地：`.run/skill-src/research/SKILL.md`
   - 链接：`https://github.com/mattpocock/skills/tree/main/skills/engineering/research` ｜ 原文：`https://raw.githubusercontent.com/mattpocock/skills/main/skills/engineering/research/SKILL.md`
   - 何时用：调研第三方 API 参数（如 SiliconFlow / DeepSeek / PaddleOCR-VL / 千问）、模型或框架新特性、需要引用官方文档的争论时。
   - 适配：原 Skill 默认把调研 Markdown 写进仓库——本项目改为写进已被忽略的 `.run/research/`（或直接回复汇报并附一手来源 URL），除非用户明确要求写进正式 `agent-docs`。
4. **`to-questionnaire`**（向外部知情人发问卷收集信息）
   - 本地：`.run/skill-src/to-questionnaire/SKILL.md`
   - 链接：`https://github.com/mattpocock/skills/tree/main/skills/productivity/to-questionnaire` ｜ 原文：`https://raw.githubusercontent.com/mattpocock/skills/main/skills/productivity/to-questionnaire/SKILL.md`
   - 何时用：用户需要向导师、评审老师、领域专家或合作方异步问清楚关键信息（用户自己答不上来，对方答得上）时。
   - 适配：先按 Skill 只问用户“发给谁、要拿回什么结论”（2 次以内短交互），写问卷时输出到 `.run/questionnaires/`（原 Skill 默认写当前目录，本项目改掉以防污染仓库根目录），把文件路径告诉用户。
5. **`writing-for-agents`**（写给 Agent 看的文档与指针）
   - 本地：`.run/skill-src/writing-for-agents/SKILL.md`（含同目录 `SKILL-MECHANICS.md`）
   - 链接：`https://github.com/mattpocock/skills/tree/main/skills/productivity/writing-for-agents` ｜ 原文：`https://raw.githubusercontent.com/mattpocock/skills/main/skills/productivity/writing-for-agents/SKILL.md`
   - 何时用：修改 `AGENT.md`、`agent-docs/` 或编写/修改 Skill 时，优化触发指针（一句话写清什么场景去读哪个文件）、控制常驻上下文负载。
   - 适配：它是编辑规范的参考方法论，**不得借优化之名删掉用户明确要求的价值观契约、交互契约和工程红线**。

**`mattpocock/skills` 中扫描后未选入自动下载的**：`to-spec`、`to-tickets`、`triage`、`wayfinder`、`setup-matt-pocock-skills` 依赖配置外部 issue tracker（可能向 GitHub Issues 发内容或往仓库写标签/跟踪配置），不纳入无确认初始化；`grill-with-docs` 会在仓库内边问边写 ADR/GLOSSARY 文件，纯访谈场景用户指定的 `grilling`（不写文件）更干净；`implement`/`implement-spec` 与特定 issue 流程绑定；`in-progress/*` 为作者半成品不采用。

### 7.3 本轮从 `cursor/plugins` 的 `pstack/skills` 精选的 10 个技能（链接均已实测 HTTP 200）
我们完整扫了 `pstack/skills` 下的全部技能目录，剔除形式化验证重装备、多智能体编排、外部模型 persona 和与项目契约冲突的项后，选出以下 10 个**零外部 CLI 依赖、方法干净、契合 WenSu** 的技能（所有链接与本地文件均已实测存在）：

1. **`how`**（代码怎么运作、模块该放哪层）
   - 本地：`.run/skill-src/how/SKILL.md` ｜ 链接：`https://github.com/cursor/plugins/tree/main/pstack/skills/how` ｜ 原文：`https://raw.githubusercontent.com/cursor/plugins/main/pstack/skills/how/SKILL.md`
   - 用途与适配：用户围绕课题/系统问“这个功能怎么实现的”“这段逻辑在哪一层”，或改代码前摸清归属与调用链时使用；与 `agent-docs/architecture.md`、`thesis-taskbook-sop.md` 配合给出有文件行号依据的讲解。
2. **`why`**（为什么当初这么设计）
   - 本地：`.run/skill-src/why/SKILL.md` ｜ 链接：`https://github.com/cursor/plugins/tree/main/pstack/skills/why` ｜ 原文：`https://raw.githubusercontent.com/cursor/plugins/main/pstack/skills/why/SKILL.md`
   - 用途与适配：问“为什么选 RAG/这个指标/这种阈值/对比页只留结论”等设计依据与权衡时使用；从代码、`git log`（本地历史）、`agent-docs/pitfalls-and-lessons.md` 找证据，找不到明确记录时如实说“未见明确记录，合理推测是……”。
3. **`blast-radius`**（改动爆炸半径与实证）
   - 本地：`.run/skill-src/blast-radius/SKILL.md` ｜ 链接：`https://github.com/cursor/plugins/tree/main/pstack/skills/blast-radius` ｜ 原文：`https://raw.githubusercontent.com/cursor/plugins/main/pstack/skills/blast-radius/SKILL.md`
   - 用途与适配：提交或合并前评估“改这一处会不会在别处炸”，要求用真实脚本/测试运行证明安全性而不是写一段听起来合理的分析。临时验证脚本放 `.run/` 并用 `uv run` / fnm 工具链执行（原 Skill frontmatter 含 `disable-model-invocation`，处理方式见第 3 节）。
4. **`principle-explain-the-number`**（先验证数字测对了再相信/汇报）
   - 本地：`.run/skill-src/principle-explain-the-number/SKILL.md` ｜ 链接：`https://github.com/cursor/plugins/tree/main/pstack/skills/principle-explain-the-number` ｜ 原文：`https://raw.githubusercontent.com/cursor/plugins/main/pstack/skills/principle-explain-the-number/SKILL.md`
   - 用途与适配：**特别适合本项目的系统效果评估（准确率/召回率/指标提升/延迟）**——在汇报一个评测指标或性能提升数字前，先确认测的是不是你想测的东西、有没有缓存/数据泄漏/口径不一致、瓶颈在哪里。配合 `thesis-taskbook-sop.md` 使用，坚决杜绝拿漂亮假指标糊弄论文。
5. **`typescript-best-practices`**（TS/TSX 类型与代码实践）
   - 本地：`.run/skill-src/typescript-best-practices/SKILL.md`（同目录 `references/patterns.md` 已带齐）
   - 链接：`https://github.com/cursor/plugins/tree/main/pstack/skills/typescript-best-practices` ｜ 原文：`https://raw.githubusercontent.com/cursor/plugins/main/pstack/skills/typescript-best-practices/SKILL.md`
   - 用途与适配：读写 `frontend/src/**/*.ts(x)` 时参考（判别联合、`unknown` 替代 `any`、禁滥用 `as`、边界解析、exhaustive 检查）。它内部引用 `type-system-discipline` 与 `boundary-discipline` 两个技能，**我们已把它们一并放进自动下载清单**（见下方 23、24 号），引用不会断链。注意：提出的类型改造须服从项目现有 `tsconfig.json` 与既有代码风格，不要为了套规则大面积硬改稳定代码。
6. **`principle-type-system-discipline`**（类型系统纪律，兼作上条依赖）
   - 本地：`.run/skill-src/principle-type-system-discipline/SKILL.md` ｜ 链接：`https://github.com/cursor/plugins/tree/main/pstack/skills/principle-type-system-discipline` ｜ 原文：`https://raw.githubusercontent.com/cursor/plugins/main/pstack/skills/principle-type-system-discipline/SKILL.md`
   - 用途与适配：设计 TS 类型或审查函数签名时让非法状态不可表达；同样不改变项目既定 `tsconfig` 配置，新增类型检查须经 `make typecheck` 验证为 0 错。
7. **`principle-boundary-discipline`**（边界集中校验，内部信任类型）
   - 本地：`.run/skill-src/principle-boundary-discipline/SKILL.md` ｜ 链接：`https://github.com/cursor/plugins/tree/main/pstack/skills/principle-boundary-discipline` ｜ 原文：`https://raw.githubusercontent.com/cursor/plugins/main/pstack/skills/principle-boundary-discipline/SKILL.md`
   - 用途与适配：编写 FastAPI 路由入参/环境变量解析/外部 LLM 与 OCR 接口响应解析时，把校验集中在边界（`config.py`、路由边界、外部适配器），业务内部逻辑保持纯粹；同时是 `typescript-best-practices` 的前端边界引用依赖。
8. **`principle-subtract-before-you-add`**（先减法清理再加新功能）
   - 本地：`.run/skill-src/principle-subtract-before-you-add/SKILL.md` ｜ 链接：`https://github.com/cursor/plugins/tree/main/pstack/skills/principle-subtract-before-you-add` ｜ 原文：`https://raw.githubusercontent.com/cursor/plugins/main/pstack/skills/principle-subtract-before-you-add/SKILL.md`
   - 用途与适配：新增功能或重构前先删死代码、失效分支与“假实现/stub”占位，契合本项目“砍假功能、只做真链路、对比页做减法”的价值观。删用户文件前先确认归属（用户明确删掉的不用多管，用户没让删的别擅自动）。
9. **`principle-make-operations-idempotent`**（命令与生命周期幂等）
   - 本地：`.run/skill-src/principle-make-operations-idempotent/SKILL.md` ｜ 链接：`https://github.com/cursor/plugins/tree/main/pstack/skills/principle-make-operations-idempotent` ｜ 原文：`https://raw.githubusercontent.com/cursor/plugins/main/pstack/skills/principle-make-operations-idempotent/SKILL.md`
   - 用途与适配：设计初始化脚本、启停脚本、OCR/入库等可中断重跑的任务时，保证中途崩溃后重跑能收敛到同一正确状态而不重复扣费/重复入库（本项目 `sync_skills.py` 与 `init-env` 的不覆盖已有配置即遵循此原则）。
10. **`correct`**（把反复犯的错变成自动防线）
    - 本地：`.run/skill-src/correct/SKILL.md` ｜ 链接：`https://github.com/cursor/plugins/tree/main/pstack/skills/correct` ｜ 原文：`https://raw.githubusercontent.com/cursor/plugins/main/pstack/skills/correct/SKILL.md`
    - 用途与适配：用户反复纠正同一类错误时（如反复误用命令、重复违反对比页契约），优先用架构唯一入口 → 类型 → lint/检查脚本 → 行为测试来根治，文档规则兜底。
    - **重要适配**：原 Skill 说“每修一类单独一个 commit”并直接往 Agent 规则文件追加表格——在本项目**未经用户同意绝不自动 git commit**，所有根治性代码/测试改动先在本地改好并验证后向用户报告，征得同意再提交；更新 `AGENT.md` 时保持现有章节结构，不乱加破坏格式的表格。

**`pstack/skills` 中扫描后明确排除的（防止后续 Agent 误装破坏规范）**：
- `principle-never-block-on-the-human`：**与本项目“模糊决策先澄清、缺资源卡死关口、首次摸底”交互契约直接冲突**，严禁安装或套用其“可逆就不问人直接做”的原则。
- `interrogate`、`arena`、`swarm`、`poteto-mode`：强绑定 worktree、并行子智能体或多角色 persona（`interrogate` 还依赖 `arena` 与 git worktree），与宿主委派纪律冲突。
- `statechart`（单技能近 500 个文件）、`create-formal-verification-skill`、`maintain-formal-verification-skill`：TLA+/Lean 形式化验证重型工具，超出本 RAG 毕设系统的实际维护需求。
- `poteto-help`、`setup-pstack`、`ketchup-video`、`make-bot-ui`、`no-comments`、`no-prose`：pstack 个人插件配置/视频播报/删减注释文档等专用风格，不适合本仓库。

## 8. 不用脚本时的手动整目录下载兜底（了解即可，正常一律用 `make skills` / `--add`）

若 `scripts/sync_skills.py` 因特殊原因不可用，可在仓库根目录用下面等价的 PowerShell 命令手动把某个技能拉进 `.run/skill-src/`（`.run/` 已被忽略）：

```powershell
# 以 pdf 为例；其他技能替换 $repoUrl 与 $skillSubDir
$repoUrl = 'https://github.com/anthropics/skills.git'
$skillSubDir = 'skills/pdf'
$cache = '.run/skill-cache/manual/pdf'
git clone --depth 1 --filter=blob:none --sparse $repoUrl $cache
git -C $cache sparse-checkout set $skillSubDir
Copy-Item (Join-Path $cache $skillSubDir) '.run/skill-src/pdf' -Recurse -Force
Test-Path '.run/skill-src/pdf/SKILL.md'
```

下载后依然执行同一条自检：确认 `git status --short` 里**看不到任何 `.run/skill-src` 下的文件**，再 `Read` 本地 `SKILL.md` 使用。
