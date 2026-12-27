# Windows 11 基础工具链安装与配置 SOP（Git / uv / fnm / Make）

面向**全新 Windows 11 机器**（或帮人装机、排查工具找不到的场景），统一用 **Winget** 安装本项目的 4 个基础工具：**Git、uv、fnm、Make**。每个工具含安装、配置、验证三步；装完重开 PowerShell 窗口后，四者均可用，Python 与 Node 后续由 uv / fnm 自动托管。

> - **前置条件**：Winget 是 Windows 11 内置组件。在 PowerShell 运行 `winget --version` 确认可用；提示找不到时，在 Microsoft Store 更新“应用安装程序（App Installer）”。
> - **权限与职责边界**：本文件面向真人装机或用户明确授权的 Agent。改用户 `$PROFILE`、持久化 User `Path` 属于用户级配置变更——Agent 执行前应告知用户，不要顺手改完不汇报。
> - **下载源与镜像**：Winget 包本身从微软/官方源拉取；Python 包、Node 二进制、pnpm 的国内镜像与 Git 代理方案见 `agent-docs/toolchain-and-mirrors.md`。

## 1. Git

### 安装
```powershell
winget install --id Git.Git -e --source winget
```
`-e` 精确匹配包 ID，`--source winget` 避免从其他源拉同名包。

### 配置
安装后**关闭所有终端窗口，重新打开 PowerShell**，使新的 PATH 生效。首次使用 Git 配置提交身份（替换为你自己的信息）：
```powershell
git config --global user.name "Your Name"
git config --global user.email "you@example.com"
```
可选：把默认提交编辑器设为 VS Code（已安装且 `code` 可用时）：
```powershell
git config --global core.editor "code --wait"
```
`--wait` 确保 Git 等编辑器关闭后再继续。Git 代理与克隆排错见 `toolchain-and-mirrors.md` 第 5 节。

### 验证
```powershell
git --version
Get-Command git
```
预期 `git version 2.x.x.windows.1`。

## 2. uv

### 安装
```powershell
winget install --id=astral-sh.uv -e
```

### 配置
uv 可执行文件默认放进 `%USERPROFILE%\.local\bin` 并加入 PATH。**装完必须重开 PowerShell 窗口**；暂时不方便重开可在当前会话临时补 PATH：
```powershell
$env:Path = "$HOME\.local\bin;$env:Path"
```
uv 无需额外初始化，它自己管理 Python 解释器，**不需要系统预装 Python**。本项目的 `backend/pyproject.toml` 要求 `requires-python = ">=3.10,<3.12"`，后端虚拟环境由 uv 自动使用托管 Python **3.11.18**。

### 验证
```powershell
uv --version
```
预期 `uv 0.x.x`（本项目本机开发基线实测 uv 版本为 `0.13.13`）。如需手动验证 uv 下载托管 Python 的能力，用与项目完全一致的精确版本 3.11.18 验证（不要拿 3.12/3.13 去建项目后端环境）：
```powershell
uv python install 3.11.18
uv python list --only-installed
```

## 3. fnm

### 安装
```powershell
winget install --id Schniz.fnm -e
```

### 配置（交互终端的 PowerShell profile hook）
如果希望在**手动打开 PowerShell** 时敲 `node -v`、`corepack pnpm` 也能自动识别版本，把 fnm hook 写入 PowerShell `$PROFILE`：
```powershell
if (!(Test-Path -Path $PROFILE)) { New-Item -ItemType File -Path $PROFILE -Force }
Add-Content -Path $PROFILE -Value 'fnm env --use-on-cd --shell powershell | Out-String | Invoke-Expression'
```
然后重开 PowerShell，或执行 `. $PROFILE` 重新加载。

- `--use-on-cd` 让 fnm 在切换目录时根据目录下的 `.node-version` 自动切 Node 版本。本项目的 `.node-version` 放在 **`frontend/.node-version`**（当前 `22.23.2`），因此 `cd` 进 `frontend/` 会自动切到 22.23.2；站在仓库根目录时根目录没有 `.node-version`，不会自动切版本。
- **项目自动化不依赖这个 profile hook**：根目录 `make` 命令、`scripts/fnm_node.py` 和 `scripts/dev.py` 直接通过 `fnm exec` 解析 Node，即使在没加载 profile 的非交互终端里也能正常运行。不加 hook 也不会影响 `make start` / `make test`。

### 验证与安装项目指定 Node
```powershell
fnm --version
fnm install 22.23.2
fnm use 22.23.2
node --version
```
- 预期 `node --version` 输出 `v22.23.2`。
- **不要随便用 `fnm install --lts` 代替项目版本**：Node 25 起官方移除内置 Corepack，新版本 LTS 可能是 Node 26（无 `corepack.js`），会导致项目 pnpm 无法调起。锁定 `.node-version` 指定的 `22.23.2` 最稳。
- 若 `fnm --version` 正常但 `node` 命令找不到，检查 `$PROFILE` 里是否写入了 `fnm env` 并重开终端。

## 4. Make

### 安装
```powershell
winget install --id ezwinports.make -e
```
> Winget 上有多个 Make 包。`GnuWin32.Make` 版本常停留在较旧的 GNU Make 3.81，而本项目 Makefile 按现代 GNU Make 编写，**推荐 `ezwinports.make`（GNU Make 4.x）**。Make 是本项目标准工作流必备入口，不可省略。

### 配置
`ezwinports.make` 通常由 Winget 自动配置 PATH，重开终端后直接可用。如果 `make --version` 提示找不到命令，定位 `make.exe`：
```powershell
Get-ChildItem -Path $env:LOCALAPPDATA\Microsoft\WinGet\Packages -Recurse -Filter make.exe -ErrorAction SilentlyContinue | Select-Object -First 1 -ExpandProperty DirectoryName
```
若暂时不修改持久环境变量，可在当前 PowerShell 会话临时加入 PATH（把 `<目录>` 换成上面输出）：
```powershell
$env:Path = "<上述目录>;$env:Path"
```
如需永久生效（用户级），确认后执行（注意拼接分号）并**重开所有终端**：
```powershell
$dir = "<上述目录>"
[Environment]::SetEnvironmentVariable("Path", ([Environment]::GetEnvironmentVariable("Path", "User").TrimEnd(';') + ";" + $dir), "User")
```

### 验证
```powershell
make --version
```
预期以 `GNU Make 4.x` 开头。

---

## 最终验收清单

在**新开的 PowerShell 窗口**中依次执行：
```powershell
git --version
uv --version
fnm --version
make --version
```
四项均输出版本号即基础工具链就绪。进入本项目根目录后再执行：
```powershell
make doctor
```
`make doctor` 会一次性确认 `make`、fnm 及其解析出的 Node 22.23.2（v22.23.2）、pnpm 11.22.0、uv 0.13.13、托管 Python 3.11.18 全部就绪（缺 Node 版本时 `make doctor` 内部会自动用镜像补装对应版本）。

## 常见问题速查

| 现象 | 可能原因 | 处理 |
|---|---|---|
| `git` / `make` 命令找不到 | 安装后未重开终端，或目录未进 PATH | 先重开 PowerShell；仍不行用上面的搜索命令定位目录后临时/永久补 PATH |
| `uv` 命令找不到 | PATH 未生效 | 重开终端，或运行 `$env:Path = "$HOME\.local\bin;$env:Path"` |
| `fnm` 能用但 `node` 不能用（交互终端） | PowerShell profile 未配置 `fnm env` | 检查 `$PROFILE` 中是否有 `fnm env --use-on-cd --shell powershell`，重开终端；或直接跑根目录 `make doctor`（不依赖 profile） |
| 进了仓库根目录 `node -v` 不是 22.23.2 | `.node-version` 在 `frontend/` 子目录，根目录无版本文件 | 正常现象：`cd frontend` 后自动切；或显式 `fnm use 22.23.2`；项目 `make` 命令不受影响 |
