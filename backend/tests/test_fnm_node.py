"""fnm_node 单元测试（纯 mock，不触发真实 fnm install / node 子进程）。"""
from __future__ import annotations

import importlib.util
import pathlib
import subprocess
import sys
from unittest.mock import MagicMock, patch

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]
SCRIPT_PATH = ROOT / "scripts" / "fnm_node.py"

spec = importlib.util.spec_from_file_location("fnm_node", SCRIPT_PATH)
assert spec is not None and spec.loader is not None
fnm_node = importlib.util.module_from_spec(spec)
sys.modules["fnm_node"] = fnm_node
spec.loader.exec_module(fnm_node)


def _cp(returncode: int, stdout: str = "", stderr: str = "") -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(args=["fnm"], returncode=returncode, stdout=stdout, stderr=stderr)


def _make_fake_install(tmp_path: pathlib.Path, with_corepack: bool = True) -> tuple[pathlib.Path, pathlib.Path | None]:
    inst = tmp_path / "node-versions" / "v22.23.2" / "installation"
    inst.mkdir(parents=True, exist_ok=True)
    node = inst / ("node.exe" if fnm_node.os.name == "nt" else "node")
    node.write_bytes(b"")
    corepack = None
    if with_corepack:
        corepack = inst / "node_modules" / "corepack" / "dist" / "corepack.js"
        corepack.parent.mkdir(parents=True, exist_ok=True)
        corepack.write_bytes(b"")
    return node, corepack


def _write_version(tmp_path: pathlib.Path, version: str = "22.23.2") -> None:
    (tmp_path / "frontend").mkdir(parents=True, exist_ok=True)
    (tmp_path / "frontend" / ".node-version").write_text(f"{version}\n", encoding="utf-8")


def test_read_node_version_from_frontend_file(tmp_path: pathlib.Path):
    _write_version(tmp_path, "22.23.2")
    assert fnm_node.read_node_version(tmp_path) == "22.23.2"


def test_read_node_version_fallback_to_root(tmp_path: pathlib.Path):
    (tmp_path / ".node-version").write_text("20.20.2\n", encoding="utf-8")
    assert fnm_node.read_node_version(tmp_path) == "20.20.2"


def test_resolve_returns_fnm_node_and_corepack_without_mutating_default(tmp_path: pathlib.Path):
    _write_version(tmp_path, "22.23.2")
    node, corepack = _make_fake_install(tmp_path)
    fake_calls = []

    def fake_run(cmd, **kwargs):
        fake_calls.append(cmd)
        return _cp(0, f"{node}\n{corepack}\n")

    with patch.object(fnm_node.shutil, "which", return_value="fnm"), patch.object(
        fnm_node.subprocess, "run", side_effect=fake_run
    ):
        got_node, got_corepack = fnm_node.resolve(tmp_path)

    assert got_node == node and got_corepack == corepack
    # 只读 exec 探测，绝不执行 fnm default / fnm use
    joined = " ".join(" ".join(c) for c in fake_calls)
    assert "default" not in joined
    assert " use " not in f" {joined} "
    assert "--using=22.23.2" in fake_calls[0]


def test_resolve_auto_installs_missing_version_with_mirror_env(tmp_path: pathlib.Path):
    _write_version(tmp_path, "22.23.2")
    node, corepack = _make_fake_install(tmp_path)
    seen_install_envs = []

    def fake_run(cmd, **kwargs):
        if cmd[1] == "install":
            seen_install_envs.append(kwargs["env"])
            return _cp(0, "installed")
        if not seen_install_envs:
            return _cp(1, "", "not installed")
        return _cp(0, f"{node}\n{corepack}\n")

    with patch.object(fnm_node.shutil, "which", return_value="fnm"), patch.object(
        fnm_node.subprocess, "run", side_effect=fake_run
    ), patch.dict("os.environ", {"FNM_NODE_DIST_MIRROR": ""}, clear=False):
        got_node, _ = fnm_node.resolve(tmp_path)

    assert got_node == node
    assert len(seen_install_envs) == 1
    assert seen_install_envs[0]["FNM_NODE_DIST_MIRROR"] == fnm_node.DEFAULT_FNM_MIRROR


def test_resolve_rejects_node_without_corepack(tmp_path: pathlib.Path):
    _write_version(tmp_path, "26.7.0")
    node, _ = _make_fake_install(tmp_path, with_corepack=False)
    out = f"{node}\n\n"

    with patch.object(fnm_node.shutil, "which", return_value="fnm"), patch.object(
        fnm_node.subprocess, "run", return_value=_cp(0, out)
    ):
        with pytest.raises(fnm_node.FnmError, match="Corepack"):
            fnm_node.resolve(tmp_path, auto_install=False)


def test_cli_pnpm_output_is_quoted_command(tmp_path: pathlib.Path, capsys):
    node, corepack = _make_fake_install(tmp_path)
    with patch.object(fnm_node, "resolve", return_value=(node, corepack)):
        rc = fnm_node.main(["fnm_node.py", "pnpm"])
    out = capsys.readouterr().out.strip()
    assert rc == 0
    assert out == f'"{node}" "{corepack}" pnpm'
