"""同步项目推荐的第三方 Agent Skill 到本仓库本地忽略目录 `.run/skill-src/`。

用法（在仓库根目录执行）：
    uv run --no-project python scripts/sync_skills.py                 # 缺什么补什么；全部就绪则零网络秒退
    uv run --no-project python scripts/sync_skills.py --refresh       # 强制拉取上游最新版本覆盖本地缓存
    uv run --no-project python scripts/sync_skills.py --add owner/repo@skill  # 额外按需下载清单外单个技能

纪律：
1. 下载的 Skill 内容只落在已被 `.gitignore` 忽略的 `.run/skill-src/` 与 `.run/skill-cache/`；
   链接地址写在 `AGENT.md` 与 `agent-docs/skills-and-capabilities.md` 中，绝不提交第三方 Skill 文件进 Git。
2. 整目录同步（含 `scripts/`、`references/` 等附属文件），不只抓单个 `SKILL.md`。
3. 使用纯标准库，经 `uv run --no-project python` 执行，不碰后端依赖声明、不需要先 `uv sync`。
4. 默认批量同步下，GitHub 不可达 / 离线 / 超时只打印警告并继续，退出码仍为 0，绝不卡死项目初始化。
"""
from __future__ import annotations

import argparse
import pathlib
import shutil
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
SRC_DIR = ROOT / ".run" / "skill-src"
CACHE_DIR = ROOT / ".run" / "skill-cache"

# (缓存键, git 仓库 URL, [(本地技能目录名, 仓库内技能子目录), ...])
REPO_MANIFEST: list[tuple[str, str, list[tuple[str, str]]]] = [
    (
        "anthropics--skills",
        "https://github.com/anthropics/skills.git",
        [
            ("pdf", "skills/pdf"),
            ("webapp-testing", "skills/webapp-testing"),
            ("frontend-design", "skills/frontend-design"),
            ("skill-creator", "skills/skill-creator"),
        ],
    ),
    (
        "obra--superpowers",
        "https://github.com/obra/superpowers.git",
        [
            ("systematic-debugging", "skills/systematic-debugging"),
            ("test-driven-development", "skills/test-driven-development"),
            ("verification-before-completion", "skills/verification-before-completion"),
        ],
    ),
    (
        "openai--skills",
        "https://github.com/openai/skills.git",
        [
            ("security-best-practices", "skills/.curated/security-best-practices"),
            ("skill-installer", "skills/.system/skill-installer"),
        ],
    ),
    (
        "mattpocock--skills",
        "https://github.com/mattpocock/skills.git",
        [
            ("code-review", "skills/engineering/code-review"),
            ("grilling", "skills/productivity/grilling"),
            ("codebase-design", "skills/engineering/codebase-design"),
            ("diagnosing-bugs", "skills/engineering/diagnosing-bugs"),
            ("research", "skills/engineering/research"),
            ("to-questionnaire", "skills/productivity/to-questionnaire"),
            ("writing-for-agents", "skills/productivity/writing-for-agents"),
        ],
    ),
    (
        "vercel-labs--skills",
        "https://github.com/vercel-labs/skills.git",
        [
            ("find-skills", "skills/find-skills"),
        ],
    ),
    (
        "cursor--plugins",
        "https://github.com/cursor/plugins.git",
        [
            ("how", "pstack/skills/how"),
            ("why", "pstack/skills/why"),
            ("blast-radius", "pstack/skills/blast-radius"),
            ("principle-explain-the-number", "pstack/skills/principle-explain-the-number"),
            ("typescript-best-practices", "pstack/skills/typescript-best-practices"),
            ("principle-type-system-discipline", "pstack/skills/principle-type-system-discipline"),
            ("principle-boundary-discipline", "pstack/skills/principle-boundary-discipline"),
            ("principle-subtract-before-you-add", "pstack/skills/principle-subtract-before-you-add"),
            ("principle-make-operations-idempotent", "pstack/skills/principle-make-operations-idempotent"),
            ("correct", "pstack/skills/correct"),
        ],
    ),
]


def _safe_rmtree(target: pathlib.Path, allowed_parent: pathlib.Path) -> None:
    t = target.resolve()
    p = allowed_parent.resolve()
    if t == p or p not in t.parents:
        raise RuntimeError(f"拒绝删除越界目录: {t}")
    if t.exists():
        shutil.rmtree(t)


def _git(args: list[str], timeout: int = 180) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )


def _ensure_sparse_cache(cache_key: str, repo_url: str, subdirs: list[str], refresh: bool) -> pathlib.Path:
    cache = CACHE_DIR / cache_key
    if refresh and cache.exists():
        _safe_rmtree(cache, CACHE_DIR)
    if not (cache / ".git").is_dir():
        if cache.exists():
            _safe_rmtree(cache, CACHE_DIR)
        r = _git(["clone", "--quiet", "--depth", "1", "--filter=blob:none", "--sparse", repo_url, str(cache)])
        if r.returncode != 0:
            raise RuntimeError(f"git clone 失败 ({repo_url}): {((r.stderr or r.stdout) or '').strip()[:240]}")
    r = _git(["-C", str(cache), "sparse-checkout", "set", *subdirs])
    if r.returncode != 0:
        raise RuntimeError(f"git sparse-checkout 失败 ({cache_key}): {((r.stderr or r.stdout) or '').strip()[:240]}")
    def _materialized() -> bool:
        return all((cache / pathlib.PurePosixPath(s)).is_dir() and any((cache / pathlib.PurePosixPath(s)).iterdir()) for s in subdirs)
    if not _materialized():
        # 兼容旧版 --no-checkout 留下的空工作树缓存：补一次 checkout 触发落盘
        r2 = _git(["-C", str(cache), "checkout", "--quiet"])
        if r2.returncode != 0 or not _materialized():
            raise RuntimeError(f"sparse-checkout 后目录仍未落盘 ({cache_key}): {((r2.stderr or r2.stdout) or '').strip()[:240]}")
    return cache


def _materialize_skill(cache: pathlib.Path, subdir: str, local_name: str) -> pathlib.Path:
    src = cache / pathlib.PurePosixPath(subdir)
    if not (src / "SKILL.md").is_file():
        raise RuntimeError(f"仓库内未找到 {subdir}/SKILL.md")
    dst = SRC_DIR / local_name
    _safe_rmtree(dst, SRC_DIR)
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns(".git"))
    if not (dst / "SKILL.md").is_file():
        raise RuntimeError(f"复制后缺少 SKILL.md: {dst}")
    return dst


def _sync_manifest(refresh: bool, strict: bool) -> int:
    SRC_DIR.mkdir(parents=True, exist_ok=True)
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    ok_count = 0
    fail_count = 0
    for cache_key, repo_url, items in REPO_MANIFEST:
        if not refresh:
            missing = [name for name, _ in items if not (SRC_DIR / name / "SKILL.md").is_file()]
            if not missing:
                print(f"[skills-sync] 已就绪，跳过网络: {cache_key} ({len(items)} 个技能)")
                ok_count += len(items)
                continue
        subdirs = sorted({subdir for _, subdir in items})
        try:
            cache = _ensure_sparse_cache(cache_key, repo_url, subdirs, refresh)
        except (RuntimeError, OSError, subprocess.SubprocessError) as e:
            fail_count += len(items)
            print(f"[skills-sync] 警告：{cache_key} 下载失败（不影响项目启动）：{e}", file=sys.stderr)
            continue
        for name, subdir in items:
            try:
                _materialize_skill(cache, subdir, name)
                ok_count += 1
            except (RuntimeError, OSError) as e:
                fail_count += 1
                print(f"[skills-sync] 警告：技能 {name} 同步失败：{e}", file=sys.stderr)
        print(f"[skills-sync] 已同步仓库 {cache_key} -> {SRC_DIR}")
    print(f"[skills-sync] 批量结果：就绪 {ok_count} 个，失败 {fail_count} 个。目录：.run/skill-src/（已被 Git 忽略）")
    return 1 if (strict and fail_count > 0) else 0


def _add_one(spec: str) -> int:
    if "@" not in spec:
        print("[skills-sync] --add 参数格式应为 <owner/repo>@<skill>，例如 vercel-labs/skills@find-skills", file=sys.stderr)
        return 2
    owner_repo, skill_name = spec.rsplit("@", 1)
    parts = owner_repo.strip("/").split("/")
    if len(parts) != 2 or not skill_name.strip() or "/" in skill_name:
        print(f"[skills-sync] 无法解析技能包标识: {spec}（期望 owner/repo@skill）", file=sys.stderr)
        return 2
    repo_url = f"https://github.com/{owner_repo}.git"
    cache_key = f"adhoc/{parts[0]}--{parts[1]}"
    cache_dir = CACHE_DIR / cache_key
    SRC_DIR.mkdir(parents=True, exist_ok=True)
    cache_dir.parent.mkdir(parents=True, exist_ok=True)
    try:
        # 用独立 adhoc 缓存（不改动清单缓存的 sparse 配置），--sparse 克隆保证后续 sparse-checkout set 正常落盘
        if not (cache_dir / ".git").is_dir():
            if cache_dir.exists():
                _safe_rmtree(cache_dir, CACHE_DIR)
            r = _git(["clone", "--quiet", "--depth", "1", "--filter=blob:none", "--sparse", repo_url, str(cache_dir)])
            if r.returncode != 0:
                raise RuntimeError(f"git clone 失败: {((r.stderr or r.stdout) or '').strip()[:240]}")
        ls = _git(["-C", str(cache_dir), "ls-tree", "-r", "--name-only", "HEAD"])
        if ls.returncode != 0:
            raise RuntimeError(f"git ls-tree 失败: {((ls.stderr or ls.stdout) or '').strip()[:240]}")
        matches = []
        for line in (ls.stdout or "").splitlines():
            norm = line.replace("\\", "/")
            if norm.endswith(f"/{skill_name}/SKILL.md") and "/in-progress/" not in f"/{norm}":
                matches.append(norm[: -len("/SKILL.md")])
        if not matches:
            raise RuntimeError(f"仓库 {owner_repo} 中未找到名为 {skill_name} 的正式技能目录")
        # 多个同名目录时优先 skills/ 浅层路径，其余歧义在日志里列出前几个供排查
        matches.sort(key=lambda p: (0 if p.startswith("skills/") else 1, len(p)))
        chosen = matches[0]
        if len(matches) > 1:
            print(f"[skills-sync] 同名目录 {len(matches)} 个，选用 {chosen}（其余如 {matches[1]}）")
        cache = _ensure_sparse_cache(cache_key, repo_url, [chosen], refresh=False)
        dst = _materialize_skill(cache, chosen, skill_name)
    except (RuntimeError, OSError, subprocess.SubprocessError) as e:
        print(f"[skills-sync] 追加下载失败（{spec}）：{e}", file=sys.stderr)
        return 1
    rel = dst.relative_to(ROOT).as_posix() + "/SKILL.md"
    print(f"[skills-sync] 已下载到本地忽略目录：{rel}（先用 Read 通读再使用；不会进入 Git 跟踪）")
    return 0


def main(argv: list[str]) -> int:
    if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
            sys.stderr.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, OSError):
            pass
    parser = argparse.ArgumentParser(description="同步第三方 Skill 到本地忽略目录 .run/skill-src/")
    parser.add_argument("--refresh", action="store_true", help="强制重新拉取上游最新版本")
    parser.add_argument("--add", metavar="OWNER/REPO@SKILL", help="额外按需下载清单外单个技能到 .run/skill-src/")
    parser.add_argument("--strict", action="store_true", help="批量同步遇到失败时返回非零退出码（默认仅警告返回 0）")
    args = parser.parse_args(argv[1:])
    if args.add:
        return _add_one(args.add)
    return _sync_manifest(args.refresh, args.strict)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
