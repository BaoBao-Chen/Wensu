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
