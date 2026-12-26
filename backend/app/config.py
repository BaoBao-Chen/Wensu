"""统一配置管理 - 基于 Pydantic Settings,从 .env / 环境变量读取"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Dict, List, Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """应用全局配置"""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # ---- LLM 配置 ----
    llm_api_key: str = Field(default="sk-mock-key", description="LLM API 密钥")
    llm_base_url: str = Field(
        default="https://api.deepseek.com/v1",
        description="LLM API 基础地址 (兼容 OpenAI 协议)",
    )
    llm_model: str = Field(default="deepseek-chat", description="LLM 模型名")
    llm_temperature: float = Field(default=0.3, ge=0.0, le=2.0)
    llm_max_tokens: int = Field(default=2000, gt=0)

    # ---- 嵌入模型配置 (仅云端 SiliconFlow,不提供本地模型回退) ----
    embedding_provider: Literal["siliconflow"] = Field(
        default="siliconflow",
        description="嵌入服务商,当前仅支持 siliconflow",
    )
    embedding_model: str = Field(
        default="Pro/BAAI/bge-m3",
        description="SiliconFlow 嵌入模型名（BGE 系列，由毕设技术要求指定）",
    )
    embedding_dimension: int = Field(default=1024, gt=0, description="嵌入向量维度")
    embedding_base_url: str = Field(
        default="https://api.siliconflow.cn/v1",
        description="SiliconFlow OpenAI 兼容接口基础地址",
    )
    # repr=False: 密钥不进入配置对象的 repr / 日志 / 错误信息
    embedding_api_key: str = Field(default="", repr=False, description="SiliconFlow API 密钥")
    embedding_batch_size: int = Field(
        default=32, gt=0, description="单次嵌入请求的最大文本条数"
    )
    embedding_timeout_seconds: float = Field(
        default=60.0, gt=0.0, description="嵌入请求超时时间(秒)"
    )
    embedding_max_retries: int = Field(
        default=2, ge=0, description="嵌入请求失败后的最大重试次数"
    )

    # ---- 向量库 ----
    vector_db_path: str = Field(default="./data/chroma_db")
    # v2 真实学位论文库；旧库 thesis_bge_m3 保留作回退，不删除
    default_collection: str = Field(default="thesis_v2_bge_m3")

    # ---- 文档处理 ----
    upload_dir: str = Field(default="./data/uploads")
    corpus_dir: str = Field(
        default="./data/corpus/theses",
        description=(
            "真实语料目录：批量导入的原始 PDF 存放处。`/api/documents/{id}/file` 在上传目录"
            "找不到文件时会从这里兜底取，避免为演示复制几十 MB 文件。"
        ),
    )
    ocr_dir: str = Field(
        default="./data/ocr",
        description=(
            "扫描件 OCR 产物根目录：``<ocr_dir>/<doc_id>/page_XXXX.md``（1-based 物理页）。"
            "OCR 是**离线一次性数据准备**（云端 PaddleOCR-VL Job API），在线服务只读本地"
            "已落盘产物，不进在线链路、断网也能跑。目录不存在时扫描件仍按 needs_ocr 处理。"
        ),
    )
    chunk_size: int = Field(default=500, gt=0)
    chunk_overlap: int = Field(default=50, ge=0)
    # 切块策略：section_tree_v2（章节树贪心打包，默认）/ section_window_v1（旧滑动窗口回退）
    chunk_strategy: Literal["section_tree_v2", "section_window_v1"] = Field(
        default="section_tree_v2"
    )
    max_upload_size_mb: int = Field(default=50, gt=0)

    # ---- 检索配置 ----
    retrieval_top_k: int = Field(default=20, gt=0, description="向量召回候选数（重排前）")
    rerank_top_k: int = Field(default=6, gt=0, description="重排后保留条数")
    similarity_threshold: float = Field(default=0.3, ge=0.0, le=1.0)
    evidence_min_score: float = Field(
        default=0.30,
        ge=0.0,
        le=1.0,
        description="硬证据门槛：重排得分低于该值的片段不送 LLM，低于门槛即拒答；"
        "2026-12-25 真实语料评测标定（82 可答 / 22 不可答），0.30 下 gold 进 prompt 0.8293、"
        "不可答门槛拒答率仍为 1.0，可答门槛误拒 0.0244",
    )
    # 分分支证据门槛：``{branch: 门槛值}``，空 dict = 全部走统一 ``evidence_min_score``。
    # 评测结论：分数层分分支无收益（见实测报告），默认保持空，避免对小样本分支过拟合。
    evidence_min_score_by_branch: Dict[str, float] = Field(
        default_factory=dict,
        description="按文档分支（text_layer/journal/ocr_markdown）覆盖证据门槛；空 = 统一阈值",
    )

    # ---- 阶段2：答案级支撑闸（生成后）----
    # 总开关默认关闭：不静默改变线上默认行为；标定达标后可显式打开。
    answer_support_gate_enabled: bool = Field(
        default=False,
        description="生成后答案级支撑闸：话题命中但断言定位不到原文时改判拒答；默认关闭",
    )
    supported_claim_min_ratio: float = Field(
        default=0.35,
        ge=0.0,
        le=1.0,
        description="支撑闸阈值：逐句支撑率低于该值判为支撑不足；取值由真实生成结果标定",
    )
    support_reject_on_unsupported_numbers: bool = Field(
        default=True,
        description="支撑闸是否把「答案含无法溯源的具体数值」也计为支撑不足",
    )

    # ---- 第 1 层：实体—属性共现闸（生成前，确定性，不调 LLM）----
    # 总开关默认关闭：不静默改变线上默认行为；标定达标后显式打开。
    entity_attr_gate_enabled: bool = Field(
        default=False,
        description="实体-属性近距离共现核验：问题索要的属性在证据中无共现时直接拒答；默认关闭",
    )
    entity_attr_window_chars: int = Field(
        default=40,
        ge=5,
        le=200,
        description="实体与属性允许的最大字符距离（同句或紧邻窗口），超出则视为未共现",
    )
    entity_attr_require_value_token: bool = Field(
        default=False,
        description="共现核验是否要求属性附近出现值型 token（数字/百分比/金额/型号串）",
    )

    # ---- 第 2 层：原子 claim 逐条支撑核验（生成后，调 LLM 结构化判定）----
    claim_verify_enabled: bool = Field(
        default=False,
        description="答案拆成原子 claim 逐条判定 supported/partial/unsupported；默认关闭",
    )
    claim_min_supported_ratio: float = Field(
        default=0.66,
        ge=0.0,
        le=1.0,
        description="claim 支撑率阈值：supported=1 / partial=0.5 / unsupported=0，低于该值判支撑不足",
    )
    claim_reject_on_unsupported: bool = Field(
        default=True,
        description="claim 闸是否把「存在 unsupported 原子 claim」也计为支撑不足",
    )

    # ---- 重排（SiliconFlow /v1/rerank）----
    rerank_enabled: bool = Field(default=True, description="是否启用语义重排")
    rerank_model: str = Field(
        default="Qwen/Qwen3-Reranker-8B", description="重排模型名"
    )
    rerank_base_url: str = Field(
        default="https://api.siliconflow.cn/v1", description="重排接口基础地址"
    )
    # 留空则复用 EMBEDDING_API_KEY；repr=False 保证密钥不进日志
    rerank_api_key: str = Field(
        default="", repr=False, description="重排 API 密钥（留空复用嵌入密钥）"
    )
    rerank_timeout_seconds: float = Field(
        default=8.0, gt=0.0, description="重排请求超时（秒），超时即降级"
    )
    rerank_max_retries: int = Field(
        default=0, ge=0, description="重排请求重试次数；默认不重试，直接降级"
    )
    rerank_include_section_path: bool = Field(
        default=True,
        description="送重排时拼接章节路径前缀，缓解同文档候选区分度不足",
    )
    # ---- P7-rerank 工程优化（默认值保持线上现状，关闭即等价旧行为）----
    rerank_max_chars_per_doc: int = Field(
        default=0, ge=0, description="P7-rerank: 单条文档送重排前截断字符数，0=不截断"
    )
    rerank_batch_size: int = Field(
        default=0, ge=0, description="P7-rerank: 单请求文档条数，0=同一题候选一批送完"
    )
    rerank_concurrency: int = Field(
        default=1, ge=1, le=16, description="P7-rerank: 分批并发线程数，1=串行"
    )

    # ---- 编排 ----
    langchain_enabled: bool = Field(
        default=True, description="是否启用 LangChain LCEL 编排（关闭则走旧链路）"
    )

    # ---- 拒答话术 ----
    no_context_template_mode: Literal["rotate", "fixed", "random"] = Field(
        default="rotate",
        description="拒答话术选择方式：rotate 轮换 / fixed 固定 index / random 随机",
    )
    no_context_template_index: int = Field(
        default=0, ge=0, description="NO_CONTEXT_TEMPLATE_MODE=fixed 时使用的模板序号"
    )

    # ---- 服务配置 ----
    api_host: str = Field(default="0.0.0.0")
    api_port: int = Field(default=8000)
    frontend_port: int = Field(default=8501)
    frontend_dist_dir: str = Field(
        default="../frontend/dist",
        description=(
            "前端构建产物目录（相对 backend 工作目录）。存在 index.html 时由 FastAPI "
            "单端口托管 SPA；不存在则跳过，开发期仍走 Vite。"
        ),
    )
    log_level: str = Field(default="INFO")

    # ---- 持久化（阶段3：总结缓存 / 历史 / 对比）----
    app_db_path: str = Field(default="./data/app/smartkb.db", description="SQLite 库文件路径")
    # 可比性持久化缓存（profile / pair_matrix 快照 + 质心二进制），独立于业务库
    comparability_dir: str = Field(
        default="./data/comparability",
        description="可比性缓存目录：doc_profile/pair_matrix SQLite 快照与质心 f32 文件根目录",
    )
    history_page_size: int = Field(default=20, gt=0, description="会话列表默认每页条数")
    history_max_page_size: int = Field(default=100, gt=0, description="会话列表每页上限")
    conversation_reuse_window_minutes: int = Field(
        default=30,
        ge=0,
        description=(
            "未传 conversation_id 时，同一 session_key 在该窗口（分钟）内继续用最近会话；"
            "0 表示关闭复用（每轮新建会话）"
        ),
    )

    # ---- 章节总结（map-reduce）----
    summary_enabled: bool = Field(default=True, description="是否启用章节总结")
    summary_prompt_version: str = Field(default="v1", description="总结提示词版本（参与缓存键）")
    summary_max_input_chars: int = Field(
        default=12000, gt=0, description="单次 map 合并输入的最大字符数（超出则分批）"
    )
    summary_max_chapter_chars: int = Field(
        default=24000,
        gt=0,
        description=(
            "单章准入上限：章内总字符超过该值即强制走分批 map-reduce，"
            "且单批不超过 min(summary_max_input_chars, summary_max_chapter_chars)"
        ),
    )
    summary_concurrency: int = Field(
        default=4,
        ge=1,
        le=16,
        description="全文总结时按章并发的线程数（章节之间互不依赖）",
    )
    summary_key_points_min: int = Field(default=3, gt=0, description="要求模型给出的要点下限")
    summary_temperature: float = Field(default=0.2, ge=0.0, le=2.0, description="总结温度")
    summary_max_tokens: int = Field(default=1200, gt=0, description="总结输出上限")

    # ---- 跨文档对比 ----
    compare_max_docs: int = Field(default=4, ge=2, le=4, description="一次对比允许的文档数上限")
    compare_top_k_per_doc: int = Field(
        default=6, gt=0, description="每篇文档每个维度独立检索的片段数"
    )
    compare_prompt_version: str = Field(default="v1", description="对比提示词版本")
    compare_default_dimensions: str = Field(
        default="研究目标,关键技术,评价指标,主要结果,局限性",
        description="未指定维度时使用的默认维度（逗号分隔）",
    )
    compare_temperature: float = Field(default=0.2, ge=0.0, le=2.0)
    compare_max_retries: int = Field(default=1, ge=0, description="结构化输出解析失败的重试次数")
    compare_vector_min_score: float = Field(
        default=0.30,
        ge=0.0,
        le=1.0,
        description=(
            "对比场景的证据门槛（按向量相似度，而非重排分）："
            "0.35 的 evidence_min_score 是为问答对标定的，单维度探针下重排分不可用"
        ),
    )

    # ---- 跨文档独立检索通道（阶段4.1 A2）----
    cross_doc_channel_enabled: bool = Field(
        default=True,
        description="问题里出现 ≥2 个文档标识时，走「按文档分组召回」的独立通道（不套单文档门槛）",
    )
    cross_doc_per_doc_k: int = Field(
        default=3, ge=1, le=6, description="跨文档通道里每篇文档保留的证据条数"
    )
    cross_doc_candidates_per_doc: int = Field(
        default=10, ge=1, le=40, description="跨文档通道里每篇文档的向量召回候选数"
    )
    cross_doc_secondary_detection: bool = Field(
        default=False,
        description=(
            "次级跨文档判定（无显式文档 id 时靠对比词 + 引号实体兜底）："
            "默认关闭，避免误伤单文档问答"
        ),
    )

    # ---- P7：多文档证据合并救援（线上能力，默认开启；关闭即等价旧行为）----
    # P7: 多文档证据合并救援总开关。关闭后主路径不做分组二次召回、不做合并重试。
    p7_rescue_enabled: bool = Field(
        default=True,
        description="P7: 多文档证据合并救援总开关；关闭时线上行为与 P7 改造前一致",
    )
    # P7: 救援探针分组后，至少命中多少篇文档才触发合并（多文档兜底口径）。
    p7_rescue_min_docs: int = Field(
        default=2, ge=1, le=6,
        description="P7: 分组兜底触发合并所需的最少命中文档数",
    )
    # P7: 救援通道每篇文档保留的证据条数（与离线消融口径一致）。
    p7_rescue_per_doc_k: int = Field(
        default=3, ge=1, le=6, description="P7: 救援通道每篇文档保留证据条数"
    )
    # P7: 救援通道每篇文档的向量召回候选数。
    p7_rescue_per_doc_candidates: int = Field(
        default=10, ge=1, le=40, description="P7: 救援通道每篇文档向量召回候选数"
    )
    # P7: 救援探针召回下限（向量相似度，非生产门槛；evidence_min_score 仍冻结 0.30）。
    p7_rescue_entry_min_score: float = Field(
        default=0.15, ge=0.0, le=1.0,
        description="P7: 救援探针向量相似度下限，仅用于分组候选准入，不改动生产证据门槛",
    )
    # P7: 章节级聚合候选并入排序池（章节标题 + 首块/摘要块参与排序）。
    p7_section_recall_enabled: bool = Field(
        default=True, description="P7: 章节级聚合候选并入召回排序池"
    )
    # P7: 并入排序池的章节聚合条数上限。
    p7_section_recall_top_n: int = Field(
        default=6, ge=0, le=20, description="P7: 章节聚合候选并入排序池的条数上限"
    )
    # P7: 问题关键词命中 section_title/section_path 时的加分上限（按命中率折算）。
    p7_section_title_boost: float = Field(
        default=0.05, ge=0.0, le=0.2,
        description="P7: 章节标题/路径关键词命中加分上限，叠加在重排分上，不改动门槛",
    )
    # P7: 章节聚合代表块是否拼接摘要一句话（summary_one_line）。
    p7_section_include_summary: bool = Field(
        default=True, description="P7: 章节聚合代表块拼接摘要一句话"
    )

    # ---- 安全 ----
    allowed_origins: str = Field(
        default="http://localhost:8501,http://localhost:3000"
    )

    @property
    def cors_origins(self) -> List[str]:
        return [o.strip() for o in self.allowed_origins.split(",") if o.strip()]

    @property
    def upload_path(self) -> Path:
        p = Path(self.upload_dir)
        p.mkdir(parents=True, exist_ok=True)
        return p

    @property
    def corpus_path(self) -> Path:
        """真实语料目录（批量导入的原始 PDF 存放处，/file 兜底从此处取）"""
        p = Path(self.corpus_dir)
        p.mkdir(parents=True, exist_ok=True)
        return p

    @property
    def vector_db_full_path(self) -> Path:
        p = Path(self.vector_db_path)
        p.mkdir(parents=True, exist_ok=True)
        return p


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """获取全局单例配置 (lru_cache 保证只实例化一次)"""
    return Settings()
