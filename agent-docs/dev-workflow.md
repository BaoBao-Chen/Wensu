# 开发工作流与包管理铁律（agent-docs/dev-workflow.md）

## 1. 必须准备的基础工具（仅限这 4 类）
| 工具 | 为什么必备 | 备注 |
|---|---|---|
| Git | 版本控制、提交与回退保护 | 仓库 remote：`https://github.com/BaoBao-Chen/Wensu.git` |
| Make | 项目标准命令入口（`Makefile`） | Windows 下用户本地为 GNU Make 4.4.1 |
| uv | Python 解释器托管 + 后端依赖/锁文件管理 | 禁止 Conda 另起环境，禁止 pip |
| Node.js LTS | 前端运行时 + 内置 Corepack 提供锁定版 pnpm | 无需单独全局安装 pnpm；Make 命令内部走 `corepack pnpm` |

不需要真人手动装 Python：uv 按 `backend/pyproject.toml` 的 `requires-python = ">=3.10,<3.12"` 自动下载并使用自己托管的 Python（实测自动选用托管 3.11.x）。机器上的系统 Python（如 3.13）不要用来建后端虚拟环境。

## 2. “糊弄命令” vs “业界标准命令”对照表（红线执行）

| 场景 | 严禁使用的糊弄做法 | 唯一正确标准做法 |
|---|---|---|
| 后端临时加个库试试 | `pip install xxx` / `python -m pip install xxx` / `uv pip install xxx` | `cd backend && uv add xxx`（测试库加 `--dev`），自动更新 `pyproject.toml` + `uv.lock` |
| 移除后端依赖 | 手改 `pyproject.toml` 后直接用 `pip uninstall` | `cd backend && uv remove xxx` |
| 同步后端环境 | `pip install -r requirements.txt` 装进未知 Python | `cd backend && uv sync`（严格按 `uv.lock` 同步） |
| 跑后端测试/脚本 | 激活别的环境裸跑 `pytest` 或系统 `python` | `cd backend && uv run pytest tests -q` / `uv run python -m ...` |
| 改 requirements | 手动加一行包名、改版本号、加注释 | 先 `uv add` 改声明，再根目录 `make export-requirements` |
| 前端装依赖 | 使用 `npm` / `yarn` 装包，或用 npm 全局安装（带 `-g` / `--global` 参数）pnpm 等任何包 | 根目录 `make setup` 或 `cd frontend && corepack pnpm install --frozen-lockfile` |
| 前端加依赖 | `npm install xxx`（生成 `package-lock.json`） | `cd frontend && corepack pnpm add xxx`（dev 依赖加 `-D`）并提交 `pnpm-lock.yaml` |
| 前端跑测试/构建 | 随便找个 mock 模式跑 `vite build` 充数 | `make test-frontend` / `make typecheck` / `make build`（带 real 门禁） |
| 后台启动项目 | 手写临时 `.ps1`、同时开多个 uvicorn `--reload` | `make start`（内部 `scripts/dev.py` 单实例管理） |
| 停止项目 | 凭猜 `taskkill /IM python.exe /F` 杀掉所有 Python（包括无关程序） | `make stop`（只杀归属本项目的进程树） |

> `uv export` 标准参数（已封装进 Makefile `export-requirements`，不要手写改 requirements）：
> - 运行时：`cd backend && uv export --format requirements-txt --no-dev --no-emit-project --no-hashes -o requirements.txt`
> - 含开发组：`cd backend && uv export --format requirements-txt --group dev --no-default-groups --no-emit-project --no-hashes -o requirements-dev.txt`
> - 重新导出后用 `git diff backend/requirements*.txt` 核对变更范围，确认与 `uv.lock` 一致后提交。

## 3. 根 Makefile 编写微操（Windows 无 bash 环境也能跑）
本机 Windows 上 GNU Make 默认 shell 是 **`cmd.exe`**，没有 `sh`/`bash`：
1. **不要写 bash 语法**：禁止 `export VAR=...`（shell 语句）、`VAR=val cmd` 前缀赋值、`$(shell ...)` 里依赖 bash、`if [ ... ]`、反斜杠管道符 bash 语法。统一用 `cd 子目录 && 命令`。
2. **环境变量用 GNU Make 自己的 `export` 指令**：在 Makefile 顶部写 `export VITE_API_MODE := real`，这样所有子进程（无论 cmd 还是 sh）都能继承。
3. **`@echo` 避免英文双引号**：在 Windows `cmd.exe` 下 `@echo "中文"` 有时会把双引号原样打印出来，且括号/特殊字符容易触发解析问题；用 `@echo   make xxx  中文说明` 纯文本即可。
4. 变量默认值支持外部覆盖：`UV ?= uv`、`PNPM ?= corepack pnpm`、`BACKEND_PORT ?= 8000`。如开发者已自行装好了 pnpm，也可临时 `make PNPM=pnpm <target>`，但仓库默认值保持 `corepack pnpm`。

## 4. `scripts/dev.py` 启停设计与排障原理
- **启动 `start`**：
  - 检查 `backend/.venv`，不存在则自动执行 `uv sync`。
  - 用 `backend/.venv/Scripts/python.exe -m uvicorn app.main:app --host 127.0.0.1 --port <BACKEND_PORT>`（无 `--reload`）后台拉起后端，工作目录 `backend/`（相对路径 `./data/...` 依赖这个工作目录！）。
  - 前端不用 `pnpm.ps1`（Windows PowerShell 执行策略下 `.ps1` 经 `Start-Process` 会卡死），而是直接用 `node.exe <绝对路径>/frontend/node_modules/vite/bin/vite.js --host 127.0.0.1 --port <FRONTEND_PORT> --strictPort` 启动，并注入 `VITE_API_MODE=real` 等环境变量。
  - 记录 PID 到 `.run/pids.json`，日志写 `.run/backend.log`、`.run/frontend.log`（目录不存在会自动建），然后轮询等端口监听（最长 40s）并请求 `/api/health`。
  - 若端口已被监听：不重复启动，会用 `netstat` 反查实际监听 PID 写回 `pids.json`。
- **停止 `stop`（防误杀设计）**：
  - 读取进程表（Windows 用 `powershell Get-CimInstance Win32_Process` 拿真实 `CommandLine` 与父子关系，不用 `os.kill(pid, 0)`——Windows 不支持信号 0 存活探测，会抛 WinError 87）。
  - 终止前校验命令行归属本项目（含仓库路径，或 `uvicorn app.main:app` 加本后端端口），不匹配的外部 PID 拒绝终止。
  - 用 `taskkill /PID <pid> /T /F` 杀整棵进程树（Windows 上 venv 的 `python.exe` 是跳转器，真实监听进程可能是它的子 python，必须 `/T` 连子孙一起杀）。POSIX 下对独立会话进程组发 `SIGTERM`，超时再对组发 `SIGKILL`。
  - 不用固定 `sleep` 糊弄，而是轮询最多 8 秒确认目标进程退出且端口不再监听；另有 `netstat` 端口反查兜底（即使 `pids.json` 被误删，也能按端口找到并清掉归属本项目的残留服务）。
  - 只有 8000 和 5173 都不再有监听才删除 `pids.json` 并返回退出码 0；否则保留现场、打印残留占用详情并返回退出码 1（让 `make stop` 明确报错而不是假成功）。
  - 注意：如果 `pids.json` 里写的是外部进程 PID，而 8000 上恰好跑着正常的 Wensu 服务，`make stop` 会跳过外部 PID 并继续按端口反查停掉 Wensu 服务——这是符合“停止本项目服务”预期的。

## 5. 前端工程约定（原 frontend/README 信息归并于此）
- 包管理：Corepack pnpm（`package.json` `packageManager` 字段固定 `pnpm@11.22.0`），`pnpm-lock.yaml` 必须入库且保持同步。
- 常用脚本（`frontend/package.json`）：
  - `corepack pnpm dev`：Vite 开发服务器（记得配 real 环境变量，或直接用根 `make frontend` / `make start`）
  - `corepack pnpm test`：Vitest 单元测试（`vitest run`）
  - `corepack pnpm typecheck`：`tsc --noEmit`（提交前必过）
  - `corepack pnpm lint`：`eslint src --max-warnings 0`
  - `corepack pnpm build`：先跑 `node scripts/assert-real.mjs`（强制 `VITE_API_MODE` 非 mock），再 `tsc --noEmit && vite build`
- UI 修改视觉基准：先看 `agent-docs/docs/design/index.html` 和 `agent-docs/docs/design/设计说明.md`（由原 `docs/design/` 迁移而来），保持纸感/学术溯源风格一致，不要写死假数据进组件。
- **`tsconfig.json` 防 TS 6 弃用报错纪律（2026-12-27 修正）**：
  - **不要写 `"baseUrl": "."` 或 `"esModuleInterop": true`**：VS Code 内置 TS 6 语言服务会对它们报弃用诊断（`esModuleInterop` 在 TS 5 已默认启用）。`paths` 直接用相对于 `tsconfig.json` 所在目录的路径 `"@/*": ["./src/*"]`（TS 5.7 与 TS 6 均正常解析，Vite `resolve.alias` 本就独立配置 `'@' -> ./src`）。TS 5 兼容 `bundler` + 纯 `paths` 不需要 `baseUrl`。
  - **严禁用 `"ignoreDeprecations"` 或关诊断把报错藏起来**（用户明确要求“改正，不要隐藏错误”）。
  - 改完 tsconfig 后，除 `make typecheck`（本地 TS 5.7）外，必须再用 TS 6 实测一次确认 0 错：
    `cd frontend && corepack pnpm --package=typescript@6 dlx tsc --noEmit -p tsconfig.json`
    （注意不能用 `pnpm dlx typescript@6 tsc`，typescript 包有 `tsc`/`tsserver` 两个 bin 会报 `ERR_PNPM_DLX_MULTIPLE_BINS`；用上面 `--package=typescript@6 dlx tsc` 形式）。

