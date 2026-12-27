"""文溯 WenSu 跨平台开发环境启停脚本（由 Makefile 通过 `uv run --no-project python` 调用）。

- `start`：后台拉起 FastAPI(uvicorn) 与 Vite，写日志到 .run/，记录 PID 到 .run/pids.json
- `stop`：按 PID 回收由本脚本启动的进程树
"""
from __future__ import annotations

import json
import os
import pathlib
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parent.parent
BACKEND_DIR = ROOT / "backend"
FRONTEND_DIR = ROOT / "frontend"
RUN_DIR = ROOT / ".run"
PID_FILE = RUN_DIR / "pids.json"

BACKEND_PORT = int(os.environ.get("BACKEND_PORT", "8000"))
FRONTEND_PORT = int(os.environ.get("FRONTEND_PORT", "5173"))


def port_listening(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


def wait_port(port: int, timeout_s: float = 40.0) -> bool:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if port_listening(port):
            return True
        time.sleep(0.5)
    return False


def spawn_bg(cmd: list[str], cwd: pathlib.Path, log_path: pathlib.Path, extra_env: dict | None = None) -> subprocess.Popen:
    RUN_DIR.mkdir(parents=True, exist_ok=True)
    logf = open(log_path, "ab", buffering=0)
    env = os.environ.copy()
    if extra_env:
        env.update(extra_env)
    kwargs = {"cwd": str(cwd), "env": env, "stdout": logf, "stderr": subprocess.STDOUT, "stdin": subprocess.DEVNULL}
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) | getattr(
            subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200
        )
    else:
        kwargs["start_new_session"] = True
    try:
        proc = subprocess.Popen(cmd, **kwargs)
    finally:
        logf.close()
    return proc


def start() -> int:
    if not BACKEND_DIR.joinpath("app", "main.py").is_file():
        print("找不到 backend/app/main.py")
        return 1
    venv_py = (
        BACKEND_DIR / ".venv" / "Scripts" / "python.exe"
        if os.name == "nt"
        else BACKEND_DIR / ".venv" / "bin" / "python"
    )
    if not venv_py.is_file():
        uv = shutil.which("uv") or "uv"
        print("[WenSu] 未检测到 backend/.venv，先执行 uv sync ...")
        subprocess.run([uv, "sync"], cwd=str(BACKEND_DIR), check=True)

    state = {"backend": None, "frontend": None, "ports": {"backend": BACKEND_PORT, "frontend": FRONTEND_PORT}}
    if PID_FILE.is_file():
        try:
            state = json.loads(PID_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass

    # 后端
    if port_listening(BACKEND_PORT):
        print(f"[WenSu] 后端端口 {BACKEND_PORT} 已在监听，跳过重复启动")
    else:
        p = spawn_bg(
            [str(venv_py), "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(BACKEND_PORT)],
            BACKEND_DIR,
            RUN_DIR / "backend.log",
        )
        state["backend"] = p.pid
        print(f"[WenSu] 后端已启动 PID={p.pid}，日志 .run/backend.log")

    # 前端
    if port_listening(FRONTEND_PORT):
        print(f"[WenSu] 前端端口 {FRONTEND_PORT} 已在监听，跳过重复启动")
    else:
        node = shutil.which("node")
        if not node:
            print("[WenSu] 未找到 node，请先安装 Node.js")
            return 1
        vite_entry = FRONTEND_DIR / "node_modules" / "vite" / "bin" / "vite.js"
        if not vite_entry.is_file():
            print("[WenSu] 未安装前端依赖，请先运行 make setup（或 pnpm install）")
            return 1
        env = {
            "VITE_API_MODE": "real",
            "VITE_API_BASE": "/api",
            "VITE_PROXY_TARGET": os.environ.get("VITE_PROXY_TARGET", f"http://127.0.0.1:{BACKEND_PORT}"),
        }
        p = spawn_bg(
            [node, str(vite_entry), "--host", "127.0.0.1", "--port", str(FRONTEND_PORT), "--strictPort"],
            FRONTEND_DIR,
            RUN_DIR / "frontend.log",
            extra_env=env,
        )
        state["frontend"] = p.pid
        print(f"[WenSu] 前端已启动 PID={p.pid}，日志 .run/frontend.log")

    state["ports"] = {"backend": BACKEND_PORT, "frontend": FRONTEND_PORT}
    PID_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")

    ok_b = wait_port(BACKEND_PORT)
    ok_f = wait_port(FRONTEND_PORT)
    try:
        health = urllib.request.urlopen(f"http://127.0.0.1:{BACKEND_PORT}/api/health", timeout=5).status
    except Exception as e:
        health = f"未就绪({e})"
    print(f"[WenSu] 后端 http://127.0.0.1:{BACKEND_PORT} (health={health}) | 前端 http://127.0.0.1:{FRONTEND_PORT} (监听={ok_f})")
    print("[WenSu] 停止：make stop")
    return 0 if (ok_b and ok_f) else 1


def _stop_tree(pid: int, label: str) -> None:
    print(f"[WenSu] 停止 {label} (PID {pid})")
    if os.name == "nt":
        # Windows 不支持 os.kill(pid, 0) 存活探测（WinError 87）；taskkill 自身处理不存在 PID
        r = subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, text=True)
        if r.returncode != 0:
            out = (r.stdout or "") + (r.stderr or "")
            print(f"[WenSu] {label} taskkill 返回 {r.returncode}: {out.strip()[:160]}")
        else:
            # 等端口/进程释放
            time.sleep(1.0)
    else:
        try:
            os.killpg(os.getpgid(pid), signal.SIGTERM)
        except OSError:
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass


def stop() -> int:
    stopped_any = False
    if PID_FILE.is_file():
        try:
            state = json.loads(PID_FILE.read_text(encoding="utf-8"))
        except Exception:
            state = {}
        for key, label in (("backend", "后端"), ("frontend", "前端")):
            pid = state.get(key)
            if isinstance(pid, int) and pid > 0:
                _stop_tree(pid, label)
                stopped_any = True
        try:
            PID_FILE.unlink()
        except OSError:
            pass
    if not stopped_any:
        print("[WenSu] 未找到 make start 记录的 PID 文件（前台 make backend/frontend 请按 Ctrl+C 停止）")
    return 0


if __name__ == "__main__":
    action = sys.argv[1] if len(sys.argv) > 1 else "start"
    sys.exit(start() if action == "start" else stop())
