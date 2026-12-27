"""通过 fnm 解析项目指定的 Node 与 pnpm（不修改 fnm default / 不污染全局环境）。

用法（供 Makefile 或脚本调用）：
    uv run --no-project python scripts/fnm_node.py node   # 输出带引号的 node.exe 路径
    uv run --no-project python scripts/fnm_node.py pnpm   # 输出带引号的 "<node>" "<corepack.js>" pnpm
    uv run --no-project python scripts/fnm_node.py npx --yes skills find "query"  # 直接用 fnm 的 node 执行 npx-cli.js 透传参数

设计要点：
1. 版本固定读 frontend/.node-version（Node 属前端工具链；兼容兜底根目录 .node-version），只执行 `fnm exec --using=<ver>` 做只读探测，
   从不执行 `fnm default` / `fnm use` / 永久写环境变量，不影响用户本机其他项目和全局默认版本。
2. 直接取该版本目录下的 node 可执行文件，并用 `node <corepack.js> pnpm` 调 pnpm，
   绕开 Windows 下 fnm exec（Rust Command 不带扩展名只找 .exe）找不到 `corepack.cmd` 的坑，
   也绕开 PowerShell `.ps1` shim 卡死问题。
3. 若本机 fnm 尚未安装 .node-version 指定版本，自动 `fnm install` 补齐该版本；
   补装时仅在子进程内默认使用 npmmirror Node 镜像（用户已设 FNM_NODE_DIST_MIRROR 则尊重用户）。
"""
from __future__ import annotations

import os
import pathlib
import shutil
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
DEFAULT_FNM_MIRROR = "https://npmmirror.com/mirrors/node"
DEFAULT_COREPACK_REGISTRY = "https://registry.npmmirror.com"

_PROBE_JS = (
    "const p=require('path'),fs=require('fs');"
    "const d=p.dirname(process.execPath);"
    "const c=[p.join(d,'node_modules','corepack','dist','corepack.js'),"
    "p.resolve(d,'..','lib','node_modules','corepack','dist','corepack.js')]"
    ".find(x=>fs.existsSync(x));"
    "console.log(process.execPath);console.log(c||'');"
)


class FnmError(RuntimeError):
    pass


def read_node_version(root: pathlib.Path = ROOT) -> str:
    root = pathlib.Path(root)
    for vf in (root / "frontend" / ".node-version", root / ".node-version"):
        if vf.is_file():
            txt = vf.read_text(encoding="utf-8").strip()
            if txt:
                return txt
    return "22.23.2"


def _find_fnm() -> str:
    found = shutil.which("fnm")
    if found:
        return found
    if os.name == "nt":
        candidates = [
            pathlib.Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WinGet" / "Links" / "fnm.exe",
            pathlib.Path.home() / "scoop" / "shims" / "fnm.exe",
        ]
        for c in candidates:
            if c.is_file():
                return str(c)
    raise FnmError("未找到 fnm 可执行文件，请先安装 fnm（如 Windows 可用 winget install Schniz.fnm）后重开终端。")


def _probe_fnm_node(fnm: str, version: str) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    env["COREPACK_NPM_REGISTRY"] = env.get("COREPACK_NPM_REGISTRY") or DEFAULT_COREPACK_REGISTRY
    return subprocess.run(
        [fnm, "exec", f"--using={version}", "node", "-e", _PROBE_JS],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        env=env,
    )


def _install_fnm_node(fnm: str, version: str) -> None:
    env = os.environ.copy()
    if not env.get("FNM_NODE_DIST_MIRROR"):
        env["FNM_NODE_DIST_MIRROR"] = DEFAULT_FNM_MIRROR
    env["COREPACK_NPM_REGISTRY"] = env.get("COREPACK_NPM_REGISTRY") or DEFAULT_COREPACK_REGISTRY
    r = subprocess.run(
        [fnm, "install", version],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=180,
        env=env,
    )
    if r.returncode != 0:
        detail = ((r.stderr or "") + " " + (r.stdout or "")).strip()[:300]
        raise FnmError(f"fnm install {version} 失败（退出码 {r.returncode}）：{detail}")


def _parse_probe_stdout(stdout: str) -> tuple[pathlib.Path, pathlib.Path | None]:
    lines = [ln.strip() for ln in (stdout or "").splitlines() if ln.strip()]
    if not lines:
        raise FnmError(f"fnm 探测输出为空：{stdout!r}")
    node_exe = pathlib.Path(lines[0])
    corepack_js = pathlib.Path(lines[1]) if len(lines) >= 2 and lines[1] != "None" else None
    if not node_exe.is_file():
        raise FnmError(f"探测到的 node 可执行文件不存在：{node_exe}")
    return node_exe, corepack_js


def resolve(root: pathlib.Path = ROOT, auto_install: bool = True) -> tuple[pathlib.Path, pathlib.Path]:
    """返回 (fnm 托管的 node 可执行文件路径, 其自带 corepack.js 路径)。不改全局默认版本。"""
    version = read_node_version(root)
    fnm = _find_fnm()
    r = _probe_fnm_node(fnm, version)
    if r.returncode != 0:
        if not auto_install:
            raise FnmError(f"fnm 中未可用 Node {version}：{(r.stderr or '').strip()[:200]}")
        _install_fnm_node(fnm, version)
        r = _probe_fnm_node(fnm, version)
        if r.returncode != 0:
            raise FnmError(f"安装后仍无法通过 fnm exec 运行 Node {version}：{(r.stderr or '').strip()[:200]}")

    node_exe, corepack_js = _parse_probe_stdout(r.stdout)
    if corepack_js is None or not corepack_js.is_file():
        raise FnmError(
            f"Node {version}（{node_exe.parent}）未内置 Corepack（Node 25+ 官方已移除 Corepack）。"
            f"请使用项目 .node-version 指定的版本（如 22.23.2），不要选无 Corepack 的版本。"
        )
    return node_exe, corepack_js


def fnm_child_env(root: pathlib.Path = ROOT) -> dict[str, str]:
    """供子进程使用：把 fnm 对应 Node 目录放到 PATH 最前，避免子进程落到系统/其他运行时 node。"""
    node_exe, _ = resolve(root)
    env = os.environ.copy()
    env["PATH"] = str(node_exe.parent) + os.pathsep + env.get("PATH", "")
    env["COREPACK_NPM_REGISTRY"] = env.get("COREPACK_NPM_REGISTRY") or DEFAULT_COREPACK_REGISTRY
    return env


def _quote(p: str | pathlib.Path) -> str:
    return '"' + str(p).replace('"', '\\"') + '"'


def _resolve_npx_js(node_exe: pathlib.Path) -> pathlib.Path:
    d = node_exe.parent
    for c in (
        d / "node_modules" / "npm" / "bin" / "npx-cli.js",
        d / "lib" / "node_modules" / "npm" / "bin" / "npx-cli.js",
        d.parent / "lib" / "node_modules" / "npm" / "bin" / "npx-cli.js",
    ):
        if c.is_file():
            return c
    raise FnmError(f"在 fnm Node 目录（{d}）下未找到 npm 自带的 npx-cli.js")


def _run_npx(extra_args: list[str]) -> int:
    node_exe, _ = resolve(ROOT)
    npx_js = _resolve_npx_js(node_exe)
    args = list(extra_args)
    if args and args[0] == "--":
        args = args[1:]
    r = subprocess.run([str(node_exe), str(npx_js), *args], env=fnm_child_env(ROOT))
    return r.returncode


def main(argv: list[str]) -> int:
    action = argv[1] if len(argv) > 1 else ""
    try:
        if action == "node":
            node_exe, _ = resolve(ROOT)
            print(_quote(node_exe))
            return 0
        if action == "pnpm":
            node_exe, corepack_js = resolve(ROOT)
            print(f"{_quote(node_exe)} {_quote(corepack_js)} pnpm")
            return 0
        if action == "npx":
            return _run_npx(argv[2:])
    except (FnmError, OSError, subprocess.SubprocessError) as e:
        print(f"[fnm_node] 解析失败：{e}", file=sys.stderr)
        return 1
    print("用法: python scripts/fnm_node.py <node|pnpm|npx [args...]>", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
