# 文溯 WenSu · 前端骨架交付说明（P2 真实链路 + P3 文档域）

> 范围：`F:\project\Wensu\frontend\`。技术栈：React 18.3 + TypeScript 5（strict）+ Vite 6 + Tailwind CSS 3.4 + React Router 6（BrowserRouter）+ TanStack Query 5 + Zustand 4 + react-markdown 9 + remark-gfm 4 + lucide-react + Radix 按需原语。
> 设计依据：`docs/design/index.html` 与 7 张 PNG（1600×1000 CSS px 基准）；接口依据：`docs/00_前后端接口契约_v1.md` 与后端 `app/api/routes_*.py` 现状。

## 一、验证结果

| 命令 | 结果 |
| --- | --- |
| `pnpm install` | 通过（esbuild 构建脚本已批准；lockfile 已生成） |
| `pnpm typecheck` | 通过，零 TypeScript 报错 |
| `pnpm lint` | 通过，0 error / 0 warning |
| `pnpm test` | 通过，1 个用例（`cn` 类名合并） |
| `pnpm build` | 通过，零错误、零 warning |
| `pnpm dev` | 5173 启动成功；`/`、`/chat/demo`、`/library`、`/compare`、`/history` 均返回 200；real 模式经代理访问 8000，验证后关闭前端 dev（后端 8000 未重启） |

### 构建产物摘要（`pnpm build`）

| 产物 | 体积 | gzip |
| --- | --- | --- |
| `dist/index.html` | 0.92 kB | 0.68 kB |
| `dist/assets/index-*.css` | 40.38 kB | 8.74 kB |
| `dist/assets/index-*.js` | 502.07 kB | 159.06 kB |

- 模块数：1967；无 chunk 告警（`chunkSizeWarningLimit=1200`）。
- 未引入 antd / element / shadcn 整套组件库；图标全部 lucide-react，无 iconfont；未引入 EventSource / WebSocket / tRPC / GraphQL。

### 真实后端联调证据（本轮 real 模式，后端 `http://127.0.0.1:8000` 在线）

> 复验口径：前端以 `VITE_API_MODE=real` + `VITE_API_BASE=/api` 起 Vite dev（5173，代理 `/api`→8000）；下列 HTTP 码与数值均为本轮实抓，非 mock 估算。后端进程未被本任务重启 / kill。

| 接口 | 实测结果 |
| --- | --- |
| `GET /api/health` | 200；`default_collection=thesis_v2_bge_m3`、`chunk_strategy=section_tree_v2`、`chunker_version=2.0`、`rerank_top_k=6`、`evidence_min_score=0.35` |
| `GET /api/stats/overview` | 200；`documents=12`、`chapters=630`、`chunks=1521`、`citation_coverage=1.0` |
| `GET /api/documents?page_size=20` | 200；`total=12`，其中 `indexed=8`、`needs_ocr=4`（扫描件 chunks=0 / chapters=0） |
| `GET /api/documents/{id}/chapters` | 200，`{ items }` 解包；样例文档 57 章（见 §七 章节数口径缺口） |
| `GET /api/documents/e26911aa31a2/file`（Range `bytes=0-1023`） | **206**，1024 字节，`Content-Type=application/octet-stream`，`Content-Disposition=inline` |
| `POST /api/chat/stream`（DSP/GPS/GSM/GIS 硬件模块问题） | 200 `text/event-stream`；事件序列 `conversation → citations → steps → retrieval → delta×N → verification → done`；6 条 citations 全部带 `doc_id / page_start / page_end / section_path / chunk_id`；整流约 5.4s |
| `GET /api/conversations` | 200；`total=5`，列表项字段为 `id / title / collection / pinned / created_at / updated_at` |
| `GET /api/compare?limit=20` | 200；`count=0`，历史对比列表为空 |

- 真实引用页码（测试文档 `e26911aa31a2` 张樨《基于DSP_GPS_GSM_GIS…》）：[1] p5、**[2] p34**、**[3] p78**、[4] p12、[5] p14–15、[6] p11–12；与后端 citation 实测一致。
- 无头 Chrome（CDP 驱动，真实等待 ≥9s 再截屏）逐屏目检；截图存于 `frontend/.run/`（已被根 `.gitignore` 的 `.run/` 规则忽略，不入库），前缀 `real-*.png`。

### 截图清单（1600×1000 CSS px）

| 屏 | 文件 | 真实数据核对结果 |
| --- | --- | --- |
| 01 首页 `/` | `real-home.png` | 统计 12 篇 / 630 章 / 1,521 片段 / 0 无依据；最近解析两条「扫描件 · 待 OCR」徽标正确 |
| 02 问答 `/chat/demo?q=…` | `real-chat.png`、`real-chat-cite3.png` | 7 步检索、命中 6 段；答案角标 2/2/2/3/5/2/1；点角标 3 → 右栏 3 号卡高亮；6 条页码齐全；「打开原文」拼 `/api/documents/e26911aa31a2/file#page=78` |
| 03 文档库 `/library` | `real-library.png` | 12 张文档卡、4 条待 OCR 徽标；统计 12 / 630 / 1,521 / 8·12；右栏章节列表渲染 |
| 04 对比 `/compare` | `real-compare.png` | 12 篇文档多选框真实列出；结果三卡仍为占位（历史对比为空，POST 未首屏触发） |
| 05 历史 `/history` | `real-history.png` | 5 条会话真实渲染（标题 + 相对时间）；消息数 / 关联文档 / 徽标字段后端未回传，元信息行为空 |

## 二、目录树（两层）

```
frontend/
├─ index.html                  # 入口 HTML（标题「文溯 WenSu · 毕设文献智能问答」）
├─ package.json                # scripts: dev/build/preview/typecheck/lint/test
├─ vite.config.ts              # /api 代理 → 127.0.0.1:8000，outDir=dist
├─ tailwind.config.ts          # 语义令牌 → CSS 变量映射
├─ postcss.config.js
├─ tsconfig.json               # strict + @/* 路径别名
├─ eslint.config.js
├─ pnpm-workspace.yaml         # 批准 esbuild 构建脚本
├─ .env.example                # VITE_API_MODE=mock|real、VITE_API_BASE=/api
├─ README.md
└─ src/
   ├─ main.tsx                 # 挂载入口 + QueryClient
   ├─ App.tsx                  # 路由表 + ⌘K 快捷键
   ├─ styles/                  # tokens.css（唯一色值来源）/ globals.css（组件样式）
   ├─ api/                     # http / sse / types / queries / mock
   ├─ store/                   # uiStore（仅 UI 态）
   ├─ components/              # AppShell / Sidebar / Topbar / SourcePanel / MarkdownAnswer / ExportDialog
   ├─ lib/                     # utils（cn / formatRelativeTime）
   └─ pages/                   # Home / Chat / Library / Compare / History
```

## 三、本轮 P2 / P3 接入状态（A–D，real 模式已复验）

> 复验结论：A / B / C 主链路真实跑通；D 为半通（列表真实、结果与批量操作待后端）。

### A. 真实 SSE 接驳 —— ✅ 真通（real 模式实测）

- `VITE_API_MODE=real` 时 `startChatStream` 走 `POST {API_BASE}/chat/stream`，`http.ts` 统一错误解析 `{detail}`，`sse.ts` 切帧解析 `event:` / `data:`、JSON 失败回退纯文本、`AbortController` 可中断、半帧 / 粘包留 buffer 拼齐。
- **本轮修复**：后端帧分隔为 `\r\n\r\n`，初版按 `\n\n` 切帧切不到（`\r\n\r\n` 不含相邻 `\n\n`），导致整流静默空答案；已在解码后先归一化 `\r\n → \n` 再切帧（`sse.ts`）。
- 事件序列完整消费：`conversation → citations → steps → retrieval → delta×N → verification → done`，`citations` 先于 `steps` 到达也各自独立入 store。实测 7 步，`elapsed_ms=null` 的 4 步（交叉验证 / 冲突判定 / 生成答案等）显示「—」，非 null 步显示秒数（如召回 0.2s、重排 0.9s）。
- 真实答案引用标记为 `[来源 n]` / `[n]`（非 mock 的 `⟦n⟧`），`MarkdownAnswer` 正则已兼容三种写法 `⟦n⟧ / [来源 n] / [n]`。
- `error` 帧与网络异常落地为错误态；空证据 / 拒答（`refused_by` 非空且非 `none`，或 `done` 时答案与引用均为空）显示拒答卡片。
- verification 字段为 `unsupported_claims: string[]`（另含 `citation_indices / invalid_indices / support_score / stripped_citations / notes / refused_by`）；前端取 `unsupported_claims.length` 计数。

### B. 角标 → 页码 → 原文 PDF 链路 —— ✅ 真通（real 模式实测）

- 点击正文角标 `[n]` → `setActiveCite(n)` + 打开右栏 → 对应卡片高亮并 `scrollIntoView({ block: 'nearest' })`。实测点击 3 号角标，右栏 3 号卡（p78）同步高亮。
- 引用卡页码：`page_start == page_end` 显示「第 N 页」，不同则「第 N–M 页」；页码缺失显示「页码待定位」。6 条实测页码 p5 / p34 / p78 / p12 / p14–15 / p11–12 全部正确。
- 「打开原文」拼接 `/api/documents/{doc_id}/file#page={page_start}`，`window.open(..., '_blank', 'noopener')`；实测截获跳转 `/api/documents/e26911aa31a2/file#page=78`；文件接口 Range 返回 206 + 1024 字节。`doc_id` 或页码缺失时不渲染该链接；前端不引入 pdf.js。
- 「复制」按钮复制 `text_snippet` 到剪贴板（非安全上下文失败时静默忽略）。

### C. 文档库接真实 `/api/documents` —— ✅ 真通（real 模式实测）

- `useDocuments({ query, fileType, status, page, pageSize })`：搜索关键词 / 状态分段 / 分页走后端查询参数，不在前端全量过滤；响应按 `{ items, total, page, page_size }` 解包。实测 12 张卡、4 条 `needs_ocr` 徽标。
- `useChapters(docId)` 接 `GET /api/documents/{doc_id}/chapters`，按 `{ items }` 解包；未选中 / 选中项不在列表时默认选中第一篇 indexed 文档。
- `status=needs_ocr`（纯图扫描件）：卡片徽标「扫描件 · 待 OCR」，子项「待 OCR / 0 片段」，右栏给 OCR 占位文案；解析进行中（pending/parsing/cleaning/chunking/embedding）右栏显示「正在解析中」。
- 统计块接 `/api/stats/overview`：12 篇 / 630 章 / 1,521 片段；已完成解析数由列表 `indexed` 过滤（实测 8 / 12），不再前端汇总章节 / 片段数。
- 页数 / 字数 / 章数 / 片段数取后端字段；`words=0` 显示「字数 —」，不做前端估算。相对时间由 `uploaded_at` / `updated_at` 本地格式化。

### D. 04 对比 / 05 历史 —— 🟡 半通（列表真实，结果与批量操作待后端）

- **05 历史**：`useConversations` 接 `GET /api/conversations`，实测 5 行渲染（标题 + 相对时间）；字段已兼容后端 `id`（别名 `conversation_id ?? id`）。后端未回传 `message_count / first_question / doc_names / badges`，元信息行为空；分组（置顶 / 今天 / 近 7 天）、批量选择 / 置顶 / 删除 / 导出未接入。
- **04 对比**：选择条从 `/api/documents` 拉取 12 篇真实文档；`useCompareMutation` 选中 ≥2 篇时 `POST /api/compare`。后端 `/compare` 历史 `count=0`，对齐表 / 差异卡 / 对齐度条当前保留占位骨架；`difference_cards / alignment_score` 等模型字段未回传，前端类型已留可选。
- **未接入（保留标注）**：批量置顶 / 删除 / 导出（`/conversations/batch`、`/conversations/export`）、对比历史列表、上传进度 SSE。

## 四、已还原（与设计图对齐）

### 骨架与令牌
- 全屏 `100vh`、`.app` flex 布局，主区不出现页面级滚动条；侧栏 266px（≤1120px 收为 228px）、顶栏 60px。
- 色值、字体族、阴影、圆角、描边全部走 `tokens.css` 变量；Tailwind 配置只做语义名映射，组件内不散落十六进制。
- 宋体族用于大标题 / 章节题 / 引用原文，无衬线族用于界面；字体本地系统回退优先（离线可用），CDN 字体在 `index.html` 中以注释可选开启。

### 01 新建问答 `/`
- 宋体大标题两行，第二行「有据可查」凌霄橙 + 手写下划线；副文案逐字照原型。
- 四个统计块接 `/api/stats/overview`，real 实测 **12 / 630 / 1,521 / 0**（mock 模式仍用本地演示值）。
- 主输入框：占位文案、内嵌「上传文档 / 范围：全部 4 篇 / 深度检索 / 强制溯源」四控件、右下青绿圆形发送键；底部溯源提示 + Enter / Shift+Enter 键位提示。
- 四张功能卡；「最近解析」三条（类型标签、已解析·N 章、解析中 78% 橙标、相对时间）。
- 发送后写入提问并跳转 `/chat/new`，触交流式。

### 02 问答与溯源 `/chat/:id`（核心屏）
- 用户气泡（右下「已选 4 篇文档 · 10:42」）；助手行青绿圆形 logo +「文溯」+「引用覆盖 100%」「N 段原文」胶囊。
- 可折叠「已完成 7 步检索 · 用时 4.2 秒 · 命中 4 个段落」卡；7 步逐条带图标 / 文案 / 右侧耗时，耗时 **0.2 / 0.6 / 0.4 / 0.9 / 1.6 / 0.3 / 0.2 s**（mock 与设计图一致）。
- Markdown 答案：二级标题橙色竖条编号；正文 `[n]` 渲染为橙色可点角标；对照表三行判定 **冲突 / 冲突 / 一致**（橙 pill / 青 pill）；流式期间同样走 Markdown 渲染，末尾带闪烁光标。
- 文档 chips 行（真实模式由引用文档名去重生成）+「追加文档」；底部追问输入框（深度检索 / 强制溯源 + 发送键）。
- 右侧「原文溯源」面板：标题 + 段数计数 + 关闭；三个 tab；引用卡（序号 badge、文档名 / 章节路径、分数 + 青色进度条、被引段落、页码、「打开原文 · 复制」），mock 引用分 **0.94 / 0.91 / 0.88 / 0.86**。
- 点击正文角标 → 右栏对应卡高亮并平滑滚动；「溯源」开关控制面板显隐；≤1120px 自动隐藏（CSS 媒体查询）。

### 03 文档库 `/library`
- 页头 + 统计块；拖拽上传区 + 三条上传进度（静态 mock）；分段筛选 + 搜索框 + 排序 / 视图按钮。
- 文档卡网格：类型图标、页数 / 字数 / 章数 / 片段数 / 相对时间、状态 pill 与附加标签、行内操作按钮。
- 右栏章节结构面板：章节点位、页码、选中章一句话摘要；「生成全文总结」「复制 / 导出本章」按钮；点选文档切换右栏数据；扫描件 / 解析中给出占位文案。

### 06 导出弹窗（Radix Dialog，顶栏「导出记录」打开）
- 三种格式卡；三种范围单选；四项内容开关；右侧深色目录树预览；底部隐私说明 + 取消 / 导出。
- Radix Dialog 处理遮罩、焦点圈定与 Esc 关闭。

### 数据层
- `http.ts`：fetch 封装、统一 `{detail}` 错误解析、`ApiError` 携带 status；查询参数支持 string / number / boolean。
- `sse.ts`：POST + fetch + ReadableStream；按 `\n\n` 切帧、解析 `event:` / `data:`、JSON 失败回退纯文本、`AbortController` 可中断、半帧 / 粘包留 buffer。
- `types.ts`：按契约与后端模型手写类型，未编造契约外字段（扩展字段均为可选）。
- mock 事件序列严格按契约 §3.2：`conversation → citations → steps → retrieval → delta×N → verification → done`。
- Zustand 只放 UI 态（会话、答案缓冲、步骤、引用、面板开合、选中文档、拒答 / 错误态）；服务端数据一律 TanStack Query。

## 五、未还原 / 待接入

- **04 跨文档对比**：选择条已接文档列表；对齐表 / 差异卡 / 对齐度条需后端返回 `matrix.cells[].conflict`、`difference_cards`、`alignment_score` 后成形；当前未返回时保留占位骨架。
- **05 问答历史**：列表已接 `/api/conversations`；分组（置顶 / 今天 / 近 7 天）、批量选择条、批量置顶 / 删除 / 导出待 `/batch` 与 `/export` 接通。
- **07 设计规范页**：未单独建路由；色板 / 字阶 / 组件规范令牌已集中在 `tokens.css`，后续可补静态展示页。
- 文档库上传进度为静态 mock，未接 `upload-async` 与 `tasks/{id}/events` SSE 轮询 / 推送。
- 导出弹窗「导出」按钮仅关闭弹窗，尚未调用 `POST /api/conversations/export` 下载文件流。
- 02 屏答案底部「复制 / 重新生成 / 有帮助」、03 卡片行内操作、搜索框 / 分段控件为视觉态，暂无后端行为。

## 六、与原型的已知偏差

1. 引用段落内的 `<mark>` 高亮词：mock 文本整段平铺，未做关键词拆词高亮（`.quote mark` 样式已预留，后端回传高亮区间后可接）。
2. 右栏宽 406px（≤1420px 收 360px）；原型 02 右栏卡片间距 / 截断行数按整屏高估算，长段落未做 2 行截断。
3. 首页「最近解析」相对时间由 `uploaded_at` 本地格式化；历史 / 文档库时间同口径，未使用后端 `time_label`。
4. 未联网加载 Noto 字体，标题 / 正文走系统宋体、黑体回退；在无中文字体的极端环境下字形可能与设计图略有差异。
5. 答案 Markdown 表格判定 pill 由单元格文本「冲突 / 一致」映射；未来若后端返回结构化判定字段，应改为直接渲染字段。
6. 原型为 hash 路由，本骨架按要求使用 BrowserRouter；刷新子路径由 Vite / 后端 StaticFiles 兜底 index.html。
7. 导出弹窗的入场动画为纯淡入（居中定位用 `translate(-50%,-50%)` 保留，未再叠加位移 / 缩放），与原型的 `pop` 微动效仅有细微差异。
8. 流式期间答案经 `MarkdownAnswer` 解析，未闭合的标题 / 列表先按段落成形、表格在分隔行与各行齐之前保持半成形；流式末尾渲染细闪烁光标，`done` 后消失。极短窗口内未闭合的 `**` 强调标记可能闪现星号，未做尾随标记裁剪。
9. 侧栏首组右侧标签为「置顶 1」（前缀小字「置顶」+ 计数）；选中项白底浮起，左侧 3px 竖条按原型 CSS 为青绿 jade，前置圆点为凌霄橙（侧栏导航项的竖条才是橙色）。
10. 答案底部「复制 / 重新生成 / 有帮助」操作行已实现（纯视觉态），位于答案下方；长答案时处于首屏可视区下方、需上滚可见，原型 02 首屏同样未露出该行。
11. ~~文档库统计块由 mock 文档前端汇总~~ 已接 `/api/stats/overview`（篇数 / 章节 / 片段取统计接口，已解析数按列表 indexed 过滤）；列表项 `chapters` 元数据与 `/chapters` 实返条数可能不一致（见 §七 9），章节数以后者为准。
12. mock 模式下文档库仅 5 条示例论文；real 模式以后端注册表为准（本轮实测 12 篇：8 indexed + 4 needs_ocr）。

## 七、契约缺口 / 前后端待确认

> 以下字段在契约与后端模型中尚未齐备，前端未擅自编造；缺失时给空值 / 占位文案。

1. **文档附加标签**：文档卡展示标签（主文档、对比文献、含图表数等）`DocumentSummary` 无 `tags / category` 字段，需补充或约定由文件名 / 集合推导。
2. **会话列表扩展字段**：后端 `GET /api/conversations` 列表项实测回 `id / title / collection / pinned / created_at / updated_at`（无 `conversation_id`，前端已兼容 `id` 别名）；契约 §6.1 约定的 `message_count / first_question / doc_names / badges` 尚未返回，前端缺省为空；点击历史会话回填问题 / 答案的会话详情接口也待确认。
3. **对比结果扩展字段**：后端 `CompareResult` 模型当前仅有 `matrix / conclusion / differences`；契约 §5.1 的 `comparison_id / alignment_score / dimensions / difference_cards` 与 `cells[].conflict` 待补，前端类型已留可选。
4. **`needs_ocr` 状态枚举**：`DocStatus` 目前枚举不含 `needs_ocr`；前端已按「扫描件待 OCR」处理，需后端在状态机 / 注册表中固定该状态值并在 `/api/documents` 列表回传。
5. **导出预估体积**：导出范围选项的体积预估，契约未提供；建议导出前由后端给 `estimate_bytes`，否则前端只展示消息数。
6. **对比分项对齐度**：04 屏分项百分比（方法重合 / 术语一致 / 指标可比 / 结论互证）契约仅有总体 `alignment_score`，需补分项数组。
7. **消息已选文档数**：对话页用户气泡「已选 4 篇文档」的数量，需在会话 / 消息体中明确 `doc_ids` 或 `doc_count` 来源。
8. **章节摘要 SSE 载荷**：需确认摘要生成 SSE 的 `chapter_started / chapter_done` 载荷是否带 `section_id`，以便前端逐条更新章节摘要。
9. **章节数口径已对齐**：列表项 `chapters` 与 `/documents/{id}/chapters` 的 items 长度同源同算（向量库 metadata 中 distinct `section_id`；未产生 chunk 的空章节不计入），不再出现列表 66、章节接口 57 这类偏差。
10. **章节层级未做可折叠树**：`/chapters` 项仅回 `section_id / title / level / page_start / page_end / char_count / chunk_count / has_summary / summary`，无 `parent_id / children`；`section_path` 仅出现在 citation 上。前端当前按平铺列表渲染，未按 `level` 缩进 / 折叠展开；待后端补父子层级后接树形控件。
11. **verification 字段命名**：后端已统一为契约字段 `unsupported_claims: string[]`（旧名 `unsupported_numbers` 已移除，不留双名），另含 `citation_indices / invalid_indices / support_score / stripped_citations / notes / refused_by`。
12. **health 字段名**：`/api/health` 实测回 `embedding_model / embedding_dimension`（前端 `HealthInfo` 类型为 `model / dimension`），未影响当前渲染；类型字段名待与契约对齐。

## 八、给后端的联调注意事项

1. **SSE 事件序列与中断**：问答流固定顺序 `conversation → citations → steps → retrieval → delta×N → verification → done`（契约 §3.2；后端现状在 `retrieval` 后补推 `steps`，前端按事件名独立消费，不依赖固定先后）。`steps[].elapsed_ms` 必须是实测值，未埋点传 `null` 不要传 0；`delta` 载荷为纯文本增量，中文不转义；`error` 帧用 `event: error` + 可读文案。前端 `AbortController` 中断后，后端不得在回收前留下空会话。
2. **错误与空态 / P0 接口**：业务错误体统一 `{detail: string | object}`；401/403/409 语义保留。前端任何接口失败都退化为可读空态、不白屏；`/api/stats/overview`、`/api/documents`、`/documents/{id}/chapters`、`/chat/stream`、`/documents/{id}/file` 为 P0，缺失会直接影响 01/02/03 屏主链路。
3. **引用定位口径**：`Citation.index` 从 1 起，正文角标与右栏卡片按 `index-1` 对齐；`doc_id / page_start / page_end / section_title / text_snippet` 必须齐全；「打开原文」走 `GET /api/documents/{doc_id}/file#page={page_start}`（契约 §2.5，Range 206 已支持），前端不引入 pdf.js。扫描件在 OCR 完成前不要回传空章节 / 片段。
