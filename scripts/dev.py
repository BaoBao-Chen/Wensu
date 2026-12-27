"""文溯 WenSu 跨平台开发环境启停脚本（由 Makefile 通过 `uv run --no-project python` 调用）。

- `start`：后台拉起 FastAPI(uvicorn) 与 Vite，写日志到 .run/，记录 PID 到 .run/pids.json
- `stop`：回收由本脚本启动的进程树；杀前校验命令行归属本项目，杀后轮询确认端口释放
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
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from fnm_node import resolve as resolve_fnm_node  # noqa: E402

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


def _run_capture(cmd: list[str], timeout_s: float = 20) -> subprocess.CompletedProcess:
    # Windows 中文系统 taskkill/netstat/PowerShell 可能输出 GBK 或混合编码，必须 errors="replace" 防 UnicodeDecodeError
    kwargs = dict(capture_output=True, text=True, errors="replace", timeout=timeout_s)
    if os.name != "nt":
        kwargs["encoding"] = "utf-8"
    return subprocess.run(cmd, **kwargs)


def _norm(path_or_cmd: str) -> str:
    p = path_or_cmd.replace("/", "\\" if os.name == "nt" else "/").lower()
    return p if os.name != "nt" else p.replace("\\\\", "\\")


def _belongs_to_wensu(cmdline: str | None) -> bool:
    if not cmdline:
        return False
    c = _norm(cmdline)
    if _norm(str(ROOT)) in c:
        return True
    # 兼容部分解释器子进程命令行只带相对模块名的情况：必须同时匹配 uvicorn + app.main + 本后端端口
    return "app.main:app" in c and "uvicorn" in c and (f"--port {BACKEND_PORT}" in cmdline or f"--port={BACKEND_PORT}" in cmdline)


def _process_table() -> dict[int, dict]:
    """返回 {pid: {"ppid": int, "cmd": str}}。失败时返回空字典（不抛异常）。"""
    try:
        if os.name == "nt":
            ps = shutil.which("powershell") or shutil.which("pwsh")
            if not ps:
                return {}
            r = _run_capture(
                [
                    ps, "-NoProfile", "-NonInteractive", "-Command",
                    "Get-CimInstance Win32_Process | Select-Object ProcessId,ParentProcessId,CommandLine | ConvertTo-Json -Compress",
                ],
                timeout_s=25,
            )
            if r.returncode != 0 or not (r.stdout or "").strip():
                return {}
            data = json.loads(r.stdout)
            if isinstance(data, dict):
                data = [data]
            out: dict[int, dict] = {}
            for item in data:
                try:
                    pid = int(item["ProcessId"])
                    out[pid] = {"ppid": int(item.get("ParentProcessId") or 0), "cmd": item.get("CommandLine") or ""}
                except Exception:
                    continue
            return out
        r = _run_capture(["ps", "-eo", "pid=,ppid=,args="], timeout_s=10)
        out = {}
        for line in (r.stdout or "").splitlines():
            parts = line.strip().split(None, 2)
            if len(parts) >= 2 and parts[0].isdigit():
                out[int(parts[0])] = {"ppid": int(parts[1]), "cmd": parts[2] if len(parts) > 2 else ""}
        return out
    except Exception as e:
        print(f"[WenSu] 读取进程表失败：{e}")
        return {}


def _descendants(root_pid: int, table: dict[int, dict]) -> set[int]:
    seen: set[int] = set()
    frontier = [root_pid]
    while frontier:
        cur = frontier.pop()
        for pid, info in table.items():
            if info["ppid"] == cur and pid not in seen and pid != root_pid:
                seen.add(pid)
                frontier.append(pid)
    return seen


def _listening_pids(port: int) -> set[int]:
    pids: set[int] = set()
    try:
        if os.name == "nt":
            r = _run_capture(["netstat", "-ano", "-p", "TCP"], timeout_s=15)
            suffix = f":{port}"
            for line in (r.stdout or "").splitlines():
                parts = line.split()
                if len(parts) >= 5 and parts[3].upper() == "LISTENING" and parts[1].endswith(suffix):
                    if parts[4].isdigit():
                        pids.add(int(parts[4]))
        else:
            r = _run_capture(["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-t"], timeout_s=10)
            for token in (r.stdout or "").split():
                if token.isdigit():
                    pids.add(int(token))
    except Exception as e:
        print(f"[WenSu] 查询端口 {port} 监听进程失败：{e}")
    return pids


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

    state: dict = {"backend": None, "frontend": None}
    if PID_FILE.is_file():
        try:
            loaded = json.loads(PID_FILE.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                state.update(loaded)
        except Exception:
            pass

    # 后端
    if port_listening(BACKEND_PORT):
        lpids = _listening_pids(BACKEND_PORT)
        print(f"[WenSu] 后端端口 {BACKEND_PORT} 已在监听，跳过重复启动")
        if lpids:
            state["backend"] = sorted(lpids)[0]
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
        lpids = _listening_pids(FRONTEND_PORT)
        print(f"[WenSu] 前端端口 {FRONTEND_PORT} 已在监听，跳过重复启动")
        if lpids:
            state["frontend"] = sorted(lpids)[0]
    else:
        try:
            node_exe, _ = resolve_fnm_node(ROOT)
        except Exception as e:
            print(f"[WenSu] 无法通过 fnm 解析 Node（版本以 frontend/.node-version 为准）：{e}")
            PID_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
            return 1
        node = str(node_exe)
        vite_entry = FRONTEND_DIR / "node_modules" / "vite" / "bin" / "vite.js"
        if not vite_entry.is_file():
            print("[WenSu] 未安装前端依赖，请先运行 make setup")
            PID_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
            return 1
        env = {
            "VITE_API_MODE": "real",
            "VITE_API_BASE": "/api",
            "VITE_PROXY_TARGET": os.environ.get("VITE_PROXY_TARGET", f"http://127.0.0.1:{BACKEND_PORT}"),
            "PATH": str(node_exe.parent) + os.pathsep + os.environ.get("PATH", ""),
            "COREPACK_NPM_REGISTRY": os.environ.get("COREPACK_NPM_REGISTRY", "https://registry.npmmirror.com"),
        }
        p = spawn_bg(
            [node, str(vite_entry), "--host", "127.0.0.1", "--port", str(FRONTEND_PORT), "--strictPort"],
            FRONTEND_DIR,
            RUN_DIR / "frontend.log",
            extra_env=env,
        )
        state["frontend"] = p.pid
        print(f"[WenSu] 前端已启动 PID={p.pid}，日志 .run/frontend.log")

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


def _stop_tree(pid: int, label: str, ports: tuple[int, ...] = ()) -> bool:
    """安全停止 pid 所属进程树。仅当目标命令行属于本 Wensu 项目时才动手，杀后确认端口释放。"""
    if not isinstance(pid, int) or pid <= 0:
        return True
    table = _process_table()
    info = table.get(pid)

    if os.name != "nt":
        # POSIX：优先对整个独立会话进程组发 SIGTERM，超时再对整个组发 SIGKILL
        if info is not None and not _belongs_to_wensu(info.get("cmd")):
            # 子进程命令行可能不含绝对路径，但若其父链也不在 Wensu 则拒绝杀
            print(f"[WenSu] {label} (PID {pid}) 命令行不属于当前项目，拒绝强杀")
            return False
        for sig in (signal.SIGTERM, signal.SIGKILL):
            try:
                os.killpg(pid, sig)
            except ProcessLookupError:
                return True
            except OSError:
                try:
                    os.kill(pid, sig)
                except ProcessLookupError:
                    return True
                except OSError as e:
                    print(f"[WenSu] {label} 发送信号失败：{e}")
                    return False
            deadline = time.time() + (5.0 if sig == signal.SIGTERM else 3.0)
            while time.time() < deadline:
                alive = (pid in _process_table()) and not any(port_listening(p) for p in ports)
                if not alive:
                    return True
                time.sleep(0.25)
        return not (pid in _process_table())

    # Windows
    targets: set[int] = set()
    if info is not None:
        if _belongs_to_wensu(info.get("cmd")):
            targets.add(pid)
            # 连同其派生的子进程一并记录用于存活确认（uvicorn/venv 跳转器会派生真实 python.exe）
            targets.update(_descendants(pid, table))
        else:
            print(f"[WenSu] {label} (PID {pid}) 命令行非本 Wensu 项目（可能为陈旧/复用 PID），拒绝强杀：{(info.get('cmd') or '')[:100]}")
            # 即使根 PID 不可信，若其某个子孙确认属于 Wensu 且持有目标端口，仅杀已确认归属的子孙
            for child in _descendants(pid, table):
                if _belongs_to_wensu(table.get(child, {}).get("cmd")):
                    targets.add(child)

    else:
        print(f"[WenSu] {label} 存在归属本项目的子进程，仅处理已确认归属的子进程")
    if info is not None and not targets:
        print(f"[WenSu] {label} (PID {pid}) 非本项目进程且未在目标端口监听，已跳过（不触碰该外部进程）")
        return True
    for tpid in sorted(targets):
        try:
            r = _run_capture(["taskkill", "/PID", str(tpid), "/T", "/F"], timeout_s=15)
            if r.returncode != 0 and tpid in _process_table():
                out = ((r.stdout or "") + " " + (r.stderr or "")).strip()
                print(f"[WenSu] {label} taskkill PID={tpid} 返回 {r.returncode}：{out[:200]}")
        except Exception as e:
            print(f"[WenSu] {label} 执行 taskkill 异常：{e}")

    # 轮询等待：目标进程退出 且 关联端口不再监听（替代固定 sleep 的拍脑袋等待）
    deadline = time.time() + 8.0
    while time.time() < deadline:
        now_table = _process_table()
        alive_procs = any(t in now_table for t in targets)
        busy_ports = any(port_listening(p) for p in ports)
        if not alive_procs and not busy_ports:
            print(f"[WenSu] {label} 已停止，相关端口已释放")
            return True
        time.sleep(0.3)

    remaining = [t for t in targets if t in _process_table()]
    print(f"[WenSu] {label} 停止超时：残留进程={remaining}，端口仍占用={[p for p in ports if port_listening(p)]}")
    return False


def _cleanup_port_listeners(port: int, label: str) -> bool:
    """无 PID 记录或 PID 未覆盖时，按监听端口反查归属本项目的进程并停止。返回端口最终是否空闲。"""
    if not port_listening(port):
        return True
    table = _process_table()
    for lpid in sorted(_listening_pids(port)):
        cmd = table.get(lpid, {}).get("cmd", "")
        if _belongs_to_wensu(cmd):
            _stop_tree(lpid, f"{label} 端口反查进程", ports=(port,))
        else:
            print(f"[WenSu] 端口 {port} 被非本项目的进程占用 (PID={lpid})，不擅自终止：{cmd[:100]}")
    return not port_listening(port)


def stop() -> int:
    if PID_FILE.is_file():
        try:
            state = json.loads(PID_FILE.read_text(encoding="utf-8"))
            if not isinstance(state, dict):
                state = {}
        except Exception:
            state = {}
    else:
        state = {}

    ok_b_rec = True
    ok_f_rec = True
    bp = state.get("backend")
    fp = state.get("frontend")
    if isinstance(bp, int) and bp > 0:
        ok_b_rec = _stop_tree(bp, "后端", ports=(BACKEND_PORT,))
    if isinstance(fp, int) and fp > 0:
        ok_f_rec = _stop_tree(fp, "前端", ports=(FRONTEND_PORT,))
    if not (isinstance(bp, int) and bp > 0) and not (isinstance(fp, int) and fp > 0):
        print("[WenSu] 无有效 PID 记录，按端口 8000/5173 反查本项目残留服务")

    # 端口兜底：处理 .venv 跳转器退出后留下的子进程、或 PID 文件缺失的情况
    ok_b = ok_b_rec and _cleanup_port_listeners(BACKEND_PORT, "后端")
    ok_f = ok_f_rec and _cleanup_port_listeners(FRONTEND_PORT, "前端")

    if ok_b and ok_f and not port_listening(BACKEND_PORT) and not port_listening(FRONTEND_PORT):
        try:
            PID_FILE.unlink(missing_ok=True)
        except OSError as e:
            print(f"[WenSu] 清理 PID 文件失败（不影响服务停止）：{e}")
        print("[WenSu] 前后端均已停止。")
        return 0

    print(
        f"[WenSu] 停止未完成：8000 监听={port_listening(BACKEND_PORT)}，5173 监听={port_listening(FRONTEND_PORT)}"
        "（已保留 pids.json 供排查）"
    )
    return 1


if __name__ == "__main__":
    action = sys.argv[1] if len(sys.argv) > 1 else "start"
    if action == "start":
        sys.exit(start())
    elif action == "stop":
        sys.exit(stop())
    else:
        print(f"未知操作：{action}（仅支持 start / stop）")
        sys.exit(2)
