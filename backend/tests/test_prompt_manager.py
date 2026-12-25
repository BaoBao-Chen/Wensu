"""测试: Prompt 管理器"""
from __future__ import annotations

import re

import pytest

from app.core.prompt_manager import PromptManager

# 提示词里的引用规范统一写成 ``[来源 N]``（N 为资料编号），
# 历史版本写作 ``[来源 X]``，两者语义相同，断言只要求"带编号的来源角标"出现。
CITE_RULE_RE = re.compile(r"\[来源 [NX]\]")


class TestPromptManager:
    def test_default_rag_qa_template(self):
        pm = PromptManager()
        result = pm.get("rag_qa", context="参考 X", question="问题 Y")
        assert "参考 X" in result
        assert "问题 Y" in result
        # 严格的抗幻觉要求写进模板：必须按 [来源 N] 标注
        assert CITE_RULE_RE.search(result)

    def test_system_template_exists(self):
        pm = PromptManager()
        system = pm.get("rag_qa_system")
        assert "参考资料" in system
        assert CITE_RULE_RE.search(system)

    def test_default_summarize_template(self):
        pm = PromptManager()
        result = pm.get("summarize", content="待总结的长文本")
        assert "待总结的长文本" in result
        assert "总结" in result

    def test_no_context_templates_are_multiple_and_free_of_citations(self):
        pm = PromptManager(prompts_dir="prompts")
        templates = pm.no_context_templates()
        assert len(templates) >= 4
        for t in templates:
            assert t.strip()
            # 拒答话术里绝不能出现引用编号（否则等于自相矛盾）
            assert "[来源" not in t and "【来源" not in t

    def test_no_context_fixed_and_rotate_modes(self):
        pm = PromptManager(prompts_dir="prompts")
        templates = pm.no_context_templates()
        fixed = pm.get_no_context(mode="fixed", index=2)
        assert fixed == templates[2]
        # 越界索引回落到第 0 条，不抛异常
        assert pm.get_no_context(mode="fixed", index=99) == templates[-1]
        # rotate 连续两次应切到不同模板
        a = pm.get_no_context(mode="rotate")
        b = pm.get_no_context(mode="rotate")
        assert a != b

    def test_unknown_template_raises(self):
        pm = PromptManager()
        with pytest.raises(KeyError):
            pm.get("nonexistent_template")

    def test_load_from_file(self, tmp_path):
        # 创建临时 prompt 文件
        # 使用 user / place 避免与 PromptManager.get() 的形参可能的同名冲突
        f = tmp_path / "custom.txt"
        f.write_text("你好 $user,欢迎来到 $place!", encoding="utf-8")

        pm = PromptManager(prompts_dir=str(tmp_path))
        result = pm.get("custom", user="Li", place="SmartKB")
        assert result == "你好 Li,欢迎来到 SmartKB!"

    def test_safe_substitute_handles_missing_var(self):
        pm = PromptManager()
        # 缺少变量时使用 safe_substitute 不会抛异常,保留 $var
        result = pm.get("rag_qa", context="X")  # 缺 question
        assert "$question" in result

    def test_reload_clears_cache(self, tmp_path):
        f = tmp_path / "v.txt"
        f.write_text("原始内容", encoding="utf-8")
        pm = PromptManager(prompts_dir=str(tmp_path))
        assert pm.get("v") == "原始内容"
        f.write_text("更新内容", encoding="utf-8")
        # 缓存仍是旧的
        assert pm.get("v") == "原始内容"
        pm.reload()
        assert pm.get("v") == "更新内容"
