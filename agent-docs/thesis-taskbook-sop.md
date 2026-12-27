# 毕设课题功能对照与交付 SOP（agent-docs/thesis-taskbook-sop.md）

> 适用场景：用户围绕课题《基于RAG的毕设文档智能问答系统的设计与实现》向 Agent 提需求。
> 典型触发语：「给我系统效果评估 / 准确率和召回率」「帮我写论文实验评估小节」「讲讲 XX 功能怎么回事 / 答辩怎么介绍」「重跑一次评测」「OCR 跑一批论文 / 换台电脑怎么跑评估」。
> 任务书要求已完整内嵌在本文，直接按本文执行即可。

---

## 1. 课题任务书要求与两条补充事实

课题名称：**《基于RAG的毕设文档智能问答系统的设计与实现》**

- **外部功能**：
  1. 支持 PDF、Word 格式毕设文档批量上传；
  2. 可针对文档内容进行自然语言提问，自动生成答案并溯源原文段落，同时支持文档章节自动总结；
  3. 跨文档内容对比，有效抑制大模型幻觉；
  4. 提供问答历史记录管理，支持导出问答记录。
- **内部实现（任务书原始表述）**：
  1. 采用 `pdfplumber`、`python-docx` 解析文档文本；
  2. 使用滑动窗口算法进行文本分段清洗；
  3. BGE 作为嵌入模型完成文本向量化；
  4. Chroma 向量数据库存储向量；
  5. LangChain 搭建 RAG 检索增强生成链路，增加检索重排模块提升召回精度；
  6. 后端调用大模型生成流式回答；
  7. Streamlit 开发 Web 前端，实现文档上传、对话展示、原文溯源功能；
  8. 采用准确率、召回率做系统效果评估。
- **两条补充事实**：
  - 测试语料目录 **`backend/data/corpus/theses/` 不推送远程仓库**（仓库中不含这些 PDF）。题库与标准答案针对这批论文编写，因此跑真实语料评估前，本地必须已有这批论文 PDF 和对应建好的向量库（基线 31 篇 PDF），缺了就请用户提供，严禁编造指标。
  - **PaddleOCR 官网本身提供免费 API 调用，每日文档解析上限为 20,000 页，正常跑论文够用。** 批量 OCR 使用本地 `.env` 里的 `PADDLEOCR_TOKEN`；遇到鉴权失败或额度报错时，指引真人去 https://aistudio.baidu.com/paddleocr 检查 Token 和当日用量。

---

## 2. 用户问「讲讲 XX 功能怎么回事 / 怎么实现的 / 答辩怎么说」时的回答依据

### 2.1 任务书措辞 vs 当前真实代码口径对照表
任务书是开题阶段写的，后续实现有升级。向用户解释或整理说明时，**按下表的「当前实现」讲代码事实**，并提示任务书原措辞的差异点供用户统一论文口径。

| 任务书原话 | 当前代码真实实现 | 代码位置 | 解释要点 |
|---|---|---|---|
| `pdfplumber`、`python-docx` 解析文本 | **属实**：PDF 用 `pdfplumber` 逐页提取字符按 y 坐标聚行、按字号中位数识标题、单独提表格，并清洗页眉页脚/页码、跳过封面/声明/目录区；DOCX 用 `python-docx` 按 body 子元素顺序遍历段落与表格，样式名+中文标题正则识别 Heading。扫描件先经 PaddleOCR-VL 离线转 Markdown 再解析。DOCX 无真实分页按 `PAGE_CHARS_PER_PAGE=1200` 估算页码并标 `page_count_estimated` | `backend/app/core/document_loader.py`、`backend/app/services/ocr_jobs.py`、`ocr_markdown.py` | 版面清洗 + 章节结构识别 + 页码锚点保留，是后面精准溯源的基础 |
| 滑动窗口算法分段清洗 | **默认策略为章节树贪心打包 `section_tree_v2`**；滑动窗口作为旧回退策略 `section_window_v1` 保留（开关 `CHUNK_STRATEGY`）。块长 `CHUNK_SIZE=500`、重叠 `CHUNK_OVERLAP=50`，块带 `doc_id/section_id/section_path` 元数据 | `backend/app/core/sectionizer.py`（`section_tree_v2` 走贪心打包，V1 走 `_slide_window`） | 表述参考：以重叠切分为基础，引入章节结构感知打包，减少语义段落被硬切断 |
| BGE 嵌入模型向量化 | **BGE-M3**（SiliconFlow 云端 `Pro/BAAI/bge-m3`，1024 维，`EMBEDDING_BASE_URL=https://api.siliconflow.cn/v1`），不在本地跑模型权重 | `backend/app/core/` 嵌入客户端与 `config.py` | BGE 系列第三代模型 M3，云端接口免去本地 GPU 部署 |
| Chroma 向量数据库存储向量 | ChromaDB 本地持久化 `./data/chroma_db`（`VECTOR_DB_PATH`），集合名取 `.env` 的 `DEFAULT_COLLECTION`（`.env.example` 默认 `thesis_v2_bge_m3`） | `backend/app/core/vector_store.py` | 向量元数据携带文档与章节标识，支持按文档过滤与跨文档检索 |
| LangChain 链路 + 检索重排 | `LANGCHAIN_ENABLED=true` 走 LangChain LCEL 编排；先向量召回 `RETRIEVAL_TOP_K`（默认 20），再经 SiliconFlow `Qwen/Qwen3-Reranker-8B` 语义重排取 `RERANK_TOP_K`（默认 6）；重排超时/异常降级关键词或向量序，接口不 500 | `backend/app/core/langchain_chain.py`、`rag_engine.py`、`reranker.py` | 「向量粗排 → 语义重排精排」两级检索提升召回精度 |
| 后端调用大模型流式回答 | 调用兼容 OpenAI 协议的大模型（`LLM_BASE_URL` / `LLM_MODEL` 以 `.env` 为准），SSE 流式推送检索阶段事件、增量答案与引用来源 | `backend/app/api/routes_chat.py`：`POST /api/chat/stream`（SSE）与 `POST /api/chat` | 流式降低首字等待，引用角标对应检索证据 |
| **Streamlit 开发 Web 前端** | **Streamlit 已废弃，当前为前后端分离：React 18 + TypeScript + Vite（`frontend/`，5173 端口）+ FastAPI（8000 端口）** | `frontend/src/pages/ChatPage.tsx` 等；后端 `backend/app/api/` | 可提示用户论文表述演进为「React + FastAPI 前后端分离架构，覆盖文档上传、对话展示、原文溯源功能」，最终措辞由用户拍板 |
| 准确率、召回率评估 | 检索侧 `Recall@k / Hit@k / MRR / nDCG@k`；答案侧关键词口径 `answer_accuracy` 及引用/拒答指标，另有独立双模型评审脚本 | `backend/eval/metrics.py`、`run_real_eval.py` | 报指标时附上指标口径（见 3.4 节） |

### 2.2 外部功能讲解速查（代码坐标 + 数据流）

1. **PDF/Word 批量上传与入库**
   - 接口：`POST /api/documents/upload`（同步批量）、`POST /api/documents/upload-async`（异步 202，配套 `GET /api/documents/jobs/{job_id}`、`GET /api/documents/jobs/{job_id}/stream` SSE 进度、`POST /api/documents/jobs/{job_id}/cancel` 取消）。
   - 链路：文件落盘 `backend/data/uploads/` → `document_loader.py` 解析 → `sectionizer.py` 切分 → 嵌入向量化 → 写 Chroma 与 SQLite `documents` 表。
   - 位置：`backend/app/api/routes_documents.py`、`backend/app/services/registry_service.py`、`rag_engine.py`。

2. **自然语言提问、流式答案与原文溯源**
   - 接口：`POST /api/chat/stream`（SSE）、`POST /api/chat`。
   - 链路：向量召回（跨文档可走分组召回）→ 重排 → `EVIDENCE_MIN_SCORE` 门槛过滤 → LLM 生成带引用答案 → 前端 `ChatPage.tsx`、`MarkdownAnswer.tsx` 渲染角标、`EvidenceCards.tsx` 展示证据。
   - 溯源打开原文：`GET /api/documents/{doc_id}/file` 返回 PDF 原文件流（`routes_documents.py`），前端据此打开对应 PDF 原页。

3. **文档章节自动总结**
   - 接口（`routes_summaries.py`，前缀 `/api/documents`）：`POST /{doc_id}/summaries`、`POST /{doc_id}/summaries/stream`、`GET /{doc_id}/summaries`。
   - 实现：`backend/app/services/summary_service.py` —— map-reduce 分批总结 + 内容哈希缓存（未变化章节直接读缓存），参数为 `.env` 中 `SUMMARY_*` 组。

4. **跨文档内容对比（当前只输出对比结论）**
   - 接口（`routes_compare.py`，前缀 `/api/compare`）：`POST /api/compare`、`GET /api/compare`、`GET /api/compare/{comparison_id}`、`POST /api/compare/detail`。
   - 实现：`compare_service.py` 单次 LLM 生成 Markdown 对比结论；前端 `ComparePage.tsx` 只展示结论卡、复制/插入第二章、点击角标打开 PDF 原页，导出也只含结论。
   - 讲解表述：跨文档对比将多篇论文相关内容凝练为对比结论并保留原文跳转证据。**不要给对比页加回维度对齐表、差异卡或对齐度条。**

5. **抑制大模型幻觉**
   - ① 证据硬门槛：`EVIDENCE_MIN_SCORE`（默认 0.30）以下片段不送进 prompt，全低于门槛直接拒答、不调用 LLM；
   - ② 提示词与链路约束：`prompts/` 与 `langchain_chain.py` 要求仅依据证据作答；
   - ③ 模型拒答兜底与话术轮换：`app/core/refusal.py` 与 `NO_CONTEXT_TEMPLATE_MODE`（rotate/fixed/random），答案附角标供溯源核对。
   - 量化指标来自第 3 节 `baseline.answer_side`：`unanswerable_refusal_accuracy`（不可答拒答准确率）、`gate_refusal_rate`（门槛拒答率）、`answer_refusal_rate`（模型文本拒答率）与 `false_refusal_rate`（可答误拒率）。

6. **问答历史管理与导出**
   - 会话管理（`routes_conversations.py`，前缀 `/api/conversations`）：`GET` / `POST` / `PATCH /{id}` / `DELETE /{id}` / `POST /batch`。
   - 导出：单会话 `GET /api/conversations/{conversation_id}/export?format=md|docx|json`（`history_service.py`）；批量/多类型导出 `POST /api/export`（`markdown`/`json`/`pdf`）与 `POST /api/export/conversations`（ZIP/Markdown/PDF，实现在 `export_service.py`；PDF 缺 reportlab 时返回 501）。前端入口 `HistoryPage.tsx`、`ExportDialog.tsx`。

---

## 3. 专项 SOP：用户要「系统效果评估 / 准确率和召回率 / 实验报告」时怎么做

### 3.1 前置自检与 gold 配套（先检查，缺条件就停下告知用户，绝不编数）
1. **交付口径原则**：
   - 同一组写进论文的“准确率 + 召回率”优先来自**同一轮 `--answer-mode full` 实验**，并注明题数、模型配置（读 JSON 的 `env` 字段）与生成时间（`generated_at`）。
   - `backend/eval/results/` 是本地运行产物目录，**被 `.gitignore` 忽略、不随仓库分发**。新克隆仓库的机器上该目录是空的；若本机已有历史评测目录，只能按 3.3 核验后才可引用，否则直接走下述重跑流程。
2. **本地环境与语料检查**（在仓库根目录 PowerShell 执行）：
   ```powershell
   (Get-ChildItem backend/data/corpus/theses -Filter *.pdf -File -ErrorAction SilentlyContinue).Count
   Test-Path backend/data/chroma_db
   Test-Path backend/.env
   ```
   - 语料基线为 31 篇论文 PDF（仓库不含 PDF）。若 PDF 数为 0、`chroma_db` 不存在（尚未建库）或 `.env` 未配好 Key，立刻告诉用户缺什么：需要用户先把本地测试论文 PDF 放入并通过系统上传建索引（或拷入现成的 `backend/data/`），**不能把别的文档库冒充这批评测题对应的语料库**。
   - 确认 `.env` 已配置有效的 SiliconFlow `EMBEDDING_API_KEY`（`pk-` 新 Key）和 `LLM_API_KEY`；在 `backend/` 下执行 `uv run python -c "from app.config import get_settings; s=get_settings(); print(s.default_collection, s.embedding_model, s.rerank_enabled)"` 核对集合与模型配置。
3. **题库与 gold 必须配套，且 gold 映射要匹配当前向量库 chunk_id**（以下 gold 文件均已进 Git）：
   | 题库 `--dataset`（相对 `backend/`） | 规模 | 配套 `--gold`（已重映射） | 说明 |
   |---|---|---|---|
   | `eval/datasets/eval_qa.jsonl` | 104 题（82 可答 / 22 不可答） | `eval/datasets/gold_chunks_remapped.jsonl` | 不要使用默认未重映射的 `gold_chunks.jsonl`（早期 chunk_id，重建索引后易失配导致 Recall 假低） |
   | `eval/datasets/eval_qa_all.jsonl` | 193 题（164 题有非空 gold） | `eval/datasets/gold_chunks_all.jsonl` | 193 题全集 |
   | `eval/datasets/eval_qa_all_223.jsonl` | 223 题（194 题有非空 gold） | `eval/datasets/gold_chunks_all_223.jsonl` | 223 题扩展集 |
   | `eval/datasets/eval_qa_scanned.jsonl` | 32 题（扫描件） | `eval/datasets/gold_chunks_scanned.jsonl` | 扫描件测试集 |

   注意：`chunk_id` 与切分内容哈希相关，若用户后续改了切块策略或大幅重建索引，现有 remapped gold 的 chunk_id 可能再次失配——表现为检索 Recall 异常跌到极低值。此时章节级 gold（`gold_section_keys`）通常更稳，或用 `eval/remap_gold_current.py`（先读文件内路径常量）/ `eval/gold.py` 重新映射后再评。

### 3.2 标准重跑流程（新 clone 或需同轮闭环报告时默认走这里）

**Step 1 — 先跑 5 题小样本冒烟（在 `backend/` 下执行）**
```bash
uv run python -m eval.run_real_eval --dataset eval/datasets/eval_qa.jsonl --gold eval/datasets/gold_chunks_remapped.jsonl --answer-mode full --limit 5 --out eval/results/smoke_limit5
```
- 冒烟会真实调用嵌入、重排和少量 LLM（约几十秒）。
- 通过标准：退出码 0；生成的 `eval_results.json` 里 `baseline.answer_side` 非空且含 `answer_accuracy`；检索指标不全为 0。失败先看报错（Key、网络、语料未入库），修好再重跑，不要直接跑全量。

**Step 2 — 正式全量跑（必须显式指定 `--gold` 和全新的 `--out` 目录，避免覆盖已有报告）**
- **只测检索召回率**（不调 LLM 写答案，但仍调 SiliconFlow 嵌入与重排接口）：
  ```bash
  uv run python -m eval.run_real_eval --dataset eval/datasets/eval_qa.jsonl --gold eval/datasets/gold_chunks_remapped.jsonl --answer-mode retrieval --out eval/results/eval_retrieval_YYYYMMDD
  ```
- **完整评估准确率 + 召回率 + 引用/拒答指标**（全题真实调用 LLM）：
  ```bash
  uv run python -m eval.run_real_eval --dataset eval/datasets/eval_qa.jsonl --gold eval/datasets/gold_chunks_remapped.jsonl --answer-mode full --out eval/results/eval_full_YYYYMMDD
  ```
  - 需要 193 题或 223 题口径时，同步替换上表配套的 `--dataset` 与 `--gold`。
  - **跑前告知用户并征得同意**：full 模式每题都会调真实 LLM 生成答案。耗时参考（历史实测）：104 题约 2.5 分钟、193 题约 4.5~5 分钟（受网络与模型速度影响）。`--out` 目录名中的 `YYYYMMDD` 换成当天日期或语义化新名称，**不要复用默认 `eval/results/real_eval` 或已存在的重要目录名**。

**Step 3 — 核对产物并整理交付**
- 标准输出目录 `--out` 下生成：
  - `report.md`：**脚本自动生成的中文 Markdown 表格**（检索指标表 + 基线答案侧指标表 + 阈值扫描表），优先直接读取整理给用户；
  - `eval_results.json`：完整结构化指标（`env` 模型/集合配置快照、`dataset` 题量、`retrieval`、`baseline`、`sweep`、`elapsed_s`）；
  - `per_question.jsonl`：逐题检索命中与位次；`answer_rows.jsonl`（仅 full 模式）：逐题答案、`keyword_coverage`、`citations` 等明细。
- **交付给用户的固定结构**：
  1. 一段话概览（数据集题数、`env` 模型配置、`generated_at` 生成时间、总体召回率与准确率）；
  2. 表 1 检索效果表（Recall@1/3/5/6、Hit@6、MRR，分章节级 `retrieval.overall.section` 与片段级 `retrieval.overall.chunk`）；
  3. 表 2 答案与防幻觉表（字段取自 `baseline.answer_side`：`answer_accuracy`、`citation_doc_accuracy`、`citation_section_accuracy`、`unanswerable_refusal_accuracy`、`gate_refusal_rate`、`answer_refusal_rate`、`false_refusal_rate`）。若这批是 `retrieval` 模式跑的（没有答案侧），表 2 明确说明“本次未跑 LLM 生成，无答案侧指标”，**绝不拿旧批次的准确率拼进来冒充同一次结果**；
  4. 附上产物文件的相对路径，方便用户打开核对或截图。
- 若用户要“重排 vs 不加/关键词重排”消融对比实验（对应任务书“增加检索重排模块提升召回精度”）：先读 `backend/eval/p7_rerank_ab.py`、`p7_recall_ab.py` 或 `runner.py` 顶部说明与 `argparse` 参数（或跑 `uv run python -m eval.<模块名> --help`），确认输入参数与 API 消耗后再运行，不盲跑历史实验脚本。

### 3.3 核对本机已有评测结果是否可用的只读脚本
如果用户机器上 `backend/eval/results/` 里已有跑过的结果目录，**先检查再用，读不到就重跑**：
```bash
cd backend && uv run python -c "import json,pathlib,sys; p=pathlib.Path(sys.argv[1]); j=json.loads(p.read_text(encoding='utf-8')); s=(j.get('baseline') or {}).get('answer_side') or {}; print('generated=',j.get('generated_at'),'total=',(j.get('dataset') or {}).get('total'),'env=',j.get('env'),'has_answer_side=',bool(s),'answer_accuracy=',s.get('answer_accuracy'),'chunk_r@6=',((j.get('retrieval') or {}).get('overall') or {}).get('chunk',{}).get('recall@6'))" eval/results/<结果目录>/eval_results.json
```
判断标准：`--answer-mode retrieval` 产出的报告 `answer_side` 为空 `{}`，**没有 `answer_accuracy`**，目录名叫 `full` 也不能说明它跑了答案生成。同时核对 `env` 里的 `collection`、模型是否与当前系统一致，不一致就只作参考并明确告知用户。

### 3.4 论文“实验指标定义”口径模板（解释指标或写实验小节时直接用）
- **检索召回率 Recall@k**：在测试集可回答问题上取平均，前 k 个检索结果中命中的标准证据数占该题标准证据总数的比例（`metrics.py` `recall_at_k`）。分**章节级**（按 `(doc_id, section_id)` 去重，衡量是否找对章节）和 **片段级/chunk 级**（衡量是否直接找对证据片段）。单 gold 题中 Recall@k 等于命中率 Hit@k；`Hit@k` 为前 k 个结果至少命中一个标准证据的问题比例，`MRR` 为首个命中结果倒数排名的均值。检索指标在完整排序上计算，不受送入 LLM 前的门槛截断影响。
- **答案准确率 `answer_accuracy`**（关键词要点自动判分口径，`baseline.answer_side.answer_accuracy`）：在可回答题上，答案对标准答案要点关键词的覆盖率（去空白、忽略大小写后中文子串匹配）≥ **0.67** 判为正确，取判对题目比例。引用该数字时必须写明是“标准答案要点关键词覆盖率阈值 0.67 自动判分”，不要说成人工盲评。
- **引用与幻觉抑制指标**（均在 `baseline.answer_side`）：`citation_doc_accuracy` / `citation_section_accuracy`（引用文档/章节准确率）；`unanswerable_refusal_accuracy`（不可答拒答准确率）；`gate_refusal_rate` 与 `answer_refusal_rate`（证据门槛直接拒答比例 / 模型文本拒答比例）；`false_refusal_rate`（可答题被误拒的比例，越低说明拒答策略越不误伤正常提问）。

---

## 4. OCR 与语料运维规范

1. **批量离线 OCR 论文**：
   - 离线脚本：`backend/scripts/ocr_theses.py`（在 `backend/` 下用 `uv run python scripts/ocr_theses.py ...` 调用；**运行前先读脚本参数定义或执行 `--help` 确认选项**，不要猜参数）。
   - 底层走云端 Job API：`backend/app/services/ocr_jobs.py`，端点 `PADDLEOCR_JOB_URL=https://paddleocr.aistudio-app.com/api/v2/ocr/jobs`，模型 `PADDLEOCR_MODEL=PaddleOCR-VL-1.8`，鉴权读 `.env` 的 `PADDLEOCR_TOKEN`。
   - 额度：PaddleOCR 免费 API 每日上限 **20,000 页/天**，整批论文 OCR 远低于此额度。若遇鉴权失败或额度超限，把接口原始错误信息给用户，请真人到 https://aistudio.baidu.com/paddleocr 查看 Token 与当日页数用量，不要无退避死循环重试。
   - 在线链路解耦：OCR 只用于离线把扫描论文转成文本入库，在线问答检索不实时调用 PaddleOCR。
2. **语料不入库**：`backend/data/`（含 `corpus/theses/` 论文 PDF）整目录已被 `.gitignore` 忽略且不在 Git 中，永不提交、永不推远程仓库。
