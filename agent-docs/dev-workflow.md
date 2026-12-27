# 开发工作流与包管理铁律（agent-docs/dev-workflow.md）

## 1. 必须准备的基础工具（仅限这 4 类）
全新 Windows 11 机器用 Winget 安装这 4 个工具的完整步骤（含 PATH、PowerShell profile hook、验收清单）见 **`agent-docs/windows-toolchain-setup.md`**。
| 工具 | 为什么必备 | 备注 |
|---|---|---|
| Git | 版本控制、提交与回退保护 | 仓库 remote：`https://github.com/BaoBao-Chen/Wensu.git` |
| Make | 项目标准命令入口（`Makefile`） | Windows 下用户本地为 GNU Make 4.4.1 |
| uv | Python 解释器托管 + 后端依赖/锁文件管理 | 禁止 Conda 另起环境，禁止 pip |
| `fnm` | Node.js 版本管理器，按 `frontend/.node-version`（当前 `22.23.2`）提供 Node | Node `v22.23.2`（`22.23.2`）自带 Corepack 提供锁定版 pnpm `11.22.0`；Make 命令自动经 `scripts/fnm_node.py` 调用 |

不需要真人手动装 Python 或 Node：Python 由 uv 托管，当前严格对齐本机 `.venv` 实跑版本 **Python `3.11.18`**（`backend/pyproject.toml` 声明 `requires-python = ">=3.10,<3.12"`，不要用系统 Python 3.13 建虚拟环境）；Node 由 fnm 按 `frontend/.node-version` 安装并使用 **`22.23.2`（`v22.23.2`）**（缺版本时 `scripts/fnm_node.py` 会自动 `fnm install` 该精确版本）。pnpm 由该 Node 自带 Corepack 提供，锁定 **`11.22.0`**，无需单独全局安装。各工具下载镜像源与 git 代理配置见 `agent-docs/toolchain-and-mirrors.md`。

## 2. “糊弄命令” vs “业界标准命令”对照表（红线执行）

| 场景 | 严禁使用的糊弄做法 | 唯一正确标准做法 |
|---|---|---|
| 后端临时加个库试试 | `pip install xxx` / `python -m pip install xxx` / `uv pip install xxx` | `cd backend && uv add xxx`（测试库加 `--dev`），自动更新 `pyproject.toml` + `uv.lock` |
| 移除后端依赖 | 手改 `pyproject.toml` 后直接用 `pip uninstall` | `cd backend && uv remove xxx` |
| 同步后端环境 | `pip install` 装进未知 Python 或绕过锁文件手装 | `cd backend && uv sync`（严格按 `uv.lock` 同步） |
| 跑后端测试/脚本 | 激活别的环境裸跑 `pytest` 或系统 `python` | `cd backend && uv run pytest tests -q` / `uv run python -m ...` |
| 维护依赖声明 | 手写/维护 `requirements*.txt` 或手改 `uv.lock` | 只用 `uv add` / `uv remove` / `uv lock`，以 `pyproject.toml` + `uv.lock` 为唯一依据 |
| 前端装依赖 | 使用 `npm` / `yarn` 装包，或用 npm 全局安装（带 `-g` / `--global` 参数）pnpm 等任何包 | 根目录 `make setup` / `make install`（自动经 fnm Node 调 `corepack.js pnpm install --frozen-lockfile`） |
| 前端加依赖 | `npm install xxx`（生成 `package-lock.json`） | 在已加载 `fnm env` 的前端终端执行 `cd frontend && corepack pnpm add xxx`（dev 依赖加 `-D`），或调用 `scripts/fnm_node.py` 解析出的 pnpm 命令，并提交 `pnpm-lock.yaml` |
| 前端跑测试/构建 | 随便找个 mock 模式跑 `vite build` 充数 | `make test-frontend` / `make typecheck` / `make build`（带 real 门禁） |
| 后台启动项目 | 手写临时 `.ps1`、同时开多个 uvicorn `--reload` | `make start`（内部 `scripts/dev.py` 单实例管理） |
| 停止项目 | 凭猜 `taskkill /IM python.exe /F` 杀掉所有 Python（包括无关程序） | `make stop`（只杀归属本项目的进程树） |

> 仓库彻底只靠 `backend/pyproject.toml` 与 `backend/uv.lock` 管理后端依赖，不导出、不维护任何 `requirements*.txt` 文件。

### 2.1 本地 Agent Skill 同步与 fnm 下的 `npx` 调用
- **初始化自动同步本地 Skill 与触发约定**：`make setup`（含 `make install`）与 `make init-env` 末尾会自动执行 `scripts/sync_skills.py`，把 `AGENT.md` / `agent-docs/skills-and-capabilities.md` 中列链接的 27 个预置第三方 Skill 下载到 `.run/skill-src/<技能名>/`，镜像项目自有的基建型 Skill `skill-dispatch` 到 `.run/skill-src/skill-dispatch/`，并在每个本地 `SKILL.md` 的 frontmatter 后自动写入「触发场景/收益/标准话术」块、生成 `.run/skill-src/INDEX.md`。也可单独跑 `make skills`（已就绪则零网络跳过）或加 `--refresh` 强制更新上游版本。
- **不入库且容错**：Skill 实体只存本机并被 `.gitignore` 忽略（`.run/skill-src/`、`.run/skill-cache/` 及 `.agents/skills/`、`.claude/skills/`、`.codex/skills/`），Git 里只提交链接文档；下载超时/离线只打印警告、返回退出码 0，绝不卡死 `make setup`。额外按需下载单个技能用 `uv run --no-project python scripts/sync_skills.py --add <owner/repo>@<skill>`（同样只落本地忽略目录）。
- **运行 `npx` 工具（如 `find-skills` 的 `skills find`）**：必须走 `scripts/fnm_node.py npx`（直接用 fnm 对应版本 Node 跑 `npx-cli.js`，不依赖系统全局 Node 或 PowerShell `.ps1` shim），例如 `uv run --no-project python scripts/fnm_node.py npx --yes skills find "react testing"`。

## 3. 根 Makefile 编写微操（Windows 无 bash 环境也能跑）
本机 Windows 上 GNU Make 默认 shell 是 **`cmd.exe`**，没有 `sh`/`bash`：
1. **不要写 bash 语法**：禁止 `export VAR=...`（shell 语句）、`VAR=val cmd` 前缀赋值、`$(shell ...)` 里依赖 bash、`if [ ... ]`、反斜杠管道符 bash 语法。统一用 `cd 子目录 && 命令`。
2. **环境变量用 GNU Make 自己的 `export` 指令**：在 Makefile 顶部写 `export VITE_API_MODE := real`，这样所有子进程（无论 cmd 还是 sh）都能继承。
3. **`@echo` 避免英文双引号**：在 Windows `cmd.exe` 下 `@echo "中文"` 有时会把双引号原样打印出来，且括号/特殊字符容易触发解析问题；用 `@echo   make xxx  中文说明` 纯文本即可。
4. 变量默认值支持外部覆盖：`UV ?= uv`、`NODE ?= $(shell ... fnm_node.py node)`、`PNPM ?= $(shell ... fnm_node.py pnpm)`、`BACKEND_PORT ?= 8000`。默认 `PNPM` 展开为 `"<fnm node.exe>" "<corepack.js>" pnpm`（见 `scripts/fnm_node.py`），在任意非交互终端和 cmd 下都能稳定找到 fnm 的 Node `22.23.2` 与其内置 pnpm，不依赖 `fnm env` hook，也不改用户的 `fnm default`。一般无需手动覆盖；如确有特殊需求可临时 `make PNPM=... <target>`。

## 4. `scripts/dev.py` 启停设计与排障原理
- **启动 `start`**：
  - 检查 `backend/.venv`，不存在则自动执行 `uv sync`。
  - 用 `backend/.venv/Scripts/python.exe -m uvicorn app.main:app --host 127.0.0.1 --port <BACKEND_PORT>`（无 `--reload`）后台拉起后端，工作目录 `backend/`（相对路径 `./data/...` 依赖这个工作目录！）。
  - 前端不用 `pnpm.ps1`（Windows PowerShell 执行策略下 `.ps1` 经 `Start-Process` 会卡死），也不用 PATH 上不确定归属的 `node`，而是通过 `scripts/fnm_node.py` 解析 fnm 的 `node.exe`，直接执行 `node.exe <绝对路径>/frontend/node_modules/vite/bin/vite.js --host 127.0.0.1 --port <FRONTEND_PORT> --strictPort` 启动，并把该 fnm Node 目录放到子进程 `PATH` 最前、注入 `VITE_API_MODE=real` 等环境变量。
  - 记录 PID 到 `.run/pids.json`，日志写 `.run/backend.log`、`.run/frontend.log`（目录不存在会自动建），然后轮询等端口监听（最长 40s）并请求 `/api/health`。
  - 若端口已被监听：不重复启动，会用 `netstat` 反查实际监听 PID 写回 `pids.json`。
- **停止 `stop`（防误杀设计）**：
  - 读取进程表（Windows 用 `powershell Get-CimInstance Win32_Process` 拿真实 `CommandLine` 与父子关系，不用 `os.kill(pid, 0)`——Windows 不支持信号 0 存活探测，会抛 WinError 87）。
  - 终止前校验命令行归属本项目（含仓库路径，或 `uvicorn app.main:app` 加本后端端口），不匹配的外部 PID 拒绝终止。
  - 用 `taskkill /PID <pid> /T /F` 杀整棵进程树（Windows 上 venv 的 `python.exe` 是跳转器，真实监听进程可能是它的子 python，必须 `/T` 连子孙一起杀）。POSIX 下对独立会话进程组发 `SIGTERM`，超时再对组发 `SIGKILL`。
  - 不用固定 `sleep` 糊弄，而是轮询最多 8 秒确认目标进程退出且端口不再监听；另有 `netstat` 端口反查兜底（即使 `pids.json` 被误删，也能按端口找到并清掉归属本项目的残留服务）。
  - 只有 8000 和 5173 都不再有监听才删除 `pids.json` 并返回退出码 0；否则保留现场、打印残留占用详情并返回退出码 1（让 `make stop` 明确报错而不是假成功）。
  - 注意：如果 `pids.json` 里写的是外部进程 PID，而 8000 上恰好跑着正常的 Wensu 服务，`make stop` 会跳过外部 PID 并继续按端口反查停掉 Wensu 服务——这是符合“停止本项目服务”预期的。

## 5. 前端工程约定
- 包管理：Corepack pnpm（`package.json` `packageManager` 字段固定 `pnpm@11.22.0`），`pnpm-lock.yaml` 必须入库且保持同步。未加载 `fnm env` 的终端里直接敲 `corepack` 可能找不到命令，统一用根目录 `make` target 或用 `scripts/fnm_node.py pnpm` 解析出的 `"<node>" "<corepack.js>" pnpm` 前缀。
- 常用脚本（在 `frontend/` 下运行，非 fnm hook 终端请用上述解析前缀或根 `make` target）：
  - `corepack pnpm dev`：Vite 开发服务器（记得配 real 环境变量，或直接用根 `make frontend` / `make start`）
  - `corepack pnpm test`：Vitest 单元测试（`vitest run`）
  - `corepack pnpm typecheck`：`tsc --noEmit`（提交前必过）
  - `corepack pnpm lint`：`eslint src --max-warnings 0`
  - `corepack pnpm build`：先跑 `node scripts/assert-real.mjs`（强制 `VITE_API_MODE` 非 mock），再 `tsc --noEmit && vite build`
- UI 视觉参考：看 `agent-docs/docs/design/index.html`，保持纸感/学术溯源风格（青绿主色、宋体标题、橙色引用角标）。该原型为早期静态设计稿，其中的对比维度表等结构不代表当前产品（当前对比页只出结论），也不要往组件写死假数据。
- **`tsconfig.json` 防 TS 6 弃用报错纪律（2026-12-27 修正）**：
  - **不要写 `"baseUrl": "."` 或 `"esModuleInterop": true`**：VS Code 内置 TS 6 语言服务会对它们报弃用诊断（`esModuleInterop` 在 TS 5 已默认启用）。`paths` 直接用相对于 `tsconfig.json` 所在目录的路径 `"@/*": ["./src/*"]`（TS 5.7 与 TS 6 均正常解析，Vite `resolve.alias` 本就独立配置 `'@' -> ./src`）。TS 5 兼容 `bundler` + 纯 `paths` 不需要 `baseUrl`。
  - **严禁用 `"ignoreDeprecations"` 或关诊断把报错藏起来**（用户明确要求“改正，不要隐藏错误”）。
  - 改完 tsconfig 后，除 `make typecheck`（本地 TS 5.7）外，必须再用 TS 6 实测一次确认 0 错：
    `cd frontend && corepack pnpm --package=typescript@6 dlx tsc --noEmit -p tsconfig.json`
    （注意不能用 `pnpm dlx typescript@6 tsc`，typescript 包有 `tsc`/`tsserver` 两个 bin 会报 `ERR_PNPM_DLX_MULTIPLE_BINS`；用上面 `--package=typescript@6 dlx tsc` 形式）。

