# 两段式 steps 回填 · 实现与验收报告

日期：2026-12-25
范围：问答流式链路的 `steps` 帧两段式回填；**未改 SSE 契约字段结构**，未改入库 / 解析 / 对比链路。

## 1. 目标与落地结论

| 要求 | 落地情况 |
|---|---|
| 检索段各步（intent/recall/section/rerank）实时发 steps 帧 | ✅ 第一段帧在 `retrieval` 事件处实时下发 |
| crosscheck / conflict / compose 生成结束后第二段回填帧补发 | ✅ 第二段帧在 `verification` 之后、`done` 之前补发，复用同一帧结构（同 id、同字段） |
| 前端按 step id 覆盖更新（upsert），不追加重复项 | ✅ 新增 `upsertSteps` 纯函数，store 按 id 合并；同 id 只渲染一行 |
| 断言回填帧耗时非 null、结束时间不早于生成完成时间 | ✅ 后端用例覆盖实测非负、秒表单调（生成开始 ≤ 生成完成 ≤ 校验完成）；前端用例覆盖 null 被实测值覆盖 |
| 真测不到仍传 null，禁止造假 | ✅ `conflict` 在 chat 链路无独立检测器，恒为 `null`；`section` 无埋点保持 `null` |

## 2. 改动清单

### 后端
- `backend/app/core/rag_engine.py`（仅流式 steps 埋点部分；`ingest_file` / 入库 / 解析逻辑未动）
  - 新增内部事件 `step_timings`：携带 `compose_ms / crosscheck_ms / conflict_ms` 与秒表读数 `compose_started_at / compose_finished_at / crosscheck_finished_at`。
  - `compose` 计时：LLM 流式生成墙钟（sync `_stream_with_chain` / async `aquery_stream` / 旧链路 `query_stream` 三处）。
  - `crosscheck` 计时：答案校验（verifier）墙钟。
  - `conflict_ms`：chat 链路无独立多文档冲突判定检测器，恒为 `None`（对比一致性由 `/compare` 链路负责），不造假。
  - 秒表读数只供后端断言物理先后，**不进入对外 SSE 帧**。
- `backend/app/api/routes_chat.py`
  - `_build_steps(..., timings=None)`：第一段 `timings=None` 时后三步 `elapsed_ms=None`；第二段回填帧用实测耗时覆盖。
  - 事件流：收到 `step_timings` 后补发第二段 `steps` 帧；`step_timings` 为引擎内部事件，不外发。
- `backend/tests/test_steps_event.py`：两段式用例（见 §5）。
- `backend/tests/test_langchain_chain.py`：引擎级秒表单调断言 + 事件顺序断言适配。

### 前端
- `frontend/src/api/types.ts`：`RetrievalStep` 字段不变，补「同 id 可被后续帧多次更新、按 id upsert」注释。
- `frontend/src/lib/steps.ts`（新增）：`upsertSteps(current, incoming)` 按 id 合并，同 id 覆盖、保留首帧顺序、新 id 追加。
- `frontend/src/lib/steps.test.ts`（新增）：4 条 upsert 用例。
- `frontend/src/store/uiStore.ts`：新增 `upsertSteps`；保留 `setSteps`。
- `frontend/src/pages/ChatPage.tsx`：`steps` 事件改用 `upsertSteps`。
- `frontend/src/api/mock/data.ts`：拆出 `MOCK_STEPS_STAGE1`（后三步 null）/ `MOCK_STEPS_STAGE2`（实测值回填），`MOCK_STEPS` 保留为最终合并态。
- `frontend/src/api/mock/index.ts`：mock 流改为两段帧（verification → steps(2 回填) → done）。

### 文档
- `docs/00_前后端接口契约_v1.md` §3.2：事件序列补第二段回填帧；约束补「两段式回填 / 同 id 可多次更新 / 字段结构不变 / 测不到传 null」。
- `backend/docs/api.md`：steps 两段式语义说明，字段不变。

## 3. 帧协议（字段结构未变）

对外帧仍为 `{"id","label","detail","elapsed_ms","status"}`，7 个固定 id：
`intent / recall / section / rerank / crosscheck / conflict / compose`。

事件序列：

```
conversation → citations → steps(第一段) → retrieval → delta×N
            → verification → steps(第二段·回填) → done
```

- 第一段：检索段各步带实测耗时；crosscheck / conflict / compose 的 `elapsed_ms` 为 `null`。
- 第二段：同 id 覆盖更新；检索段数值保持不变；未携带字段保留首帧值。
- 无证据拒答：只发第一段帧，后三步 `status:"skipped"`，不补发回填帧。

## 4. 真实流式验证（直连 127.0.0.1:8000，真实 LLM / embedding / rerank）

探针：`.run/probe_steps.py`（stdlib，无第三方依赖）。集合 `thesis_v2_bge_m3`。

### 4.1 可回答问题 A
问：「本文设计研制的是一种基于什么工艺、面向多少路模拟信号选择的模块？」

事件序列：
```
conversation, citations, steps, retrieval, delta×128, verification, steps, done
```

| step id | 第一段 elapsed_ms | 第二段 elapsed_ms（回填） | status |
|---|---:|---:|---|
| intent | 0.0 | 0.0 | done |
| recall | 209.9 | 209.9 | done |
| section | null | null | done |
| rerank | 1017.8 | 1017.8 | done |
| crosscheck | null | **0.5** | done |
| conflict | null | null | done |
| compose | null | **1971.2** | done |

答案：本文设计研制的是一种基于厚膜（混合）集成工艺、面向 64 路模拟信号选择的开关模块（引用 1/2/4）。verification：`passed=true, support_score=0.568, refused_by=none`。

### 4.2 可回答问题 B
问：「厚膜元器件的膜厚一般在什么范围？」

| step id | 第一段 elapsed_ms | 第二段 elapsed_ms（回填） | status |
|---|---:|---:|---|
| intent | 0.0 | 0.0 | done |
| recall | 176.8 | 176.8 | done |
| section | null | null | done |
| rerank | 1403.2 | 1403.2 | done |
| crosscheck | null | **0.2** | done |
| conflict | null | null | done |
| compose | null | **798.2** | done |

### 4.3 拒答路径（对照）
问：「请详细介绍量子引力和弦理论的数学框架。」

- 只出现 **1 段** steps 帧，无回填帧；
- `section / crosscheck / conflict / compose` 均为 `status:"skipped"`，耗时 `null`；
- verification：`notes=["no_evidence_refusal"], refused_by="gate"`。

### 4.4 读数说明（防造假）
- `compose` 为 LLM 生成墙钟（A 1971.2 ms / B 798.2 ms），与 delta 流式时长同量级；`crosscheck` 为本地校验墙钟（0.2–0.5 ms），符合本地二元组比对的预期量级。
- 物理先后由后端秒表断言保证：`compose_started_at ≤ compose_finished_at ≤ crosscheck_finished_at`；不允许回填出「校验完成早于生成完成」的数据。
- `conflict` 在 chat 链路确实没有独立检测器，两段帧均为 `null`，未编造数值；`section` 无耗时埋点，保持 `null`。

## 5. 测试与门禁结果

### 后端
命令：`cd backend; F:\project\smartkb-rag\.venv\Scripts\python.exe -m pytest -q`

- 结果：**371 passed**（基线 326；新增两段式用例后只增不减）。
- 新增/扩展用例：
  - `TestBuildStepsPayload::test_stage_one_post_gen_steps_are_null`：第一段后三步必须为 null。
  - `TestBuildStepsPayload::test_backfill_fills_post_gen_timings`：第二段回填 compose/crosscheck 实测值，conflict 保持 null，检索段数值不变。
  - `TestTwoStageBackfill::test_two_frames_same_ids_stage1_null_stage2_filled`：两帧同 id、顺序正确、null 被实测值覆盖。
  - `TestTwoStageBackfill::test_no_backfill_frame_when_timings_absent`：无 `step_timings` 路径只发一段帧。
  - `TestEngineWithChain::test_stream_emits_post_gen_timings_monotonic`：实测耗时非负、秒表单调、事件顺序 verification → step_timings → done。

### 前端
命令（`frontend` 目录，`pnpm.CMD`）：

| 门禁 | 结果 |
|---|---|
| `pnpm typecheck` | ✅ 通过 |
| `pnpm lint` | ✅ 通过（0 warning） |
| `pnpm test` | ✅ 5 passed（steps.test.ts 4 + utils.test.ts 1） |
| `pnpm build` | ✅ `tsc --noEmit && vite build` 成功 |

upsert 用例覆盖：同 id 只保留一行并覆盖耗时；首帧 null 被第二段实测值覆盖；保留首帧顺序、新 id 追加；后帧缺字段不清先帧值。

## 6. 未触碰的范围

- 未改 `ingest_file` 与入库 / 解析逻辑；未碰 `sectionizer.py / document_loader.py / chunker.py`、对比链路（`compare_service.py / routes_compare.py`）、`backend/data/**`、`backend/scripts/ocr_*.py`。
- 未重建索引、未动向量库；numpy 保持 **1.26.4**（未升级）。
