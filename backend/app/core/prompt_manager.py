"""Prompt 模板管理 - 集中管理所有 prompt,便于版本控制和 A/B 测试"""
from __future__ import annotations

import random
import re
from pathlib import Path
from string import Template
from typing import Dict, List, Optional

from app.utils.logger import logger


class PromptManager:
    """Prompt 模板管理器"""

    DEFAULT_RAG_QA_SYSTEM = (
        "你是一个严谨的文档问答助手，只能依据【参考资料】作答；"
        "资料中没有的信息不要写。引用必须写成带编号的角标 `[来源 N]`，N 是 `[资料 N]` 里的资料号；"
        "`[来源]` 这种不带编号的角标无效。没有出处的句子不要带角标。"
        "资料不足时直接说明无法回答。"
    )

    DEFAULT_RAG_QA = """【参考资料】
$context

【用户问题】
$question

【回答】请严格依据上面的参考资料作答。每个结论后用带编号的角标标注，格式 `[来源 N]`，
N 必须是上面 `[资料 N]` 中真实存在的资料号；`[来源]` 这种不带编号的角标无效，不要写。
没有出处的句子不要带角标，也不要写资料里没有的结论；资料不足时直接说明无法回答。"""

    DEFAULT_SUMMARIZE = """请用中文总结下面的内容,要求:
- 保留核心要点
- 输出 3-5 条 bullet 形式
- 每条不超过 30 字

【内容】
$content

【总结】"""

    DEFAULT_NO_CONTEXT = (
        "抱歉，我在已上传的文档里没有找到能支撑这个问题的内容。"
        "你可以换一种问法，或补充一份相关材料后再问我，我不想只凭猜测给你答案。"
    )

    # 多套拒答话术之间的分隔线（prompts/no_context.txt 里用 --- 分段）
    TEMPLATE_SEPARATOR = re.compile(r"^\s*-{3,}\s*$", re.MULTILINE)

    def __init__(self, prompts_dir: Optional[str] = None):
        self.prompts_dir = Path(prompts_dir) if prompts_dir else None
        self._cache: Dict[str, str] = {}
        self._rotate_cursor = 0

    def get(self, template_name: str, **variables) -> str:
        """获取模板并填充变量

        参数命名 ``template_name`` 而非 ``name``,避免与 ``**variables`` 中的
        ``name`` 关键字冲突。
        """
        template_str = self._load(template_name)
        try:
            return Template(template_str).safe_substitute(**variables)
        except Exception as exc:
            logger.warning(f"模板替换失败 {template_name}: {exc}, 返回原文")
            return template_str

    # ---- 拒答话术（多模板）----
    def no_context_templates(self) -> List[str]:
        """返回所有拒答模板（prompts/no_context.txt 中按 --- 分段）"""
        raw = self._load("no_context")
        parts = [self.TEMPLATE_SEPARATOR.sub("\n", p).strip() for p in self.TEMPLATE_SEPARATOR.split(raw)]
        parts = [p for p in parts if p]
        return parts or [self.DEFAULT_NO_CONTEXT]

    def get_no_context(
        self,
        question: str = "",
        mode: str = "rotate",
        index: int = 0,
    ) -> str:
        """按模式取一条拒答话术

        - ``rotate``：按进程内游标轮换，避免每次回复一模一样
        - ``fixed``：固定使用第 ``index`` 条（越界则取第 0 条）
        - ``random``：随机挑一条
        """
        templates = self.no_context_templates()
        if mode == "fixed":
            picked = templates[min(max(index, 0), len(templates) - 1)]
        elif mode == "random":
            picked = random.choice(templates)
        else:
            picked = templates[self._rotate_cursor % len(templates)]
            self._rotate_cursor += 1

        try:
            return Template(picked).safe_substitute(question=question)
        except Exception:  # pragma: no cover - 模板里出现非法 $
            return picked

    def _load(self, key: str) -> str:
        if key in self._cache:
            return self._cache[key]

        if self.prompts_dir and self.prompts_dir.exists():
            for ext in [".txt", ".md", ".tmpl"]:
                fp = self.prompts_dir / f"{key}{ext}"
                if fp.exists():
                    content = fp.read_text(encoding="utf-8")
                    self._cache[key] = content
                    logger.debug(f"加载 prompt 模板 (文件): {key}")
                    return content

        defaults = {
            "rag_qa": self.DEFAULT_RAG_QA,
            "rag_qa_system": self.DEFAULT_RAG_QA_SYSTEM,
            "summarize": self.DEFAULT_SUMMARIZE,
            "no_context": self.DEFAULT_NO_CONTEXT,
        }
        if key in defaults:
            self._cache[key] = defaults[key]
            logger.debug(f"使用内置 prompt 模板: {key}")
            return defaults[key]

        raise KeyError(f"未找到 prompt 模板: {key}")

    def reload(self):
        self._cache.clear()
