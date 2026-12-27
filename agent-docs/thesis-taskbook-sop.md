# 毕设课题任务书对照与交付 SOP（agent-docs/thesis-taskbook-sop.md）

> 适用场景：用户围绕课题《基于RAG的毕设文档智能问答系统的设计与实现》向 Agent 提需求。
> 典型触发语：「给我系统效果评估 / 准确率和召回率」「系统效果评估报告在哪」「帮我写论文实验评估小节」「讲讲 XX 功能怎么回事 / 答辩怎么介绍」「重跑一次评测」「OCR 跑一批论文 / 换台电脑怎么跑评估」。
> 本文已完整内嵌任务书要求，**即使在新机器拉仓库、读不到用户桌面的 `珲.txt` 文件，也能独立完成交付**。

---

## 1. 课题任务书要求（原文要点存档）与两条硬补充

课题名称：**《基于RAG的毕设文档智能问答系统的设计与实现》**

- **外部功能（5 项）**：
  1. 支持 PDF、Word 格式毕设文档批量上传；
  2. 可针对文档内容进行自然语言提问，自动生成答案并溯源原文段落（同时支持文档章节自动总结）；
  3. 跨文档内容对比，有效抑制大模型幻觉；
  4. 提供问答历史记录管理，支持导出问答记录。
- **内部实现（任务书原始表述 8 项）**：
  1. 采用 `pdfplumber`、`python-docx` 解析文档文本；
  2. 使用滑动窗口算法进行文本分段清洗；
  3. BGE 作为嵌入模型完成文本向量化；
  4. Chroma 向量数据库存储向量；
  5. LangChain 搭建 RAG 检索增强生成链路，增加检索重排模块提升召回精度；
  6. 后端调用大模型生成流式回答；
  7. Streamlit 开发 Web 前端，实现文档上传、对话展示、原文溯源功能；
  8. 采用准确率、召回率做系统效果评估。
- **任务书附带的 2 条硬事实补充（重要）**：
  - 本地测试语料目录 **`backend/data/corpus/theses/` 没有推送远程仓库**（已 gitignore 且经历史清洗，远端 0 残留）。当前本机有 **31 篇 PDF**；任何换机器/全新 clone 的 Agent **必须先确认本地有这批 PDF 和已建好的向量库才能跑真实语料评估**，不能假装跑过。
  - **PaddleOCR 官网本身提供免费 API 调用，每日文档解析上限已提升至 20,000 页，够用了。** 批量论文 OCR 优先用本地已配置的 `PADDLEOCR_TOKEN` 正常跑；只有遇到鉴权失败/额度报错时才指引真人去 https://aistudio.baidu.com/paddleocr 处理。

---

## 2. 用户问「讲讲 XX 功能怎么回事 / 怎么实现的 / 答辩怎么说」时的标准回答依据

### 2.1 任务书措辞 vs 当前真实代码口径对照表（必读，别把过时表述当现状讲！）
任务书是开题阶段写的，后续实现有升级。Agent 向用户解释或帮写论文段落时，**按下表的「当前实现」讲事实**，同时主动向用户提示与原任务书措辞的差异点（方便用户在论文正文里统一口径）。

| 任务书原话 | 当前代码真实实现 | 精确代码位置 | 给用户解释时的要点（话术参考） |
|---|---|---|---|
| `pdfplumber`、`python-docx` 解析文本 | **属实且更精细**：PDF 用 `pdfplumber` 逐页提取字符按 y 坐标聚合成行、字号中位数识别标题、单独提取表格，并清洗页眉页脚/页码、跳过封面/声明/目录区；DOCX 按 body 子元素顺序遍历段落与表格（python-docx），样式名+中文标题正则识别章节。扫描件走 PaddleOCR-VL-1.8 离线 OCR 成 Markdown 再解析。DOCX 无真实分页按约 1200 字/页估算页码（标记 `page_count_estimated`） | `backend/app/core/document_loader.py`、`ocr_jobs.py`、`ocr_markdown.py` | 强调「版面清洗 + 章节结构识别 + 页码锚点保留」，这是后面能精准溯源到页/段的基础 |
| 滑动窗口算法文本分段清洗 | **默认已升级为章节树贪心打包 `section_tree_v2`**；滑动窗口作为旧回退策略 `section_window_v1` 保留在代码里（开关 `CHUNK_STRATEGY`）。块长 `CHUNK_SIZE=500`、重叠 `CHUNK_OVERLAP=50`，块携带 `doc_id/section_id/section_path` 等元数据 | `backend/app/core/sectionizer.py`（`CHUNK_STRATEGY_V2` 走 `_greedy_pack`，V1 走 `_slide_window`） | 建议表述为「以滑动窗口重叠切分为基础，引入章节结构感知的贪心打包策略，保证语义段落不被硬切断，同时保留块间重叠」 |
| BGE 嵌入模型向量化 | **BGE-M3**（SiliconFlow 云端模型 `Pro/BAAI/bge-m3`，1024 维，`EMBEDDING_BASE_URL=https://api.siliconflow.cn/v1`），不是本地下载 BGE 权重跑 GPU | `backend/app/core/` 嵌入客户端（配置 `config.py` `embedding_*`） | 说明是 BGE 系列第三代模型 BGE-M3，中文语义表征强；走云端接口免去本地重显存部署 |
| Chroma 向量数据库存储向量 | **属实**：ChromaDB 本地持久化 `./data/chroma_db`（`VECTOR_DB_PATH`），集合名以 `.env` `DEFAULT_COLLECTION` 为准（本机当前 `thesis_v2_bge_m3`） | `backend/app/core/vector_store.py` | 强调向量库按文档元数据隔离过滤，支持同库检索与跨文档分组检索 |
| LangChain 链路 + 检索重排 | **属实**：`LANGCHAIN_ENABLED=true` 走 LangChain LCEL 编排（`langchain_chain.py`）；检索先向量召回 `RETRIEVAL_TOP_K=20`，再用 **SiliconFlow `Qwen/Qwen3-Reranker-8B` 语义重排**取 `RERANK_TOP_K=6`；重排超时/异常自动降级关键词/向量序不让接口 500 | `backend/app/core/langchain_chain.py`、`rag_engine.py`、`reranker.py`、`config.py` | 重点讲「粗排（向量相似度）→ 精排（Cross-Encoder 重排）」两级检索为什么提升召回精度（下方第 3 节有实测 Recall 指标可佐证） |
| 后端调用大模型流式回答 | **属实**：DeepSeek（本机 `LLM_MODEL=deepseek-flash`），SSE 流式接口，边生成边推送，附检索过程事件与引用来源 | `backend/app/api/routes_chat.py`：`POST /api/chat/stream`（SSE）与 `POST /api/chat`（非流式） | 说明流式降低首字等待体感，答案中的角标对应检索证据片段 |
| **Streamlit 开发 Web 前端** | **已演进替换！Streamlit（旧 8501 端口）早已废弃，当前是前后端分离架构：React 18 + TypeScript + Vite 前端（`frontend/`，5173 端口）+ FastAPI 后端（8000）** | 前端 `frontend/src/`（`pages/ChatPage.tsx`、文档库、`EvidenceCards.tsx` 等）；后端 `backend/app/api/routes_*.py` | **必须提醒用户**：论文里不要写“当前系统用 Streamlit”。可写「Web 端由早期 Streamlit 原型演进为 React + FastAPI 前后端分离架构，完整实现文档上传、对话展示、原文溯源功能，交互与扩展性更强」——最终措辞请用户自己拍板 |
| 准确率、召回率做系统效果评估 | **两套指标代码均已实现**（见第 3 节）：检索侧 `Recall@1/3/5/6`、`Hit@k`、`MRR`、`nDCG@k`；答案侧 `answer_accuracy`（要点覆盖判对）与双模型评审判对率 | `backend/eval/metrics.py`、`run_real_eval.py`、`dual_full193.py` | 给用户报指标时一定要附上指标口径定义（写论文防答辩追问），见 3.4 节 |

### 2.2 五大外部功能讲解速查（代码坐标 + 数据流 + 验证方式）

1. **PDF/Word 批量上传与解析入库**
   - 接口：`POST /api/documents/upload`（同步批量返回结果）、`POST /api/documents/upload-async`（异步任务返回 202，配套 `GET /api/documents/jobs/{job_id}` 查进度、`GET /api/documents/jobs/{job_id}/stream` SSE 进度推送、`POST /api/documents/jobs/{job_id}/cancel` 取消）。
   - 流程：接收文件落盘 `backend/data/uploads/` → `document_loader.py` 解析清洗 → `sectionizer.py` 章节树切分 → 嵌入接口向量化 → 写入 Chroma + SQLite `documents` 注册表。
   - 文件位置：`backend/app/api/routes_documents.py`、`backend/app/services/registry_service.py`、`rag_engine.py`；前端文档库上传组件在 `frontend/src/`（拖拽批量上传）。

2. **自然语言提问、流式生成答案并溯源原文段落**
   - 接口：`POST /api/chat/stream`（SSE 流式）、`POST /api/chat`；消息/历史查询在 `routes_conversations.py`、`routes_chat.py` 下 `messages_router`（`/api/messages`）。
   - 链路：问题 → 向量召回（跨文档题可走分组召回 `cross_doc.grouped_search`）→ 重排 → 证据门槛过滤 → LangChain/LLM 生成带引用标记的答案 → 前端 `ChatPage.tsx` 流式渲染 + `MarkdownAnswer.tsx` 渲染角标 + `EvidenceCards.tsx` 证据卡。
   - 溯源闭环：点击角标/证据可调 `GET /api/documents/{doc_id}/file`（后端 PDF 原文件流接口，见 `routes_documents.py:940`）打开原文并定位页码/段落。跨文档对比结论页点角标会 `window.open(fileUrl(ev))` 打开对应 PDF。

3. **文档章节自动总结**
   - 接口（`routes_summaries.py`，前缀 `/api/documents`）：`POST /{doc_id}/summaries`（生成）、`POST /{doc_id}/summaries/stream`（流式）、`GET /{doc_id}/summaries`（读取已生成列表）。
   - 实现：`backend/app/services/summary_service.py` —— **map-reduce 分批总结 + 内容哈希缓存**（章节内容没变就直接命中缓存不重算；单章超长强制按 `SUMMARY_MAX_CHAPTER_CHARS` 分批）。参数见 `.env` 的 `SUMMARY_*` 组。

4. **跨文档内容对比（当前产品契约：只产对比结论）**
   - 接口（`routes_compare.py`，前缀 `/api/compare`）：`POST /api/compare`（生成）、`GET /api/compare`（历史列表）、`GET /api/compare/{comparison_id}`（单条回读）、`POST /api/compare/detail`。
   - 实现：`compare_service.py` 单次 LLM 生成一份 Markdown 对比结论（只传证据要点，旧维度表/差异卡/对齐度字段返回空数组/空值）；前端 `ComparePage.tsx` 只展示结论卡 + 复制结论 + 插入第二章 + 点角标打开 PDF 原页；导出也只带结论。
   - **注意**：用户已明确砍掉对齐表等模块，讲解时说「跨文档对比将多篇论文相关内容凝练为结构化对比结论文稿，并保留逐条原文跳转证据」，**不要把维度表加回来**。

5. **抑制大模型幻觉（可单独作为答辩亮点讲，且有量化指标支撑）**
   - 三层防线：
     - ① **检索证据硬门槛**：`EVIDENCE_MIN_SCORE`（默认 0.30）以下片段不送进 prompt，一条都没过门槛时直接走拒答分支，**根本不调用 LLM**；
     - ② **提示词证据约束 + LangChain 链路**：`prompts/` 与 `langchain_chain.py` 要求严格基于给定证据作答；
     - ③ **模型文本拒答兜底 + 拒答话术轮换**：`app/core/refusal.py` 与 `.env` `NO_CONTEXT_TEMPLATE_MODE`（rotate/fixed/random）避免每次拒答话术一模一样显得机械；答案附引用角标供逐句核对。
   - 量化支撑指标（在第 3 节提取）：`unanswerable_refusal_accuracy`（不可答题被正确拒答的比例）、`false_refusal_rate`（可答题被误拒的比例），以及证据充分性/支撑闸相关标定结果（`backend/eval/results/stage2/`）。

6. **问答历史管理与导出**
   - 会话 CRUD（`routes_conversations.py`，前缀 `/api/conversations`）：`POST` 新建、`GET` 列表、`GET /{conversation_id}` 详情、`PATCH /{conversation_id}` 重命名、`DELETE /{conversation_id}` 删除、`POST /batch` 批量删除。
   - 导出三条路径：
     - 单会话导出：`GET /api/conversations/{conversation_id}/export?format=md|docx|json`（`history_service.py` 支持 Markdown / Word docx / JSON）；
     - 多内容打包：`POST /api/export`（问答/对比/章节/文档打包为 Markdown / JSON / PDF，格式值 `markdown`/`json`/`pdf`）、`POST /api/export/conversations`（会话历史打包 ZIP / Markdown / PDF）。
   - 前端入口：历史页 `frontend/src/pages/HistoryPage.tsx`、导出弹窗 `frontend/src/components/ExportDialog.tsx`；PDF 导出用 `reportlab`（缺失时接口返回 501 明确提示而非崩溃）。

---

## 3. 专项 SOP：用户要「系统效果评估 / 准确率和召回率 / 实验报告」时怎么高效交付

### 3.0 三条铁律（先读再动手，防拿错数字糊弄人）
1. **准确率、召回率必须对应真实可解释的口径**，且交付给用户的数字必须标明**题集规模、生成日期、模型配置**。严禁把不同时间、不同配置跑出来的零散数字混成“同一次实验结果”写进论文。
2. **警惕本地已有评测目录的三大陷阱（已实测核实，2026-12-27 排查结果）**：
   - ❌ **严禁引用 `backend/eval/results/real_eval/` 里的旧指标**：该目录下现存 `eval_results.json`（`2026-12-25T22:27:38`）是在索引重建后拿旧 chunk_id gold 跑出来的失真结果（chunk Recall@6 只有 **0.1098**），且它是 `retrieval` 模式跑的，`answer_side` 为空（报告里明写“答案侧指标缺失”）。看到它的低分不是模型真变差了，是 gold 失配！
   - ❌ **不要以为目录名叫 `*_full` 就跑了大模型答案**：`run_real_eval` 的 `results/allset_full`、`allset_gate`、`calib_base` 等现存 `eval_results.json` **实际都是 `--answer-mode retrieval` 跑的**，`baseline.answer_side` 是空 `{}`，没有 `answer_accuracy`！读任何现成 JSON 前，必须先用脚本检查 `bool(j['baseline'].get('answer_side'))`。
   - ❌ **重跑时严禁覆盖默认输出目录**：`run_real_eval.py` 默认 `--out` 是 `eval/results/real_eval`，而默认 `--gold` 是旧的 `gold_chunks.jsonl`。正式重跑**必须显式指定 remapped gold 文件 + 一个全新的 `--out` 子目录**。
3. **gold 映射必须与当前向量库索引匹配**：`chunk_id` 由切分内容哈希生成，一旦重建过向量索引，旧 chunk_id 全部失效。本地 gold 文件实测非空情况如下（均为 2026-12-27 实测）：
   | 题集 `--dataset` | 题数（可答/不可答分布） | 当前应配套的 `--gold`（已重映射） | 非空 chunk/section gold 条数 | 禁用的过时组合 |
   |---|---|---|---|---|
   | `eval/datasets/eval_qa.jsonl`（默认 104 题） | 104（可答 82 / 不可答 22） | `eval/datasets/gold_chunks_remapped.jsonl` | 82 / 82 | 默认 `--gold gold_chunks.jsonl`（旧未重映射版，易致 Recall 失真到 0.1 量级） |
   | `eval/datasets/eval_qa_all.jsonl`（193 题全集） | 193（gold 非空 164） | `eval/datasets/gold_chunks_all.jsonl`（已 remap） | 164 / 164 | 与 `gold_chunks.jsonl`（104 条）混配（脚本会因缺 gold 直接报 FAIL） |
   | `eval/datasets/eval_qa_all_223.jsonl`（223 题扩展集） | 223（gold 非空 194） | `eval/datasets/gold_chunks_all_223.jsonl` | 194 / 194 | 配错 193 版 gold |
   | `eval/datasets/eval_qa_scanned.jsonl`（扫描件集） | 32 | `eval/datasets/gold_chunks_scanned.jsonl` | — | — |

### 3.1 路径 A（秒级、零 API 消耗）：用本地已有的真实评测结果先交付
当用户只是想“拿到系统效果评估的数字/表格/报告看看”而没有指定“现在立刻重跑一次”时，**优先用下面这批本地已跑完的真实产物**（都在 `backend/eval/results/` 下，本地文件，已 gitignore，读它们零成本）。**交付时必须把每个数字的来源目录、生成时间、口径写清楚，不能把 A 目录的准确率和 B 目录的召回率说成同一次跑出来的。**

1. **答案准确率（现成可用的两类真实结果）**：
   - **口径 A1：双评审大模型判定的准确率（193 题全集，最适合写论文正文）**
     - 来源文件：`backend/eval/results/dual_full193/dual_full193_summary.json`（生成时间 `2026-12-26T08:44:15+08:00`，`mode=two_models`，逐题明细在同目录 `dual_full193.jsonl`）。
     - 指标位置（`metrics` 下）：
       - `consensus_correct.rate`：双评审一致判对率（两评审一致判对的题数占比，已实测值 `0.8238`，`k=159, n=193`，含 `wilson95` 置信区间）；
       - `judge_correct_rate.main.rate` / `judge_correct_rate.secondary.rate`：主评（DeepSeek）/ 副评（千问）各自判对率；
       - `avg_score_rate`：评审平均得分率；`agreement.agree.rate`：两评审判定一致率。
     - 口径说明：由主、副两个不同厂商大模型盲评打分判定，比关键词匹配更能衡量语义正确性；用时可注明“双评审模型判对率”。
   - **口径 A2：关键词要点覆盖判对（基于已跑完的答案明细现算，零 LLM 调用）**
     - 来源文件：`backend/eval/results/p7_after_answers/answer_rows.jsonl`（生成时间 `2026-12-26 12:08:35`，逐题含 `answerable`、`keyword_correct`、`keyword_coverage`、`refused_by`、`citations`、`latency_ms` 字段；汇总 `summary.json` 里还有 `false_refused_rate` 误拒率、`unanswerable_refusal_rate` 不可答拒绝率）。
     - 直接可用的只读统计命令（在 `backend/` 下执行，输出真实计算值）：
       ```bash
       uv run python -c "import json,pathlib; rows=[json.loads(l) for l in pathlib.Path('eval/results/p7_after_answers/answer_rows.jsonl').read_text(encoding='utf-8').splitlines() if l.strip()]; a=[r for r in rows if r['answerable']]; print('answerable_n=',len(a),'answer_accuracy_keyword=',round(sum(1 for r in a if r['keyword_correct'])/len(a),4))"
       ```
     - 该文件对应跑的模型配置在 `summary.json` 的 `config` 字段里，交付前一并读出来核对。

2. **检索召回率 Recall@k（现成有效结果，均基于当前 collection）**：
   - **193 题版**：`backend/eval/results/allset_full/eval_results.json`（生成 `2026-12-25T23:14:50+08:00`，模型 `deepseek-flash` / `Qwen/Qwen3-Reranker-8B` / `bge-m3`，collection `thesis_v2_bge_m3`）：
     - 章节级 Recall@6 ≈ `0.9037`，chunk 级 Recall@6 ≈ `0.8823`；其余 `recall@1/3/5/6`、`hit@k`、`mrr`、`ndcg@k` 在 `retrieval.overall.section` 和 `retrieval.overall.chunk` 下。
   - **223 题版（更大题集）**：`backend/eval/results/p7_223_retrieval/eval_results.json`（生成 `2026-12-26 12:03` 左右）：
     - chunk 级 Recall@6 ≈ `0.9082`，章节级 Recall@6 ≈ `0.916`（具体各 k 值同样从 `retrieval.overall.*` 读实时 JSON，不要只背这几个数）。
   - 按题型细分的召回率：`retrieval.by_type`（键为中文题型名：单文档事实题、章节定位题、跨文档对比题等）。

3. **Agent 交付给用户时的标准产出结构（直接照这个格式输出）**：
   - ① **结果概览一段话**：写清用了哪次评测数据（日期、题数、模型、collection），核心准确率（说明是双评判对率还是关键词判对率）与召回率（Recall@1 / Recall@6，章节级与片段级）是多少。
   - ② **论文用 Markdown 表格（2 张）**：
     - 表 1：检索召回效果表（指标：Recall@1、Recall@3、Recall@5、Recall@6、Hit@6、MRR；行：章节级、chunk 级）。
     - 表 2：答案质量与幻觉抑制指标表（指标：答案准确率【注明判分口径】、引用准确率（若有）、不可答拒答率/准确率、可答误拒率）。**字段为 null 或缺失时如实写“该批次未测”，绝不编数字填表。**
   - ③ **本地原始文件路径清单**：把对应的 `report.md` / `*_summary.json` / `eval_results.json` 完整相对路径告诉用户，方便他自己打开核对或截图。
   - ④ **主动提醒一句**：「如果你想要『准确率和召回率来自同一批配置、同一轮实验』的完整闭环报告（论文里更规范），我可以按下面的路径 B 现在帮你重跑一次 full 评测（约几分钟，需要调真实 API），要跑吗？」

### 3.2 路径 B（用户要求“重跑 / 复现 / 出一版同配置完整报告”时）：标准执行步骤

**Step B1 — 前置环境与语料自检（只读，不通过就停下报告，不许造假绕过）**
在仓库根目录用 PowerShell 执行：
- 检查本地语料 PDF（任务书明确未推远仓）与数据目录：
  ```powershell
  (Get-ChildItem backend/data/corpus/theses -Filter *.pdf -File -ErrorAction SilentlyContinue).Count
  Test-Path backend/data/chroma_db
  Test-Path backend/.env
  ```
  正常应返回 PDF 数量 > 0（本机 31）。**如果返回 0 或目录不存在**：立刻告诉用户“当前机器没有本地测试语料 `backend/data/corpus/theses/`（它不入仓库），评测需要论文原件与对应向量索引”，请用户提供语料，**严禁用 mock 或小样本瞎编指标**。
- 确认后端依赖环境：在 `backend/` 下 `uv run python -c "from app.config import get_settings; s=get_settings(); print(s.default_collection, s.embedding_model, s.rerank_enabled)"` 确认 collection 名、嵌入与重排配置，并确认 `.env` 中 `EMBEDDING_API_KEY`（`pk-` 新 Key）与 `LLM_API_KEY` 已配置。

**Step B2 — 5 题小样本冒烟（先验证链路通，再烧全量）**
```bash
cd backend && uv run python -m eval.run_real_eval --dataset eval/datasets/eval_qa.jsonl --gold eval/datasets/gold_chunks_remapped.jsonl --answer-mode full --limit 5 --out eval/results/smoke_limit5
```
- 检查点：返回码 0；输出 JSON 的 `baseline.answer_side` **非空**且含 `answer_accuracy`；检索 `recall@6` 在合理量级（不应全是 0）。通过后再进 B3。

**Step B3 — 正式全量跑（必须显式指定配套 remapped gold 和新的 `--out` 目录）**
- ① 只评估检索召回率（不调 LLM 生成答案，但仍调用真实 SiliconFlow 嵌入与重排接口）：
  ```bash
  cd backend && uv run python -m eval.run_real_eval --dataset eval/datasets/eval_qa.jsonl --gold eval/datasets/gold_chunks_remapped.jsonl --answer-mode retrieval --out eval/results/eval_retrieval_YYYYMMDD
  ```
  （或跑 193 题：把 `--dataset` / `--gold` 换成 `eval_qa_all.jsonl` / `gold_chunks_all.jsonl`；根目录 `make eval-real-fast` 也可用，但它走默认旧 gold 参数，**不推荐直接用默认 target**，用上面显式传参更稳。）
- ② 完整评估（同时产出答案准确率 + 召回率 + 引用/拒答指标）：
  ```bash
  cd backend && uv run python -m eval.run_real_eval --dataset eval/datasets/eval_qa.jsonl --gold eval/datasets/gold_chunks_remapped.jsonl --answer-mode full --out eval/results/eval_full_YYYYMMDD
  ```
  - **跑前必须向用户说明并征得确认**：这会真实调用 LLM（全题生成答案）+ 嵌入 + 重排。历史实测参考耗时：**104 题约 150 秒（2.5 分钟）**、193 题 full 链路约 270~300 秒（具体看当时网络与模型响应速度）。
  - 跑完核对退出码 0，并验证 `eval_results.json` 中 `baseline.answer_side` 非空、含 `answer_accuracy`，以及 `retrieval.overall.chunk.recall@6` 在正常合理区间（若又出现异常低值，先检查 gold 是否再次因重建索引失配，不要直接把坏数字交付）。

**Step B4 — 可选进阶：做“加重排 vs 不加/关键词重排”消融对比实验（对应任务书“增加检索重排模块提升召回精度”）**
- 仓库已有实验脚本：`backend/eval/runner.py`（含 E1 关键词重排基线 vs Qwen3 语义重排配置）、`backend/eval/p7_rerank_ab.py`、`p7_recall_ab.py`。
- 操作规范：**先读脚本文件头部 docstring 与 `argparse` 参数定义（或跑 `uv run python -m eval.<脚本名> --help`）再运行**，确认数据集路径、gold 文件和预计 API 调用量；本地 `backend/eval/results/p7_rerank_ab` 目录已有历史实验结果，可先读取复用并向用户说明实验日期与配置。不要盲跑不熟悉的 `three_stage_*` 长任务脚本。

### 3.3 现成产物目录快速核对脚本（防止 Agent 读错字段）
在 `backend/` 下运行这段只读 Python，可一次性列出某结果目录有没有答案侧指标：
```bash
uv run python -c "import json,pathlib; p=pathlib.Path('eval/results/<目录名>/eval_results.json'); j=json.loads(p.read_text(encoding='utf-8')); s=(j.get('baseline') or {}).get('answer_side') or {}; print('generated=',j.get('generated_at'),'total=',(j.get('dataset') or {}).get('total'),'has_answer_side=',bool(s),'answer_accuracy=',s.get('answer_accuracy'),'chunk_r@6=',((j.get('retrieval') or {}).get('overall',{}).get('chunk',{}) or {}).get('recall@6'))"
```
（把 `<目录名>` 替换为实际目录名。）

### 3.4 论文“实验指标定义”口径模板（给用户解释指标或写论文段落时直接用，数字按实际填入）
- **检索召回率 Recall@k**：在测试集所有可回答问题上取平均，前 k 个检索结果中命中的标准证据标识数占该题标准证据标识总数的比例（代码 `metrics.py` `recall_at_k`）。分**章节级**（按 `(doc_id, section_id)` 去重后衡量是否找对章节）和 **chunk 级**（直接衡量是否找对证据片段）两种口径。注意单 gold 题目中 Recall@k 与命中率 Hit@k 数值相同，多 gold 题 Recall@k 反映证据找全程度。另 `Hit@k` 为前 k 个结果至少命中一个标准证据的问题比例，`MRR` 为首个命中结果倒数排名的均值。检索指标在完整排序序列上计算，不受送入 prompt 前的阈值截断影响。
- **答案准确率**（系统存在两种判分口径，引用哪个写哪个，不可混称）：
  - 自动要点覆盖口径（`metrics.py`）：答案对标准答案关键要点的覆盖率（去空白、忽略大小写后中文子串匹配）达到阈值 **0.67** 视为回答正确（`is_keyword_correct`），`answer_accuracy` 为可回答题中判对题目占比。
  - 大模型评审口径（`dual_full193`）：由主评与副评两个大模型按盲评标准对答案正确性打分，报告两评审一致判对率（`consensus_correct.rate`）及各自判对率，并给出 Wilson 95% 置信区间。
- **幻觉抑制相关指标**：不可答拒答准确率/拒答率（无答案问题被系统拒绝回答的比例，越高说明越不容易硬编答案）与误拒率（有答案问题被错误拒答的比例，衡量拒答策略是否过激，需与召回/准确率一起看）。

---

## 4. OCR 与语料运维微操（配合 `珲.txt` 补充说明）

1. **批量离线 OCR 论文怎么做**：
   - 离线脚本入口：`backend/scripts/ocr_theses.py`（在 `backend/` 下用 `uv run python scripts/ocr_theses.py ...` 调用；**运行前先用 `uv run python scripts/ocr_theses.py --help` 或读脚本参数确认命令行选项**，不要瞎猜参数）。
   - 底层走云端 Job API：`backend/app/services/ocr_jobs.py`，端点 `PADDLEOCR_JOB_URL=https://paddleocr.aistudio-app.com/api/v2/ocr/jobs`，模型 `PADDLEOCR_MODEL=PaddleOCR-VL-1.8`，鉴权读取 `.env` 的 `PADDLEOCR_TOKEN`。
   - 额度事实：**PaddleOCR 官网免费提供 API，每日文档解析上限 20,000 页/天**（任务书补充原话）。正常整批 31 篇或几百篇论文远低于此额度。若日志返回鉴权失败或额度错误，把接口返回的原始错误码/信息给用户，指引真人打开 https://aistudio.baidu.com/paddleocr 检查 Token 有效性和当日已用页数；不要无退避死循环重试。
   - 在线功能解耦：OCR 只用于离线把扫描版论文转成 Markdown/解析文本入库，**在线问答检索链路不实时调用 PaddleOCR**。
2. **论文语料版权与仓库纪律**：`backend/data/corpus/theses/` 里的 31 篇真实学位论文版权属原作者，仅供本地实验/毕设测试，**永远不进 Git、不上传远程仓库**（已确认 Git 全历史无 PDF/二进制语料残留）。
