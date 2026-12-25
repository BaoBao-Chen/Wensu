"""答案校验器 - 抗幻觉最后一道闸

三件事：
1. **引用编号合法性**：答案里的 ``[来源 X]`` 必须是本次上下文里真实存在的编号，
   非法编号从答案中剥离并记录（不静默放过）；
2. **支撑度**：答案正文与所引用片段之间的字面重合度，用来发现"引用挂羊头卖狗肉"；
3. **数字核对**：答案里出现的数字若在所有引用片段中都找不到，单独记为
   ``unsupported_claims``（论文里作为幻觉观测指标）。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

# [来源 1] / 【来源1】 / [资料 2] 都接受，只取编号
CITATION_RE = re.compile(r"[\[【]\s*(?:来源|资料|reference|ref)\s*[::]?\s*(\d{1,3})\s*[\]】]", re.I)
# 不带编号的角标（``[来源]`` / ``【资料】``）：模型偶发的无效引用，前端无法跳转，直接剥掉。
# 提示词侧已用 few-shot 明令禁止，这里再做一层确定性兜底 —— 不依赖模型是否听话。
BARE_CITATION_RE = re.compile(
    r"[\[【]\s*(?:来源|资料|reference|ref)\s*[::]?\s*[\]】]", re.I
)
NUMBER_RE = re.compile(r"\d+(?:\.\d+)?")

# 支撑度阈值：答案正文的字面二元组有多大比例能在引用片段里找到
DEFAULT_MIN_SUPPORT = 0.35
# 单句支撑阈值：一句答案的二元组被引用片段覆盖到该比例以上，即判该句有依据
DEFAULT_SENTENCE_SUPPORT = 0.15

# 句子切分：按句末标点 / 换行断开（标点保留在句尾）
_SENTENCE_RE = re.compile(r"[^。！？；!?\n]+[。！？；!?]?")


@dataclass
class VerificationResult:
    """一次校验的结果"""

    passed: bool
    citation_indices: List[int] = field(default_factory=list)
    invalid_indices: List[int] = field(default_factory=list)
    stripped_citations: int = 0
    bare_citations_stripped: int = 0
    support_score: float = 0.0
    unsupported_claims: List[str] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)
    answer: str = ""  # 清洗后的答案（非法引用已被剥离）
    # 阶段2：逐句支撑率——能定位到被引 chunk 原文的句子数 / 总句子数
    supported_claim_ratio: float = 0.0
    unsupported_sentences: List[str] = field(default_factory=list)

    def metric(self) -> Dict[str, Any]:
        return {
            "passed": self.passed,
            "citation_indices": self.citation_indices,
            "invalid_indices": self.invalid_indices,
            "stripped_citations": self.stripped_citations,
            "bare_citations_stripped": self.bare_citations_stripped,
            "support_score": round(self.support_score, 3),
            "supported_claim_ratio": round(self.supported_claim_ratio, 3),
            "unsupported_claims": self.unsupported_claims,
            "unsupported_sentences": self.unsupported_sentences,
            "notes": self.notes,
        }


def _bigrams(text: str) -> set:
    clean = re.sub(r"[\s\u3000，。、；：？！（）()【】\[\]“”\"'·—…]+", "", text)
    return {clean[i : i + 2] for i in range(len(clean) - 1)}


class AnswerVerifier:
    """答案校验器

    Args:
        min_support: 支撑度阈值，低于该值记为 ``low_support``
        enforce_citations: 有证据时答案必须至少含一个合法引用，否则记 ``no_citation``
    """

    def __init__(
        self,
        min_support: float = DEFAULT_MIN_SUPPORT,
        enforce_citations: bool = True,
    ):
        self.min_support = min_support
        self.enforce_citations = enforce_citations

    def verify(
        self,
        answer: str,
        citations: Sequence[Dict[str, Any]],
        evidence_texts: Optional[Sequence[str]] = None,
    ) -> VerificationResult:
        """校验答案

        Args:
            answer: LLM 原始答案
            citations: 本次送进上下文的片段（每项至少含 ``index`` 与正文）
            evidence_texts: 片段正文列表；缺省时从 citations 里取 ``text``/``text_snippet``
        """
        available = [int(c["index"]) for c in citations if "index" in c]
        texts = list(evidence_texts or [])
        if not texts:
            texts = [
                str(c.get("text") or c.get("text_snippet") or "") for c in citations
            ]

        result = VerificationResult(passed=True, answer=answer or "")

        # 0) 先剥掉不带编号的角标（无信息量、前端无法跳转），再按编号校验
        raw_answer = answer or ""
        result.bare_citations_stripped = len(BARE_CITATION_RE.findall(raw_answer))
        if result.bare_citations_stripped:
            raw_answer = BARE_CITATION_RE.sub("", raw_answer)
            result.notes.append("bare_citations_stripped")

        # 1) 引用编号合法性
        def _replace(match: re.Match) -> str:
            idx = int(match.group(1))
            if idx in available:
                return match.group(0)
            result.invalid_indices.append(idx)
            result.stripped_citations += 1
            return ""

        cleaned = CITATION_RE.sub(_replace, raw_answer)
        cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
        # 剥离后可能留下"依据。"这种断句，压掉多余空白行
        cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
        result.answer = cleaned

        for idx in CITATION_RE.findall(raw_answer):
            if int(idx) in available:
                result.citation_indices.append(int(idx))
        result.citation_indices = sorted(set(result.citation_indices))
        result.invalid_indices = sorted(set(result.invalid_indices))

        if result.invalid_indices:
            result.notes.append("invalid_citations_stripped")
        if available and not result.citation_indices and self.enforce_citations:
            result.passed = False
            result.notes.append("no_citation")

        # 2) 支撑度：答案正文 vs 被引用片段
        body = CITATION_RE.sub("", cleaned)
        cited_texts = [
            texts[i - 1]
            for i in result.citation_indices
            if 0 <= i - 1 < len(texts)
        ] or texts
        result.support_score = self._support(body, cited_texts)
        if result.citation_indices and result.support_score < self.min_support:
            result.passed = False
            result.notes.append("low_support")

        # 2.1) 逐句支撑：一句话是否能在被引片段里找到依据（二元组重合 + 句内数字可溯源）
        result.supported_claim_ratio, result.unsupported_sentences = self._sentence_support(
            body, cited_texts
        )

        # 3) 数字核对：答案里的数字是否出现在任一引用片段（含其锚点信息）中
        if body.strip():
            pool_parts = list(cited_texts)
            # 锚点信息也算"有依据"：文档编号、章节号、页码常被答案自然引用
            for idx in result.citation_indices or available:
                if not (0 <= idx - 1 < len(citations)):
                    continue
                cit = citations[idx - 1]
                for key in ("doc_id", "section_path", "section_title", "page_start", "source"):
                    value = cit.get(key)
                    if value not in (None, ""):
                        pool_parts.append(str(value))
            pool = " ".join(pool_parts)
            missing = [
                num
                for num in set(NUMBER_RE.findall(body))
                if num not in pool and len(num) > 1
            ]
            if missing:
                result.unsupported_claims = sorted(missing)
                result.notes.append("unsupported_claims")

        return result

    @staticmethod
    def _support(answer: str, texts: Iterable[str]) -> float:
        """答案字面二元组被引用片段覆盖的比例（0~1）"""
        ans_grams = _bigrams(answer)
        if not ans_grams:
            return 0.0
        pool = set()
        for text in texts:
            pool |= _bigrams(text)
        if not pool:
            return 0.0
        return len(ans_grams & pool) / len(ans_grams)

    @classmethod
    def _sentence_support(
        cls, body: str, texts: Sequence[str], sentence_min: float = DEFAULT_SENTENCE_SUPPORT
    ) -> Tuple[float, List[str]]:
        """逐句核验：返回 ``(支撑率, 未被支撑的句子原文)``

        一句判为"有依据"需同时满足：
        - 二元组重合度 ≥ ``sentence_min``（话题/措辞能在原文找到）；
        - 句内出现的数字都能在被引片段（含锚点）里找到。
        空句不计入分母；答案为空时支撑率记 0.0。
        """
        pool_grams: set = set()
        pool_text_parts: List[str] = []
        for text in texts:
            pool_grams |= _bigrams(text)
            pool_text_parts.append(str(text))
        pool_text = " ".join(pool_text_parts)

        sentences = [s.strip() for s in _SENTENCE_RE.findall(body or "") if s.strip()]
        if not sentences:
            return 0.0, []

        unsupported: List[str] = []
        supported = 0
        for sent in sentences:
            grams = _bigrams(sent)
            nums = [n for n in NUMBER_RE.findall(sent) if len(n) > 1]
            nums_ok = all(n in pool_text for n in nums)
            overlap = len(grams & pool_grams) / len(grams) if grams else 0.0
            if grams and overlap >= sentence_min and nums_ok:
                supported += 1
            else:
                unsupported.append(sent[:80])
        ratio = supported / len(sentences)
        return round(ratio, 3), unsupported


def strip_citation_markers(text: str) -> Tuple[str, List[int]]:
    """工具函数：去掉所有引用编号并返回被去掉的编号（用于话术自检）"""
    indices = [int(i) for i in CITATION_RE.findall(text or "")]
    return CITATION_RE.sub("", text or ""), indices