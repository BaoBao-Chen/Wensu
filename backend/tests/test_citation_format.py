"""`[来源]` / `[来源 N]` 角标处理用例（提示词 + 校验器兜底）

两个失败模式必须锁死：
1. **不带编号的角标**（``[来源]``）：前端无法跳转，校验器直接剥掉，且计入 `bare_citations_stripped`；
2. **越界编号**（资料只有 4 条却写 ``[来源 9]``）：沿用原逻辑剥掉整个角标。
合法角标必须原样保留。
"""
from __future__ import annotations

from app.core.answer_verifier import AnswerVerifier, strip_citation_markers
from app.core.prompt_manager import PromptManager


class TestBareCitation:
    def test_bare_bracket_stripped(self):
        verifier = AnswerVerifier()
        res = verifier.verify(
            "样本量为 320 份[来源]，覆盖三所院校[来源 2]。",
            citations=[{"index": 1, "text": "样本量为 320 份，覆盖三所院校。"}, {"index": 2, "text": "样本量为 320 份，覆盖三所院校。"}],
        )
        assert "[来源]" not in res.answer
        assert "[来源 2]" in res.answer
        assert res.bare_citations_stripped == 1
        assert "bare_citations_stripped" in res.notes

    def test_fullwidth_bare_bracket_stripped(self):
        verifier = AnswerVerifier()
        res = verifier.verify(
            "该方法出自第二章【资料】。", citations=[{"text": "该方法出自第二章。"}]
        )
        assert "【资料】" not in res.answer
        assert res.bare_citations_stripped == 1

    def test_numbered_citation_kept(self):
        verifier = AnswerVerifier()
        res = verifier.verify(
            "样本量 320 份[来源 1]。", citations=[{"index": 1, "text": "样本量 320 份。"}]
        )
        assert res.answer == "样本量 320 份[来源 1]。"
        assert res.bare_citations_stripped == 0
        assert res.citation_indices == [1]

    def test_out_of_range_number_still_stripped(self):
        verifier = AnswerVerifier()
        res = verifier.verify(
            "结论如此[来源 9]。", citations=[{"index": 1, "text": "结论如此。"}]
        )
        assert "[来源 9]" not in res.answer
        assert res.invalid_indices == [9]
        assert res.stripped_citations == 1

    def test_mixed_bare_and_valid(self):
        verifier = AnswerVerifier()
        res = verifier.verify(
            "甲[来源][来源 1]乙[来源]。",
            citations=[{"index": 1, "text": "甲 乙"}],
        )
        assert res.answer.count("[来源]") == 0
        assert res.bare_citations_stripped == 2
        assert res.citation_indices == [1]

    def test_strip_helper_unchanged(self):
        text, indices = strip_citation_markers("甲[来源 2]乙[来源]")
        assert indices == [2]
        # 辅助函数只处理带编号角标；裸角标由校验器负责
        assert "[来源 2]" not in text


class TestPromptWording:
    def test_prompt_forbids_bare_bracket(self):
        pm = PromptManager()
        user = pm.get("rag_qa", context="[资料 1] 内容", question="问什么")
        system = pm.get("rag_qa_system")
        for text in (user, system):
            assert "[来源 N]" in text
            assert "[资料 N]" in text or "资料号" in text
        assert "无效" in user

    def test_prompt_file_matches_default(self):
        """prompts/rag_qa.txt 与内置默认值口径一致（避免两套说法打架）。"""
        from pathlib import Path

        prompts_dir = Path(__file__).resolve().parents[1] / "prompts"
        if not (prompts_dir / "rag_qa.txt").exists():
            return
        file_text = (prompts_dir / "rag_qa.txt").read_text(encoding="utf-8")
        assert "角标" in file_text and "[来源 N]" in file_text