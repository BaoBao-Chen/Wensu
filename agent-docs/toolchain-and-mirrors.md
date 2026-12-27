# 工具链源配置、代理与 Node 版本管理（git / uv / fnm / Corepack）

> 全新 Windows 11 机器还没装 Git / uv / fnm / Make 时，安装与配置步骤先看 `agent-docs/windows-toolchain-setup.md`；本文讲镜像源、代理和已装工具后的排错。

本文记录本项目在本机（Windows 11）实测验证过的**下载源（镜像）与代理成熟方案**，以及为什么这样配、别的机器/Agent 接管时怎么判断，避免照抄本机私有端口或路径而踩坑。文中标注“已实测 HTTP 200”的地址均为实测可达且路径层级核对无误。

## 0. 总原则（先记住这 4 条）

1. **不污染用户全局配置**：项目能自动做的事，全部放在仓库文件（`pyproject.toml`、`frontend/.node-version`、`Makefile` 变量、`scripts/fnm_node.py`）或**当前子进程环境变量**里完成。绝不擅自改用户全局 `~/.gitconfig`、fnm 的 `default` 别名、`corepack` 全局 shim 或 `~/.npmrc` 的 `prefix`。
2. **克隆到新机器先探测，别盲抄本机路径和端口**：不同电脑的安装路径、代理端口都不一样。下面给出的 `127.0.0.1:7897` 只是当前维护机正在运行的代理端口（已实测处于 LISTEN 状态），**换一台没开该代理软件的电脑直接抄会全部连不上**。
3. **基础必装工具就四样**：Git、Make、uv、fnm。Python 3.11.18 由 uv 自动下载托管；Node.js 22.23.2 由 fnm 自动安装；pnpm 由 Node 22.23.2 自带的 Corepack 提供——这三样都不需要人手动下载安装包。
4. **包管理器纪律不变**：前端只用 pnpm（经 Corepack），严禁用其他包管理器安装依赖或全局安装任何包（含全局安装 pnpm 本身），严禁生成 `package-lock.json` / `yarn.lock`。

---

## 1. Node 版本与 fnm：本项目怎么做到“不干扰用户 fnm”的

### 1.1 项目的固定约定
- **`frontend/.node-version`** 固定为 **`22.23.2`**（已入 Git）。Node 是前端运行时，所以版本文件放在 `frontend/` 下：fnm 的 `--use-on-cd` 在进入 `frontend/` 时会向上命中它；项目脚本由 `scripts/fnm_node.py` 显式读取该文件（兼容兜底根目录 `.node-version`）。
- **为什么锁 Node 22.23.2 而不能随便用 Node 24/26**：Node 22.23.2 官方安装包**内置 Corepack**（`node_modules/corepack/dist/corepack.js` 存在，pnpm 版本由 `frontend/package.json` 的 `"packageManager": "pnpm@11.22.0"` 精确锁定）。Node 25 起官方**不再内置 Corepack**——维护机实测本机 fnm 下的 `v26.7.0` 目录里没有 `corepack.js`。切到无 Corepack 的版本会导致 pnpm 无法直接调起。
- **项目内不需要先执行 `fnm env` 或 `fnm default`**：
  - 交互终端如果没配置 PowerShell hook，直接跑 `fnm current` 会报 `fnm env was not applied in this context`；Makefile 默认用 `cmd.exe` 跑命令，也没有 fnm shell hook，且非交互终端里 PATH 上的 `node` 可能指向别的软件自带运行时。
  - 因此 Makefile 的 `$(NODE)`、`$(PNPM)` 与 `scripts/dev.py` 统一调用 **`scripts/fnm_node.py`**（纯标准库）：
    1. 读 `.node-version` 拿版本号；
    2. 用 `fnm exec --using=<ver> node -e "<探测脚本>"` 做**只读探测**，从 `process.execPath` 拿到该版本真实的 `node.exe` 绝对路径，并检查同目录 `node_modules/corepack/dist/corepack.js` 是否存在；
    3. 若本机 fnm 还没装该版本，自动执行一次 `fnm install <ver>`（子进程内默认用 npmmirror 镜像，见第 3 节）后重试探测；
    4. 前端 `pnpm` 命令最终展开为：`"<node.exe>" "<corepack.js>" pnpm ...`。
- **为什么写 `node "<corepack.js>" pnpm` 而不是直接写 `corepack pnpm` 或 `fnm exec ... corepack`**：
  - Windows 上 `corepack` 是 `corepack.cmd` 批处理文件，Rust 的 `std::process::Command`（`fnm exec` 底层）**只按 `.exe` 查找无扩展名命令**——实测 `fnm exec --using=v22.23.2 corepack pnpm --version` 报 `Can't spawn program: program not found`；而 `node` 是 `.exe`，`fnm exec ... node` 完全正常。直接用真实 `node.exe` 跑 `corepack.js` 是跨 shell（cmd / PowerShell / Git Bash / 非交互环境）最稳的方式，也完全绕开 `pnpm.ps1` 执行策略卡死问题。
  - 因为 `fnm exec` 只设置单次子进程环境，本项目**从不执行 `fnm default`、`fnm use`（改默认版本）、`corepack enable`（写全局 shim 到 fnm 目录）**，也**不往 `%APPDATA%\fnm` 或 `fnm` 的 aliases 目录写任何文件**。你本机原来的 default（如 v22.23.2）和其他项目用的 v20/v24 完全不受影响。

### 1.2 用户交互终端想直接用 `node` / `corepack`（可选，不影响项目脚本）
项目脚本不依赖本节的配置。如果希望手动打开 PowerShell 终端敲 `node -v`、`corepack pnpm` 时也自动走 fnm：
- 临时当前窗口生效：`fnm env --use-on-cd --shell powershell | Out-String | Invoke-Expression`（之后进含 `.node-version` 的目录会自动切到对应版本；在 PowerShell 里 `corepack.cmd` 可正常执行）。
- 在 PowerShell profile 里配 fnm hook 属于用户个人偏好，**Agent 不要主动改用户的 `$PROFILE`**。

---

## 2. uv：PyPI 包源与托管 Python 下载源（均已实测）

### 2.1 PyPI 依赖源（阿里云源，已写入仓库自动生效）
- 仓库已在 `backend/pyproject.toml` 配置：
  ```toml
  [tool.uv]
  package = false

  [[tool.uv.index]]
  url = "https://mirrors.aliyun.com/pypi/simple/"
  default = true
  ```
- 阿里云 simple 源已实测 **HTTP 200**。任何机器 `git clone` 后在 `backend/` 下执行 `uv sync`、`uv add`、`uv run pytest` 都会**自动走阿里云源**，无需每个人手动配环境变量。
- 临时换源（不修改 `pyproject.toml` 时）：只在当前终端进程设置环境变量 `UV_DEFAULT_INDEX` 后再运行 uv 命令，例如 PowerShell 当前会话：
  ```powershell
  $env:UV_DEFAULT_INDEX = "https://pypi.tuna.tsinghua.edu.cn/simple"
  ```
  （注意 `UV_DEFAULT_INDEX` 是进程环境变量，关掉窗口即失效，不污染全局。）

### 2.2 uv 托管 Python 下载源（`UV_PYTHON_INSTALL_MIRROR`）
`backend/pyproject.toml` 锁定 `requires-python = ">=3.10,<3.12"`，uv 会下载官方托管的 CPython 3.11.18（`astral-sh/python-build-standalone`）。uv 默认从 GitHub Releases 下载，国内慢/超时可用两种成熟方案：

- **方案 A（推荐，实测镜像可达）**：把 `UV_PYTHON_INSTALL_MIRROR` 指向南京大学镜像的对应目录（仅当前进程设置）：
  ```powershell
  $env:UV_PYTHON_INSTALL_MIRROR = "https://mirror.nju.edu.cn/github-release/astral-sh/python-build-standalone"
  ```
  - 已实测验证：根地址 HTTP 200，其下子目录结构为 `<发布标签>/cpython-<版本>+<标签>-<平台>-install_only_stripped.tar.gz`，与 uv 默认地址 `https://github.com/astral-sh/python-build-standalone/releases/download` 的拼接规则**完全一致**。
  - **避坑（已实测 404 的错误写法，不要抄进配置）**：镜像路径必须带 **`github-release`** 这一段，像 `https://mirror.nju.edu.cn/astral-sh/python-build-standalone/`、`https://mirrors.tuna.tsinghua.edu.cn/astral-sh/python-build-standalone/` 这类省掉 `github-release` 的短路径实测是 **404**。
- **方案 B（本机已有 HTTP 代理软件时最省心）**：给当前 uv 子进程传标准代理环境变量（以下 `7897` 仅为示例端口，用前先确认本机实际代理端口在监听）：
  ```powershell
  $env:HTTPS_PROXY = "http://127.0.0.1:7897"
  $env:HTTP_PROXY = "http://127.0.0.1:7897"
  ```
  uv 原生支持标准代理变量，下载托管 Python 和 PyPI 包都会走该代理。

---

## 3. fnm：Node 二进制下载源（`FNM_NODE_DIST_MIRROR`）

- fnm 默认从 `https://nodejs.org/dist` 下载 Node 官方压缩包。国内网络如果拉取慢，可使用 **npmmirror 的 Node 镜像**：
  - 镜像根地址：`https://npmmirror.com/mirrors/node`（已实测该地址下 `index.json` 及 `v22.23.2/node-v22.23.2-win-x64.zip` 均返回 **HTTP 200**）。
- **三种使用方式（推荐前两种临时方式，不污染全局）**：
  1. 单次命令带参数（`fnm install` 原生支持 `--node-dist-mirror` 参数）：
     ```powershell
     fnm install 22.23.2 --node-dist-mirror https://npmmirror.com/mirrors/node
     ```
  2. 仅当前 PowerShell 会话设置环境变量后再 `fnm install`：
     ```powershell
     $env:FNM_NODE_DIST_MIRROR = "https://npmmirror.com/mirrors/node"
     fnm install 22.23.2
     ```
  3. （用户自己可选）持久化到当前用户环境变量：`[Environment]::SetEnvironmentVariable('FNM_NODE_DIST_MIRROR', 'https://npmmirror.com/mirrors/node', 'User')`。设了新开的终端才生效；**Agent 不要擅自执行这条全局持久化命令**。
- 项目内自动化兜底：`scripts/fnm_node.py` 在发现 `.node-version` 对应版本未安装、自动执行 `fnm install` 时，**仅在子进程的 env 字典里**设置 `FNM_NODE_DIST_MIRROR`（若用户已在外部设置该变量则尊重用户原值），不写注册表、不改用户全局环境变量。

---

## 4. Corepack 与 pnpm：包与包管理器自身下载源

pnpm 的“来源”分两层，别混为一谈：

1. **Corepack 下载 pnpm 包管理器自身的 tarball**：由 Corepack 环境变量 `COREPACK_NPM_REGISTRY` 控制。
   - 项目 `Makefile` 顶部已写 `COREPACK_NPM_REGISTRY ?= https://registry.npmmirror.com` 并 `export`——只对 `make` 及其子进程生效，不写全局环境变量。npmmirror registry（`https://registry.npmmirror.com/pnpm/latest`）已实测 **HTTP 200**。即便本地 pnpm 缓存尚未命中，Corepack 也能从 npmmirror 拉取锁定版 pnpm。
2. **pnpm 下载项目依赖包（react、vite 等）**：由 `.npmrc` 的 `registry` 决定。
   - 维护机用户级 `~/.npmrc` 当前已配 `registry=https://registry.npmmirror.com/`（实测可达）。注意本机 `~/.npmrc` 里还有自定义的 npm 全局目录 `prefix`，**不要修改或覆盖用户的 `~/.npmrc`**；pnpm 用自己的 store（`pnpm store path`），不使用 npm 的全局 `prefix`。
   - 若换到新机器没配镜像，可在 `frontend/.npmrc`（项目级文件，作用域仅限本仓库前端）加一行 `registry=https://registry.npmmirror.com`——项目级 `.npmrc` 优先级高于用户全局配置，也不污染其他项目。
   - 安装一律用 `make setup` / `make install`（底层等价于 `--frozen-lockfile` 严格按 `pnpm-lock.yaml` 安装）。

---

## 5. Git：远程源与 HTTP 代理的成熟做法

### 5.1 远程地址保持官方 `origin`，不要乱改第三方镜像站去 push
- 项目远程 `origin` 为官方 GitHub 仓库（HTTPS 形如 `https://github.com/<owner>/<repo>.git`，也可配 SSH `git@github.com:<owner>/<repo>.git`）。
- **保持 `origin` 指向官方 GitHub**。市面上很多“GitHub 加速镜像站”只代理只读的 `git clone` / 文件下载，**不支持账号认证的 `git push`**，或者会重写 URL。把 `origin` 永久改成第三方加速域名容易导致推送失败、凭据外发或后续拉错源。临时只读拉代码如确需加速，也应由用户自己手动执行并核实域名可信度，Agent 不擅自替换仓库 remote。

### 5.2 代理配置：本机已验证的现状与跨机器排错（最实用的部分）
- **维护机当前真实配置（`git config --global --list` 实测）**：
  - `http.proxy = http://127.0.0.1:7897`
  - `https.proxy = http://127.0.0.1:7897`
  - `http.noproxy = codeup.aliyun.com`（公司/校园内部代码托管域名直连，不走代理——这个思路值得保留：内部 Git 域名加到 `http.noproxy`）
  - 实测维护机 `127.0.0.1:7897` 端口**正在 LISTEN**，代理软件处于运行状态，因此当前机器执行 `git fetch` / `git push` 走该本地代理工作正常。
- **换电脑 / 别人从仓库 clone 时最常见的坑（务必会诊断）**：
  - 如果把带 `http.proxy=http://127.0.0.1:7897` 的全局 `.gitconfig` 原样拷到另一台电脑，而那台电脑**没启动代理软件**或代理软件端口不是 7897（例如有的软件默认是 7890），所有 GitHub 请求都会报 `Failed to connect to 127.0.0.1 port 7897: Connection refused`，连 `git ls-remote` 都过不去。
  - **正确诊断步骤（只读，不改配置）**：
    1. 查全局代理值：`git config --global --get http.proxy`、`git config --global --get https.proxy`
    2. 确认本机该端口是否在监听（Windows PowerShell）：`Get-NetTCPConnection -LocalPort 7897 -State Listen -ErrorAction SilentlyContinue`（把 7897 换成第 1 步查到的端口）
    3. **单次**绕过代理测直连（不动全局 `.gitconfig`）：`git -c http.proxy= -c https.proxy= ls-remote origin`（PowerShell/cmd 均可直接运行 `-c key=` 清空语法）
    4. **单次**指定正确代理测试：`git -c http.proxy=http://127.0.0.1:<实际端口> ls-remote origin`
  - 确认是代理失效后：若用户自己有可用的代理软件，让终端本次会话走 `$env:HTTPS_PROXY = "http://127.0.0.1:<端口>"`（git/curl/uv 都识别）；是否修改或取消全局 `git config --global http.proxy` 必须由用户确认后再执行，**Agent 不要擅自 unset 用户的全局代理**。
- **只想给单个仓库配代理（不影响其他仓库）**：用户明确同意后可在项目根执行 `git config http.proxy http://127.0.0.1:<端口>`（写入本仓库 `.git/config`，`--local` 默认即此作用域），天然隔离全局配置。
