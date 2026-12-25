# 文溯 WenSu · 前端骨架

毕设文献智能问答系统前端第一阶段骨架：React 18.3 + TypeScript 5 + Vite 6 + Tailwind CSS 3.4 + React Router 6 + TanStack Query 5 + Zustand 4。

## 环境要求

- Node.js 22.x、pnpm 11.x

## 安装与启动

```bash
pnpm install      # 安装依赖
pnpm dev          # 开发服务器，默认 http://127.0.0.1:5173
pnpm build        # 类型检查 + 产物构建到 dist/
pnpm preview      # 预览构建产物
```

## 校验脚本

```bash
pnpm typecheck    # tsc --noEmit，严格模式
pnpm lint         # eslint
pnpm test         # vitest 单测
```

## 数据模式：mock / real

配置见 `.env.example`，复制为 `.env.local` 后修改：

| 变量 | 取值 | 说明 |
| --- | --- | --- |
| `VITE_API_MODE` | `mock`（默认）/ `real` | `mock` 全部走本地模拟数据与模拟 SSE 流，脱离后端可跑；`real` 走后端接口 |
| `VITE_API_BASE` | `/api` | 后端接口前缀，开发期由 Vite 代理到 `http://127.0.0.1:8000`（见 `vite.config.ts`） |

- `mock` 模式下首页统计（12 / 148 / 3,204 / 0）、7 步耗时、引用分（0.94 / 0.91 / 0.88 / 0.86）等数值与设计图一致。
- `real` 模式下请先启动后端；未连通时页面退化为空态，不白屏。

## 目录结构

```
frontend/
├─ index.html                  # 入口 HTML（标题「文溯 WenSu · 毕设文献智能问答」）
├─ vite.config.ts              # 构建配置、/api 代理、dist 产物
├─ tailwind.config.ts          # 语义令牌 → CSS 变量映射
├─ postcss.config.js
├─ tsconfig.json              # strict
├─ .env.example
└─ src/
   ├─ main.tsx                # 挂载入口、QueryClient
   ├─ App.tsx                 # 路由表 + 全局快捷键（⌘K）
   ├─ styles/
   │  ├─ tokens.css           # 设计令牌（色值 / 字体 / 阴影，唯一色值来源）
   │  └─ globals.css          # 组件样式（自原型抽取改写，非 innerHTML 注入）
   ├─ api/
   │  ├─ http.ts              # fetch 封装、统一 {detail} 错误解析
   │  ├─ sse.ts               # POST + fetch + ReadableStream 的 SSE 解析器（可中断、半帧粘包）
   │  ├─ types.ts             # 按接口契约手写的类型
   │  ├─ queries.ts           # TanStack Query hooks + 流式入口
   │  └─ mock/                # mock 数据、打字机模拟、事件序列
   ├─ store/uiStore.ts        # Zustand：仅 UI 态（会话 / 缓冲 / 面板 / 选中文档）
   ├─ components/             # AppShell、Sidebar、Topbar、SourcePanel、MarkdownAnswer、ExportDialog
   └─ pages/                  # Home / Chat / Library / Compare / History
```

## 样式纪律

- 颜色只引用 `tokens.css` 中的 CSS 变量；标题与引用原文用宋体族，界面用无衬线族。
- 字体优先本地系统回退（Noto Serif SC / Songti SC / SimSun；Noto Sans SC / PingFang SC / Microsoft YaHei），答辩机器离线可正常显示；联网字体 CDN 在 `index.html` 中以注释形式给出，可按需开启。
- 圆角 9–18px，1px 暖灰描边 `#E5E1D6`，阴影只用 `--sh-1 / --sh-2 / --sh-3`。
