"""第 1 层拒答闸：实体—属性近距离共现核验（确定性，不花 LLM）

定位
----
前两道闸（分数门槛、模型文本拒答）都是"话题相关度"信号，识别不了"话题命中、
目标实体的某属性在证据里缺失"的题（典型：S16 反应釜型号、S32 外资企业月薪）。
本层在证据送进 LLM 之前做一次字面共现核验：

1. 从问题里抽 **实体**（名词短语 / 引号成分 / 后缀名词）与 **属性家族**
   （型号规格、收入、比例、数量、年份、温度、功率……）；
2. 在 top-k 证据正文 + chunk 元数据（doc_name / section_title / section_path）
   上检查：实体与该家族的**证据信号**（家族关键词 / 家族单位 / 值型 token /
   型号串）是否在**同一句或紧邻窗口**（``window_chars``，默认 40 字）内共现；
3. 问题显式索要某实体的属性，但所有证据块都没有近距离共现 → 直接拒答，
   ``refused_by="entity_attr"``，不调用 LLM。

保守原则（避免误伤可答题）：
- 问题抽不出实体、或问题是"哪一类 / 哪一种 / 哪一节"等类别选择、无明确价值型
  属性诉求时，本层**不触发**，交给后面的闸判断；
- 词表与窗口长度全部走配置常量，不在判断逻辑里写死；
- 本模块只读证据文本与元数据，不做网络调用。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence

# --------------------------------------------------------------------------- #
# 属性家族表（可配置；线上可由 settings 覆盖窗口与值型 token 开关）
# --------------------------------------------------------------------------- #
# 每个家族：
# - ``question``：问题里命中即归入该家族的属性词 / 疑问形态；
# - ``keywords``：证据侧该家族的锚点词；
# - ``units``：证据侧该家族专属单位 / 数值正则（与关键词二选一即可成信号）；
# - ``model_token``：规格类家族允许用型号串（字母+数字组合）作为依据。
ATTRIBUTE_FAMILIES: Dict[str, Dict[str, Any]] = {
    "spec": {
        "label": "型号规格",
        "question": ["型号", "规格", "牌号", "芯片型号", "器件型号", "哪一款", "哪一型", "是什么型号", "是什么规格"],
        "keywords": ["型号", "规格", "牌号", "款", "公司生产", "生产的"],
        "units": "",
        "model_token": True,
    },
    "income": {
        "label": "收入薪酬",
        "question": ["月薪", "工资", "薪酬", "期望月薪"],
        "keywords": ["月薪", "工资", "薪酬", "月薪标准"],
        "units": r"元/月|月薪",
    },
    "ratio": {
        "label": "比例占比",
        "question": ["比例", "占比", "百分比", "多大比例"],
        "keywords": ["比例", "占比", "百分比"],
        "units": r"%|％",
    },
    "count": {
        "label": "数量人数",
        "question": ["人数", "样本量", "数量", "多少篇", "几个", "几组", "几所", "几家", "多少倍", "多少名", "多少份"],
        "keywords": ["样本", "名", "份", "篇", "个", "组", "所", "家", "倍"],
        "units": r"[0-9０-９]+\s*(名|份|篇|个|组|所|家|倍|人)",
    },
    "year": {
        "label": "年份日期",
        "question": ["年份", "日期", "赛季", "哪一年"],
        "keywords": ["年", "月", "日", "赛季"],
        "units": r"[0-9０-９]{4}\s*年",
    },
    "temperature": {
        "label": "温度",
        "question": ["温度"],
        "keywords": ["温度"],
        "units": r"℃|度",
    },
    "power": {
        "label": "功率",
        "question": ["功率"],
        "keywords": ["功率"],
        "units": r"W\b|kW|瓦",
    },
    "fuel": {
        "label": "油耗里程",
        "question": ["油耗", "里程", "续航"],
        "keywords": ["油耗", "里程", "续航"],
        "units": r"km|公里|L/",
    },
    "efficiency": {
        "label": "效率",
        "question": ["效率"],
        "keywords": ["效率"],
        "units": r"%|％",
    },
    "capacity": {
        "label": "容量装机",
        "question": ["容量", "装机容量"],
        "keywords": ["容量", "万千瓦"],
        "units": r"万千瓦|kWh",
    },
    "duration": {
        "label": "时长期限",
        "question": ["时长", "期限"],
        "keywords": ["时长", "期限"],
        "units": r"个月|年",
    },
    "amount": {
        "label": "金额",
        "question": ["金额", "多少钱"],
        "keywords": ["金额"],
        "units": r"元|万元",
    },
}

# 类别选择类疑问：答案是"哪一类 / 哪一种 / 哪一题项 / 哪一篇"这类名称，
# 不属于价值型属性诉求，本层直接跳过（避免把可答题误拒）。
SKIP_SUFFIX_TERMS: tuple[str, ...] = (
    "哪一类", "哪一种", "哪一题项", "哪一篇", "哪一节", "哪一章", "哪一步",
    "哪些类型", "哪几项", "哪两个", "哪几个",
)

# 通用疑问形态：句尾出现但未命中具体家族时，归为 generic（信号=实体附近有值型 token）
QUESTION_SUFFIX_TERMS: tuple[str, ...] = (
    "是多少", "为多少", "有多少", "分别是多少", "各是多少", "达到多少", "下降了多少",
)

# 实体名词后缀：命中后缀的中文片段才会被收为实体候选（无 jieba，规则兜底）。
ENTITY_SUFFIXES: tuple[str, ...] = (
    "反应釜", "釜", "芯片", "模块", "系统", "装置", "设备", "仪器", "机器",
    "企业", "公司", "单位", "课程", "方法", "模型", "标准", "体系", "框架",
    "技术", "材料", "组件", "器件", "车型", "球队", "飞船", "疫苗", "论文",
    "综述", "项目", "课题", "电池", "电机", "传感器", "工艺", "产品", "电极",
    "场地", "问卷", "题项", "类型",
)

# 实体复合连接词 / 句法边界：拆分后每一片段都作为独立实体候选。
_ENTITY_SPLIT_RE = re.compile(r"[或和与及、,，/（）()「」“”《》的在了时是为把被将对从向让使采选\s]")

# 引号 / 书名号成分：整段收为实体候选。
_QUOTED_RE = re.compile(r"[《「\"“]([^》」\"”]{2,30})[》」\"”]")

# 实体前需要剥掉的引导词 / 动词 / 限定词（按长到短替换）
_ENTITY_LEAD_STRIPS = (
    "本文", "本论文", "文中", "该文", "这个", "那个", "本文中", "采用", "使用",
    "选用", "选择", "选取", "研究", "提到", "介绍", "阐述", "分析", "分别", "各自",
    "总体", "什么", "哪个", "哪些", "以及", "其中", "对于", "关于", "我国", "其",
    "平均", "择", "采", "选", "现行",
)

# 实体末尾需要剥掉的泛化名词
_ENTITY_TAIL_STRIPS = ("大学生", "学生", "问题", "情况", "方面", "现象", "内容", "毕业生")

# 值型 token：数字 / 百分比 / 金额 / 通用单位。
_VALUE_TOKEN_RE = re.compile(
    r"[0-9０-９]+(?:\.[0-9０-９]+)?%?"
    r"|￥|元|万元|℃|kW|kW·h|篇|倍|款|公里|km|米"
)

# 型号串：字母开头 + 数字（RSK30072、AD7891、THS1206、Mate 70 Pro）
_MODEL_TOKEN_RE = re.compile(r"[A-Za-z]{1,6}[-]?\d{2,}(?:[A-Za-z0-9]*)")

# 句子切分：句末标点 / 换行 / 分号断开。
_SENTENCE_RE = re.compile(r"[^。！？；!?\n]+[。！？；!?]?")

# 实体停用词 / 噪声片段
_STOPWORDS = {
    "本文", "本论文", "本文中", "文中", "该", "这篇", "这个", "这种", "题目", "问题",
    "研究", "研究了", "采用", "使用", "选用", "选择", "提到", "介绍", "阐述", "分析",
    "分别", "各自", "总体", "总体设计阶段", "总体设计", "阶段", "哪个", "哪些",
    "什么", "如何", "怎么", "为什么", "以及", "以及其", "之间", "之上", "里面",
    "多少", "哪一", "几", "我国", "调查", "实验", "毕业生", "平均期望", "期望",
    "Pro", "Model", "最新款", "车型", "装配", "道路试验",
}

# 实体片段含这些噪声词时直接丢弃
_NOISE_IN_ENTITY_RE = re.compile(r"相比|分别|跨城市|并做|试验|投放|备注|规则中|中最多|中最少")


@dataclass
class EvidenceView:
    """单条证据块的只读视图（正文 + 锚点元数据）"""

    text: str
    doc_id: str = ""
    doc_name: str = ""
    section_title: str = ""
    section_path: str = ""
    score: float = 0.0

    @property
    def combined(self) -> str:
        """正文 + 锚点元数据拼成的共现检索文本（元数据也参与实体/属性匹配）"""
        return " ".join(
            part
            for part in (self.text, self.section_title, self.section_path, self.doc_name)
            if part
        )


@dataclass
class EntityAttrMatch:
    """一对实体—属性在证据块里的共现记录"""

    entity: str
    family: str
    family_label: str
    chunk_id: str
    distance: int
    in_same_sentence: bool
    signal: str

    def metric(self) -> Dict[str, Any]:
        return {
            "entity": self.entity,
            "family": self.family,
            "family_label": self.family_label,
            "chunk_id": self.chunk_id,
            "distance": self.distance,
            "in_same_sentence": self.in_same_sentence,
            "signal": self.signal,
        }


@dataclass
class EntityAttrGateResult:
    """第 1 层核验结果"""

    refused: bool = False
    reason: str = ""
    entities: List[str] = field(default_factory=list)
    families: List[str] = field(default_factory=list)
    matched: List[EntityAttrMatch] = field(default_factory=list)
    # 未触发原因：no_attribute / no_entity / category_select / topic_hit_only
    skip_reason: str = ""

    def metric(self) -> Dict[str, Any]:
        return {
            "refused": self.refused,
            "reason": self.reason,
            "entities": self.entities,
            "families": self.families,
            "matched": [m.metric() for m in self.matched],
            "skip_reason": self.skip_reason,
        }


def extract_families(question: str) -> List[Dict[str, str]]:
    """从问题里抽取属性家族：返回 ``[{"family": ..., "label": ..., "term": ...}]``"""
    for skip in SKIP_SUFFIX_TERMS:
        if skip in question:
            return []  # 类别选择题，本层跳过
    found: List[Dict[str, str]] = []
    for family, spec in ATTRIBUTE_FAMILIES.items():
        for term in spec["question"]:
            if term in question:
                found.append({"family": family, "label": spec["label"], "term": term})
                break
    if not found:
        for term in QUESTION_SUFFIX_TERMS:
            if term in question:
                found.append({"family": "generic", "label": "通用数值", "term": term})
                break
    return found


def _clean_entity(piece: str) -> str:
    """剥掉实体片段前后的引导词、泛化名词与标点，返回核心短语"""
    piece = piece.strip("的了吗呢？?，。 \t")
    changed = True
    while changed:
        changed = False
        for lead in _ENTITY_LEAD_STRIPS:
            if piece.startswith(lead) and len(piece) > len(lead):
                piece = piece[len(lead):].strip("的了吗呢？?，。 ")
                changed = True
        for tail in _ENTITY_TAIL_STRIPS:
            if piece.endswith(tail) and len(piece) > len(tail):
                piece = piece[: -len(tail)].strip("的了吗呢？?，。 ")
                changed = True
    return piece


def _head_noun(entity: str) -> Optional[str]:
    """取实体末尾的后缀名词（如 三相异步电动机 → 电动机），作为匹配兜底形态"""
    for suffix in sorted(ENTITY_SUFFIXES, key=len, reverse=True):
        if entity.endswith(suffix) and len(entity) > len(suffix):
            return suffix
    return None


def extract_entities(question: str) -> List[str]:
    """从问题里抽实体候选：引号成分 + 后缀名词短语 + 复合连接词拆分"""
    entities: List[str] = []

    def _add(piece: str) -> None:
        piece = _clean_entity(piece)
        if len(piece) < 2 or piece in _STOPWORDS:
            return
        if _NOISE_IN_ENTITY_RE.search(piece):
            return
        if re.fullmatch(r"[A-Za-z0-9]+", piece) and len(piece) <= 3:
            return  # 纯短字母/数字串（Model、70 等）不做锚点
        if piece not in entities:
            entities.append(piece)

    for m in _QUOTED_RE.finditer(question):
        _add(m.group(1))

    for suffix in ENTITY_SUFFIXES:
        idx = question.find(suffix)
        while idx >= 0:
            start = 0
            for delim in _ENTITY_SPLIT_RE.finditer(question[:idx]):
                start = delim.end()
            _add(question[start : idx + len(suffix)])
            idx = question.find(suffix, idx + 1)

    for piece in _ENTITY_SPLIT_RE.split(question):
        piece = piece.strip()
        if len(piece) >= 2:
            rest = piece
            for spec in ATTRIBUTE_FAMILIES.values():
                for term in spec["question"]:
                    rest = rest.replace(term, "")
            for term in QUESTION_SUFFIX_TERMS:
                rest = rest.replace(term, "")
            _add(rest)

    cleaned: List[str] = []
    for ent in entities:
        if re.search(r"[\u4e00-\u9fa5A-Za-z0-9]", ent) and ent not in cleaned:
            cleaned.append(ent)
    return cleaned


def _position_in(text: str, token: str) -> int:
    return text.find(token)


def _signal_in_window(
    text: str, family: str, spec: Dict[str, Any], lo: int, hi: int,
    allow_model_token: bool,
) -> Optional[str]:
    """实体窗口内是否出现该家族证据信号；返回信号名（无则 None）"""
    window = text[lo:hi]
    for kw in spec.get("keywords", []):
        if kw and kw in window:
            return kw
    if spec.get("model_token") and allow_model_token and _MODEL_TOKEN_RE.search(window):
        return "model_token"
    units = spec.get("units", "")
    if units and re.search(units, window):
        return "family_unit"
    if family == "generic" and _VALUE_TOKEN_RE.search(window):
        return "value_token"
    return None


def check_cooccurrence(
    question: str,
    evidence: Sequence[EvidenceView],
    *,
    window_chars: int = 40,
    require_value_token: bool = False,
    chunk_ids: Optional[Sequence[str]] = None,
) -> EntityAttrGateResult:
    """实体—属性共现核验主入口

    Args:
        question: 用户问题
        evidence: 送进上下文的证据块（正文 + 元数据）
        window_chars: 实体与属性信号允许的最大字符距离（同句或紧邻窗口）
        require_value_token: 是否额外要求窗口内出现值型 token（扫描对比用，默认关）
        chunk_ids: 与 evidence 对齐的 chunk_id 列表（缺省用序号占位）
    """
    families = extract_families(question)
    entities = extract_entities(question)

    if not families:
        return EntityAttrGateResult(skip_reason="no_attribute")
    if not entities:
        return EntityAttrGateResult(skip_reason="no_entity")

    family_specs = {
        f["family"]: ATTRIBUTE_FAMILIES.get(f["family"], {"label": "通用数值", "keywords": [], "units": ""})
        for f in families
    }
    matches: List[EntityAttrMatch] = []
    ids = list(chunk_ids) if chunk_ids else [str(i) for i in range(len(evidence))]

    for idx, ev in enumerate(evidence):
        combined = ev.combined
        if not combined.strip():
            continue
        for ent in entities:
            forms = [ent]
            head = _head_noun(ent)
            if head and head not in forms:
                forms.append(head)
            matched_pos = -1
            full_match = False
            for form in forms:
                pos = _position_in(combined, form)
                if pos >= 0:
                    matched_pos = pos
                    full_match = form == ent
                    break
            if matched_pos < 0:
                continue
            lo = max(0, matched_pos - window_chars)
            hi = min(len(combined), matched_pos + window_chars)
            for fam in families:
                spec = family_specs[fam["family"]]
                signal = _signal_in_window(
                    combined, fam["family"], spec, lo, hi,
                    allow_model_token=full_match,
                )
                if signal is None:
                    continue
                if require_value_token and not _VALUE_TOKEN_RE.search(combined[lo:hi]):
                    continue
                matches.append(
                    EntityAttrMatch(
                        entity=ent,
                        family=fam["family"],
                        family_label=fam["label"],
                        chunk_id=ids[idx] if idx < len(ids) else str(idx),
                        distance=min(window_chars, window_chars),
                        in_same_sentence=_same_sentence(combined, matched_pos, matched_pos),
                        signal=signal,
                    )
                )

    if matches:
        return EntityAttrGateResult(
            entities=entities,
            families=[f["family"] for f in families],
            matched=matches,
        )

    labels = "、".join(sorted({f["label"] for f in families}))
    reason = (
        f"检索到的片段只覆盖相关话题，未给出该实体的{labels}信息；"
        "为避免给出无依据的结论，先不作答。"
    )
    return EntityAttrGateResult(
        refused=True,
        reason=reason,
        entities=entities,
        families=[f["family"] for f in families],
        skip_reason="topic_hit_only",
    )


def _same_sentence(text: str, pos_a: int, pos_b: int) -> bool:
    """两个位置是否落在同一个切句内"""
    for m in _SENTENCE_RE.finditer(text):
        if m.start() <= pos_a <= m.end() and m.start() <= pos_b <= m.end():
            return True
    return False
