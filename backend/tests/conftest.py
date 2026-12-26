"""pytest 共享 fixtures"""
from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path
from typing import List

import pytest

# 单端口托管：测试期强制指向不存在的目录，保证 dist 存在与否都不会改变接口行为
# （放在模块顶层，确保早于任何 `import app.*` 生效）
os.environ.setdefault(
    "FRONTEND_DIST_DIR", str(Path(tempfile.gettempdir()) / "smartkb-test-no-dist")
)


@pytest.fixture(scope="session", autouse=True)
def _set_test_env():
    """设置测试环境变量,避免污染真实数据 / 读取真实密钥 / 发起真实请求"""
    os.environ.setdefault("LLM_API_KEY", "sk-test-key")
    os.environ.setdefault("LLM_BASE_URL", "http://localhost:1/v1")
    os.environ.setdefault("LLM_MODEL", "test-model")

    # 嵌入:固定走 siliconflow 测试配置,密钥为占位值,不读取真实 .env
    os.environ.setdefault("EMBEDDING_PROVIDER", "siliconflow")
    os.environ.setdefault("EMBEDDING_API_KEY", "sk-test-embedding")
    os.environ.setdefault("EMBEDDING_BASE_URL", "http://localhost:1/v1")
    os.environ.setdefault("EMBEDDING_MODEL", "test-embedding-model")
    # fake_embedder 返回 8 维向量,测试维度与之一致
    os.environ.setdefault("EMBEDDING_DIMENSION", "8")
    # 阶段3:业务库（总结缓存/会话/对比）落到临时目录,避免污染 ./data/app/smartkb.db
    _test_db_dir = tempfile.mkdtemp(prefix="smartkb-test-db-")
    os.environ.setdefault("APP_DB_PATH", str(Path(_test_db_dir) / "smartkb_test.db"))
    yield
    shutil.rmtree(_test_db_dir, ignore_errors=True)


@pytest.fixture
def tmp_workdir(tmp_path):
    """提供临时工作目录"""
    return tmp_path


@pytest.fixture(scope="session", autouse=True)
def _disable_lifespan_warmup_thread():
    """测试会话内禁止 lifespan 启动后台可比性预热线程。

    预热线程是守护线程且生命周期跨 TestClient 存活数分钟，会读取其它测试临时切换的
    APP_DB_PATH 并在后台写可比性缓存，造成大量跨用例污染。这里保留 lifespan 的
    init_db() 初始化行为，仅不启动后台预热线程；直接调用 warm_up() 的测试不受影响。
    """
    from contextlib import asynccontextmanager

    from app import main as app_main
    from app.db import init_db

    @asynccontextmanager
    async def _test_lifespan(_app):
        try:
            init_db()
        except Exception:
            pass
        yield

    router = app_main.app.router
    original = router.lifespan_context
    router.lifespan_context = _test_lifespan
    try:
        yield
    finally:
        router.lifespan_context = original


@pytest.fixture(autouse=True)
def _clear_settings_cache_between_tests(tmp_path):
    """隔离 get_settings() lru_cache 与默认落盘目录（uploads / chroma / comparability）。

    未显式 monkeypatch 对应路径的测试统一落到各自的 tmp_path，绝不写入真实 data/ 目录；
    teardown 中先恢复环境变量再清缓存，保证下一个用例不会读到已删除临时路径。
    """
    from pytest import MonkeyPatch

    from app.config import get_settings

    get_settings.cache_clear()
    mp = MonkeyPatch()
    mp.setenv("UPLOAD_DIR", str(tmp_path / "uploads"))
    mp.setenv("VECTOR_DB_PATH", str(tmp_path / "chroma_default"))
    mp.setenv("COMPARABILITY_DIR", str(tmp_path / "comparability"))
    get_settings.cache_clear()
    try:
        yield
    finally:
        mp.undo()
        get_settings.cache_clear()


@pytest.fixture(autouse=True)
def _reset_sse_app_status():
    """每个用例前解绑 sse_starlette 的全局 Event

    多个 TestClient 会各自新建事件循环，而 ``AppStatus.should_exit_event`` 是模块级单例，
    跨用例复用会报 "bound to a different event loop"；置空后由下一次请求在新循环里重建。
    """
    try:
        from sse_starlette.sse import AppStatus

        AppStatus.should_exit_event = None
    except Exception:  # pragma: no cover - 未安装/版本差异时忽略
        pass
    yield


@pytest.fixture
def sample_text() -> str:
    return (
        "公司年假政策:员工入职满一年享有 5 天带薪年假;"
        "满三年增加到 10 天;满十年享有 15 天。"
        "请假流程:登录 OA 系统提交申请,直属上级审批后生效。"
        "病假需提供医院开具的证明,连续超过 3 天需 HR 备案。"
        "调休假累计有效期为 6 个月,过期作废。"
    )


@pytest.fixture
def sample_long_text() -> str:
    """生成一段较长的中文文本用于切片测试"""
    paragraphs = []
    for i in range(20):
        paragraphs.append(
            f"第 {i + 1} 段内容。这里描述某个业务流程的细节,"
            f"包含若干步骤和注意事项。每个段落约 60-80 字,"
            f"用于验证切片器在长文本上的分块效果与重叠机制。"
            f"切片应当保持中文语义完整,避免在词中间断开。"
        )
    return "\n\n".join(paragraphs)


@pytest.fixture
def fake_embedder():
    """快速假的嵌入器,避免下载真实模型"""
    from app.core.embedder import BaseEmbedder

    class FakeEmbedder(BaseEmbedder):
        @property
        def dimension(self) -> int:
            return 8

        def embed(self, texts: List[str]) -> List[List[float]]:
            # 简单 hash 投影到 8 维
            results = []
            for t in texts:
                vec = [0.0] * 8
                for i, ch in enumerate(t):
                    vec[i % 8] += (ord(ch) % 100) / 100.0
                # 归一化
                import math

                norm = math.sqrt(sum(v * v for v in vec)) or 1.0
                results.append([v / norm for v in vec])
            return results

        def embed_query(self, text: str) -> List[float]:
            return self.embed([text])[0]

    return FakeEmbedder()


@pytest.fixture
def temp_chroma_path(tmp_path):
    """临时 ChromaDB 路径"""
    p = tmp_path / "chroma"
    p.mkdir()
    yield str(p)
    # 清理
    shutil.rmtree(p, ignore_errors=True)
